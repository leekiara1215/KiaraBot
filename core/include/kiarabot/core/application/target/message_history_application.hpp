#pragma once

#include <functional>
#include <memory>

#include "kiarabot/core/application/target/context.hpp"
#include "kiarabot/core/domain/target/message_history.hpp"
#include "kiarabot/core/ports/target/runtime_authorization.hpp"
#include "kiarabot/core/ports/target/unit_of_work.hpp"

namespace kiarabot::core::target {

struct MessageHistoryCommand {
  CommandContext context;
  MessageHistoryQuery query;
  std::string cursor;
};

struct MessageHistoryDependencies {
  RuntimeUnitOfWorkFactory& transactions;
  RuntimeAuthorizationPort& authorization;
  std::function<TimePoint()> now;
};

class MessageHistoryApplication {
public:
  virtual ~MessageHistoryApplication() = default;
  virtual Outcome<MessageHistoryPage> list(const MessageHistoryCommand& command) = 0;
};

std::unique_ptr<MessageHistoryApplication>
make_message_history_application(MessageHistoryDependencies dependencies);

} // namespace kiarabot::core::target
