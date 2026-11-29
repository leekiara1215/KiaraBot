#include "message_history.hpp"

#include <chrono>
#include <optional>
#include <string>
#include <utility>

namespace kiarabot::infrastructure::postgres::detail {
namespace t = core::target;

t::Outcome<std::vector<t::MessageHistoryRecord>>
list_message_records(SqlWork& work, const t::MessageHistoryQuery& query) {
  if (query.limit == 0 || query.limit > 101) {
    return t::rejected(t::ErrorCode::InvalidArgument, t::Recovery::CorrectInput);
  }
  std::vector<t::MessageHistoryRecord> records;
  const auto result = work.run([&](pqxx::transaction_base& transaction) -> t::Status {
    // Account and conversation components use the Core length-prefixed canonical storage key.
    // starts_with is literal, never LIKE/regex: '%' and '_' in a platform id cannot widen scope.
    // All filters precede pagination. No schema migration or duplicate body storage is needed.
    const auto rows = transaction.exec(
        R"sql(
WITH history AS (
  SELECT 'received:' || adapter || ':' || event_id AS id,
         $1::text AS account_id, adapter AS adapter_id, 'received'::text AS direction,
         'received'::text AS status, ''::text AS execution_outcome,
         ''::text AS platform_message_id, event_id, ''::text AS action_id,
         NULL::smallint AS error_code, occurred_at, received_at AS recorded_at,
         serialized_envelope
    FROM kiarabot.events
   WHERE payload_kind=0 AND has_conversation
     AND starts_with(conversation_key, octet_length(adapter)::text || ':' || adapter ||
         octet_length($1::text)::text || ':' || $1::text ||
         CASE WHEN $2::text='' THEN '' ELSE octet_length($2::text)::text || ':' || $2::text END)
     AND received_at >= (extract(epoch FROM clock_timestamp())*1000000000)::bigint - 604800000000000
  UNION ALL
  SELECT 'sent:' || action_id, account_id, adapter_id, 'sent',
         CASE WHEN state=0 AND dispatch_state=1 THEN 'dispatched'
              WHEN execution_outcome=3 THEN 'unknown'
              WHEN state=0 THEN 'accepted' WHEN state=1 THEN 'succeeded'
              WHEN state=2 THEN 'failed' WHEN state=3 THEN 'expired' ELSE 'cancelled' END,
         CASE execution_outcome WHEN 0 THEN 'NOT_STARTED' WHEN 1 THEN 'KNOWN_SUCCEEDED'
              WHEN 2 THEN 'KNOWN_FAILED' ELSE 'UNKNOWN' END,
         COALESCE(platform_message_id,''), '', action_id, error_code,
         created_at, created_at, serialized_envelope
    FROM kiarabot.actions
   WHERE account_id=$1 AND kind=1 AND ($2::text='' OR target_conversation=$2)
     AND created_at >= (extract(epoch FROM clock_timestamp())*1000000000)::bigint - 604800000000000
)
SELECT * FROM history
 WHERE ($3::text='all' OR direction=$3) AND ($4::text='all' OR status=$4)
   AND ($5::bigint IS NULL OR (recorded_at, id COLLATE "C") < ($5::bigint, $6::text COLLATE "C"))
 ORDER BY recorded_at DESC, id COLLATE "C" DESC LIMIT $7
)sql",
        pqxx::params{
            query.account_id.value, query.conversation_id, query.direction, query.status,
            query.before
                ? std::optional<std::int64_t>{query.before->recorded_at.time_since_epoch().count()}
                : std::nullopt,
            query.before ? query.before->id : std::string{}, static_cast<int>(query.limit)});
    records.reserve(rows.size());
    for (const auto& row : rows) {
      t::MessageHistoryRecord record;
      record.id = row["id"].as<std::string>();
      record.account_id.value = row["account_id"].as<std::string>();
      record.adapter_id = row["adapter_id"].as<std::string>();
      record.direction = row["direction"].as<std::string>();
      record.status = row["status"].as<std::string>();
      record.execution_outcome = row["execution_outcome"].as<std::string>();
      record.platform_message_id = row["platform_message_id"].as<std::string>();
      record.event_id = row["event_id"].as<std::string>();
      record.action_id = row["action_id"].as<std::string>();
      if (!row["error_code"].is_null()) {
        record.error = static_cast<t::ErrorCode>(row["error_code"].as<int>());
      }
      record.occurred_at =
          t::TimePoint{std::chrono::nanoseconds{row["occurred_at"].as<std::int64_t>()}};
      record.recorded_at =
          t::TimePoint{std::chrono::nanoseconds{row["recorded_at"].as<std::int64_t>()}};
      const auto bytes = row["serialized_envelope"].as<pqxx::bytes>();
      record.serialized_envelope.assign(reinterpret_cast<const char*>(bytes.data()), bytes.size());
      records.push_back(std::move(record));
    }
    return std::monostate{};
  });
  if (const auto* rejected = std::get_if<t::Failure>(&result)) {
    return *rejected;
  }
  return records;
}
} // namespace kiarabot::infrastructure::postgres::detail
