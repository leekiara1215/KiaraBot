#pragma once

#include <cstddef>
#include <optional>
#include <string>
#include <vector>

#include "kiarabot/core/domain/target/foundation.hpp"

namespace kiarabot::core::target {

// Owner-local projection of already accepted Event/Action envelopes. The platform boundary
// decodes the unified envelope; database/platform-specific message objects never enter Core.
struct MessageHistoryRecord {
  std::string id;
  ResourceId account_id;
  std::string adapter_id;
  std::string direction;
  std::string conversation_id;
  std::string status;
  std::string execution_outcome;
  std::string platform_message_id;
  std::string event_id;
  std::string action_id;
  std::optional<ErrorCode> error;
  TimePoint occurred_at{};
  TimePoint recorded_at{};
  std::string serialized_envelope;
};

struct MessageHistoryCursor {
  TimePoint recorded_at{};
  std::string id;
};

struct MessageHistoryQuery {
  ResourceId account_id;
  std::string direction = "all";
  std::string status = "all";
  std::string conversation_id;
  std::size_t limit = 50;
  std::optional<MessageHistoryCursor> before;
};

struct MessageHistoryPage {
  std::vector<MessageHistoryRecord> records;
  std::string next_cursor;
};

// Versioned opaque cursor. Includes the exact account and filters so a cursor cannot silently
// change scope; it contains no credentials or message content. Authorization is checked anew.
std::string encode_message_history_cursor(const MessageHistoryQuery& query,
                                          const MessageHistoryRecord& last);
Outcome<MessageHistoryCursor> decode_message_history_cursor(const MessageHistoryQuery& query,
                                                            const std::string& cursor);
bool valid_message_history_query(const MessageHistoryQuery& query);

} // namespace kiarabot::core::target
