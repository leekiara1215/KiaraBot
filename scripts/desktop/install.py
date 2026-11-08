#!/usr/bin/env python3
"""Idempotent, recoverable desktop installation engine.

Steps (persisted in the launcher-compatible install state document):

``resources.verify`` → ``dirs.create`` → ``secrets.generate`` → ``tls.generate``
→ ``pg.cluster.init`` → ``db.initialize.{identity,runtime,scheduler,model}``
→ ``identity.bootstrap`` → ``config.publish``

Every step is written to disk *before* it runs (``running``) and after it
finishes, so a crash leaves a ``running`` step that the next invocation converts
to ``unknown`` and blocks on instead of blindly re-running. A second install on a
complete installation is a no-op. ``--retry-blocked`` is the explicit operator
re-open path: it re-executes each remaining step whose real resource state is
independently re-checked (initialized databases are skipped, existing secrets and
certificates are reused, a running owned cluster is not re-initialized).

The install never leaves services running: it stops the private PostgreSQL
cluster it started once configuration is published, so ``start`` is the only
place a long-lived process appears.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform

import config
import identity
import layout as layout_module
import pki
import postgres
import state as state_module

INSTALL_STEPS = state_module.STEP_IDS


class InstallError(Exception):
    def __init__(self, code, detail, blocked=False, log_tail=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.blocked = blocked
        self.log_tail = log_tail or []


def platform_summary():
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "release": platform.release(),
        "python": platform.python_version(),
        "supported": platform.system() == "Darwin" and platform.machine() == "arm64",
    }


class Installer:
    def __init__(self, layout):
        self.layout = layout
        self.pg = postgres.Postgres(layout)
        self.state = None
        self.install_id = None
        self.result = {}

    # -- driver --------------------------------------------------------------
    def run(self, retry_blocked=False):
        self.layout.require_resources()
        self.state = state_module.InstallState.load(self.layout.state_file)
        if self.state is None:
            self.layout.ensure()
            install_id = state_module.new_install_id()
            self.state = state_module.InstallState.fresh(
                install_id, release_version()
            )
            self.state.save(self.layout.state_file)
        else:
            if self.state.mark_interrupted_as_unknown():
                self.state.save(self.layout.state_file)
            if self.state.is_complete():
                return {
                    "result": "already_installed",
                    "state": self.state.summary(),
                    "endpoints": self._endpoints_document(),
                }
            if self.state.is_blocked():
                if not retry_blocked:
                    raise InstallError(
                        "install_blocked",
                        self.state.blocked_reason() or "installation is blocked",
                        blocked=True,
                    )
                self._reopen_blocked_state()
        self.install_id = self.state.install_id
        self.layout.ensure()
        try:
            for step_id in INSTALL_STEPS:
                step = self.state.step(step_id)
                if step["status"] == state_module.STATUS_SUCCEEDED:
                    continue
                self._run_step(step_id)
        finally:
            # Never leave the private cluster running after an install attempt
            # (successful or failed); the authoritative state stays on disk.
            self._stop_cluster_after_install()
        endpoints = self._endpoints_document()
        self.result["state"] = self.state.summary()
        self.result["endpoints"] = endpoints
        self.result["result"] = "installed"
        return self.result

    def _reopen_blocked_state(self):
        for step in self.state.steps:
            if step["status"] in (state_module.STATUS_FAILED, state_module.STATUS_UNKNOWN):
                step["status"] = state_module.STATUS_PENDING
                step["started_at_ms"] = None
                step["finished_at_ms"] = None
                step["detail"] = None
                step["error_code"] = None
        self.state.phase = self.state.derive_phase()
        self.state.updated_at_ms = state_module.now_ms()
        self.state.save(self.layout.state_file)

    def _run_step(self, step_id):
        self.state.begin_step(step_id)
        self.state.save(self.layout.state_file)
        handler = getattr(self, "_step_" + step_id.replace(".", "_").replace("-", "_"))
        try:
            detail = handler()
        except InstallError as error:
            self.state.finish_step(
                step_id, False, error_code=error.code, detail=error.detail[:400]
            )
            self.state.save(self.layout.state_file)
            raise
        except (layout_module.LayoutError, config.ConfigError, pki.PkiError,
                postgres.PostgresError, identity.BootstrapError) as error:
            self.state.finish_step(
                step_id, False, error_code=error.code, detail=error.detail[:400]
            )
            self.state.save(self.layout.state_file)
            raise InstallError(error.code, error.detail, blocked=True) from None
        except Exception as error:  # noqa: BLE001 - every failure becomes a stable step outcome
            self.state.finish_step(
                step_id, False, error_code="internal",
                detail=("unexpected failure: %s" % type(error).__name__)[:400],
            )
            self.state.save(self.layout.state_file)
            raise InstallError("internal", "install step %s failed internally" % step_id,
                               blocked=True) from None
        self.state.finish_step(step_id, True, detail=detail)
        self.state.save(self.layout.state_file)

    # -- steps ---------------------------------------------------------------
    def _step_resources_verify(self):
        problems = self.layout.resource_problems()
        if problems:
            raise InstallError(
                "resources_missing",
                "desktop release resources are incomplete: %s"
                % json.dumps(problems, sort_keys=True),
            )
        report = platform_summary()
        if not report["supported"]:
            raise InstallError(
                "platform_unsupported",
                "this desktop first layer targets macOS arm64; current platform is %s/%s"
                % (report["system"], report["machine"]),
            )
        pg = self.layout.pg_bin / "postgres"
        version = postgres.postgres_version_text(pg)
        if version != postgres.EXPECTED_VERSION:
            raise InstallError(
                "postgres_version", "PostgreSQL 16.4 is required (found %r)" % version
            )
        openssl = (
            os.environ.get("KIARABOT_DESKTOP_OPENSSL") or str(self.layout.openssl)
        )
        if not Path(openssl).is_file():
            raise InstallError("openssl_missing", "OpenSSL CLI is required for certificate generation")
        return "resources verified (%s/%s)" % (report["system"], report["machine"])

    def _step_dirs_create(self):
        self.layout.ensure()
        marker = self.layout.load_owner() or {}
        if marker.get("install_id") != self.install_id:
            marker = dict(marker)
            marker.update({"install_id": self.install_id,
                           "updated_at_ms": state_module.now_ms()})
            layout_module.write_private_json(self.layout.owner_marker, marker)
        endpoints = config.ensure_endpoints(self.layout)
        ports = endpoints["ports"]
        if not all(layout_module.port_is_free(port) for port in ports.values()):
            occupied = [
                name for name, port in ports.items()
                if not layout_module.port_is_free(port)
            ]
            raise InstallError(
                "port_unavailable",
                "recorded install ports are already bound: %s" % occupied,
            )
        return "owned data tree ready; %d loopback ports reserved" % len(ports)

    def _step_secrets_generate(self):
        report = config.ensure_secrets(self.layout)
        return "secrets ready (created %d files, reused %d)" % (
            len(report["created"]), len(report["kept"])
        )

    def _step_tls_generate(self):
        report = config.ensure_tls(self.layout)
        chain = pki.verify_chain(self.layout.openssl, self.layout.tls_dir)
        invalid = [name for name, ok in chain.items() if not ok]
        if invalid:
            raise InstallError(
                "tls_chain_invalid", "leaf certificates failed CA verification: %s" % invalid
            )
        for name in pki.SERVICE_IDENTITIES:
            info = pki.verify_leaf(
                self.layout.openssl, self.layout.tls_dir, name, pki.SAN_PREFIX + name
            )
            if not info["ok"]:
                raise InstallError(
                    "tls_leaf_invalid", "certificate %s is unusable: %s" % (name, info["problems"])
                )
        return "instance CA + %d leaves ready (%d created, %d reused, 30-day leaves)" % (
            len(pki.SERVICE_IDENTITIES), len(report["created"]), len(report["kept"])
        )

    def _step_pg_cluster_init(self):
        endpoints = self.layout.load_endpoints()
        if endpoints is None:
            raise InstallError("endpoints_missing", "endpoints.json is missing")
        self.pg.set_port(endpoints["ports"]["postgres"])
        if not self.pg.version_ok():
            raise InstallError("postgres_version", "PostgreSQL 16.4 is required")
        created = self.pg.init_cluster()
        started = self.pg.start()
        return "private PostgreSQL cluster ready (%s)" % (
            "created" if created.get("created") else "reused"
        ) + ("" if started.get("started") else " (already running)")

    def _database_step(self, service):
        endpoints = self.layout.load_endpoints()
        self.pg.set_port(endpoints["ports"]["postgres"])
        if not self.pg.running():
            self.pg.start()
        self.pg.ensure_roles_and_database(service)
        current = self.pg.database_state(service)
        if current == "initialized":
            return "kiarabot_%s already initialized; skipped" % service
        if current == "partial":
            raise InstallError(
                "db_initialize_conflict",
                "kiarabot_%s has a partial kiarabot schema; inspect the real state before "
                "retrying (no automatic reset)" % service,
            )
        if current == "absent":
            raise InstallError(
                "db_missing", "database kiarabot_%s was not created" % service
            )
        self.pg.initialize_database(service)
        if self.pg.database_state(service) != "initialized":
            raise InstallError(
                "db_initialize_verify",
                "kiarabot_%s did not report its schema marker after initialization" % service,
            )
        return "kiarabot_%s schema initialized" % service

    def _step_db_initialize_identity(self):
        return self._database_step("identity")

    def _step_db_initialize_runtime(self):
        return self._database_step("runtime")

    def _step_db_initialize_scheduler(self):
        return self._database_step("scheduler")

    def _step_db_initialize_model(self):
        return self._database_step("model")

    def _step_identity_bootstrap(self):
        endpoints = self.layout.load_endpoints()
        installation = config.ensure_installation(self.layout, self.install_id)
        # The bootstrap CLI reads the Identity service config file, so it is written
        # here (the atomic publish of every service config happens in the last step).
        configs = config.build_service_configs(self.layout, installation, endpoints)
        layout_module.write_private_json(
            self.layout.config_file("identity"), configs["identity"]
        )
        identity.publish_enrollment(self.layout, installation)
        self.result["grants"] = identity.grant_summary(installation)
        outcome = identity.ensure_bootstrap(self.layout)
        if outcome.get("skipped"):
            return "identity bootstrap already consumed; no replay"
        status = identity.bootstrap_status(self.layout)
        if status != "consumed":
            raise InstallError(
                "identity_bootstrap_verify",
                "identity bootstrap did not reach the consumed state (status %r)" % status,
            )
        return "offline identity bootstrap committed (administrator + 4 platform peers)"

    def _step_config_publish(self):
        endpoints = self.layout.load_endpoints()
        installation = config.load_installation(self.layout)
        if installation is None:
            raise InstallError("installation_missing", "installation identifiers are missing")
        published = config.publish_configs(self.layout, installation, endpoints)
        problems = config.config_problems(self.layout)
        if problems:
            raise InstallError(
                "config_verify", "published configuration is invalid: %s" % problems
            )
        return "published %d service configurations, gateway configuration and endpoints" % len(
            published["configs"]
        )

    # -- helpers -------------------------------------------------------------
    def _endpoints_document(self):
        endpoints = self.layout.load_endpoints()
        if endpoints is None:
            return None
        return {
            "ports": endpoints["ports"],
            "gateway_url": endpoints["gateway_url"],
            "control_url": endpoints["control_url"],
            "gateway_port": endpoints["ports"]["gateway"],
            "control_https_port": endpoints["ports"]["control_https"],
            "postgres_port": endpoints["ports"]["postgres"],
        }

    def _stop_cluster_after_install(self):
        if not self.pg.initialized():
            return
        try:
            if self.pg.running():
                self.result["cluster_stopped"] = self.pg.stop().get("stopped", False)
        except postgres.PostgresError as error:
            self.result["cluster_stop_warning"] = error.detail


def release_version():
    """Release version recorded in the install state document."""
    marker = layout_module.REPO_ROOT / "launcher" / "Cargo.toml"
    try:
        for line in marker.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("version") and "=" in stripped:
                return stripped.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "0.1.0-desktop"


def diagnose(layout):
    """Read-only inspection used by install --status style diagnostics and doctor."""
    report = {"data_dir": str(layout.data_dir), "resources": layout.resource_problems()}
    try:
        report["state"] = state_module.InstallState.load(layout.state_file).summary()
    except state_module.StateError as error:
        report["state"] = {"error": error.code, "detail": error.detail}
    try:
        report["endpoints"] = layout.load_endpoints()
    except layout_module.LayoutError as error:
        report["endpoints"] = {"error": error.code, "detail": error.detail}
    pg = postgres.Postgres(layout)
    try:
        endpoints = layout.load_endpoints()
        if endpoints:
            pg.set_port(endpoints["ports"]["postgres"])
        report["postgres"] = pg.summary()
    except (layout_module.LayoutError, postgres.PostgresError) as error:
        report["postgres"] = {"error": getattr(error, "code", "unavailable")}
    configs = {}
    for service in layout_module.SERVICES:
        path = layout.config_file(service)
        configs[service] = {"path": str(path), "present": path.is_file()}
    report["configs"] = configs
    secrets = {
        "admin_password": layout.admin_password.is_file(),
        "pg_admin_password": layout.pg_admin_password.is_file(),
        "enrollment": layout.enrollment_file.is_file(),
        "tls_ca": (layout.tls_dir / "ca.pem").is_file(),
    }
    report["secrets"] = secrets
    return report
