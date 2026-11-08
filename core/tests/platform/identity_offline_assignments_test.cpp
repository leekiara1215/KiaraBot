// Trusted offline installer path for caller-identified exact Identity assignments.
//
// The application boundary owns: explicit-permission-only rows, whole-batch atomicity, create /
// update / unchanged semantics, version CAS, the consumed-bootstrap audit actor, receipts, audit
// entries and authorization watermark advance. These tests use an in-memory transactional UoW
// double (commit publishes the working copy, rollback discards it) so a rejected batch provably
// leaves no partial state.
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <functional>
#include <iostream>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "kiarabot/core/application/target/identity_admin_application.hpp"
#include "kiarabot/core/domain/target/identity_invalidation.hpp"
#include "kiarabot/core/domain/target/persistence_rules.hpp"

namespace t = kiarabot::core::target;
using std::chrono_literals::operator""s;

namespace {
void check(bool value, std::string_view name) {
  if (!value) {
    std::cerr << "offline assignment assertion: " << name << '\n';
    std::exit(1);
  }
}
template <typename Value> bool error(const t::Outcome<Value>& result, t::ErrorCode code) {
  const auto* failure = std::get_if<t::Failure>(&result);
  return failure != nullptr && failure->code == code;
}
t::Failure invalid() {
  return t::rejected(t::ErrorCode::InvalidArgument, t::Recovery::CorrectInput);
}
// Unused UoW/repository surfaces abort instead of masking accidental access.
template <typename Type> Type& unused() {
  std::abort();
}
constexpr std::string_view kAdministrator = "11111111-1111-4111-8111-111111111111";
constexpr std::string_view kControl = "22222222-2222-4222-8222-222222222222";
constexpr std::string_view kAssignment = "33333333-3333-4333-8333-333333333333";
constexpr std::string_view kSecondAssignment = "44444444-4444-4444-8444-444444444444";

t::ResourceRef catalog(std::string id = "desktop-verification") {
  return {t::ResourceKind::Catalog, t::ResourceId{std::move(id)}};
}
t::OfflineAssignmentUpdate
assignment_row(std::string id, std::string principal, std::vector<t::Permission> permissions,
               std::vector<t::ResourceRef> scope,
               std::optional<std::uint64_t> expected_version = std::nullopt) {
  t::OfflineAssignmentUpdate row;
  row.assignment_id = t::AssignmentId{std::move(id)};
  row.principal = t::SubjectId{std::move(principal)};
  row.permissions = std::move(permissions);
  row.scope = std::move(scope);
  if (expected_version) {
    row.expected_version = t::ResourceVersion{*expected_version};
  }
  return row;
}
struct Store {
  std::map<std::string, t::Principal> principals;
  std::map<std::string, t::AuthorizationState> authorizations;
  std::map<std::string, t::AssignmentStateRecord> assignments;
  std::vector<std::pair<t::ReceiptKey, t::CommandReceipt>> receipts;
  std::vector<t::AuditEntry> audits;
};
struct Script {
  Store store;
  t::AdministratorBootstrap marker{
      t::BootstrapState::Consumed, {2}, t::SubjectId{std::string{kAdministrator}}, std::nullopt};
  t::TimePoint now{100s};
  t::CommitResult commit = t::CommitResult::Committed;
  int commits = 0;
};
// Deterministic stand-in for the mature SHA-256 adapter: the same structural validation and the
// same digest reuse within a test, without pretending the bytes are cryptographic.
class Fingerprints final : public t::IdentityAssignmentFingerprintPort {
public:
  bool fail = false;
  int calls = 0;
  t::Outcome<t::Sha256Digest> set_assignment(const t::ExactAssignmentSpec& spec,
                                             std::optional<t::AssignmentId> target,
                                             std::optional<t::ResourceVersion> expected) override {
    ++calls;
    if (fail) {
      return t::rejected(t::ErrorCode::UpstreamUnavailable, t::Recovery::Backoff);
    }
    const auto& explicit_spec = std::get<t::ExplicitAssignmentSpec>(spec.basis);
    if (!t::valid_uuid_text(spec.subject.value) || target.has_value() != expected.has_value() ||
        (target && !t::valid_uuid_text(target->value)) || (expected && expected->value == 0) ||
        !t::unique_policy_resources(explicit_spec.scope) || explicit_spec.permissions.empty() ||
        explicit_spec.permissions.size() > t::kPermissionNames.size()) {
      return invalid();
    }
    for (std::size_t index = 0; index < explicit_spec.permissions.size(); ++index) {
      if (!t::known_permission(explicit_spec.permissions[index])) {
        return invalid();
      }
      for (std::size_t previous = 0; previous < index; ++previous) {
        if (explicit_spec.permissions[previous] == explicit_spec.permissions[index]) {
          return invalid();
        }
      }
    }
    std::uint64_t hash = 1469598103934665603ULL;
    const auto mix = [&hash](std::uint64_t value) {
      for (int shift = 0; shift < 64; shift += 8) {
        hash ^= (value >> shift) & 0xffU;
        hash *= 1099511628211ULL;
      }
    };
    mix(explicit_spec.permissions.size());
    for (const auto permission : explicit_spec.permissions) {
      mix(static_cast<std::uint64_t>(permission));
    }
    mix(explicit_spec.scope.size());
    for (const auto& resource : explicit_spec.scope) {
      mix(static_cast<std::uint64_t>(resource.kind));
      for (const char character : resource.id.value) {
        mix(static_cast<std::uint64_t>(static_cast<unsigned char>(character)));
      }
    }
    if (target) {
      mix(1);
      for (const char character : target->value) {
        mix(static_cast<std::uint64_t>(static_cast<unsigned char>(character)));
      }
    } else {
      mix(0);
    }
    mix(expected ? expected->value : 0);
    t::Sha256Digest digest{};
    for (std::size_t index = 0; index < digest.bytes.size(); ++index) {
      digest.bytes[index] =
          std::byte{static_cast<unsigned char>((hash >> ((index % 8) * 8)) & 0xffU)};
    }
    return digest;
  }
  t::Outcome<t::Sha256Digest> revoke_assignment(const t::AssignmentId&,
                                                t::ResourceVersion) override {
    std::abort();
  }
};
class Work;

class PrincipalRepository final : public t::Repository<t::SubjectId, t::Principal> {
public:
  explicit PrincipalRepository(Work& work) : work_(work) {}
  t::Outcome<std::optional<t::Principal>> find(const t::SubjectId& key) override;
  t::Status save(const t::Principal& value, std::optional<t::ResourceVersion> expected) override;

private:
  Work& work_;
};
class AuthorizationRepository final : public t::Repository<t::SubjectId, t::AuthorizationState> {
public:
  explicit AuthorizationRepository(Work& work) : work_(work) {}
  t::Outcome<std::optional<t::AuthorizationState>> find(const t::SubjectId& key) override;
  t::Status save(const t::AuthorizationState& value,
                 std::optional<t::ResourceVersion> expected) override;

private:
  Work& work_;
};
class AssignmentRepository final : public t::IdentityExactAssignmentRepository {
public:
  explicit AssignmentRepository(Work& work) : work_(work) {}
  t::Outcome<std::optional<t::AssignmentStateRecord>> current(const t::AssignmentId& key) override;
  t::Status save_state(const t::AssignmentStateRecord& record,
                       std::optional<t::ResourceVersion> expected) override;
  t::Status save(const t::ExactAssignment& record,
                 std::optional<t::ResourceVersion> expected) override;
  t::Outcome<std::vector<t::ExactAssignment>> for_subject(const t::SubjectId&) override {
    std::abort();
  }

private:
  Work& work_;
};
class Receipts final : public t::ReceiptRepository {
public:
  explicit Receipts(Work& work) : work_(work) {}
  t::Outcome<std::optional<t::CommandReceipt>> find(const t::ReceiptKey& key) override;
  t::Outcome<t::ReceiptWrite> insert(const t::CommandReceipt& receipt,
                                     t::ReceiptCapacity capacity) override;
  t::Outcome<std::size_t> prune_expired(t::TimePoint, std::size_t) override {
    std::abort();
  }

private:
  Work& work_;
};
class Journal final : public t::JournalRepository {
public:
  explicit Journal(Work& work) : work_(work) {}
  t::Status append_audit(const t::AuditEntry& entry) override;
  t::Status enqueue(const t::OutboxEntry&, t::JournalCapacity, t::TimePoint) override {
    std::abort();
  }
  t::Outcome<std::vector<t::OutboxClaim>> claim(t::Service, std::size_t, t::TimePoint,
                                                std::chrono::seconds) override {
    std::abort();
  }
  t::Status confirm(const t::HandoffKey&, const t::ClaimToken&, t::TimePoint) override {
    std::abort();
  }
  t::Outcome<std::optional<t::InboxRecord>> received(const t::HandoffKey&) override {
    std::abort();
  }
  t::Outcome<t::InboxWrite> record_received(const t::InboxRecord&, t::JournalCapacity,
                                            t::TimePoint) override {
    std::abort();
  }
  t::Outcome<std::size_t> prune_received(t::TimePoint, std::size_t) override {
    std::abort();
  }

private:
  Work& work_;
};
class Bootstrap final : public t::IdentityBootstrapRepository {
public:
  explicit Bootstrap(Script& script) : script_(script) {}
  t::Outcome<t::AdministratorBootstrap> state() override {
    return script_.marker;
  }
  t::Status consume(const t::AdministratorBootstrap&, t::ResourceVersion) override {
    std::abort();
  }

private:
  Script& script_;
};
class Work final : public t::IdentitySecurityUnitOfWork {
public:
  Work(Script& script)
      : script_(script), working_(script.store), principals_(*this), authorizations_(*this),
        assignments_(*this), receipts_(*this), journal_(*this), bootstrap_(script) {}
  ~Work() override {
    rollback();
  }
  t::Outcome<t::TimePoint> current_time() override {
    return script_.now;
  }
  t::Repository<t::SubjectId, t::Principal>& principals() override {
    return principals_;
  }
  t::Repository<t::SessionId, t::LoginSession>& sessions() override {
    return unused<t::Repository<t::SessionId, t::LoginSession>>();
  }
  t::Repository<t::AssignmentId, t::ResourceGrant>& grants() override {
    return unused<t::Repository<t::AssignmentId, t::ResourceGrant>>();
  }
  t::Repository<t::SubjectId, t::AuthorizationState>& authorizations() override {
    return authorizations_;
  }
  t::IdentityCredentialRepository& credentials() override {
    return unused<t::IdentityCredentialRepository>();
  }
  t::IdentitySessionSecurityRepository& session_security() override {
    return unused<t::IdentitySessionSecurityRepository>();
  }
  t::IdentityExactAssignmentRepository& exact_assignments() override {
    return assignments_;
  }
  t::IdentitySecretReceiptRepository& secret_receipts() override {
    return unused<t::IdentitySecretReceiptRepository>();
  }
  t::IdentityBootstrapRepository& bootstrap() override {
    return bootstrap_;
  }
  t::ReceiptRepository& receipts() override {
    return receipts_;
  }
  t::JournalRepository& journal() override {
    return journal_;
  }
  t::Repository<t::OperationId, t::Operation>& operations() override {
    return unused<t::Repository<t::OperationId, t::Operation>>();
  }
  t::CommitResult commit() override {
    if (!active_) {
      return t::CommitResult::RolledBack;
    }
    active_ = false;
    ++script_.commits;
    if (script_.commit == t::CommitResult::Committed) {
      script_.store = working_;
    }
    return script_.commit;
  }
  void rollback() noexcept override {
    active_ = false;
  }

