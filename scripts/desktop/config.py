#!/usr/bin/env python3
"""Generated secrets, identity identifiers and service configuration documents.

Everything written here is derived from the fixed install plan and the resolved
loopback ports; the JSON shapes are the strict schema v1 consumed by
``core/src/runtime/platform/service_config.cpp`` (exact key sets, no unknown
fields). Field meanings follow the reference p14 native fixture:

* ``tls`` points at the instance CA and one leaf per service;
* ``database`` carries the runtime role password *file*, never the password;
* ``identity_security``/``model_security`` only reference owner-only key files;
* the runtime ``resource_catalogs`` map fixes the five catalog UUIDs used by the
  product onboarding paths (accounts/installations/instances/adapters/hosts);
* Control additionally records the exact browser origin of the local gateway
  (``https://localhost:<gateway>``) and keeps
  ``websocket_allow_missing_origin=false`` so a missing Origin never authorizes a
  WebSocket upgrade.

Secrets are generated once with ``secrets.token_hex(32)`` (256-bit), stored in
``0600`` files below ``<data>/secrets`` and never echoed in output or reports.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import time
import uuid

import layout as layout_module
import pki

SCHEMA_VERSION = 1
CATALOG_FAMILIES = ("accounts", "installations", "instances", "adapters", "hosts")

#: Stable deployment identifiers for the identity material files. The values are
#: not secrets; the files themselves are owner-only.
SYMMETRIC_KEYS = (
    ("token", "identity-token-v1"),
    ("request", "identity-request-v1"),
    ("receipt", "identity-receipt-v1"),
)

VERIFICATION_VERSION = 1
KEY_VERSION = 1
DELEGATION_LIFETIME_SECONDS = 365 * 24 * 60 * 60
CLOCK_MAXIMUM_SKEW_MS = 2000


class ConfigError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _hex_secret():
    return secrets.token_hex(32)


def _write_secret(path, value, mode=0o600):
    layout_module.write_private_file(path, value + "\n", mode=mode)


def _existing_secret(path):
    try:
        raw = layout_module.read_private_file(path, required=False)
    except layout_module.LayoutError:
        return None
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _ensure_hex_secret(path):
    existing = _existing_secret(path)
    if existing is not None and len(existing) >= 32:
        return False
    _write_secret(path, _hex_secret())
    return True


def password_file(layout, name):
    return layout.secret(name)


def ensure_secrets(layout):
    """Create the password/key material; existing valid files are preserved.

    Returns a non-secret summary (created/skipped names only).
    """
    created, kept = [], []
    for directory in (layout.secrets_dir, layout.secrets_dir / "identity",
                      layout.secrets_dir / "model", layout.secrets_dir / "pg"):
        layout_module.ensure_private_directory(directory)
    material = [(layout.pg_admin_password,)]
    # The first-run UI may supply a human administrator password. Preserve it;
    # secret-key length rules do not apply to passwords.
    if not _existing_secret(layout.admin_password):
        _write_secret(layout.admin_password, _hex_secret())
        created.append(layout.admin_password.name)
    else:
        kept.append(layout.admin_password.name)
    for service in layout_module.SERVICES:
        material.append((layout.secret("pg/%s_migration" % service),))
        material.append((layout.secret("pg/%s_runtime" % service),))
    for path in material:
        if _ensure_hex_secret(path[0]):
            created.append(path[0].name)
        else:
            kept.append(path[0].name)

    identity_keys = []
    for name, key_id in SYMMETRIC_KEYS:
        path = layout.secret("identity/%s.hex" % name)
        identity_keys.append({"file": path, "id": key_id})
        if _ensure_hex_secret(path):
            created.append(path.name)
        else:
            kept.append(path.name)

    delegation_private = layout.secret("identity/delegation.key")
    delegation_public = layout.secret("identity/delegation.pem")
    if not (delegation_private.is_file() and delegation_public.is_file()):
        _generate_ed25519(layout.openssl, delegation_private, delegation_public)
        created.extend([delegation_private.name, delegation_public.name])
    else:
        kept.extend([delegation_private.name, delegation_public.name])

    model_root = layout.secret("model/root.key")
    if _ensure_hex_secret(model_root):
        created.append(model_root.name)
    else:
        kept.append(model_root.name)
    os.chmod(str(layout.secrets_dir / "identity"), 0o700)
    os.chmod(str(layout.secrets_dir / "model"), 0o700)
    os.chmod(str(layout.secrets_dir / "pg"), 0o700)
    return {"created": sorted(set(created)), "kept": sorted(set(kept))}


def _generate_ed25519(openssl, private_path, public_path):
    private_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(str(private_path.parent), 0o700)
    for arguments in (
        ["genpkey", "-algorithm", "ED25519", "-out", str(private_path)],
        ["pkey", "-in", str(private_path), "-pubout", "-out", str(public_path)],
    ):
        reply = subprocess.run(
            [str(openssl)] + arguments, capture_output=True, text=True, timeout=30
        )
        if reply.returncode != 0:
            raise ConfigError("key_generation_failed", "ED25519 delegation key generation failed")
    os.chmod(str(private_path), 0o600)
    os.chmod(str(public_path), 0o600)


def ensure_tls(layout):
    """Create/verify the instance CA and one leaf per service identity."""
    pki.generate_ca(layout.openssl, layout.tls_dir)
    pki.generate_pg_server_certificate(layout.openssl, layout.tls_dir)
    created, kept = [], []
    for name in pki.SERVICE_IDENTITIES:
        san = pki.SAN_PREFIX + name
        if pki.is_leaf_valid(layout.openssl, layout.tls_dir, name, san, minimum_days=2):
            kept.append(name)
            continue
        pki.generate_leaf(layout.openssl, layout.tls_dir, name, san)
        created.append(name)
    return {"created": created, "kept": kept}


CREDENTIALS_DIRECTORY_NAME = "credentials"
BOOTSTRAP_RECIPIENTS_NAME = "bootstrap-recipients.json"


def credentials_directory(layout):
    """Owner-only fixed directory for controlled credential delivery."""
    directory = layout.secrets_dir / CREDENTIALS_DIRECTORY_NAME
    layout_module.ensure_private_directory(directory)
    return directory


def bootstrap_recipients_path(layout):
    return layout.config_dir / BOOTSTRAP_RECIPIENTS_NAME


def _default_bootstrap_recipients(layout):
    # Kind-level INSTANCE recipient: the delivered bootstrap file name is derived
    # from the exact instance UUID by Control, so this default needs no account or
    # instance identifier known at install time. It keeps the controlled delivery
    # surface enabled with a non-empty registry (Control refuses an empty one).
    directory = credentials_directory(layout)
    return {
        "schema": 1,
        "recipients": [
            {
                "recipient_id": "instance-bootstrap",
                "resource_kind": "instance",
                "directory": str(directory),
                "owner": "%d:%d" % (os.getuid(), os.getgid()),
            }
        ],
    }


def validate_bootstrap_registry(layout, path):
    """Validate the parts Control re-checks at startup so publish fails early."""
    document = layout_module.read_private_json(Path(path), required=True)
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ConfigError("registry_invalid", "bootstrap recipient registry schema must be 1")
    recipients = document.get("recipients")
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= 127:
        raise ConfigError(
            "registry_invalid", "bootstrap recipient registry needs 1..127 recipients"
        )
    for item in recipients:
        if not isinstance(item, dict):
            raise ConfigError("registry_invalid", "bootstrap recipient entry must be an object")
        for key in ("recipient_id", "resource_kind", "directory", "owner"):
            if not isinstance(item.get(key), str) or not item[key]:
                raise ConfigError(
                    "registry_invalid", "bootstrap recipient is missing %s" % key
                )
        if item["resource_kind"] not in ("account", "instance"):
            raise ConfigError("registry_invalid", "bootstrap recipient resource_kind is invalid")
        directory = Path(item["directory"])
        if not directory.is_absolute():
            raise ConfigError("registry_invalid", "recipient directory must be absolute")
        info = directory.lstat() if directory.exists() else None
        if info is None or not info.st_mode & 0o040000 or info.st_uid != os.getuid():
            raise ConfigError(
                "registry_invalid", "recipient directory must exist and be owned by the user"
            )
        if (info.st_mode & 0o077) != 0:
            raise ConfigError("registry_invalid", "recipient directory must be owner-only")
    return document


def ensure_bootstrap_recipients(layout):
    """Create the default registry once, then keep operator-edited content."""
    path = bootstrap_recipients_path(layout)
    if not path.exists():
        layout_module.write_private_json(path, _default_bootstrap_recipients(layout))
    validate_bootstrap_registry(layout, path)
    return path


def load_installation(layout):
    return layout_module.read_private_json(layout.installation_file, required=False)


def ensure_installation(layout, install_id):
    """Create or reuse the public identity identifiers and catalog UUIDs."""
    document = load_installation(layout)
    if document is not None:
        if document.get("schema_version") != SCHEMA_VERSION:
            raise ConfigError("installation_unsupported", "installation document schema mismatch")
        if document.get("install_id") != install_id:
            raise ConfigError(
                "installation_mismatch",
                "existing installation identifiers belong to install %s, not %s"
                % (document.get("install_id"), install_id),
            )
        return document
    family_catalog = {family: str(uuid.uuid4()) for family in CATALOG_FAMILIES}
    document = {
        "schema_version": SCHEMA_VERSION,
        "install_id": install_id,
        "created_at_ms": int(time.time() * 1000),
        "administrator_id": str(uuid.uuid4()),
        "password_credential_id": str(uuid.uuid4()),
        "control_id": str(uuid.uuid4()),
        "control_credential_id": str(uuid.uuid4()),
        "platform_peers": {
            "runtime": {"principal_id": str(uuid.uuid4()), "credential_id": str(uuid.uuid4())},
            "scheduler": {"principal_id": str(uuid.uuid4()), "credential_id": str(uuid.uuid4())},
            "model": {"principal_id": str(uuid.uuid4()), "credential_id": str(uuid.uuid4())},
            "host": {
                "principal_id": str(uuid.uuid4()),
                "credential_id": str(uuid.uuid4()),
                "host_id": str(uuid.uuid4()),
            },
        },
        "resource_catalogs": family_catalog,
        "verification_catalog_id": str(uuid.uuid4()),
        "issuer": "kiarabot-desktop-instance",
    }
    layout_module.write_private_json(layout.installation_file, document)
    return document


def ensure_endpoints(layout, reserved_ports=None):
    """Resolve, verify and persist the loopback port map."""
    existing = layout.load_endpoints()
    if existing is not None and reserved_ports is None:
        return existing
    ports = layout_module.allocate_ports(reserved=reserved_ports)
    document = {
        "schema_version": SCHEMA_VERSION,
        "ports": ports,
        "gateway_url": "https://localhost:%d" % ports["gateway"],
        "control_url": "https://localhost:%d" % ports["control_https"],
        "listen_host": layout_module.LOOPBACK,
    }
    layout_module.write_private_json(layout.endpoints_file, document)
    return {
        "schema_version": SCHEMA_VERSION,
        "ports": ports,
        "gateway_url": document["gateway_url"],
        "control_url": document["control_url"],
    }


def _database_material(layout, service, ports):
    return {
        "host": "localhost",
        "port": ports["postgres"],
        "name": "kiarabot_%s" % service,
        "migration_role": "kiarabot_%s_migration" % service,
        "runtime_role": "kiarabot_%s_runtime" % service,
        "password_file": str(layout.secret("pg/%s_runtime" % service)),
        "ca_file": str(layout.pg_server_cert),
    }


def _tls_material(layout, identity_name):
    return {
        "certificate_file": str(layout.tls("%s.pem" % identity_name)),
        "private_key_file": str(layout.tls("%s.key" % identity_name)),
        "ca_file": str(layout.tls("ca.pem")),
    }


def certificate_sha256(openssl, certificate_path):
    """SHA-256 of the DER leaf, the form Runtime/Control allowlists expect."""
    reply = subprocess.run(
        [str(openssl), "x509", "-in", str(certificate_path), "-outform", "der"],
        capture_output=True, timeout=20,
    )
    if reply.returncode != 0:
        raise ConfigError("certificate_unreadable", "cannot encode %s" % certificate_path)
    return hashlib.sha256(reply.stdout).hexdigest()


def _identity_security(layout, installation):
    return {
        "token_key": {"id": "identity-token-v1", "file": str(layout.secret("identity/token.hex"))},
        "request_key": {
            "id": "identity-request-v1",
            "file": str(layout.secret("identity/request.hex")),
        },
        "receipt_key": {
            "id": "identity-receipt-v1",
            "file": str(layout.secret("identity/receipt.hex")),
        },
        "delegation_key": {
            "id": "identity-delegation-v1",
            "public_key_file": str(layout.secret("identity/delegation.pem")),
            "private_key_file": str(layout.secret("identity/delegation.key")),
        },
        "issuer": installation["issuer"],
        "clock": {"trusted": True, "maximum_known_skew_ms": CLOCK_MAXIMUM_SKEW_MS},
        "verification": {
            "catalog_id": installation["verification_catalog_id"],
            "version": VERIFICATION_VERSION,
            "key_version": KEY_VERSION,
            "valid_until_epoch_seconds": int(time.time()) + DELEGATION_LIFETIME_SECONDS,
        },
    }


def _model_security(layout):
    return {
        "root_key_file": {"id": "model-root-v1", "file": str(layout.secret("model/root.key"))},
        "key_version": KEY_VERSION,
    }


def build_service_configs(layout, installation, endpoints):
    ports = endpoints["ports"]

    def loopback(name):
        return layout_module.LOOPBACK + ":" + str(ports[name])

    identity = {
        "schema_version": SCHEMA_VERSION,
        "service": "identity",
        "probe_listen": loopback("identity_probe"),
        "grpc_listen": loopback("identity_grpc"),
        "tls": _tls_material(layout, "identity"),
        "database": _database_material(layout, "identity", ports),
        "identity_security": _identity_security(layout, installation),
    }
    runtime = {
        "schema_version": SCHEMA_VERSION,
        "service": "runtime",
        "probe_listen": loopback("runtime_probe"),
        "grpc_listen": loopback("runtime_grpc"),
        "tls": _tls_material(layout, "runtime"),
        "database": _database_material(layout, "runtime", ports),
        "identity_endpoint": loopback("identity_grpc"),
        "model_endpoint": loopback("model_grpc"),
        "scheduler_endpoint": loopback("scheduler_grpc"),
        "instance_delegation_sealed_file": str(layout.data_dir / "delegations" / "instance-delegation-{instance_id}.json"),
        "model_instance_delegation_sealed_file": str(layout.data_dir / "delegations" / "instance-delegation-{instance_id}-model.json"),
        "bridge_listen": loopback("runtime_bridge"),
        "resource_catalogs": dict(installation["resource_catalogs"]),
        "hosts": [
            {
                "host_id": installation["platform_peers"]["host"]["host_id"],
                "certificate_sha256": certificate_sha256(
                    layout.openssl, layout.tls("host.pem")
                ),
            }
        ],
        "control_runtime_peers": [
            {
                "certificate_sha256": certificate_sha256(
                    layout.openssl, layout.tls("control.pem")
                )
            }
        ],
    }
    scheduler = {
        "schema_version": SCHEMA_VERSION,
        "service": "scheduler",
        "probe_listen": loopback("scheduler_probe"),
        "grpc_listen": loopback("scheduler_grpc"),
        "tls": _tls_material(layout, "scheduler"),
        "database": _database_material(layout, "scheduler", ports),
        "identity_endpoint": loopback("identity_grpc"),
        "runtime_endpoint": loopback("runtime_grpc"),
    }
    model = {
        "schema_version": SCHEMA_VERSION,
        "service": "model",
        "probe_listen": loopback("model_probe"),
        "grpc_listen": loopback("model_grpc"),
        "tls": _tls_material(layout, "model"),
        "database": _database_material(layout, "model", ports),
        "identity_endpoint": loopback("identity_grpc"),
        "model_security": _model_security(layout),
    }
    gateway_origin = "https://localhost:%d" % ports["gateway"]
    control = {
        "schema_version": SCHEMA_VERSION,
        "service": "control",
        "probe_listen": loopback("control_probe"),
        "tls": _tls_material(layout, "control"),
        "control_api": {
            "listen": loopback("control_https"),
            "identity_endpoint": loopback("identity_grpc"),
            "runtime_endpoint": loopback("runtime_grpc"),
            "scheduler_endpoint": loopback("scheduler_grpc"),
            "model_endpoint": loopback("model_grpc"),
            "websocket_origins": [gateway_origin],
            "websocket_allow_missing_origin": False,
        },
    }
    return {
        "identity": identity,
        "runtime": runtime,
        "scheduler": scheduler,
        "model": model,
        "control": control,
    }


CONTROL_API_OVERLAY_KEYS = (
    "secret_delivery_recipients",
    "host_endpoint",
    "host_endpoints",
)


def load_deployment_overlay(layout):
    """Optional non-secret deployment overlay for keys that need external values.

    Only the Control owner-endpoint/delivery keys are accepted: the fixed
    recipient registry path and Host owner endpoints cannot be invented at
    install time, and Control materializes them at startup. Unknown keys are
    rejected so a typo never silently changes routing.
    """
    path = layout.config_dir / "deployment-overlay.json"
    document = layout_module.read_private_json(path, required=False)
    if document is None:
        return {}
    if not isinstance(document, dict) or set(document) - {"control_api"}:
        raise ConfigError(
            "overlay_invalid", "deployment overlay only supports a control_api object"
        )
    control = document.get("control_api", {})
    if not isinstance(control, dict):
        raise ConfigError("overlay_invalid", "deployment overlay control_api must be an object")
    unknown = set(control) - set(CONTROL_API_OVERLAY_KEYS)
    if unknown:
        raise ConfigError(
            "overlay_invalid", "unsupported deployment overlay keys: %s" % sorted(unknown)
        )
    if "secret_delivery_recipients" in control:
        value = control["secret_delivery_recipients"]
        if not isinstance(value, str) or not value.startswith("/"):
            raise ConfigError(
                "overlay_invalid", "secret_delivery_recipients must be an absolute path"
            )
    for key in ("host_endpoint",):
        if key in control and not isinstance(control[key], str):
            raise ConfigError("overlay_invalid", "%s must be a string" % key)
    if "host_endpoints" in control:
        value = control["host_endpoints"]
        if not isinstance(value, dict) or not value or not all(
            isinstance(name, str) and isinstance(endpoint, str)
            for name, endpoint in value.items()
        ):
            raise ConfigError("overlay_invalid", "host_endpoints must map host ids to endpoints")
    return control


def publish_configs(layout, installation, endpoints, overlay=None):
    """Write every service config and the gateway-facing endpoints document."""
    configs = build_service_configs(layout, installation, endpoints)
    if overlay is None:
        overlay = load_deployment_overlay(layout)
    registry = ensure_bootstrap_recipients(layout)
    configs["control"]["control_api"]["secret_delivery_recipients"] = str(registry)
    if overlay:
        configs["control"]["control_api"].update(overlay)
    written = []
    layout_module.write_private_json(layout.endpoints_file, {
        "schema_version": endpoints.get("schema_version", SCHEMA_VERSION),
        "ports": endpoints["ports"],
        "gateway_url": endpoints["gateway_url"],
        "control_url": endpoints["control_url"],
        "listen_host": layout_module.LOOPBACK,
    })
    written.append(str(layout.endpoints_file))
    for service, document in configs.items():
        path = layout.config_file(service)
        layout_module.write_private_json(path, document)
        written.append(str(path))
    gateway = {
        "schema_version": SCHEMA_VERSION,
        "listen": "127.0.0.1:%d" % endpoints["ports"]["gateway"],
        "origin": endpoints["gateway_url"],
        "control_listen": "127.0.0.1:%d" % endpoints["ports"]["control_https"],
        "control_server_name": "localhost",
        "panel_dist": str(layout.panel_dist),
        "certificate_file": str(layout.tls("gateway.pem")),
        "private_key_file": str(layout.tls("gateway.key")),
        "ca_file": str(layout.tls("ca.pem")),
    }
    gateway_path = layout.config_dir / "gateway.json"
    layout_module.write_private_json(gateway_path, gateway)
    written.append(str(gateway_path))
    return {"configs": configs, "written": written, "gateway": gateway}


def config_problems(layout):
    """Read-only verification used by install resume and start preflight."""
    problems = []
    for name in ("identity", "runtime", "scheduler", "model", "control"):
        path = layout.config_file(name)
        try:
            document = layout_module.read_private_json(path, required=False)
        except layout_module.LayoutError as error:
            problems.append({"config": name, "detail": error.detail})
            continue
        if document is None:
            problems.append({"config": name, "detail": "missing"})
            continue
        if document.get("service") != name:
            problems.append({"config": name, "detail": "service field mismatch"})
        if document.get("schema_version") != SCHEMA_VERSION:
            problems.append({"config": name, "detail": "schema mismatch"})
        info = os.lstat(str(path))
        if info.st_mode & 0o077:
            problems.append({"config": name, "detail": "configuration is group/other accessible"})
    if layout.load_endpoints() is None:
        problems.append({"config": "endpoints", "detail": "missing"})
    return problems


def endpoint_url(endpoints, name):
    ports = endpoints["ports"]
    return "https://localhost:%d" % ports[name]


def load_gateway_config(layout):
    document = layout_module.read_private_json(layout.config_dir / "gateway.json", required=False)
    if document is None:
        raise ConfigError("gateway_config_missing", "gateway configuration is missing; run install")
    return document
