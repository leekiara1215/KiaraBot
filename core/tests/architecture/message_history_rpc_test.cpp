#include <chrono>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#include "kiarabot/core/runtime/platform/message_history_rpc.hpp"
#include "kiarabot/v1/actions.pb.h"
#include "kiarabot/v1/events.pb.h"

namespace t = kiarabot::core::target;
namespace p = kiarabot::core::platform;
namespace v = kiarabot::v1;
namespace {
const std::string kAccount = "00000000-0000-4000-8000-000000000001";
const t::TimePoint kNow{std::chrono::seconds{1800000000}};
void require(bool condition, const char* reason) {
  if (!condition)
    throw std::runtime_error(reason);
}
t::MessageHistoryQuery query() {
  t::MessageHistoryQuery result;
  result.account_id.value = kAccount;
  return result;
}
v::EventEnvelope envelope(const std::string& body) {
  v::EventEnvelope value;
  value.mutable_source()->set_account_id(kAccount);
  auto* message = value.mutable_message_received();
  message->set_message_id("platform-message");
  message->set_sender_id("actual-sender");
  message->mutable_conversation()->set_account_id(kAccount);
  message->mutable_conversation()->set_id("conversation");
  message->mutable_conversation()->set_type(v::ConversationRef::PRIVATE);
  auto* segment = message->mutable_message()->add_segments();
  segment->set_type(v::MessageSegment::TEXT);
  segment->set_text(body);
  return value;
}
t::MessageHistoryRecord record(const std::string& id, const v::EventEnvelope& event) {
  t::MessageHistoryRecord value;
  value.id = id;
  value.account_id.value = kAccount;
  value.adapter_id = "adapter";
  value.direction = "received";
  value.status = "received";
  value.occurred_at = kNow;
  value.recorded_at = kNow;
  value.serialized_envelope = event.SerializeAsString();
  return value;
}
bool encode(const t::MessageHistoryPage& page, v::RuntimeListMessageRecordsResponse& response) {
  return std::holds_alternative<std::monostate>(
      p::encode_message_history_page(query(), page, response));
}
void run() {
  auto event = envelope("hello");
  auto* image = event.mutable_message_received()->mutable_message()->add_segments();
  image->set_type(v::MessageSegment::IMAGE);
  image->set_uri("https://example.invalid/private?credential=never-return");
  (*image->mutable_metadata()->mutable_fields())["credential"].set_string_value("never-return");
  v::RuntimeListMessageRecordsResponse response;
  require(encode({{record("received:1", event)}, {}}, response), "valid projection");
  require(response.items(0).text() == "hello[image]" &&
              response.items(0).sender_id() == "actual-sender" &&
              response.SerializeAsString().find("never-return") == std::string::npos,
          "safe media description strips URI and metadata and preserves actual sender");
  require(!response.items(0).truncated(), "ordinary message is not truncated");
  response.Clear();
  auto invalid = record("received:invalid", event);
  invalid.serialized_envelope = "malformed-envelope";
  require(!encode({{record("received:valid", event), invalid}, {}}, response) &&
              response.items().empty(),
          "parse failure cannot return a partial body");
  auto wrong = event;
  wrong.mutable_source()->set_account_id("foreign-account");
  require(!encode({{record("received:foreign", wrong)}, {}}, response),
          "source account mismatch fails closed");
  wrong = event;
  wrong.mutable_message_received()->mutable_conversation()->set_account_id("foreign-account");
  require(!encode({{record("received:foreign", wrong)}, {}}, response),
          "conversation account mismatch fails closed");
  std::string utf8;
  for (int index = 0; index < 20000; ++index)
    utf8 += "你";
  require(encode({{record("received:long", envelope(utf8))}, {}}, response),
          "long UTF-8 projection");
  require(response.items(0).truncated() && response.items(0).text().size() == 32766 &&
              response.items(0).segments(0).text() == response.items(0).text(),
          "explicit truncation preserves UTF-8 boundaries and consistent display text");
  v::RuntimeListMessageRecordsResponse roundtrip;
  require(roundtrip.ParseFromString(response.SerializeAsString()),
          "truncated UTF-8 remains valid protobuf");
  auto mentions = envelope("");
  mentions.mutable_message_received()->mutable_message()->clear_segments();
  for (int index = 0; index < 200; ++index) {
    auto* mention = mentions.mutable_message_received()->mutable_message()->add_segments();
    mention->set_type(v::MessageSegment::MENTION);
    mention->set_id(std::string(256, '\x01'));
  }
  require(encode({{record("received:mentions", mentions)}, {}}, response),
          "bounded mention projection");
  require(response.items(0).truncated() && response.items(0).segments_size() <= 128 &&
              response.items(0).ByteSizeLong() * 6 + 4096 <= 512 * 1024,
          "first record also respects conservative JSON budget");
  t::MessageHistoryPage page;
  for (int index = 0; index < 12; ++index) {
    page.records.push_back(
        record("received:" + std::to_string(900 - index), envelope(std::string(10000, 'x'))));
  }
  std::vector<std::string> seen;
  while (!page.records.empty()) {
    response.Clear();
    require(encode(page, response) && !response.items().empty(), "budget page makes progress");
    std::size_t estimate = 0;
    for (const auto& item : response.items()) {
      estimate += item.ByteSizeLong() * 6 + 4096;
      seen.push_back(item.id());
    }
    require(estimate <= 512 * 1024, "whole page respects worst-case JSON budget");
    const auto returned = static_cast<std::size_t>(response.items_size());
    if (returned < page.records.size()) {
      require(!response.next_cursor().empty(),
              "budget cutoff creates continuation even if database page was terminal");
      const auto tail = t::decode_message_history_cursor(query(), response.next_cursor());
      require(std::holds_alternative<t::MessageHistoryCursor>(tail) &&
                  std::get<t::MessageHistoryCursor>(tail).id == page.records[returned - 1].id,
              "budget cursor names last actually returned record");
    } else {
      require(response.next_cursor().empty(), "last budget page closes continuation");
    }
    page.records.erase(page.records.begin(),
                       page.records.begin() + static_cast<std::ptrdiff_t>(returned));
  }
  require(seen.size() == 12, "all shortened pages preserve all records");
  for (int index = 0; index < 12; ++index) {
    require(seen[static_cast<std::size_t>(index)] == "received:" + std::to_string(900 - index),
            "budget pagination does not skip or repeat rows");
  }
  v::ActionEnvelope action;
  action.mutable_target_source()->set_account_id(kAccount);
  auto* send = action.mutable_send_message();
  send->mutable_conversation()->set_account_id(kAccount);
  send->mutable_conversation()->set_id("conversation");
  send->mutable_conversation()->set_type(v::ConversationRef::PRIVATE);
  send->mutable_message()->set_plain_text("outgoing");
  auto outgoing = record("sent:1", envelope(""));
  outgoing.direction = "sent";
  outgoing.status = "dispatched";
  outgoing.execution_outcome = "UNKNOWN";
  outgoing.serialized_envelope = action.SerializeAsString();
  require(encode({{outgoing}, {}}, response) && response.items(0).sender_id().empty() &&
              response.items(0).text() == "outgoing" &&
              response.items(0).status() == "dispatched" &&
              response.items(0).execution_outcome() == "UNKNOWN",
          "outgoing projection preserves uncertainty and does not invent a sender identity");
}
} // namespace
int main() {
  try {
    run();
    std::cout << "message history RPC projection: ok\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