  Script& script_;
  Store working_;

private:
  PrincipalRepository principals_;
  AuthorizationRepository authorizations_;
  AssignmentRepository assignments_;
  Receipts receipts_;
  Journal journal_;
  Bootstrap bootstrap_;
  bool active_ = true;
};
t::Outcome<std::optional<t::Principal>> PrincipalRepository::find(const t::SubjectId& key) {
  const auto found = work_.working_.principals.find(key.value);
  return found == work_.working_.principals.end()
             ? t::Outcome<std::optional<t::Principal>>{std::optional<t::Principal>{}}
             : t::Outcome<std::optional<t::Principal>>{std::optional<t::Principal>{found->second}};
}
t::Status PrincipalRepository::save(const t::Principal& value, std::optional<t::ResourceVersion>) {
  work_.working_.principals[value.id.value] = value;
  return std::monostate{};
}
t::Outcome<std::optional<t::AuthorizationState>>
AuthorizationRepository::find(const t::SubjectId& key) {
  const auto found = work_.working_.authorizations.find(key.value);
  return found == work_.working_.authorizations.end()
             ? t::Outcome<
                   std::optional<t::AuthorizationState>>{std::optional<t::AuthorizationState>{}}
             : t::Outcome<std::optional<t::AuthorizationState>>{
                   std::optional<t::AuthorizationState>{found->second}};
}
t::Status AuthorizationRepository::save(const t::AuthorizationState& value,
                                        std::optional<t::ResourceVersion> expected) {
  const auto found = work_.working_.authorizations.find(value.subject.value);
  if (expected) {
    if (found == work_.working_.authorizations.end() || found->second.version != *expected) {
      return t::rejected(t::ErrorCode::Conflict, t::Recovery::ReadCurrent);
    }
  } else if (found != work_.working_.authorizations.end()) {
    return t::rejected(t::ErrorCode::Conflict, t::Recovery::ReadCurrent);
  }
  work_.working_.authorizations[value.subject.value] = value;
  return std::monostate{};
}
t::Outcome<std::optional<t::AssignmentStateRecord>>
AssignmentRepository::current(const t::AssignmentId& key) {
  const auto found = work_.working_.assignments.find(key.value);
  return found == work_.working_.assignments.end()
             ? t::Outcome<std::optional<t::AssignmentStateRecord>>{std::optional<
                   t::AssignmentStateRecord>{}}
             : t::Outcome<std::optional<t::AssignmentStateRecord>>{
                   std::optional<t::AssignmentStateRecord>{found->second}};
}
t::Status AssignmentRepository::save_state(const t::AssignmentStateRecord& record,
                                           std::optional<t::ResourceVersion> expected) {
  const auto found = work_.working_.assignments.find(record.assignment.id.value);
  if (expected) {
    if (found == work_.working_.assignments.end() ||
        found->second.assignment.version != *expected) {
      return t::rejected(t::ErrorCode::Conflict, t::Recovery::ReadCurrent);
    }
  } else if (found != work_.working_.assignments.end()) {
    return t::rejected(t::ErrorCode::Conflict, t::Recovery::ReadCurrent);
  }
  if (std::holds_alternative<t::Failure>(t::validate_assignment_state(record))) {
    return invalid();
  }
  work_.working_.assignments[record.assignment.id.value] = record;
  return std::monostate{};
}
t::Status AssignmentRepository::save(const t::ExactAssignment& record,
                                     std::optional<t::ResourceVersion> expected) {
  return save_state(t::AssignmentStateRecord{record, t::AssignmentState::Active, std::nullopt},
                    expected);
}
t::Outcome<std::optional<t::CommandReceipt>> Receipts::find(const t::ReceiptKey& key) {
  for (const auto& [stored_key, stored] : work_.working_.receipts) {
    if (stored_key == key) {
      return std::optional<t::CommandReceipt>{stored};
    }
  }
  return std::optional<t::CommandReceipt>{};
}
t::Outcome<t::ReceiptWrite> Receipts::insert(const t::CommandReceipt& receipt,
                                             t::ReceiptCapacity capacity) {
  for (const auto& [stored_key, stored] : work_.working_.receipts) {
    if (stored_key == receipt.key) {
      const auto decision = t::check_receipt_write(&stored, receipt, work_.working_.receipts.size(),
                                                   capacity, work_.script_.now);
      if (const auto* failure = std::get_if<t::Failure>(&decision)) {
        return *failure;
      }
      return t::ReceiptWrite{stored, true};
    }
  }
  const auto decision = t::check_receipt_write(nullptr, receipt, work_.working_.receipts.size(),
                                               capacity, work_.script_.now);
  if (const auto* failure = std::get_if<t::Failure>(&decision)) {
    return *failure;
  }
  work_.working_.receipts.emplace_back(receipt.key, receipt);
  return t::ReceiptWrite{receipt, false};
}
t::Status Journal::append_audit(const t::AuditEntry& entry) {
  work_.working_.audits.push_back(entry);
  return std::monostate{};
}
class Certificates final : public t::PeerCertificatePort {
public:
  t::Outcome<t::VerifiedPeer> verify(std::span<const std::byte>, const t::RegisteredPeer&,
                                     t::TimePoint) override {
    std::abort();
  }
};
class Factory final : public t::IdentitySecurityUnitOfWorkFactory {
public:
  explicit Factory(Script& script) : script_(script) {}
  t::Outcome<std::unique_ptr<t::IdentitySecurityUnitOfWork>> begin() override {
    return std::unique_ptr<t::IdentitySecurityUnitOfWork>{std::make_unique<Work>(script_)};
  }

private:
  Script& script_;
};
struct Fixture {
  Script script;
  Factory factory{script};
  Certificates certificates;
};
t::Principal principal(std::string id, t::PrincipalKind kind = t::PrincipalKind::Human,
                       t::LifecycleState state = t::LifecycleState::Active) {
  return {t::SubjectId{std::move(id)}, kind, std::nullopt, {1}, state};
}
void seed_principal(Fixture& fixture, const t::Principal& value) {
  fixture.script.store.principals[value.id.value] = value;
  fixture.script.store.authorizations[value.id.value] = t::AuthorizationState{value.id, {1}, false};
}
t::Outcome<std::vector<t::OfflineAssignmentResult>>
apply(Fixture& fixture, Fingerprints& fingerprints,
      std::vector<t::OfflineAssignmentUpdate> updates) {
  t::OfflineAssignmentBatch batch;
  batch.context = {std::string{"offline-request"}, std::string{"offline-trace"},
                   std::string{"offline-batch"}, fixture.script.now + 30s};
  batch.assignments = std::move(updates);
  t::IdentityAdminApplication application(fixture.factory, fixture.certificates);
  return application.apply_assignments(batch, fingerprints);
}
const std::vector<t::OfflineAssignmentResult>&
results(const t::Outcome<std::vector<t::OfflineAssignmentResult>>& value) {
  const auto* failure = std::get_if<t::Failure>(&value);
  if (failure) {
    std::cerr << "offline assignment unexpected failure code=" << static_cast<int>(failure->code)
              << '\n';
    std::exit(1);
  }
  return std::get<std::vector<t::OfflineAssignmentResult>>(value);
}
void create_and_noop() {
  Fixture fixture;
  seed_principal(fixture, principal(std::string{kAdministrator}));
  Fingerprints fingerprints;
  const auto row =
      assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                     {t::Permission::IdentityAssignmentRead}, {catalog(), catalog("second")});
  const auto first = results(apply(fixture, fingerprints, {row}));
  check(first.size() == 1, "create returns one result");
  check(first[0].assignment_id.value == kAssignment, "create result identity");
  check(first[0].outcome == t::OfflineAssignmentOutcome::Created && first[0].version.value == 1,
        "creation stores version 1");
  check(fingerprints.calls == 1, "creation fingerprint computed outside the UoW");
  check(
      fixture.script.store.assignments.at(std::string{kAssignment}).state ==
              t::AssignmentState::Active &&
          fixture.script.store.assignments.at(std::string{kAssignment}).assignment.version.value ==
              1,
      "active assignment persisted");
  check(fixture.script.store.authorizations.at(std::string{kAdministrator}).version.value == 2,
        "target authorization watermark advanced once");
  check(fixture.script.store.receipts.size() == 1 &&
            fixture.script.store.receipts[0].first.method == "OfflineApplyAssignment" &&
            fixture.script.store.receipts[0].first.subject.value == kAdministrator &&
            fixture.script.store.receipts[0].first.resource.kind == t::ResourceKind::Assignment &&
            fixture.script.store.receipts[0].first.idempotency_key ==
                std::string{kAssignment} + ":create",
        "creation receipt keyed by assignment identity and create mode");
  check(fixture.script.store.audits.size() == 1 &&
            fixture.script.store.audits[0].actor.value == kAdministrator &&
            fixture.script.store.audits[0].resource.kind == t::ResourceKind::Assignment &&
            fixture.script.store.audits[0].resource.id.value == kAssignment &&
            fixture.script.store.audits[0].method == "OfflineApplyAssignment" &&
            fixture.script.store.audits[0].authorization_version.value == 1,
        "creation audit records the bootstrap administrator as offline actor");
  // Idempotent replay: identical content in a different scope order is still a pure no-op.
  auto reordered = row;
  reordered.scope = {catalog("second"), catalog()};
  const auto repeated = results(apply(fixture, fingerprints, {reordered}));
  check(repeated.size() == 1 && repeated[0].outcome == t::OfflineAssignmentOutcome::Unchanged &&
            repeated[0].version.value == 1,
        "identical content is unchanged");
  check(fixture.script.store.receipts.size() == 1 && fixture.script.store.audits.size() == 1 &&
            fixture.script.store.authorizations.at(std::string{kAdministrator}).version.value == 2,
        "no-op writes no receipt/audit/watermark");
}
void update_and_conflicts() {
  Fixture fixture;
  seed_principal(fixture, principal(std::string{kAdministrator}));
  Fingerprints fingerprints;
  const auto created = assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                      {t::Permission::IdentityAssignmentRead}, {catalog()});
  results(apply(fixture, fingerprints, {created}));
  // Matching version updates the content and bumps the assignment version exactly once.
  auto changed = created;
  changed.permissions = {t::Permission::IdentityAssignmentRead,
                         t::Permission::IdentityPrincipalRead};
  changed.expected_version = t::ResourceVersion{1};
  const auto updated = results(apply(fixture, fingerprints, {changed}));
  check(updated.size() == 1 && updated[0].outcome == t::OfflineAssignmentOutcome::Updated &&
            updated[0].version.value == 2,
        "matching expected_version updates");
  check(fixture.script.store.assignments.at(std::string{kAssignment}).assignment.version.value == 2,
        "updated assignment version persisted");
  check(fixture.script.store.receipts.size() == 2 && fixture.script.store.audits.size() == 2,
        "update adds receipt and audit");
  check(fixture.script.store.receipts[1].first.idempotency_key ==
            std::string{kAssignment} + ":update:1",
        "update receipt keyed by the CAS version");
  // Content already at version 2 wins over version preconditions: rerunning the file is a no-op.
  const auto same = results(apply(fixture, fingerprints, {changed}));
  check(same.size() == 1 && same[0].outcome == t::OfflineAssignmentOutcome::Unchanged &&
            same[0].version.value == 2,
        "same content with stale expected_version stays unchanged");
  // Stale or missing expected_version for different content is CONFLICT and changes nothing.
  auto stale = changed;
  stale.permissions = {t::Permission::IdentityAssignmentRead};
  stale.expected_version = t::ResourceVersion{1};
  check(error(apply(fixture, fingerprints, {stale}), t::ErrorCode::Conflict),
        "stale expected_version conflicts");
  auto missing_version = changed;
  missing_version.permissions = {t::Permission::IdentityAssignmentRead};
  missing_version.expected_version.reset();
  check(error(apply(fixture, fingerprints, {missing_version}), t::ErrorCode::Conflict),
        "changed update without expected_version conflicts");
  // Creation rows must not carry a version; the absent row is NOT_FOUND for a versioned request.
  const auto versioned_create = assignment_row(
      std::string{kSecondAssignment}, std::string{kAdministrator},
      {t::Permission::IdentityAssignmentRead}, {catalog("second")}, std::uint64_t{1});
  check(error(apply(fixture, fingerprints, {versioned_create}), t::ErrorCode::NotFound),
        "create with expected_version is not found");
  check(
      fixture.script.store.assignments.size() == 1 &&
          fixture.script.store.assignments.at(std::string{kAssignment}).assignment.version.value ==
              2 &&
          fixture.script.store.receipts.size() == 2 && fixture.script.store.audits.size() == 2,
      "rejected attempts leave no partial state");
}
void principal_and_input_validation() {
  Fixture fixture;
  seed_principal(fixture, principal(std::string{kAdministrator}));
  seed_principal(fixture, principal(std::string{kControl}, t::PrincipalKind::PlatformService));
  Fingerprints fingerprints;
  // Unknown principal -> NOT_FOUND before any write.
  check(
      error(apply(fixture, fingerprints,
                  {assignment_row(std::string{kAssignment}, "99999999-9999-4999-8999-999999999999",
                                  {t::Permission::IdentityAssignmentRead}, {catalog()})}),
            t::ErrorCode::NotFound),
      "unknown principal is not found");
  // Disabled principal -> CONFLICT; assignments are only converged on Active subjects.
  auto disabled = principal(std::string{kSecondAssignment}, t::PrincipalKind::Human,
                            t::LifecycleState::Disabled);
  fixture.script.store.principals[disabled.id.value] = disabled;
  fixture.script.store.authorizations[disabled.id.value] =
      t::AuthorizationState{disabled.id, {1}, false};
  check(error(apply(fixture, fingerprints,
                    {assignment_row(std::string{kAssignment}, std::string{kSecondAssignment},
                                    {t::Permission::IdentityAssignmentRead}, {catalog()})}),
              t::ErrorCode::Conflict),
        "disabled principal conflicts");
  // Unknown permission NAMES are rejected by the CLI/schema boundary (covered by the real PG
  // integration test); this typed application still validates wildcard and empty inputs.
  check(
      error(apply(fixture, fingerprints,
                  {assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                  {t::Permission::IdentityAssignmentRead},
                                  {t::ResourceRef{t::ResourceKind::Catalog, t::ResourceId{"*"}}})}),
            t::ErrorCode::InvalidArgument),
      "wildcard scope rejected");
  check(error(apply(fixture, fingerprints,
                    {assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                    {t::Permission::IdentityAssignmentRead}, {})}),
              t::ErrorCode::InvalidArgument),
        "empty scope rejected");
  check(error(apply(fixture, fingerprints,
                    {assignment_row(std::string{kAssignment}, std::string{kAdministrator}, {},
                                    {catalog()})}),
              t::ErrorCode::InvalidArgument),
        "empty permissions rejected");
  // Duplicate assignment identities in one batch cannot be idempotency keys.
  check(error(apply(fixture, fingerprints,
                    {assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                    {t::Permission::IdentityAssignmentRead}, {catalog()}),
                     assignment_row(std::string{kAssignment}, std::string{kControl},
                                    {t::Permission::IdentityAssignmentRead}, {catalog("other")})}),
              t::ErrorCode::InvalidArgument),
        "duplicate assignment ids rejected");
  check(fixture.script.store.assignments.empty() && fixture.script.store.receipts.empty() &&
            fixture.script.store.audits.empty() && fixture.script.commits == 0,
        "validation failures never begin a committed transaction");
  // Fingerprint dependency failure is explicit, not an all-zero accepted content digest.
  fingerprints.fail = true;
  check(error(apply(fixture, fingerprints,
                    {assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                    {t::Permission::IdentityAssignmentRead}, {catalog()})}),
              t::ErrorCode::UpstreamUnavailable),
        "fingerprint failure is unavailable");
}
void batch_atomicity() {
  Fixture fixture;
  seed_principal(fixture, principal(std::string{kAdministrator}));
  seed_principal(fixture, principal(std::string{kControl}, t::PrincipalKind::PlatformService));
  Fingerprints fingerprints;
  const auto first = assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                    {t::Permission::IdentityAssignmentRead}, {catalog()});
  const auto second = assignment_row(
      std::string{kSecondAssignment}, std::string{kControl},
      {t::Permission::IdentityAssignmentRead},
      {t::ResourceRef{t::ResourceKind::Principal, t::ResourceId{std::string{kControl}}}});
  // A batch whose first row is valid but whose later row is not commits NOTHING.
  const auto unknown =
      assignment_row("66666666-6666-4666-8666-666666666666", "99999999-9999-4999-8999-999999999999",
                     {t::Permission::IdentityAssignmentRead}, {catalog("x")});
  check(error(apply(fixture, fingerprints, {first, unknown}), t::ErrorCode::NotFound),
        "unknown principal fails the whole batch");
  check(fixture.script.store.assignments.empty() && fixture.script.store.receipts.empty() &&
            fixture.script.store.audits.empty() && fixture.script.commits == 0,
        "failed batch publishes no partial row");
  // Valid two-subject batch commits both rows and both watermarks in one transaction.
  const auto committed = results(apply(fixture, fingerprints, {first, second}));
  check(committed.size() == 2 && committed[0].outcome == t::OfflineAssignmentOutcome::Created &&
            committed[1].outcome == t::OfflineAssignmentOutcome::Created,
        "two-subject batch creates both assignments");
  check(fixture.script.store.assignments.size() == 2 &&
            fixture.script.store.authorizations.at(std::string{kAdministrator}).version.value ==
                2 &&
            fixture.script.store.authorizations.at(std::string{kControl}).version.value == 2 &&
            fixture.script.store.receipts.size() == 2 && fixture.script.store.audits.size() == 2,
        "single commit publishes both assignments with their watermarks");
  // Re-running the same batch is a pure no-op for every row, including both watermarks.
  const auto repeated = results(apply(fixture, fingerprints, {first, second}));
  check(repeated.size() == 2 && repeated[0].outcome == t::OfflineAssignmentOutcome::Unchanged &&
            repeated[1].outcome == t::OfflineAssignmentOutcome::Unchanged,
        "two-subject replay is unchanged");
  check(fixture.script.store.receipts.size() == 2 && fixture.script.store.audits.size() == 2 &&
            fixture.script.store.authorizations.at(std::string{kAdministrator}).version.value ==
                2 &&
            fixture.script.store.authorizations.at(std::string{kControl}).version.value == 2,
        "two-subject replay writes nothing");
}
void bootstrap_precondition() {
  Fixture fixture;
  seed_principal(fixture, principal(std::string{kAdministrator}));
  Fingerprints fingerprints;
  const auto row = assignment_row(std::string{kAssignment}, std::string{kAdministrator},
                                  {t::Permission::IdentityAssignmentRead}, {catalog()});
  fixture.script.marker = {t::BootstrapState::Required, {1}, std::nullopt, std::nullopt};
  check(error(apply(fixture, fingerprints, {row}), t::ErrorCode::Conflict),
        "required bootstrap marker conflicts");
  fixture.script.marker = {t::BootstrapState::Consumed, {2}, std::nullopt, std::nullopt};
  check(error(apply(fixture, fingerprints, {row}), t::ErrorCode::Conflict),
        "consumed marker without an administrator conflicts");
  check(fixture.script.store.assignments.empty(), "bootstrap precondition writes nothing");
  fixture.script.marker = {
      t::BootstrapState::Consumed, {2}, t::SubjectId{std::string{kAdministrator}}, std::nullopt};
  results(apply(fixture, fingerprints, {row}));
  check(fixture.script.store.assignments.size() == 1, "consumed marker with administrator applies");
}
void empty_batch_is_a_noop() {
  Fixture fixture;
  Fingerprints fingerprints;
  const auto empty = results(apply(fixture, fingerprints, {}));
  check(empty.empty(), "empty batch returns no rows");
  check(fixture.script.store.assignments.empty() && fixture.script.store.audits.empty(),
        "empty batch writes nothing");
}
} // namespace

int main() {
  try {
    create_and_noop();
    update_and_conflicts();
    principal_and_input_validation();
    batch_atomicity();
    bootstrap_precondition();
    empty_batch_is_a_noop();
  } catch (const std::exception& error_value) {
    std::cerr << "offline assignment assertion: " << error_value.what() << '\n';
    return 1;
  }
  std::cout << "identity offline assignments: ok\n";
  return 0;
}
