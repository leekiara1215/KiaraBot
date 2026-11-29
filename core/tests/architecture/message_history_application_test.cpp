#include <chrono>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>

#include "kiarabot/core/application/target/message_history_application.hpp"

namespace t = kiarabot::core::target;
namespace {
const std::string kAccount = "00000000-0000-4000-8000-000000000001";
const std::string kOther = "00000000-0000-4000-8000-000000000002";
const t::TimePoint kNow{std::chrono::seconds{1800000000}};
void require(bool condition, const char* reason) {
  if (!condition) {
    throw std::runtime_error(reason);
  }
}
template <typename V> bool rejected(const t::Outcome<V>& result, t::ErrorCode code) {
  const auto* failure = std::get_if<t::Failure>(&result);
  return failure && failure->code == code;
}
struct State {
  int checks = 0;
  int reads = 0;
  int rollbacks = 0;
  bool allowed = true;
  bool wrong_scope = false;
  std::size_t limit = 0;
  std::vector<t::MessageHistoryRecord> records;
};
class Work final : public t::RuntimeUnitOfWork {
public:
  explicit Work(State& state) : state_(state) {}
  t::Service owner() const noexcept override {
    return t::Service::Runtime;
  }
  t::Outcome<t::TimePoint> current_time() override {
    return kNow;
  }
  t::CommitResult commit() override {
    throw std::logic_error("read must not commit");
  }
  void rollback() noexcept override {
    ++state_.rollbacks;
  }
  t::Outcome<std::vector<t::MessageHistoryRecord>>
  list_message_records(const t::MessageHistoryQuery& query) override {
    ++state_.reads;
    state_.limit = query.limit;
    return state_.records;
  }
#define UNUSED_PORT(Type, Method)                                                                  \
  t::Type& Method() override {                                                                     \
    throw std::logic_error("unexpected port");                                                     \
  }
  UNUSED_PORT(ReceiptRepository, receipts)
  UNUSED_PORT(JournalRepository, journal)
  UNUSED_PORT(AdapterRegistryRepository, adapters)
  UNUSED_PORT(BridgeCredentialRepository, bridge_credentials)
  UNUSED_PORT(EventRepository, events)
  UNUSED_PORT(ActionRepository, actions)
  UNUSED_PORT(ActionQuotaRepository, action_quota)
  UNUSED_PORT(ActionPolicyRepository, action_policies)
  UNUSED_PORT(ActionEvidenceRepository, action_evidence)
#undef UNUSED_PORT
#define UNUSED_REPO(Key, Value, Method)                                                            \
  t::Repository<t::Key, t::Value>& Method() override {                                             \
    throw std::logic_error("unexpected repo");                                                     \
  }
  UNUSED_REPO(OperationId, Operation, operations)
  UNUSED_REPO(ResourceId, BotAccount, accounts)
  UNUSED_REPO(ResourceId, AdapterBindingRecord, adapter_bindings)
  UNUSED_REPO(ResourceId, HostRegistration, hosts)
  UNUSED_REPO(InstallationId, PluginInstallation, installations)
  UNUSED_REPO(InstanceId, PluginInstance, instances)
  UNUSED_REPO(InstanceId, InstanceConfiguration, instance_configs)
#undef UNUSED_REPO
#define UNUSED_LIST(Type, Method)                                                                  \
  t::Outcome<std::vector<t::Type>> Method(std::size_t, const std::string&) override {              \
    throw std::logic_error("unexpected list");                                                     \
  }
  UNUSED_LIST(BotAccount, list_accounts)
  UNUSED_LIST(AdapterRecord, list_adapters)
  UNUSED_LIST(HostRegistration, list_hosts)
  UNUSED_LIST(PluginInstallation, list_installations)
  UNUSED_LIST(PluginInstance, list_instances)
#undef UNUSED_LIST
  t::Outcome<std::size_t> active_bindings(const t::InstanceId&) override {
    throw std::logic_error("unexpected binding lookup");
  }

private:
  State& state_;
};
class Factory final : public t::RuntimeUnitOfWorkFactory {
public:
  explicit Factory(State& state) : state_(state) {}
  t::Outcome<std::unique_ptr<t::RuntimeUnitOfWork>> begin() override {
    throw std::logic_error("history must use read-only snapshot");
  }
  t::Outcome<std::unique_ptr<t::RuntimeUnitOfWork>> begin_resource_snapshot() override {
    return std::unique_ptr<t::RuntimeUnitOfWork>{std::make_unique<Work>(state_)};
  }

private:
  State& state_;
};
class Authorization final : public t::RuntimeAuthorizationPort {
public:
  explicit Authorization(State& state) : state_(state) {}
  bool available() const noexcept override {
    return true;
  }
  t::Outcome<t::RuntimeAuthorizationDecision>
  check(const t::RuntimeAuthorizationRequest& request) override {
    ++state_.checks;
    auto scope = request.scope;
    if (state_.wrong_scope) {
      scope[0].id.value = kOther;
    }
    return t::RuntimeAuthorizationDecision{
        state_.allowed, request.authentication.subject, request.permission, scope, {1}, kNow, {}};
  }

private:
  State& state_;
};
t::MessageHistoryCommand command() {
  t::MessageHistoryCommand value;
  value.query.account_id.value = kAccount;
  value.query.limit = 2;
  value.context.method = "kiarabot.v1.RuntimeService/ListMessageRecords";
  value.context.deadline = kNow + std::chrono::seconds{5};
  auto& auth = value.context.authentication;
  auth.subject.value = kAccount;
  auth.direct_peer = t::PlatformPeer{t::Service::Control, {kAccount}};
  auth.audience = t::Service::Runtime;
  auth.authorization_version.value = 1;
  auth.verified_at = kNow - std::chrono::seconds{1};
  auth.expires_at = kNow + std::chrono::seconds{60};
  auth.proof = "synthetic-test-proof";
  auth.scopes = {{{t::ResourceKind::Account, {kAccount}}, "message.read"}};
  return value;
}
t::MessageHistoryRecord record(std::string id) {
  t::MessageHistoryRecord value;
  value.id = std::move(id);
  value.account_id.value = kAccount;
  value.recorded_at = kNow;
  value.serialized_envelope = "synthetic-envelope";
  return value;
}
void run() {
  State state;
  Factory factory{state};
  Authorization authorization{state};
  auto app = t::make_message_history_application({factory, authorization, [] { return kNow; }});
  auto input = command();
  const auto encoded = t::encode_message_history_cursor(input.query, record("received:1"));
  auto decoded = t::decode_message_history_cursor(input.query, encoded);
  require(std::holds_alternative<t::MessageHistoryCursor>(decoded), "valid cursor round-trip");
  require(std::get<t::MessageHistoryCursor>(decoded).recorded_at == kNow,
          "cursor nanoseconds remain exact");
  for (int change = 0; change < 4; ++change) {
    auto query = input.query;
    if (change == 0)
      query.account_id.value = kOther;
    if (change == 1)
      query.direction = "sent";
    if (change == 2)
      query.status = "succeeded";
    if (change == 3)
      query.conversation_id = "other";
    require(
        rejected(t::decode_message_history_cursor(query, encoded), t::ErrorCode::InvalidArgument),
        "cursor rejects changed account/filter");
  }
  require(
      rejected(t::decode_message_history_cursor(input.query, "xy"), t::ErrorCode::InvalidArgument),
      "invalid cursor rejected");
  auto denied = input;
  denied.context.authentication.scopes.clear();
  require(rejected(app->list(denied), t::ErrorCode::PermissionDenied) && state.reads == 0,
          "missing body permission denies before storage");
  denied.context.authentication = input.context.authentication;
  denied.context.authentication.direct_peer = t::PluginPeer{{kOther}, {kOther}};
  require(rejected(app->list(denied), t::ErrorCode::PermissionDenied),
          "plugin cannot read control history");
  state.allowed = false;
  require(rejected(app->list(input), t::ErrorCode::PermissionDenied) && state.reads == 0,
          "revoked current grant denies before storage");
  state.allowed = true;
  state.wrong_scope = true;
  require(rejected(app->list(input), t::ErrorCode::Internal),
          "wrong scope authorization response fails closed");
  state.wrong_scope = false;
  state.records = {record("received:3"), record("received:2"), record("received:1")};
  auto first = app->list(input);
  require(std::holds_alternative<t::MessageHistoryPage>(first), "valid page returned");
  auto page = std::get<t::MessageHistoryPage>(first);
  require(page.records.size() == 2 && !page.next_cursor.empty() && state.limit == 3 &&
              state.rollbacks == 1,
          "look-ahead creates exact tail continuation on read-only work");
  auto tail = t::decode_message_history_cursor(input.query, page.next_cursor);
  require(std::get<t::MessageHistoryCursor>(tail).id == "received:2",
          "cursor uses last returned row");
  state.records = {record("received:1")};
  input.cursor = page.next_cursor;
  auto final_page = app->list(input);
  require(std::get<t::MessageHistoryPage>(final_page).next_cursor.empty(),
          "last page has no false continuation");
  const auto reads = state.reads;
  state.allowed = false;
  require(rejected(app->list(input), t::ErrorCode::PermissionDenied) && state.reads == reads,
          "authorization is rechecked on cursor pages");
  state.allowed = true;
  state.records[0].account_id.value = kOther;
  require(rejected(app->list(input), t::ErrorCode::Internal),
          "bad adapter projection cannot leak another account");
}
} // namespace
int main() {
  try {
    run();
    std::cout << "message history application: ok\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
