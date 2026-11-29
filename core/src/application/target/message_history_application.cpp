#include "kiarabot/core/application/target/message_history_application.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <string_view>
#include <utility>

#include "kiarabot/core/domain/target/runtime_rules.hpp"

namespace kiarabot::core::target {
namespace {
constexpr std::string_view kMethod = "kiarabot.v1.RuntimeService/ListMessageRecords";
Failure failure(ErrorCode code, Recovery recovery = Recovery::Diagnose) {
  return {code, Acceptance::NotAccepted, recovery, {}, {}};
}
bool text(std::string_view value, std::size_t maximum) {
  return value.size() <= maximum && value.find('\0') == std::string_view::npos &&
         value.find('\n') == std::string_view::npos && value.find('\r') == std::string_view::npos;
}
std::string binding(const MessageHistoryQuery& query) {
  std::string value = "1";
  for (const auto* part :
       {&query.account_id.value, &query.direction, &query.status, &query.conversation_id}) {
    value += '\0';
    value += *part;
  }
  value += '\0';
  return value;
}
class Application final : public MessageHistoryApplication {
public:
  explicit Application(MessageHistoryDependencies dependencies)
      : dependencies_(std::move(dependencies)) {}
  Outcome<MessageHistoryPage> list(const MessageHistoryCommand& command) override {
    try {
      auto query = command.query;
      const auto& context = command.context;
      const auto& auth = context.authentication;
      const auto started = dependencies_.now();
      if (!valid_message_history_query(query) || context.method != kMethod) {
        return failure(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
      const auto* peer = std::get_if<PlatformPeer>(&auth.direct_peer);
      if (!peer || peer->service != Service::Control) {
        return failure(ErrorCode::PermissionDenied, Recovery::Authenticate);
      }
      if (!canonical_id(auth.subject.value) || auth.audience != Service::Runtime ||
          auth.authorization_version.value == 0 || auth.verified_at <= TimePoint{} ||
          auth.proof.empty() || auth.expires_at <= started) {
        return failure(ErrorCode::Unauthenticated, Recovery::Authenticate);
      }
      if (context.deadline <= started) {
        return failure(ErrorCode::Timeout, Recovery::Backoff);
      }
      const ResourceRef resource{ResourceKind::Account, query.account_id};
      const std::vector<ResourceRef> scope{resource};
      if (std::none_of(auth.scopes.begin(), auth.scopes.end(), [&](const auto& entry) {
            return entry.resource == resource && entry.permission == "message.read";
          })) {
        return failure(ErrorCode::PermissionDenied, Recovery::Authenticate);
      }
      if (!dependencies_.authorization.available()) {
        return failure(ErrorCode::UpstreamUnavailable, Recovery::Backoff);
      }
      auto authorized = dependencies_.authorization.check(
          {auth, Permission::MessageRead, std::string{kMethod}, scope, context.deadline});
      if (const auto* rejected = std::get_if<Failure>(&authorized)) {
        return *rejected;
      }
      const auto& decision = std::get<RuntimeAuthorizationDecision>(authorized);
      const auto checked = dependencies_.now();
      if (!decision.allowed) {
        return decision.denial.value_or(failure(ErrorCode::PermissionDenied));
      }
      if (decision.denial || decision.subject != auth.subject || decision.scope != scope ||
          decision.permission != Permission::MessageRead ||
          decision.authorization_version.value == 0 ||
          decision.checked_at < started - std::chrono::seconds{2} ||
          decision.checked_at > checked + std::chrono::seconds{2}) {
        return failure(ErrorCode::Internal);
      }
      if (!command.cursor.empty()) {
        auto decoded = decode_message_history_cursor(query, command.cursor);
        if (const auto* rejected = std::get_if<Failure>(&decoded)) {
          return *rejected;
        }
        query.before = std::get<MessageHistoryCursor>(std::move(decoded));
      }
      if (checked >= context.deadline || checked >= auth.expires_at) {
        return failure(ErrorCode::Timeout, Recovery::Backoff);
      }
      auto begun = dependencies_.transactions.begin_resource_snapshot();
      if (const auto* rejected = std::get_if<Failure>(&begun)) {
        return *rejected;
      }
      auto work = std::move(std::get<std::unique_ptr<RuntimeUnitOfWork>>(begun));
      if (!work || work->owner() != Service::Runtime) {
        return failure(ErrorCode::Internal);
      }
      // The port permits one look-ahead row, so exactly-full last pages do not advertise a
      // spurious continuation. Account and all filters are applied before this limit.
      ++query.limit;
      auto found = work->list_message_records(query);
      work->rollback();
      if (const auto* rejected = std::get_if<Failure>(&found)) {
        return *rejected;
      }
      if (dependencies_.now() >= std::min(context.deadline, auth.expires_at)) {
        return failure(ErrorCode::Timeout, Recovery::Backoff);
      }
      MessageHistoryPage page{std::get<std::vector<MessageHistoryRecord>>(std::move(found)), {}};
      if (page.records.size() > query.limit ||
          std::any_of(page.records.begin(), page.records.end(), [&](const auto& record) {
            return record.account_id != query.account_id || record.id.empty() ||
                   record.serialized_envelope.empty();
          })) {
        return failure(ErrorCode::Internal);
      }
      --query.limit;
      if (page.records.size() > query.limit) {
        page.records.resize(query.limit);
        page.next_cursor = encode_message_history_cursor(query, page.records.back());
      }
      return page;
    } catch (...) {
      return failure(ErrorCode::Internal);
    }
  }

private:
  MessageHistoryDependencies dependencies_;
};
} // namespace

bool valid_message_history_query(const MessageHistoryQuery& query) {
  constexpr std::array<std::string_view, 9> statuses{"all",        "received",  "accepted",
                                                     "dispatched", "succeeded", "failed",
                                                     "expired",    "cancelled", "unknown"};
  return canonical_id(query.account_id.value) && query.limit > 0 && query.limit <= 100 &&
         text(query.conversation_id, 256) &&
         (query.direction == "all" || query.direction == "received" || query.direction == "sent") &&
         std::find(statuses.begin(), statuses.end(), query.status) != statuses.end();
}

std::string encode_message_history_cursor(const MessageHistoryQuery& query,
                                          const MessageHistoryRecord& last) {
  auto raw = binding(query);
  raw += std::to_string(last.recorded_at.time_since_epoch().count());
  raw += '\0';
  raw += last.id;
  constexpr std::string_view hex = "0123456789abcdef";
  std::string result;
  result.reserve(raw.size() * 2);
  for (const unsigned char value : raw) {
    result += hex[value >> 4];
    result += hex[value & 15];
  }
  return result;
}
Outcome<MessageHistoryCursor> decode_message_history_cursor(const MessageHistoryQuery& query,
                                                            const std::string& cursor) {
  const auto invalid = failure(ErrorCode::InvalidArgument, Recovery::CorrectInput);
  if (cursor.size() > 4096 || cursor.size() % 2 != 0) {
    return invalid;
  }
  const auto digit = [](char value) -> int {
    return value >= '0' && value <= '9'   ? value - '0'
           : value >= 'a' && value <= 'f' ? value - 'a' + 10
                                          : -1;
  };
  std::string raw;
  for (std::size_t index = 0; index < cursor.size(); index += 2) {
    const auto high = digit(cursor[index]);
    const auto low = digit(cursor[index + 1]);
    if (high < 0 || low < 0) {
      return invalid;
    }
    raw += static_cast<char>((high << 4) | low);
  }
  const auto prefix = binding(query);
  if (!raw.starts_with(prefix)) {
    return invalid;
  }
  std::string_view tail{raw.data() + prefix.size(), raw.size() - prefix.size()};
  const auto separator = tail.find('\0');
  if (separator == std::string_view::npos) {
    return invalid;
  }
  std::int64_t nanos = 0;
  const auto parsed = std::from_chars(tail.data(), tail.data() + separator, nanos);
  const auto id = tail.substr(separator + 1);
  if (parsed.ec != std::errc{} || parsed.ptr != tail.data() + separator || nanos <= 0 ||
      id.empty() || !text(id, 512)) {
    return invalid;
  }
  return MessageHistoryCursor{TimePoint{std::chrono::nanoseconds{nanos}}, std::string{id}};
}

std::unique_ptr<MessageHistoryApplication>
make_message_history_application(MessageHistoryDependencies dependencies) {
  if (!dependencies.now) {
    dependencies.now = [] {
      return TimePoint{std::chrono::duration_cast<std::chrono::nanoseconds>(
          std::chrono::system_clock::now().time_since_epoch())};
    };
  }
  return std::make_unique<Application>(std::move(dependencies));
}
} // namespace kiarabot::core::target
