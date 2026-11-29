#pragma once

#include "kiarabot/core/domain/target/message_history.hpp"
#include "record_access.hpp"

namespace kiarabot::infrastructure::postgres::detail {
core::target::Outcome<std::vector<core::target::MessageHistoryRecord>>
list_message_records(SqlWork& work, const core::target::MessageHistoryQuery& query);
} // namespace kiarabot::infrastructure::postgres::detail
