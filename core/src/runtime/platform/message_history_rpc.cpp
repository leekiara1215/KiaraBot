#include "kiarabot/core/runtime/platform/message_history_rpc.hpp"

#include <algorithm>
#include <string>
#include <string_view>

#include "kiarabot/core/domain/target/invariants.hpp"
#include "kiarabot/core/runtime/platform/target_codec.hpp"
#include "kiarabot/v1/actions.pb.h"
#include "kiarabot/v1/events.pb.h"

namespace kiarabot::core::platform {
namespace t = target;
namespace codec = target_codec;
namespace {
bool timestamp(t::TimePoint value, google::protobuf::Timestamp* output) {
  const auto encoded = codec::to_wire(value);
  const auto* result = std::get_if<google::protobuf::Timestamp>(&encoded);
  if (!result)
    return false;
  *output = *result;
  return true;
}
} // namespace

target::Status encode_message_history_page(const target::MessageHistoryQuery& query,
                                           const target::MessageHistoryPage& page,
                                           v1::RuntimeListMessageRecordsResponse& destination) {
  // Stage the complete response: a malformed persisted envelope never returns a partial body.
  v1::RuntimeListMessageRecordsResponse staged;
  auto* response = &staged;
  // Reserve the response wrapper and the opaque continuation cursor as well.
  std::size_t json_budget = 8192;
  std::size_t returned = 0;
  std::string next_cursor = page.next_cursor;
  for (const auto& record : page.records) {
    if (record.account_id != query.account_id ||
        (record.direction != "received" && record.direction != "sent")) {
      return t::rejected(t::ErrorCode::Internal);
    }
    auto* output = response->add_items();
    output->set_id(record.id);
    output->set_account_id(record.account_id.value);
    output->set_adapter_id(record.adapter_id);
    output->set_direction(record.direction);
    output->set_status(record.status);
    output->set_execution_outcome(record.execution_outcome);
    output->set_platform_message_id(record.platform_message_id);
    output->set_event_id(record.event_id);
    output->set_action_id(record.action_id);
    if (!timestamp(record.occurred_at, output->mutable_occurred_at()) ||
        !timestamp(record.recorded_at, output->mutable_recorded_at())) {
      return t::rejected(t::ErrorCode::Internal);
    }
    if (record.error) {
      const auto encoded = codec::to_wire(*record.error);
      const auto* code = std::get_if<v1::ErrorCode>(&encoded);
      if (!code) {
        return t::rejected(t::ErrorCode::Internal);
      }
      output->set_error_code(v1::ErrorCode_Name(*code));
    }
    v1::EventEnvelope event;
    v1::ActionEnvelope action;
    const v1::Message* message = nullptr;
    if (record.direction == "received") {
      if (!event.ParseFromString(record.serialized_envelope) || !event.has_message_received() ||
          event.source().account_id() != record.account_id.value) {
        return t::rejected(t::ErrorCode::Internal);
      }
      const auto& received = event.message_received();
      *output->mutable_conversation() = received.conversation();
      output->set_sender_id(received.sender_id());
      output->set_platform_message_id(received.message_id());
      message = &received.message();
    } else {
      if (!action.ParseFromString(record.serialized_envelope) || !action.has_send_message() ||
          action.target_source().account_id() != record.account_id.value) {
        return t::rejected(t::ErrorCode::Internal);
      }
      *output->mutable_conversation() = action.send_message().conversation();
      message = &action.send_message().message();
    }
    if (output->conversation().account_id() != record.account_id.value ||
        (!query.conversation_id.empty() && output->conversation().id() != query.conversation_id)) {
      return t::rejected(t::ErrorCode::Internal);
    }
    bool truncated = false;
    const auto clipped = [&truncated](std::string_view value, std::size_t maximum) {
      if (value.size() <= maximum) {
        return std::string{value};
      }
      truncated = true;
      auto size = maximum;
      while (size > 0 && (static_cast<unsigned char>(value[size]) & 0xc0) == 0x80) {
        --size;
      }
      return std::string{value.substr(0, size)};
    };
    output->set_sender_id(clipped(output->sender_id(), 256));
    output->set_platform_message_id(clipped(output->platform_message_id(), 256));
    // Explicit allowlist, not a copy of Message/Struct: image URLs and platform metadata may
    // carry tokens and are neither returned nor fetched. Non-text segments are descriptions.
    std::string display;
    std::size_t id_budget = 8192;
    for (const auto& segment : message->segments()) {
      if (output->segments_size() >= 128 || display.size() >= 32768) {
        truncated = true;
        break;
      }
      auto* safe = output->add_segments();
      safe->set_type(v1::MessageSegment_Type_Name(segment.type()));
      switch (segment.type()) {
      case v1::MessageSegment::TEXT:
        safe->set_text(clipped(segment.text(), 32768 - display.size()));
        break;
      case v1::MessageSegment::MENTION:
        safe->set_id(clipped(segment.id(), std::min<std::size_t>(256, id_budget)));
        id_budget -= safe->id().size();
        safe->set_text("@" + safe->id());
        break;
      case v1::MessageSegment::REPLY:
        safe->set_id(clipped(segment.id(), std::min<std::size_t>(256, id_budget)));
        id_budget -= safe->id().size();
        safe->set_text("[reply]");
        break;
      case v1::MessageSegment::IMAGE:
        safe->set_text("[image]");
        break;
      default:
        safe->set_text("[" + safe->type() + "]");
        break;
      }
      safe->set_text(clipped(safe->text(), 32768 - display.size()));
      display += safe->text();
    }
    // Legacy text-only accepted envelopes may have no segments.
    output->set_text(message->segments().empty() ? clipped(message->plain_text(), 32768) : display);
    output->set_truncated(truncated);
    // JSON can expand one byte into six escaped characters. Bound that conservative estimate
    // below desktop IPC/gRPC limits, including duplicate text/segment views and field names.
    const auto estimated_json = output->ByteSizeLong() * 6 + 4096;
    if (returned > 0 && json_budget + estimated_json > 512 * 1024) {
      response->mutable_items()->RemoveLast();
      next_cursor = t::encode_message_history_cursor(query, page.records[returned - 1]);
      break;
    }
    json_budget += estimated_json;
    ++returned;
  }
  response->set_next_cursor(next_cursor);
  response->set_retention_days(7);
  destination.Swap(response);
  return std::monostate{};
}
} // namespace kiarabot::core::platform
