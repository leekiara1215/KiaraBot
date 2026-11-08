#pragma once

#include <optional>
#include <vector>

#include "kiarabot/core/application/target/identity_security_application.hpp"
#include "kiarabot/core/ports/target/identity_assignment_fingerprint.hpp"

namespace kiarabot::core::target {

// Trusted offline enrollment of one non-Control platform service peer
// (Runtime/Scheduler/Model/Host). The CA/SAN/chain verification happens in the offline CLI adapter
// before this struct is built; the pure application still re-validates kind, binding, service,
// certificate shape and assignment uniqueness so a malformed composition cannot persist an
// unauthenticated peer.
struct PlatformPeerEnrollment {
  Service service;
  SubjectId principal;
  CredentialId credential;
  CertificateBinding certificate;
  std::vector<ExactAssignment> assignments;
  // Host only: explicit business resource binding, independent from principal/credential IDs.
  std::optional<ResourceId> host{};
};

// Only trusted OFFLINE composition can construct this request. Password derivation and enrolled
// Control certificate CA/SAN validation have completed before entry. Never bind this to an RPC.
struct OfflineIdentityBootstrap {
  IdentityRequestContext context;
  ResourceVersion expected_marker;
  SubjectId administrator;
  CredentialId password_credential;
  std::string normalized_login;
  PasswordVerifier password;
  TimePoint password_expires_at;
  SubjectId control;
  CredentialId control_credential;
  CertificateBinding control_certificate;
  std::vector<ExactAssignment> administrator_assignments;
  std::vector<ExactAssignment> control_assignments;
  // Optional platform peers enrolled in the same once-only bootstrap transaction. Empty for the
  // historical administrator+Control-only deployments.
  std::vector<PlatformPeerEnrollment> platform_peers;
};
struct IdentityBootstrapReply {
  AdministratorBootstrap marker;
  TimePoint checked_at;
};

// One caller-identified exact assignment row for the trusted offline installer. Only explicit
// permission/scope pairs are representable: the offline tool never synthesizes fixed roles, so it
// cannot accidentally inherit future role allowlists. The assignment ID is the caller's
// idempotency key; creation rows omit expected_version and update rows must carry the current one.
struct OfflineAssignmentUpdate {
  AssignmentId assignment_id;
  SubjectId principal;
  std::vector<Permission> permissions;
  std::vector<ResourceRef> scope;
  std::optional<ResourceVersion> expected_version;
};
struct OfflineAssignmentBatch {
  IdentityRequestContext context;
  std::vector<OfflineAssignmentUpdate> assignments;
};
enum class OfflineAssignmentOutcome { Created, Updated, Unchanged };
struct OfflineAssignmentResult {
  AssignmentId assignment_id;
  OfflineAssignmentOutcome outcome = OfflineAssignmentOutcome::Unchanged;
  ResourceVersion version;
};

struct PeerRegistrationRequest {
  // Extracted by mature TLS adapter from actual transport certificate, never from request JSON.
  Sha256Digest leaf_fingerprint;
  TimePoint deadline;
};
class IdentityAdminApplication {
public:
  IdentityAdminApplication(IdentitySecurityUnitOfWorkFactory& transactions,
                           PeerCertificatePort& certificates);
  // Same physical transaction for all initial records and the durable once-only marker.
  Outcome<IdentityBootstrapReply> bootstrap_offline(const OfflineIdentityBootstrap& request);
  // Registration/current state only; this is NOT chain/proof-of-possession verification.
  Outcome<RegisteredPeer> registered_peer(const PeerRegistrationRequest& request);
  // Real DER transport evidence -> registration -> crypto without UoW -> current registration.
  Outcome<VerifiedPeer> authenticate_peer(const PeerRegistrationRequest& request,
                                          std::span<const std::byte> presented_chain);
  // Trusted OFFLINE installer path to converge caller-identified exact assignments. This is NOT an
  // RPC and never performs online actor authorization: the trust boundary is the OS user who can
  // read the instance configuration/secret files. The durable AdministratorBootstrap marker
  // supplies the audit/receipt actor and must already be Consumed. The whole batch is ONE physical
  // transaction: either every row commits or nothing changes. An absent ID is created (no
  // expected_version), an existing ID with different content is updated only when expected_version
  // matches, and identical Active content is a pure no-op (no row/receipt/audit/watermark write).
  // Revoked IDs are permanent tombstones and never restored or recreated. Fingerprints are
  // computed by the injected mature port outside every UoW.
  Outcome<std::vector<OfflineAssignmentResult>>
  apply_assignments(const OfflineAssignmentBatch& request,
                    IdentityAssignmentFingerprintPort& fingerprints);

private:
  IdentitySecurityUnitOfWorkFactory& transactions_;
  PeerCertificatePort& certificates_;
};

} // namespace kiarabot::core::target
