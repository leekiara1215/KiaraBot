#include "kiarabot/core/application/target/identity_admin_application.hpp"

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <exception>
#include <map>
#include <optional>
#include <set>
#include <span>
#include <string>
#include <string_view>
#include <utility>

#include "identity_security_application_detail.hpp"
#include "kiarabot/core/domain/target/identity_invalidation.hpp"
#include "kiarabot/core/domain/target/identity_state_rules.hpp"

namespace kiarabot::core::target {
namespace {
namespace detail = identity_security_detail;

constexpr std::size_t kMaximumPlatformPeers = 16;
// Bounded trusted installer input: one batch is one transaction, so both dimensions stay small.
constexpr std::size_t kMaximumOfflineAssignments = 256;
constexpr std::size_t kMaximumOfflineAssignmentScope = 128;
// Ordinary success receipts retain at least the domain minimum of 7 days.
constexpr auto kOfflineAssignmentReceiptRetention = std::chrono::hours{24 * 7};
constexpr std::size_t kOfflineAssignmentReceiptCapacity = 10000;
constexpr std::string_view kOfflineApplyAssignmentMethod = "OfflineApplyAssignment";

Failure internal_failure() {
  return rejected(ErrorCode::Internal, Recovery::Diagnose);
}
Failure conflict_read_current() {
  return rejected(ErrorCode::Conflict, Recovery::ReadCurrent);
}
Failure invalid_input() {
  return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
}
Failure not_found_read_current() {
  return rejected(ErrorCode::NotFound, Recovery::ReadCurrent);
}
ExactAssignmentSpec offline_spec(const OfflineAssignmentUpdate& update) {
  return {update.principal, ExplicitAssignmentSpec{update.permissions, update.scope}};
}
// Explicit permissions form one permission set shared by every exact scope resource, so content
// equality compares the resource -> permission-set map, never an ordering-sensitive vector.
bool same_explicit_content(const ExactAssignment& stored, const OfflineAssignmentUpdate& desired) {
  if (stored.subject != desired.principal || !stored.roles.empty()) {
    return false;
  }
  std::map<ResourceRef, std::set<Permission>, PolicyResourceLess> stored_permissions;
  for (const auto& binding : stored.explicit_permissions) {
    stored_permissions[binding.resource].insert(binding.permission);
  }
  std::map<ResourceRef, std::set<Permission>, PolicyResourceLess> desired_permissions;
  for (const auto& resource : desired.scope) {
    auto& permissions = desired_permissions[resource];
    permissions.insert(desired.permissions.begin(), desired.permissions.end());
  }
  return stored_permissions == desired_permissions;
}
// Receipt identity for the offline mutation: the assignment ID is the operation's idempotency key,
// and the create/update mode (including the update CAS version) makes later legitimate updates a
// distinct command instead of an ID collision.
std::string offline_receipt_key(const OfflineAssignmentUpdate& update) {
  return update.expected_version ? update.assignment_id.value +
                                       ":update:" + std::to_string(update.expected_version->value)
                                 : update.assignment_id.value + ":create";
}

// Only the target platform services that must call Identity as an mTLS consumer/mutator peer.
// Control keeps its dedicated enrollment shape and Identity is never a client of itself here.
bool service_peer(Service service) {
  return service == Service::Runtime || service == Service::Scheduler ||
         service == Service::Model || service == Service::Host;
}
Status check_deadline(TimePoint now, TimePoint deadline) {
  if (now >= deadline) {
    return rejected(ErrorCode::Timeout, Recovery::Backoff);
  }
  return std::monostate{};
}
Outcome<RegisteredPeer> read_peer(IdentitySecurityUnitOfWork& work,
                                  const PeerRegistrationRequest& request, TimePoint now) {
  const auto deadline = check_deadline(now, request.deadline);
  if (const auto* failure = std::get_if<Failure>(&deadline)) {
    return *failure;
  }
  auto found = work.credentials().by_certificate(request.leaf_fingerprint);
  if (const auto* failure = std::get_if<Failure>(&found)) {
    return *failure;
  }
  const auto& row = std::get<std::optional<CredentialVersionRecord>>(found);
  if (!row) {
    return authentication_rejected();
  }
  const auto* certificate = std::get_if<CertificateBinding>(&row->material);
  if (!certificate || certificate->fingerprint != request.leaf_fingerprint) {
    return internal_failure();
  }
  auto subject = work.principals().find(row->subject);
  if (const auto* failure = std::get_if<Failure>(&subject)) {
    return *failure;
  }
  const auto& principal = std::get<std::optional<Principal>>(subject);
  if (!principal) {
    return authentication_rejected();
  }
  auto current = work.credentials().current(row->ref.id);
  if (const auto* failure = std::get_if<Failure>(&current)) {
    return *failure;
  }
  const auto& head = std::get<std::optional<CredentialVersionRecord>>(current);
  if (!head || head->ref != row->ref) {
    return authentication_rejected();
  }
  const auto* live_certificate = std::get_if<CertificateBinding>(&head->material);
  if (!live_certificate || live_certificate->fingerprint != certificate->fingerprint ||
      live_certificate->registered_san != certificate->registered_san ||
      live_certificate->platform_service != certificate->platform_service ||
      head->subject != row->subject) {
    return internal_failure();
  }
  const auto valid = require_current_credential(*principal, *head, row->ref, now);
  if (const auto* failure = std::get_if<Failure>(&valid)) {
    return *failure;
  }
  if (principal->kind == PrincipalKind::PlatformService && certificate->platform_service) {
    const bool host = *certificate->platform_service == Service::Host;
    if ((host && (!principal->binding || principal->binding->kind != ResourceKind::Host ||
                  principal->binding->id.value.empty() || head->binding != *principal->binding)) ||
        (!host && head->binding != ResourceRef{ResourceKind::Principal, {principal->id.value}})) {
      return internal_failure();
    }
    return RegisteredPeer{PlatformPeer{*certificate->platform_service, principal->id},
                          *live_certificate, head->ref};
  }
  if (certificate->platform_service || !principal->binding ||
      head->binding != *principal->binding) {
    return authentication_rejected();
  }
  if (principal->kind == PrincipalKind::Adapter &&
      principal->binding->kind == ResourceKind::Adapter) {
    return RegisteredPeer{AdapterPeer{principal->binding->id, principal->id}, *live_certificate,
                          head->ref};
  }
  if (principal->kind == PrincipalKind::Plugin &&
      principal->binding->kind == ResourceKind::Instance) {
    return RegisteredPeer{PluginPeer{InstanceId{principal->binding->id.value}, principal->id},
                          *live_certificate, head->ref};
  }
  return authentication_rejected();
}
bool same_peer(const RegisteredPeer& left, const RegisteredPeer& right) {
  // These fields are authoritative immutable binding metadata, not secret comparisons.
  if (left.credential != right.credential || left.peer.index() != right.peer.index() ||
      left.certificate.subject != right.certificate.subject ||
      left.certificate.fingerprint != right.certificate.fingerprint ||
      left.certificate.registered_san != right.certificate.registered_san ||
      left.certificate.platform_service != right.certificate.platform_service ||
      left.certificate.not_before != right.certificate.not_before ||
      left.certificate.not_after != right.certificate.not_after) {
    return false;
  }
  if (const auto* platform = std::get_if<PlatformPeer>(&left.peer)) {
    const auto& other = std::get<PlatformPeer>(right.peer);
    return platform->service == other.service && platform->subject == other.subject;
  }
  if (const auto* adapter = std::get_if<AdapterPeer>(&left.peer)) {
    const auto& other = std::get<AdapterPeer>(right.peer);
    return adapter->adapter == other.adapter && adapter->subject == other.subject;
  }
  const auto& plugin = std::get<PluginPeer>(left.peer);
  const auto& other = std::get<PluginPeer>(right.peer);
  return plugin.instance == other.instance && plugin.subject == other.subject;
}
Status save_assignments(IdentitySecurityUnitOfWork& work, const SubjectId& subject,
                        const std::vector<ExactAssignment>& assignments) {
  const auto valid = validate_assignment_collection(assignments, subject);
  if (const auto* failure = std::get_if<Failure>(&valid)) {
    return *failure;
  }
  for (const auto& assignment : assignments) {
    if (assignment.version.value != 1) {
      return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
    }
    const auto saved = work.exact_assignments().save(assignment, std::nullopt);
    if (const auto* failure = std::get_if<Failure>(&saved)) {
      return *failure;
    }
  }
  return std::monostate{};
}
} // namespace

IdentityAdminApplication::IdentityAdminApplication(IdentitySecurityUnitOfWorkFactory& transactions,
                                                   PeerCertificatePort& certificates)
    : transactions_(transactions), certificates_(certificates) {}

Outcome<RegisteredPeer>
IdentityAdminApplication::registered_peer(const PeerRegistrationRequest& request) {
  try {
    auto begun = transactions_.begin();
    if (const auto* failure = std::get_if<Failure>(&begun)) {
      return *failure;
    }
    auto work = std::move(std::get<std::unique_ptr<IdentitySecurityUnitOfWork>>(begun));
    if (!work) {
      return internal_failure();
    }
    const auto now = work->current_time();
    if (const auto* failure = std::get_if<Failure>(&now)) {
      return *failure;
    }
    return read_peer(*work, request, std::get<TimePoint>(now));
  } catch (const std::exception&) {
    return internal_failure();
  } catch (...) {
    return internal_failure();
  }
}
Outcome<VerifiedPeer>
IdentityAdminApplication::authenticate_peer(const PeerRegistrationRequest& request,
                                            std::span<const std::byte> presented_chain) {
  try {
    auto before = registered_peer(request);
    if (const auto* failure = std::get_if<Failure>(&before)) {
      return *failure;
    }
    // The read UoW has been destroyed before key/certificate adapter code executes.
    auto begun = transactions_.begin();
    if (const auto* failure = std::get_if<Failure>(&begun)) {
      return *failure;
    }
    auto work = std::move(std::get<std::unique_ptr<IdentitySecurityUnitOfWork>>(begun));
    if (!work) {
      return internal_failure();
    }
    const auto now = work->current_time();
    if (const auto* failure = std::get_if<Failure>(&now)) {
      return *failure;
    }
    work.reset();
    auto verified = certificates_.verify(presented_chain, std::get<RegisteredPeer>(before),
                                         std::get<TimePoint>(now));
    if (const auto* failure = std::get_if<Failure>(&verified)) {
      return *failure;
    }
    if (!same_peer(std::get<VerifiedPeer>(verified).binding, std::get<RegisteredPeer>(before))) {
      return internal_failure();
    }
    auto after = registered_peer(request);
    if (const auto* failure = std::get_if<Failure>(&after)) {
      return *failure;
    }
    if (!same_peer(std::get<RegisteredPeer>(before), std::get<RegisteredPeer>(after))) {
      return authentication_rejected();
    }
    return std::move(std::get<VerifiedPeer>(verified));
  } catch (...) {
    return internal_failure();
  }
}

Outcome<IdentityBootstrapReply>
IdentityAdminApplication::bootstrap_offline(const OfflineIdentityBootstrap& request) {
  try {
    if (request.administrator.value.empty() || request.control.value.empty() ||
        request.administrator == request.control || request.password_credential.value.empty() ||
        request.control_credential.value.empty() ||
        request.password_credential == request.control_credential ||
        request.normalized_login.empty() || request.context.request_id.empty() ||
        request.context.trace_id.empty() || request.password.encoded.empty() ||
        request.password.hash_policy_version.value == 0 ||
        request.control_certificate.subject != request.control ||
        request.control_certificate.platform_service != Service::Control ||
        request.administrator_assignments.empty() || request.control_assignments.empty()) {
      return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
    }
    for (const auto& assignment : request.control_assignments) {
      if (!assignment.roles.empty()) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
    }
    for (const auto& admin : request.administrator_assignments) {
      for (const auto& control : request.control_assignments) {
        if (admin.id == control.id) {
          return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
        }
      }
    }
    // Administrator enrollment must actually include an explicit scoped Admin role. No implicit
    // all-resources role or invented catalog identifier is synthesized by this offline command.
    bool administrator_role = false;
    for (const auto& assignment : request.administrator_assignments) {
      for (const auto& role : assignment.roles) {
        administrator_role = administrator_role || role.role == FixedRole::Admin;
      }
    }
    if (!administrator_role) {
      return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
    }
    // Platform service peers are optional, but a supplied enrollment must be a genuine registered
    // service identity with its own certificate binding and explicit scoped assignments. Roles are
    // human-only; never synthesize a capability or reuse the administrator/Control identities.
    if (request.platform_peers.size() > kMaximumPlatformPeers) {
      return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
    }
    std::set<std::string> subject_ids{request.administrator.value, request.control.value};
    std::set<std::string> credential_ids{request.password_credential.value,
                                         request.control_credential.value};
    std::set<std::string> assignment_ids;
    std::set<std::string> host_ids;
    for (const auto& assignment : request.administrator_assignments) {
      assignment_ids.insert(assignment.id.value);
    }
    for (const auto& assignment : request.control_assignments) {
      assignment_ids.insert(assignment.id.value);
    }
    for (const auto& peer : request.platform_peers) {
      if ((peer.service == Service::Host) != peer.host.has_value() ||
          (peer.host && (peer.host->value.empty() || peer.host->value.size() > 128 ||
                         !host_ids.insert(peer.host->value).second))) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
      if (peer.principal.value.empty() || peer.credential.value.empty() ||
          !service_peer(peer.service) || peer.certificate.subject != peer.principal ||
          peer.certificate.platform_service != peer.service ||
          peer.certificate.not_after <= peer.certificate.not_before || peer.assignments.empty() ||
          peer.certificate.fingerprint == Sha256Digest{}) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
      if (!subject_ids.insert(peer.principal.value).second ||
          !credential_ids.insert(peer.credential.value).second) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
      if (std::holds_alternative<Failure>(
              validate_assignment_collection(peer.assignments, peer.principal))) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
      for (const auto& assignment : peer.assignments) {
        if (!assignment.roles.empty() || !assignment_ids.insert(assignment.id.value).second) {
          return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
        }
      }
    }
    auto begun = transactions_.begin();
    if (const auto* failure = std::get_if<Failure>(&begun)) {
      return *failure;
    }
    auto work = std::move(std::get<std::unique_ptr<IdentitySecurityUnitOfWork>>(begun));
    if (!work) {
      return internal_failure();
    }
    const auto sampled = work->current_time();
    if (const auto* failure = std::get_if<Failure>(&sampled)) {
      return *failure;
    }
    const auto now = std::get<TimePoint>(sampled);
    const auto deadline = check_deadline(now, request.context.deadline);
    if (const auto* failure = std::get_if<Failure>(&deadline)) {
      return *failure;
    }
    auto marker = work->bootstrap().state();
    if (const auto* failure = std::get_if<Failure>(&marker)) {
      return *failure;
    }
    auto consumed =
        consume_administrator_bootstrap(std::get<AdministratorBootstrap>(marker),
                                        request.expected_marker, request.administrator, now);
    if (const auto* failure = std::get_if<Failure>(&consumed)) {
      return *failure;
    }
    const ResourceRef admin_resource{ResourceKind::Principal,
                                     ResourceId{request.administrator.value}};
    const ResourceRef control_resource{ResourceKind::Principal, ResourceId{request.control.value}};
    const Principal administrator{
        request.administrator, PrincipalKind::Human, admin_resource, {1}, LifecycleState::Active};
    const Principal control{request.control,
                            PrincipalKind::PlatformService,
                            control_resource,
                            {1},
                            LifecycleState::Active};
    const CredentialVersionRecord password{{request.password_credential, {1}},
                                           request.administrator,
                                           request.password,
                                           CredentialState::Active,
                                           now,
                                           std::nullopt,
                                           admin_resource,
                                           request.password_expires_at};
    const CredentialVersionRecord certificate{{request.control_credential, {1}},
                                              request.control,
                                              request.control_certificate,
                                              CredentialState::Active,
                                              now,
                                              std::nullopt,
                                              control_resource,
                                              request.control_certificate.not_after};
    for (const auto* record : {&password, &certificate}) {
      const auto valid = validate_credential_record(*record);
      if (const auto* failure = std::get_if<Failure>(&valid)) {
        return *failure;
      }
    }
    if (request.control_certificate.not_before > now) {
      return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
    }
    for (const auto& peer : request.platform_peers) {
      if (peer.certificate.not_before > now || peer.certificate.not_after <= now) {
        return rejected(ErrorCode::InvalidArgument, Recovery::CorrectInput);
      }
    }
    // Lambdas execute sequentially: stop at the first failing port, never issue further writes.
    const auto apply = [&](const auto& action) -> std::optional<Failure> {
      const auto result = action();
      if (const auto* failure = std::get_if<Failure>(&result)) {
        return *failure;
      }
      return std::nullopt;
    };
    if (auto failure =
            apply([&] { return work->principals().save(administrator, std::nullopt); })) {
      return *failure;
    }
    if (auto failure = apply([&] { return work->principals().save(control, std::nullopt); })) {
      return *failure;
    }
    if (auto failure = apply([&] { return work->credentials().save(password, std::nullopt); })) {
      return *failure;
    }
    if (auto failure = apply([&] { return work->credentials().save(certificate, std::nullopt); })) {
      return *failure;
    }
    if (auto failure = apply([&] {
          return work->credentials().save_login(LoginIdentity{request.normalized_login,
                                                              request.administrator,
                                                              request.password_credential,
                                                              {1}},
                                                std::nullopt);
        })) {
      return *failure;
    }
    if (auto failure = apply([&] {
          return save_assignments(*work, request.administrator, request.administrator_assignments);
        })) {
      return *failure;
    }
    if (auto failure = apply([&] {
          return save_assignments(*work, request.control, request.control_assignments);
        })) {
      return *failure;
    }
    for (const auto& subject : {request.administrator, request.control}) {
      if (auto failure = apply([&] {
            return work->authorizations().save(AuthorizationState{subject, {1}, true},
                                               std::nullopt);
          })) {
        return *failure;
      }
    }
    // Optional platform service peers share the same once-only transaction: each gets an
    // explicit self binding, certificate credential, authorization watermark and offline audit.
    for (const auto& peer : request.platform_peers) {
      const ResourceRef peer_resource{ResourceKind::Principal, ResourceId{peer.principal.value}};
      const ResourceRef binding =
          peer.host ? ResourceRef{ResourceKind::Host, *peer.host} : peer_resource;
      const Principal platform_principal{
          peer.principal, PrincipalKind::PlatformService, binding, {1}, LifecycleState::Active};
      const CredentialVersionRecord certificate{{peer.credential, {1}},
                                                peer.principal,
                                                peer.certificate,
                                                CredentialState::Active,
                                                now,
                                                std::nullopt,
                                                binding,
                                                peer.certificate.not_after};
      const auto valid = validate_credential_record(certificate);
      if (const auto* failure = std::get_if<Failure>(&valid)) {
        return *failure;
      }
      if (auto failure =
              apply([&] { return work->principals().save(platform_principal, std::nullopt); })) {
        return *failure;
      }
      if (auto failure =
              apply([&] { return work->credentials().save(certificate, std::nullopt); })) {
        return *failure;
      }
      if (auto failure =
              apply([&] { return save_assignments(*work, peer.principal, peer.assignments); })) {
        return *failure;
      }
      if (auto failure = apply([&] {
            return work->authorizations().save(AuthorizationState{peer.principal, {1}, true},
                                               std::nullopt);
          })) {
        return *failure;
      }
      if (auto failure = apply([&] {
            return work->journal().append_audit(AuditEntry{request.administrator,
                                                           peer_resource,
                                                           request.context.request_id,
                                                           request.context.trace_id,
                                                           "BootstrapPlatformPeer",
                                                           std::nullopt,
                                                           {1},
                                                           now});
          })) {
        return *failure;
      }
    }
    if (auto failure = apply([&] {
          return work->journal().append_audit(AuditEntry{request.administrator,
                                                         admin_resource,
                                                         request.context.request_id,
                                                         request.context.trace_id,
                                                         "BootstrapAdministrator",
                                                         std::nullopt,
                                                         {1},
                                                         now});
        })) {
      return *failure;
    }
    if (auto failure = apply([&] {
          return work->bootstrap().consume(std::get<AdministratorBootstrap>(consumed),
                                           request.expected_marker);
        })) {
      return *failure;
    }
    switch (work->commit()) {
    case CommitResult::Committed:
      return IdentityBootstrapReply{std::get<AdministratorBootstrap>(consumed), now};
    case CommitResult::RolledBack:
      return rejected(ErrorCode::UpstreamUnavailable, Recovery::Backoff);
    case CommitResult::Unknown:
      return Failure{ErrorCode::UpstreamUnavailable, Acceptance::Unknown,
                     Recovery::QuerySameIdentity, std::nullopt, std::nullopt};
    }
    return internal_failure();
  } catch (...) {
    return internal_failure();
  }
}

Outcome<std::vector<OfflineAssignmentResult>>
IdentityAdminApplication::apply_assignments(const OfflineAssignmentBatch& request,
                                            IdentityAssignmentFingerprintPort& fingerprints) {
  try {
    if (!detail::bounded_text(request.context.request_id) ||
        !detail::bounded_text(request.context.trace_id) ||
        request.assignments.size() > kMaximumOfflineAssignments) {
      return invalid_input();
    }
    // Phase 1: trusted input shape and content fingerprints before any database transaction. The
    // mature adapter rejects unknown/duplicate permissions, invalid/duplicate exact scopes and
    // mismatched target/version presence; nothing here is persisted.
    std::set<std::string> assignment_ids;
    std::vector<Sha256Digest> digests;
    digests.reserve(request.assignments.size());
    for (const auto& update : request.assignments) {
      if (!valid_uuid_text(update.assignment_id.value) ||
          !valid_uuid_text(update.principal.value) || update.permissions.empty() ||
          update.permissions.size() > kPermissionNames.size() || update.scope.empty() ||
          update.scope.size() > kMaximumOfflineAssignmentScope ||
          (update.expected_version && update.expected_version->value == 0) ||
          !assignment_ids.insert(update.assignment_id.value).second) {
        return invalid_input();
      }
      // Creation rows carry a caller-assigned ID that the RPC fingerprint domain represents as a
      // server-generated one; the receipt key below binds that ID instead, while the digest binds
      // the exact desired permission/scope content.
      const auto specified =
          update.expected_version
              ? fingerprints.set_assignment(offline_spec(update), update.assignment_id,
                                            update.expected_version)
              : fingerprints.set_assignment(offline_spec(update), std::nullopt, std::nullopt);
      if (const auto* failure = std::get_if<Failure>(&specified)) {
        return *failure;
      }
      digests.push_back(std::get<Sha256Digest>(specified));
    }
    auto opened = detail::begin(transactions_, request.context);
    if (const auto* failure = std::get_if<Failure>(&opened)) {
      return *failure;
    }
    auto work = std::get<detail::Work>(std::move(opened));
    // The durable once-only marker is the ONLY actor source available offline: it records the
    // installation administrator enrolled during bootstrap. A missing/required marker is not an
    // implicit administrator and must fail closed.
    auto marker = work.transaction->bootstrap().state();
    if (const auto* failure = std::get_if<Failure>(&marker)) {
      return *failure;
    }
    const auto& bootstrap = std::get<AdministratorBootstrap>(marker);
    if (bootstrap.state != BootstrapState::Consumed || !bootstrap.administrator ||
        !valid_uuid_text(bootstrap.administrator->value)) {
      return conflict_read_current();
    }
    const SubjectId actor = *bootstrap.administrator;
    std::map<std::string, AuthorizationState> watermarks;
    std::vector<OfflineAssignmentResult> results;
    results.reserve(request.assignments.size());
    for (std::size_t index = 0; index < request.assignments.size(); ++index) {
      const auto& update = request.assignments[index];
      auto found = work.transaction->principals().find(update.principal);
      if (const auto* failure = std::get_if<Failure>(&found)) {
        return *failure;
      }
      const auto& principal = std::get<std::optional<Principal>>(found);
      if (!principal) {
        return not_found_read_current();
      }
      if (principal->id != update.principal || principal->version.value == 0 ||
          !known_principal_kind(principal->kind)) {
        return internal_failure();
      }
      if (principal->state != LifecycleState::Active) {
        return conflict_read_current();
      }
      const auto spec = offline_spec(update);
      const auto valid_spec = validate_assignment_spec(spec, *principal);
      if (const auto* failure = std::get_if<Failure>(&valid_spec)) {
        return *failure;
      }
      auto existing = work.transaction->exact_assignments().current(update.assignment_id);
      if (const auto* failure = std::get_if<Failure>(&existing)) {
        return *failure;
      }
      const auto& record = std::get<std::optional<AssignmentStateRecord>>(existing);
      std::optional<AssignmentStateRecord> previous;
      if (record) {
        if (record->assignment.id != update.assignment_id ||
            record->assignment.subject != update.principal) {
          return internal_failure();
        }
        // Revoked identifiers retain permanent evidence and are never recreated or revived; even
        // identical content is not effective again.
        if (record->state != AssignmentState::Active) {
          return conflict_read_current();
        }
        if (same_explicit_content(record->assignment, update)) {
          results.push_back({update.assignment_id, OfflineAssignmentOutcome::Unchanged,
                             record->assignment.version});
          continue;
        }
        previous = *record;
      }
      // Reuses the online domain preparation: create requires an absent expected version and
      // version 1; update requires the matching current version and owner. A create that carries
      // expected_version is NOT_FOUND; a changed update without the matching version is CONFLICT.
      auto prepared =
          prepare_assignment(update.assignment_id, spec, *principal,
                             previous ? &previous->assignment : nullptr, update.expected_version);
      if (const auto* failure = std::get_if<Failure>(&prepared)) {
        return *failure;
      }
      auto& assignment = std::get<ExactAssignment>(prepared);
      const auto outcome =
          previous ? OfflineAssignmentOutcome::Updated : OfflineAssignmentOutcome::Created;
      const ReceiptKey key{actor,
                           std::string{kOfflineApplyAssignmentMethod},
                           {ResourceKind::Assignment, ResourceId{update.assignment_id.value}},
                           offline_receipt_key(update)};
      const auto expiry = detail::add_lifetime(work.now, kOfflineAssignmentReceiptRetention);
      if (const auto* failure = std::get_if<Failure>(&expiry)) {
        return *failure;
      }
      const CommandReceipt write{key, digests[index], ReplayResult(assignment), work.now,
                                 std::get<TimePoint>(expiry)};
      auto written = work.transaction->receipts().insert(
          write, ReceiptCapacity{kOfflineAssignmentReceiptCapacity});
      if (const auto* failure = std::get_if<Failure>(&written)) {
        return *failure;
      }
      if (std::get<ReceiptWrite>(written).duplicate) {
        // An identical committed mutation would have matched the stored content above, so a
        // duplicate receipt means the assignment moved again afterwards. Never replay stale facts.
        return conflict_read_current();
      }
      // Advance the target authorization watermark in the same physical transaction. Offline mode
      // does not append the online invalidation stream (services are stopped during installation);
      // the version change is what restarted consumers observe.
      auto watermark = watermarks.find(update.principal.value);
      if (watermark == watermarks.end()) {
        auto authorization = work.transaction->authorizations().find(update.principal);
        if (const auto* failure = std::get_if<Failure>(&authorization)) {
          return *failure;
        }
        const auto& current = std::get<std::optional<AuthorizationState>>(authorization);
        if (!current || current->subject != update.principal || current->version.value == 0) {
          return internal_failure();
        }
        watermark = watermarks.emplace(update.principal.value, *current).first;
      }
      auto advanced = assignment_changed(watermark->second, watermark->second.version);
      if (const auto* failure = std::get_if<Failure>(&advanced)) {
        return *failure;
      }
      const auto previous_watermark = watermark->second.version;
      const auto saved_watermark = work.transaction->authorizations().save(
          std::get<AuthorizationState>(advanced), previous_watermark);
      if (const auto* failure = std::get_if<Failure>(&saved_watermark)) {
        return *failure;
      }
      watermark->second = std::get<AuthorizationState>(advanced);
      const auto saved = work.transaction->exact_assignments().save_state(
          AssignmentStateRecord{assignment, AssignmentState::Active, std::nullopt},
          previous ? std::optional<ResourceVersion>{previous->assignment.version} : std::nullopt);
      if (const auto* failure = std::get_if<Failure>(&saved)) {
        return *failure;
      }
      const auto audit = work.transaction->journal().append_audit(
          AuditEntry{actor,
                     {ResourceKind::Assignment, ResourceId{update.assignment_id.value}},
                     request.context.request_id,
                     request.context.trace_id,
                     std::string{kOfflineApplyAssignmentMethod},
                     std::nullopt,
                     assignment.version,
                     work.now});
      if (const auto* failure = std::get_if<Failure>(&audit)) {
        return *failure;
      }
      results.push_back({update.assignment_id, outcome, assignment.version});
    }
    const auto checkpoint = detail::final_check(work, request.context, TimePoint::max(), false);
    if (const auto* failure = std::get_if<Failure>(&checkpoint)) {
      return *failure;
    }
    const auto committed = detail::committed(*work.transaction);
    if (const auto* failure = std::get_if<Failure>(&committed)) {
      return *failure;
    }
    return results;
  } catch (const std::bad_alloc&) {
    return rejected(ErrorCode::UpstreamUnavailable, Recovery::Backoff);
  } catch (...) {
    return internal_failure();
  }
}

} // namespace kiarabot::core::target
