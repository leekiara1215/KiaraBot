#pragma once

#include "kiarabot/core/domain/target/message_history.hpp"
#include "kiarabot/v1/runtime.pb.h"

namespace kiarabot::core::platform {
// Authenticated Runtime application results only. Projects safe display content, explicitly
// marks truncation and preserves pagination when transport budgets shorten a database page.
target::Status encode_message_history_page(const target::MessageHistoryQuery& query,
                                           const target::MessageHistoryPage& page,
                                           v1::RuntimeListMessageRecordsResponse& destination);
} // namespace kiarabot::core::platform
