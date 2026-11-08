#!/usr/bin/env python3
"""Offline identity bootstrap for the owned desktop installation.

The install calls the official ``kiarabot-identity-bootstrap`` CLI once against the
private database with a sealed enrollment document. The enrollment is consumed
exactly once; a consumed bootstrap is recognised through ``--status`` and never
replayed (the CLI itself refuses a second commit).

Enrolled material mirrors the reference p14 native fixture plus the catalog-scope
management grants the desktop Control/panel onboarding paths need. Every grant is
an *exact* permission/scope pair (identity policy has no catalog ancestor
semantics); there is no role-wildcard, anonymous or all-powerful backdoor:

* administrator: explicit catalog-scope read/manage grants for
  accounts/installations/instances/adapters/hosts, the Control catalog reads
  (principals, log, audit, health, assignment read) and self principal reads;
* Control platform peer: ``identity.delegation.issue`` on its own principal (the
  only way it can issue owner delegations) plus the same catalog-scope grants so
  owner applications can authorize the direct Control caller independently;
* Runtime/Scheduler/Model peers: ``identity.authorization.check`` on their own
  principal; Runtime additionally ``identity.delegation.issue`` (it exchanges
  sealed instance delegations);
* Host peer: ``host.read`` on its enrolled Host resource (enrolled for the future
  Host/Bridge path; the Host process is not started at L1).

No secret value is ever written to a log or report; the enrollment document holds
public identifiers and PEM certificates only (mode 0600 anyway).
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import uuid

import config
import layout as layout_module
import pki

CONTROL_SAN = pki.SAN_PREFIX + "control"

ACCOUNT_CATALOG_PERMISSIONS = (
    "account.read",
    "account.manage",
    "account.policy.read",
    "account.policy.manage",
)
INSTALLATION_CATALOG_PERMISSIONS = ("plugin.read", "plugin.manage")
INSTANCE_CATALOG_PERMISSIONS = ("plugin.read",)
ADAPTER_CATALOG_PERMISSIONS = ("adapter.read",)
HOST_CATALOG_PERMISSIONS = ("host.read",)
CONTROL_CATALOG_PERMISSIONS = (
    "identity.principal.read",
    "identity.assignment.read",
    "log.read",
    "audit.read",
    "health.read",
)

#: (catalog family, permission tuple) pairs granted to both the administrator and
#: the Control platform peer. Each family becomes one exact assignment because an
#: assignment may only carry one permission set per scope resource group.
CATALOG_GRANTS = (
    ("accounts", ACCOUNT_CATALOG_PERMISSIONS),
    ("installations", INSTALLATION_CATALOG_PERMISSIONS),
    ("instances", INSTANCE_CATALOG_PERMISSIONS),
    ("adapters", ADAPTER_CATALOG_PERMISSIONS),
    ("hosts", HOST_CATALOG_PERMISSIONS),
)

CONTROL_CATALOG_SCOPE = {"kind": "RESOURCE_CATALOG", "id": "control"}


class BootstrapError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _assignment(permissions, scope):
    return {"assignment_id": str(uuid.uuid4()), "permissions": list(permissions),
            "scope": list(scope)}


def _role_assignment(role, scope):
    return {"assignment_id": str(uuid.uuid4()), "role": role, "scope": list(scope)}


def _catalog_ref(installation, family):
    return {"kind": "RESOURCE_CATALOG", "id": installation["resource_catalogs"][family]}


def administrator_assignments(installation):
    administrator = installation["administrator_id"]
    # The offline bootstrap requires an explicit *scoped* Admin role for the
    # administrator (identity_admin_application.cpp: "Administrator enrollment must
    # actually include an explicit scoped Admin role"). The role is scoped to the
    # administrator's own Principal resource only: it is not an all-resources grant,
    # and roles never apply to workload subjects. Every other capability below is an
    # exact permission/scope pair.
    assignments = [
        _role_assignment("admin", [{"kind": "RESOURCE_PRINCIPAL", "id": administrator}]),
        _assignment(
            ("identity.principal.read", "identity.assignment.read"),
            [{"kind": "RESOURCE_PRINCIPAL", "id": administrator}],
        ),
        _assignment(CONTROL_CATALOG_PERMISSIONS, [CONTROL_CATALOG_SCOPE]),
    ]
    for family, permissions in CATALOG_GRANTS:
        assignments.append(_assignment(permissions, [_catalog_ref(installation, family)]))
    return assignments


def control_assignments(installation):
    control = installation["control_id"]
    assignments = [
        _assignment(("identity.delegation.issue",),
                    [{"kind": "RESOURCE_PRINCIPAL", "id": control}]),
        _assignment(
            ("log.read", "audit.read", "health.read", "identity.principal.read"),
            [CONTROL_CATALOG_SCOPE],
        ),
    ]
    for family, permissions in CATALOG_GRANTS:
        assignments.append(_assignment(permissions, [_catalog_ref(installation, family)]))
    return assignments


def _platform_peer(layout, installation, service, permissions, host_id=None):
    identity = installation["platform_peers"][service]
    peer = {
        "service": service,
        "principal_id": identity["principal_id"],
        "credential_id": identity["credential_id"],
        "certificate_chain_file": str(layout.tls("%s.pem" % service)),
        "san": pki.SAN_PREFIX + service,
        "assignments": [
            _assignment(
                permissions,
                [{"kind": "RESOURCE_PRINCIPAL", "id": identity["principal_id"]}],
            )
        ],
    }
    if service == "host":
        peer["host_id"] = host_id
        peer["assignments"] = [
            _assignment(permissions, [{"kind": "RESOURCE_HOST", "id": host_id}])
        ]
    return peer


def build_enrollment(layout, installation):
    return {
        "schema_version": 1,
        "administrator_id": installation["administrator_id"],
        "password_credential_id": installation["password_credential_id"],
        "username": "administrator",
        "control_id": installation["control_id"],
        "control_credential_id": installation["control_credential_id"],
        "control_certificate_chain_file": str(layout.tls("control.pem")),
        "control_san": CONTROL_SAN,
        "administrator_assignments": administrator_assignments(installation),
        "control_assignments": control_assignments(installation),
        "platform_peers": [
            _platform_peer(
                layout, installation, "runtime",
                ("identity.authorization.check", "identity.delegation.issue"),
            ),
            _platform_peer(layout, installation, "scheduler", ("identity.authorization.check",)),
            _platform_peer(layout, installation, "model", ("identity.authorization.check",)),
            _platform_peer(
                layout, installation, "host", ("host.read",),
                host_id=installation["platform_peers"]["host"]["host_id"],
            ),
        ],
    }


def publish_enrollment(layout, installation):
    enrollment = build_enrollment(layout, installation)
    layout_module.write_private_json(layout.enrollment_file, enrollment)
    return enrollment


def grant_summary(installation):
    """Human/machine readable grant inventory for reports (no secrets)."""
    return {
        "administrator": administrator_assignments(installation),
        "control": control_assignments(installation),
        "platform_peers": {
            "runtime": ["identity.authorization.check", "identity.delegation.issue"],
            "scheduler": ["identity.authorization.check"],
            "model": ["identity.authorization.check"],
            "host": ["host.read"],
        },
        "catalogs": {
            family: list(permissions) for family, permissions in CATALOG_GRANTS
        },
    }


def _clean_environment():
    return {key: value for key, value in __import__("os").environ.items()
            if not key.startswith("PG")}


def _run_bootstrap(layout, arguments, timeout=60):
    binary = layout.bootstrap_binary()
    try:
        reply = subprocess.run(
            [str(binary)] + arguments,
            env=_clean_environment(),
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(layout.data_dir),
        )
    except OSError as error:
        raise BootstrapError(
            "bootstrap_unavailable", "cannot execute %s: %s" % (binary, error)
        ) from None
    except subprocess.TimeoutExpired:
        raise BootstrapError("bootstrap_timeout", "identity bootstrap timed out")
    return reply


def bootstrap_status(layout):
    """Return ``required``/``consumed``/``unknown`` from the official CLI."""
    config_path = layout.config_file("identity")
    if not config_path.is_file():
        return "unknown"
    reply = _run_bootstrap(layout, ["--config", str(config_path), "--status"], timeout=30)
    if reply.returncode != 0:
        return "unknown"
    for token in (reply.stdout or "").split():
        if token.startswith("state="):
            return token.split("=", 1)[1]
    return "unknown"


def run_bootstrap(layout):
    config_path = layout.config_file("identity")
    if not config_path.is_file():
        raise BootstrapError("identity_config_missing", "identity configuration is missing")
    reply = _run_bootstrap(
        layout,
        [
            "--config", str(config_path),
            "--enrollment", str(layout.enrollment_file),
            "--password-file", str(layout.admin_password),
        ],
    )
    if reply.returncode != 0:
        codes = [token for token in (reply.stderr or "").split() if token.startswith("error_code=")]
        raise BootstrapError(
            "identity_bootstrap_failed",
            "identity bootstrap failed (exit %s, %s); diagnostics are not echoed"
            % (reply.returncode, codes[0] if codes else "no error code"),
        )
    if "outcome=committed state=consumed" not in (reply.stdout or ""):
        raise BootstrapError(
            "identity_bootstrap_unexpected",
            "identity bootstrap did not report a committed/consumed outcome",
        )
    return {"committed": True}


def ensure_bootstrap(layout):
    """Run the bootstrap only when the CLI reports it is still required."""
    status = bootstrap_status(layout)
    if status == "consumed":
        return {"skipped": True, "status": status}
    if status != "required":
        raise BootstrapError(
            "identity_bootstrap_status_unknown",
            "identity bootstrap status is unknown; refusing to replay enrollment",
        )
    return {"skipped": False, "status": status, "result": run_bootstrap(layout)}
