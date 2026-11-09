#!/usr/bin/env python3
"""KiaraBot desktop CLI: install, start, stop, status, doctor, gateway, smoke.

Exit codes follow the frozen launcher (W1) semantics:

* ``0`` success;
* ``1`` runtime failure (failed check, I/O error, backend command failure);
* ``2`` invalid command line;
* ``3`` operator attention required (blocked/unknown install state, unsupported
  platform); do not blindly retry.

Every path comes from one owned data directory (``<repo>/data/desktop`` or
``--data-dir``); nothing is written to user/system directories. Passwords, tokens
and private keys are never printed.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import gateway as gateway_module  # noqa: E402
import identity  # noqa: E402
import install as install_module  # noqa: E402
import layout as layout_module  # noqa: E402
import pki  # noqa: E402
import postgres  # noqa: E402
import services  # noqa: E402
import state as state_module  # noqa: E402
import supervisor as supervisor_module  # noqa: E402

EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_NEEDS_ATTENTION = 3

SECURITY_BIN = "/usr/bin/security"
CA_COMMON_NAME = "KiaraBot Desktop Instance CA"
INTERACTIVE_AUTHORIZATION_REQUIRED = "interactive_authorization_required"
DEFAULT_TRUST_TIMEOUT_SECONDS = 6.0

USAGE = """usage: kiarabot.py <command> [options]

commands:
  install         create/repair the owned native installation (idempotent)
  start           start PostgreSQL and the five services plus the local gateway
  stop            stop the local gateway, the services and PostgreSQL (reverse order)
  status          report installation and process state
  doctor          inspect platform/resources/ports/permissions/engine resources
  gateway         run the same-origin HTTPS gateway in the foreground
  smoke           install -> start -> login -> panel/health/WS -> stop, with results
  publish-configs re-publish service configurations from the current overlay
  trust-ca        macOS: import this instance CA into the login keychain (bounded, JSON status)
  untrust-ca      macOS: remove this instance CA trust (dry-run unless --yes)

PoC-only note: the local gateway exposes POST/GET /__l0_selftest (loopback-only) so
the L0 Tauri self-check can persist a redacted verdict. It is not a product surface.

global options:
  --data-dir <PATH>   absolute desktop data directory (default <repo>/data/desktop)
  --json              emit stable machine-readable JSON

install options:
  --retry-blocked     explicit operator re-open of a blocked install (real state is re-checked)
"""


class CliError(Exception):
    def __init__(self, code, detail, exit_code=EXIT_FAILURE, blocked=False):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.exit_code = exit_code
        self.blocked = blocked


def _split_global(argv):
    data_dir = None
    json_flag = False
    rest = []
    index = 0
    while index < len(argv):
        argument = argv[index]
        if argument == "--json":
            json_flag = True
            index += 1
        elif argument == "--data-dir":
            if index + 1 >= len(argv):
                raise CliError("usage_invalid", "--data-dir requires a value", EXIT_USAGE)
            data_dir = argv[index + 1]
            index += 2
        elif argument.startswith("--data-dir="):
            data_dir = argument.split("=", 1)[1]
            index += 1
        else:
            rest.append(argument)
            index += 1
    return data_dir, json_flag, rest


def _emit(document, human, json_flag):
    if json_flag:
        print(json.dumps(document, indent=2, sort_keys=True))
        return
    for line in human:
        print(line)


def _resolve_layout(data_dir):
    return layout_module.Layout(data_dir=data_dir)


def _password(layout):
    return layout_module.read_private_file(layout.admin_password).strip()


def _tls_context(layout):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(layout.tls_dir / "ca.pem"))
    context.check_hostname = True
    return context


# ---------------------------------------------------------------------------
# macOS instance CA trust import/cleanup (L0-03)
# ---------------------------------------------------------------------------
def _certificate_common_name(openssl, certificate):
    reply = subprocess.run(
        [str(openssl), "x509", "-noout", "-subject", "-in", str(certificate)],
        capture_output=True, text=True, timeout=20,
    )
    if reply.returncode != 0:
        return None
    subject = reply.stdout.strip()
    marker = "CN = "
    if marker in subject:
        return subject.split(marker, 1)[1].strip()
    marker = "CN="
    if marker in subject:
        return subject.split(marker, 1)[1].strip()
    return None


def _certificate_sha256(openssl, certificate):
    reply = subprocess.run(
        [str(openssl), "x509", "-in", str(certificate), "-outform", "der"],
        capture_output=True, timeout=20,
    )
    if reply.returncode != 0:
        return None
    import hashlib

    return hashlib.sha256(reply.stdout).hexdigest()


def trust_ca_material(layout):
    """Validate the owned instance CA file; never returns key material."""
    ca_file = layout.tls_dir / "ca.pem"
    problems = []
    document = {"ca_file": str(ca_file), "present": ca_file.is_file()}
    if not ca_file.is_file():
        document["result"] = "ca_missing"
        document["detail"] = "instance CA file is missing (run install first)"
        return document
    info = ca_file.lstat()
    if not stat.S_ISREG(info.st_mode):
        problems.append("ca file is not a regular file")
    if info.st_uid != os.getuid():
        problems.append("ca file is not owned by the current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        problems.append("ca file is group/other accessible (expected 0600)")
    common_name = _certificate_common_name(layout.openssl, ca_file)
    document.update(
        {
            "ca_subject_cn": common_name,
            "ca_sha256": _certificate_sha256(layout.openssl, ca_file),
            "owned": info.st_uid == os.getuid(),
            "mode": oct(stat.S_IMODE(info.st_mode)),
        }
    )
    if common_name != CA_COMMON_NAME:
        problems.append("unexpected CA common name %r (expected %r)" % (common_name, CA_COMMON_NAME))
    document["problems"] = problems
    document["valid"] = not problems
    if problems:
        document["result"] = "ca_invalid"
        document["detail"] = "; ".join(problems)
    return document


def login_keychain_path():
    path = Path.home() / "Library" / "Keychains" / "login.keychain-db"
    return path if path.is_file() else Path.home() / "Library" / "Keychains" / "login.keychain"


def run_bounded(command, timeout):
    """Run one interactive-capable command with a hard bound.

    ``security add-trusted-cert`` may need a GUI/Keychain authorization. This
    helper never hangs: on timeout the whole process group is terminated and the
    caller reports ``interactive_authorization_required``.
    """
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [str(part) for part in command],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            text=True,
        )
    except OSError as error:
        return {
            "ran": False,
            "timed_out": False,
            "exit_code": None,
            "output": "cannot execute %s: %s" % (command[0], error.strerror),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        for signal_number in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(process.pid), signal_number)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                stdout, stderr = process.communicate(timeout=2)
                break
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
        else:  # pragma: no cover - both signals failed
            stdout, stderr = "", ""
    text = " ".join(part.strip() for part in (stdout or "", stderr or "") if part.strip())
    return {
        "ran": True,
        "timed_out": timed_out,
        "exit_code": None if timed_out else process.returncode,
        "output": services.REDACT_HEX.sub("<redacted>", text)[:400],
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def verify_instance_trust(layout, timeout=10.0):
    """Verify the gateway leaf through ``security verify-cert`` (system trust)."""
    certificate = layout.tls_dir / "gateway.pem"
    if not certificate.is_file():
        return {"available": False, "trusted": None, "output": "gateway leaf certificate is missing"}
    result = run_bounded([SECURITY_BIN, "verify-cert", "-c", str(certificate)], timeout)
    if not result["ran"]:
        return {"available": False, "trusted": None, "output": result["output"]}
    if result["timed_out"]:
        return {"available": True, "trusted": None, "output": "verify-cert timed out",
                "timed_out": True}
    return {
        "available": True,
        "trusted": result["exit_code"] == 0,
        "exit_code": result["exit_code"],
        "output": result["output"] or "no output",
    }


def trust_ca(layout, timeout=DEFAULT_TRUST_TIMEOUT_SECONDS, dry_run=False):
    """Import the instance CA into the macOS login keychain with a bounded wait."""
    if sys.platform != "darwin":
        return ({
            "command": "trust-ca",
            "platform": sys.platform,
            "supported": False,
            "result": "platform_unsupported",
            "detail": "instance CA trust import is implemented for macOS only",
        }, EXIT_FAILURE)
    material = trust_ca_material(layout)
    if not material.get("valid"):
        document = {"command": "trust-ca", "platform": "macos", "supported": True}
        document.update(material)
        return document, EXIT_FAILURE
    before = verify_instance_trust(layout)
    document = {
        "command": "trust-ca",
        "platform": "macos",
        "supported": True,
        "ca_file": material["ca_file"],
        "ca_subject_cn": material["ca_subject_cn"],
        "ca_sha256": material["ca_sha256"],
        "keychain": str(login_keychain_path()),
        "trusted_before": before["trusted"],
        "verify_before": before["output"],
        "timeout_seconds": float(timeout),
    }
    if before["trusted"]:
        document.update(
            trusted_after=True,
            action="none",
            result="trusted",
            detail="instance CA is already trusted; no import executed (avoids a fresh authorization prompt)",
        )
        return document, EXIT_SUCCESS
    command = [
        SECURITY_BIN,
        "add-trusted-cert",
        "-r", "trustRoot",
        "-k", str(login_keychain_path()),
        str(material["ca_file"]),
    ]
    document["action"] = "add-trusted-cert -r trustRoot"
    if dry_run:
        document.update(trusted_after=before["trusted"], result="dry_run",
                        detail="dry run: no keychain change executed")
        return document, EXIT_SUCCESS
    outcome = run_bounded(command, timeout)
    document["security"] = outcome
    if outcome["timed_out"]:
        document.update(
            trusted_after=before["trusted"],
            result=INTERACTIVE_AUTHORIZATION_REQUIRED,
            detail=(
                "the keychain/system authorization prompt did not complete within %.0fs; "
                "run the same command in an interactive terminal (or approve the prompt) and "
                "re-check with `trust-ca`" % float(timeout)
            ),
            suggested_command="security add-trusted-cert -r trustRoot -k %s %s"
            % (login_keychain_path(), material["ca_file"]),
        )
        return document, EXIT_NEEDS_ATTENTION
    after = verify_instance_trust(layout)
    document["verify_after"] = after["output"]
    document["trusted_after"] = after["trusted"]
    if outcome["exit_code"] == 0 and after["trusted"]:
        document.update(result="trusted", detail="instance CA imported and verified through the system trust store")
        return document, EXIT_SUCCESS
    if outcome["exit_code"] == 0:
        document.update(
            result="failed",
            detail="import command succeeded but security verify-cert still reports NOT_TRUSTED",
        )
        return document, EXIT_FAILURE
    document.update(
        result="failed",
        detail="security add-trusted-cert failed (authorization denied or unsupported context); "
               "run it in an interactive terminal",
    )
    return document, EXIT_FAILURE


def untrust_ca(layout, timeout=DEFAULT_TRUST_TIMEOUT_SECONDS, confirm=False, dry_run=False):
    """Remove only this instance CA's trust setting; dry-run unless ``--yes``."""
    if sys.platform != "darwin":
        return ({
            "command": "untrust-ca",
            "platform": sys.platform,
            "supported": False,
            "result": "platform_unsupported",
            "detail": "instance CA trust cleanup is implemented for macOS only",
        }, EXIT_FAILURE)
    material = trust_ca_material(layout)
    if not material.get("valid"):
        document = {"command": "untrust-ca", "platform": "macos", "supported": True}
        document.update(material)
        return document, EXIT_FAILURE
    before = verify_instance_trust(layout)
    document = {
        "command": "untrust-ca",
        "platform": "macos",
        "supported": True,
        "ca_file": material["ca_file"],
        "ca_subject_cn": material["ca_subject_cn"],
        "trusted_before": before["trusted"],
        "verify_before": before["output"],
        "timeout_seconds": float(timeout),
    }
    if before["trusted"] is False:
        document.update(trusted_after=False, action="none", result="not_trusted",
                        detail="instance CA is not trusted; nothing to remove")
        return document, EXIT_SUCCESS
    if dry_run or not confirm:
        document.update(
            trusted_after=before["trusted"],
            action="remove-trusted-cert",
            result="dry_run",
            detail="no change executed; re-run with --yes to remove this instance CA trust "
                   "(only the exact instance CA certificate is removed)",
            command_hint="security remove-trusted-cert %s" % material["ca_file"],
        )
        return document, EXIT_SUCCESS
    command = [SECURITY_BIN, "remove-trusted-cert", str(material["ca_file"])]
    outcome = run_bounded(command, timeout)
    document["security"] = outcome
    if outcome["timed_out"]:
        document.update(trusted_after=before["trusted"], result=INTERACTIVE_AUTHORIZATION_REQUIRED,
                        detail="trust removal needs interactive authorization; nothing was changed")
        return document, EXIT_NEEDS_ATTENTION
    after = verify_instance_trust(layout)
    document.update(verify_after=after["output"], trusted_after=after["trusted"])
    if outcome["exit_code"] == 0 and after["trusted"] is False:
        document.update(result="removed", detail="instance CA trust removed; no other certificate touched")
        return document, EXIT_SUCCESS
    document.update(result="failed", detail="trust removal did not converge; inspect the security output")
    return document, EXIT_FAILURE


class GatewayClient:
    """Tiny HTTPS client used by smoke/status against the local same-origin gateway."""

    def __init__(self, layout, port):
        self.host = "localhost"
        self.port = port
        self.context = _tls_context(layout)

    def request(self, method, target, body=None, token=None, headers=None, timeout=20):
        connection = None
        request_headers = dict(headers or {})
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if token:
            request_headers["Authorization"] = "Bearer " + token
        if method not in ("GET", "HEAD") and "Idempotency-Key" not in request_headers:
            request_headers["Idempotency-Key"] = str(__import__("uuid").uuid4())
        try:
            connection = http.client.HTTPSConnection(
                self.host, self.port, context=self.context, timeout=timeout
            )
            connection.request(method, target, encoded, request_headers)
            response = connection.getresponse()
            payload = response.read()
            document = None
            if payload:
                try:
                    document = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    document = payload
            return response.status, document, response.getheaders()
        finally:
            if connection is not None:
                connection.close()

    def websocket_status(self, target, origin, timeout=10):
        """Perform the raw client half of a WebSocket upgrade; returns the HTTP status."""
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        try:
            wrapped = self.context.wrap_socket(raw, server_hostname="localhost")
            key = __import__("base64").b64encode(secrets.token_bytes(16)).decode("ascii")
            request = (
                "GET %s HTTP/1.1\r\n"
                "Host: localhost:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: %s\r\n"
                "\r\n" % (target, self.port, key, origin)
            )
            wrapped.sendall(request.encode("latin-1"))
            data = b""
            while b"\r\n" not in data:
                chunk = wrapped.recv(1024)
                if not chunk:
                    break
                data += chunk
            first = data.split(b"\r\n", 1)[0].decode("latin-1")
            parts = first.split(" ")
            return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        finally:
            try:
                wrapped.close()
            except (OSError, NameError):
                raw.close()


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def command_install(layout, json_flag, retry_blocked=False):
    installer = install_module.Installer(layout)
    try:
        result = installer.run(retry_blocked=retry_blocked)
    except install_module.InstallError as error:
        raise CliError(
            error.code, error.detail,
            EXIT_NEEDS_ATTENTION if error.blocked else EXIT_FAILURE, blocked=error.blocked,
        ) from None
    human = []
    if result["result"] == "already_installed":
        human.append("installed: yes (already complete)")
        human.append("phase: complete")
    else:
        human.append("installed: yes")
        human.append("install id: %s" % result["state"]["install_id"])
        human.append("phase: %s" % result["state"]["phase"])
        ports = result["endpoints"]["ports"]
        human.append("postgres: 127.0.0.1:%d" % ports["postgres"])
        human.append("panel URL: %s" % result["endpoints"]["gateway_url"])
        human.append("control URL: %s" % result["endpoints"]["control_url"])
    human.append("data directory: %s" % layout.data_dir)
    human.append("admin password file: %s" % layout.admin_password)
    human.append("instance CA: %s" % (layout.tls_dir / "ca.pem"))
    _emit(result, human, json_flag)
    return EXIT_SUCCESS


def command_start(layout, json_flag, include_gateway=True):
    supervisor = supervisor_module.Supervisor(layout)
    try:
        result = supervisor.start(include_gateway=include_gateway)
    except (supervisor_module.SupervisorError, services.ServiceError,
            postgres.PostgresError) as error:
        tail = getattr(error, "log_tail", None) or []
        detail = error.detail if hasattr(error, "detail") else str(error)
        raise CliError(getattr(error, "code", "start_failed"), detail) from None
    human = ["started: yes" if result["result"] == "started" else "started: already running"]
    for name, outcome in result["services"].items():
        human.append(
            "  %-10s pid=%s ready=%s duration_ms=%s"
            % (name, outcome.get("pid"), outcome.get("probe_ready", outcome.get("ready")),
               outcome.get("duration_ms"))
        )
    human.append("panel URL: %s" % result["urls"]["gateway"])
    human.append("control URL: %s" % result["urls"]["control"])
    _emit(result, human, json_flag)
    return EXIT_SUCCESS


def command_stop(layout, json_flag):
    supervisor = supervisor_module.Supervisor(layout)
    try:
        result = supervisor.stop()
    except supervisor_module.SupervisorError as error:
        raise CliError(error.code, error.detail) from None
    human = ["stopped: yes"]
    for name, outcome in result["stopped"].items():
        human.append("  %-10s stopped=%s" % (name, outcome.get("stopped")))
    human.append("postgres running: %s" % ("yes" if result["postgres_running"] else "no"))
    _emit(result, human, json_flag)
    return EXIT_SUCCESS


def command_status(layout, json_flag):
    try:
        document = install_module.diagnose(layout)
    except (layout_module.LayoutError, state_module.StateError) as error:
        raise CliError(getattr(error, "code", "status_failed"), str(error)) from None
    supervisor = supervisor_module.Supervisor(layout)
    try:
        runtime = supervisor.status()
    except (layout_module.LayoutError, postgres.PostgresError) as error:
        runtime = {"error": getattr(error, "code", "status_failed")}
    document["runtime"] = runtime
    state_summary = document.get("state") or {}
    blocked = state_summary.get("phase") in (
        state_module.PHASE_BLOCKED, state_module.PHASE_UNKNOWN_OUTCOME
    )
    human = []
    human.append("installed: %s" % ("yes" if runtime.get("installed") else "no"))
    if state_summary:
        human.append("phase: %s" % state_summary.get("phase"))
        human.append("steps: %s/%s succeeded" % (
            state_summary.get("steps_succeeded"), state_summary.get("steps")))
    if state_summary.get("blocked_reason"):
        human.append("blocked: %s" % state_summary["blocked_reason"])
    human.append("running: %s" % ("yes" if runtime.get("running") else "no"))
    endpoints = runtime.get("endpoints")
    if endpoints:
        human.append("panel URL: %s" % endpoints["gateway_url"])
        for name, observation in runtime.get("services", {}).items():
            human.append(
                "  %-10s running=%s pid=%s probe_ready=%s"
                % (name, observation.get("running"), observation.get("pid"),
                   observation.get("probe_ready"))
            )
        gateway = runtime.get("gateway", {})
        human.append("  %-10s running=%s pid=%s ready=%s" % (
            "gateway", gateway.get("running"), gateway.get("pid"), gateway.get("ready")))
        pg = runtime.get("postgres") or {}
        human.append("  %-10s running=%s pid=%s port=%s" % (
            "postgres", pg.get("running"), pg.get("pid"), pg.get("port")))
    human.append("data directory: %s" % layout.data_dir)
    _emit(document, human, json_flag)
    return EXIT_NEEDS_ATTENTION if blocked else EXIT_SUCCESS


def doctor_checks(layout):
    checks = []

    def record(name, ok, detail, severity="failure"):
        checks.append({"check": name, "ok": bool(ok), "detail": detail,
                       "severity": severity if not ok else "ok"})

    report = install_module.platform_summary()
    record("platform.supported", report["supported"],
           "%s/%s (Python %s)" % (report["system"], report["machine"], report["python"]))
    resources = layout.resource_problems()
    record("resources.present", not resources,
           "all release resources present" if not resources else json.dumps(resources))
    version = postgres.postgres_version_text(layout.pg_bin / "postgres")
    record("postgres.version", version == postgres.EXPECTED_VERSION,
           version or "PostgreSQL binary is missing")
    record("openssl.present", Path(layout.openssl).is_file(), str(layout.openssl))
    record("panel.dist", (layout.panel_dist / "index.html").is_file(),
           str(layout.panel_dist / "index.html"))
    # Data directory ownership/permissions.
    try:
        if layout.data_dir.exists():
            info = layout.data_dir.lstat()
            owned = info.st_uid == os.getuid()
            private = (info.st_mode & 0o077) == 0
            record("data_dir.private", owned and private,
                   "owner=%s mode=%o" % (info.st_uid, info.st_mode & 0o777))
        else:
            record("data_dir.private", True, "data directory does not exist yet (will be created 0700)")
    except OSError as error:
        record("data_dir.private", False, str(error))
    # Disk space for the private cluster + logs.
    try:
        usage = shutil.disk_usage(str(layout.data_dir if layout.data_dir.exists() else layout.repo_root))
        free_gib = usage.free / (1024 ** 3)
        record("disk.free", free_gib >= 2.0, "%.1f GiB free (>= 2 GiB required)" % free_gib)
    except OSError as error:
        record("disk.free", False, str(error))
    # Engine resources: memory and CPU available for five services + PostgreSQL.
    try:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        record("engine.memory", memory >= 4 * 1024 ** 3,
               "%.1f GiB physical memory (>= 4 GiB required)" % (memory / 1024 ** 3))
    except (ValueError, OSError):
        record("engine.memory", True, "memory size unknown (not blocking)", severity="warning")
    record("engine.cpu", (os.cpu_count() or 0) >= 2,
           "%s logical CPUs (>= 2 required)" % os.cpu_count())
    # Ports.
    endpoints = None
    try:
        endpoints = layout.load_endpoints()
    except layout_module.LayoutError as error:
        record("endpoints.readable", False, error.detail)
    if endpoints is not None:
        state = None
        try:
            state = state_module.InstallState.load(layout.state_file)
        except state_module.StateError as error:
            record("install.state", False, error.detail)
        running_services = set()
        if state is not None and state.is_complete():
            process_table = services.ProcessTable(layout)
            for name, entry in process_table.entries().items():
                if services.process_alive(entry.get("pid")):
                    running_services.add(name)
            pg = postgres.Postgres(layout)
            pg.set_port(endpoints["ports"]["postgres"])
            if pg.running():
                running_services.add("postgres")
        owners = services.port_owner_map()
        occupied = []
        released = []
        for name, port in sorted(endpoints["ports"].items()):
            free = layout_module.port_is_free(port)
            if not free:
                occupied.append(name)
            else:
                released.append(name)
        acceptable = bool(occupied) and all(
            owners.get(name) in running_services for name in occupied
        )
        record("ports.available", not occupied or acceptable,
               "occupied=%s free=%s" % (occupied, released))
    # Launcher compatibility of the persisted state document.
    if layout.state_file.is_file() and layout.launcher is not None:
        reply = subprocess.run(
            [str(layout.launcher), "status", "--json", "--data-dir", str(layout.data_dir)],
            capture_output=True, text=True, timeout=30,
        )
        readable = reply.returncode in (0, 3) and reply.stdout.strip().startswith("{")
        record("launcher.state_compatible", readable,
               "launcher status exit=%s" % reply.returncode)
    elif layout.launcher is None:
        record("launcher.state_compatible", True,
               "launcher binary not built (state compatibility verified by tests)",
               severity="warning")
    # Install state.
    blocked = False
    try:
        state = state_module.InstallState.load(layout.state_file)
        if state is None:
            record("install.state", True, "no installation yet")
        else:
            blocked = state.is_blocked()
            record("install.state", not blocked, state.phase)
    except state_module.StateError as error:
        record("install.state", False, error.detail)
    if layout.config_dir.exists():
        secrets = []
        for name in ("ca.pem",):
            path = layout.tls_dir / name
            if path.exists():
                secrets.append((name, oct(path.stat().st_mode & 0o777)))
        record("secrets.present",
               all(mode == "0o600" for _name, mode in secrets) if secrets else True,
               "tls material modes: %s" % secrets if secrets else "not generated yet")
    return checks, blocked


def command_doctor(layout, json_flag):
    checks, blocked = doctor_checks(layout)
    failures = [check for check in checks if not check["ok"]]
    document = {
        "ok": not failures and not blocked,
        "blocked": blocked,
        "checks": checks,
        "data_directory": str(layout.data_dir),
    }
    human = ["doctor: %s" % ("ok" if document["ok"] else "attention required")]
    for check in checks:
        marker = "ok " if check["ok"] else ("warn" if check["severity"] == "warning" else "FAIL")
        human.append("  [%s] %-28s %s" % (marker, check["check"], check["detail"]))
    _emit(document, human, json_flag)
    if blocked:
        return EXIT_NEEDS_ATTENTION
    if failures:
        hard = [check for check in failures if check["severity"] != "warning"]
        return EXIT_FAILURE if hard else EXIT_SUCCESS
    return EXIT_SUCCESS


def command_gateway(layout, json_flag):
    try:
        configuration = config.load_gateway_config(layout)
    except (config.ConfigError, layout_module.LayoutError) as error:
        raise CliError(getattr(error, "code", "gateway_config_missing"), str(error)) from None
    if not json_flag:
        print("gateway: %s (origin %s, control https %s)" % (
            configuration["listen"], configuration["origin"], configuration["control_listen"]))
    return gateway_module.run_gateway(configuration)


def command_publish_configs(layout, json_flag):
    state = state_module.InstallState.load(layout.state_file)
    if state is None or not state.is_complete():
        raise CliError("install_incomplete", "installation is not complete; run install first")
    endpoints = layout.load_endpoints()
    installation = config.load_installation(layout)
    if endpoints is None or installation is None:
        raise CliError("install_incomplete", "installation artifacts are incomplete")
    published = config.publish_configs(layout, installation, endpoints)
    document = {
        "result": "published",
        "written": published["written"],
        "control_restart_required": True,
        "note": "restart Control (stop/start) to reload the recipient registry and owner endpoints",
    }
    human = ["published: %d files" % len(published["written"])]
    for path in published["written"]:
        human.append("  %s" % path)
    human.append("Control restart required to reload control_api changes (stop then start)")
    _emit(document, human, json_flag)
    return EXIT_SUCCESS


def _smoke_check(name, ok, detail, extra=None):
    entry = {"check": name, "ok": bool(ok), "detail": detail}
    if extra:
        entry.update(extra)
    return entry


def command_smoke(layout, json_flag):
    results = []
    installer = install_module.Installer(layout)
    supervisor = supervisor_module.Supervisor(layout)
    stopped = False
    try:
        started = time.monotonic()
        install_result = installer.run()
        results.append(_smoke_check(
            "install", True,
            "phase=%s" % ((install_result.get("state") or {}).get("phase")),
            {"duration_ms": int((time.monotonic() - started) * 1000)},
        ))
        started = time.monotonic()
        start_result = supervisor.start()
        results.append(_smoke_check(
            "start", True,
            "services=%s gateway=%s" % (len(start_result["services"]), start_result["services"].get("gateway", {}).get("ready")),
            {"duration_ms": int((time.monotonic() - started) * 1000)},
        ))
        endpoints = layout.load_endpoints()
        port = endpoints["ports"]["gateway"]
        origin = endpoints["gateway_url"]
        client = GatewayClient(layout, port)
        # 1. Panel index through the same-origin gateway.
        status, document, _headers = client.request("GET", "/")
        body = document if isinstance(document, bytes) else b""
        results.append(_smoke_check(
            "panel.index", status == 200 and b'id="root"' in body,
            "GET / -> %s, %d bytes" % (status, len(body)),
        ))
        # 2. Built asset.
        asset = None
        if isinstance(document, bytes):
            marker = b'src="/assets/'
            if marker in document:
                tail = document.split(marker, 1)[1]
                asset = "/assets/" + tail.split(b'"', 1)[0].decode("utf-8")
        asset_status = None
        if asset:
            asset_status, asset_body, _headers = client.request("GET", asset)
        results.append(_smoke_check(
            "panel.asset", bool(asset) and asset_status == 200,
            "GET %s -> %s" % (asset, asset_status),
        ))
        # 3. SPA fallback for a client-side route.
        spa_status, spa_body, _headers = client.request("GET", "/accounts")
        results.append(_smoke_check(
            "panel.spa_fallback",
            spa_status == 200 and isinstance(spa_body, bytes) and b'id="root"' in spa_body,
            "GET /accounts -> %s" % spa_status,
        ))
        # 4. Login against the real Control/Identity chain through the gateway.
        password = _password(layout)
        login_status, tokens, _headers = client.request(
            "POST", "/api/v1/auth/login",
            {"username": "administrator", "password": password},
        )
        token = tokens.get("access_token") if isinstance(tokens, dict) else None
        results.append(_smoke_check(
            "control.login", login_status == 200 and bool(token),
            "POST /api/v1/auth/login -> %s%s" % (
                login_status,
                "" if login_status == 200 else
                " code=%s" % (tokens.get("code") if isinstance(tokens, dict) else None),
            ),
        ))
        # 5. Authenticated aggregate health (requires the exact catalog grants). The
        #    owners converge their own dependency observation just after startup, so
        #    poll the real endpoint instead of assuming an instant HEALTHY.
        deadline = time.monotonic() + 30.0
        health_status, health, state_value = 0, None, None
        while time.monotonic() < deadline:
            health_status, health, _headers = client.request("GET", "/api/v1/health", token=token)
            state_value = health.get("state") if isinstance(health, dict) else None
            if health_status == 200 and state_value == "HEALTHY":
                break
            time.sleep(0.2)
        results.append(_smoke_check(
            "control.health", health_status == 200 and state_value == "HEALTHY",
            "GET /api/v1/health -> %s state=%s" % (health_status, state_value),
        ))
        # 6. Authorized catalog read.
        principals_status, principals, _headers = client.request(
            "GET", "/api/v1/principals?page_size=2", token=token
        )
        principal_items = []
        if isinstance(principals, dict):
            principal_items = principals.get("principals") or principals.get("items") or []
        results.append(_smoke_check(
            "control.principals", principals_status == 200,
            "GET /api/v1/principals -> %s items=%s" % (
                principals_status,
                len(principal_items) if isinstance(principal_items, list) else "?",
            ),
        ))
        # 7. WebSocket upgrade forwarded by the gateway with the browser Origin. The
        #    control channel route requires an owner_service selector, so the stable
        #    selector-free channel /ws/health exercises the same upgrade path.
        ws_status = client.websocket_status("/ws/health", origin)
        results.append(_smoke_check(
            "gateway.websocket_upgrade", ws_status == 101,
            "GET /ws/health (Origin %s) -> %s" % (origin, ws_status),
        ))
        results.append(_smoke_check("gateway.port", True, "https://localhost:%d" % port))
    except (install_module.InstallError, supervisor_module.SupervisorError,
            services.ServiceError, postgres.PostgresError, layout_module.LayoutError,
            config.ConfigError, state_module.StateError) as error:
        results.append(_smoke_check(
            "exception", False,
            "%s: %s" % (getattr(error, "code", "error"), getattr(error, "detail", str(error))),
        ))
    finally:
        try:
            stop_result = supervisor.stop()
            stopped = True
            results.append(_smoke_check(
                "stop", True,
                "services stopped, postgres running=%s" % stop_result["postgres_running"],
            ))
        except (supervisor_module.SupervisorError, services.ServiceError,
                postgres.PostgresError, layout_module.LayoutError) as error:
            results.append(_smoke_check(
                "stop", False,
                "%s: %s" % (getattr(error, "code", "error"), getattr(error, "detail", str(error))),
            ))
    # Residual verification: no desktop-managed pid may survive, and PostgreSQL must be down.
    leftovers = supervisor.residual_processes()
    pg = postgres.Postgres(layout)
    pg_running = False
    try:
        endpoints = layout.load_endpoints()
        if endpoints:
            pg.set_port(endpoints["ports"]["postgres"])
            pg_running = pg.initialized() and pg.running()
    except (postgres.PostgresError, layout_module.LayoutError):
        pass
    results.append(_smoke_check(
        "cleanup.residual", not leftovers and not pg_running,
        "leftover_pids=%s postgres_running=%s" % (leftovers, pg_running),
    ))
    ok = stopped and all(entry["ok"] for entry in results)
    document = {"ok": ok, "checks": results,
                "panel_url": (layout.load_endpoints() or {}).get("gateway_url")}
    human = ["smoke: %s" % ("passed" if ok else "failed")]
    for entry in results:
        human.append("  [%s] %-26s %s" % ("ok" if entry["ok"] else "FAIL", entry["check"],
                                          entry["detail"]))
    _emit(document, human, json_flag)
    return EXIT_SUCCESS if ok else EXIT_FAILURE


def command_trust_ca(layout, json_flag, timeout, dry_run=False):
    document, exit_code = trust_ca(layout, timeout=timeout, dry_run=dry_run)
    human = ["trust-ca: %s" % document.get("result")]
    for key in ("ca_file", "ca_subject_cn", "keychain", "trusted_before", "trusted_after",
                "timeout_seconds", "detail", "suggested_command"):
        if document.get(key) is not None:
            human.append("  %-16s %s" % (key, document[key]))
    if document.get("verify_before"):
        human.append("  %-16s %s" % ("verify_before", document["verify_before"]))
    _emit(document, human, json_flag)
    return exit_code


def command_untrust_ca(layout, json_flag, timeout, confirm=False, dry_run=False):
    document, exit_code = untrust_ca(layout, timeout=timeout, confirm=confirm, dry_run=dry_run)
    human = ["untrust-ca: %s" % document.get("result")]
    for key in ("ca_file", "ca_subject_cn", "trusted_before", "trusted_after", "detail",
                "command_hint"):
        if document.get(key) is not None:
            human.append("  %-16s %s" % (key, document[key]))
    _emit(document, human, json_flag)
    return exit_code


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------
def dispatch(argv):
    data_dir, json_flag, rest = _split_global(argv)
    if not rest or rest[0] in ("-h", "--help", "help"):
        print(USAGE)
        return EXIT_SUCCESS if rest else EXIT_USAGE
    command, arguments = rest[0], rest[1:]
    layout = _resolve_layout(data_dir)
    if command == "install":
        parser = argparse.ArgumentParser(prog="kiarabot.py install", add_help=False)
        parser.add_argument("--retry-blocked", action="store_true")
        parsed, unknown = parser.parse_known_args(arguments)
        if unknown:
            raise CliError("usage_invalid", "unknown install options: %s" % unknown, EXIT_USAGE)
        return command_install(layout, json_flag, retry_blocked=parsed.retry_blocked)
    if command == "start":
        if arguments:
            raise CliError("usage_invalid", "start takes no options: %s" % arguments, EXIT_USAGE)
        return command_start(layout, json_flag)
    if command == "stop":
        if arguments:
            raise CliError("usage_invalid", "stop takes no options: %s" % arguments, EXIT_USAGE)
        return command_stop(layout, json_flag)
    if command == "status":
        if arguments:
            raise CliError("usage_invalid", "status takes no options: %s" % arguments, EXIT_USAGE)
        return command_status(layout, json_flag)
    if command == "doctor":
        if arguments:
            raise CliError("usage_invalid", "doctor takes no options: %s" % arguments, EXIT_USAGE)
        return command_doctor(layout, json_flag)
    if command == "gateway":
        if arguments:
            raise CliError("usage_invalid", "gateway takes no options: %s" % arguments, EXIT_USAGE)
        return command_gateway(layout, json_flag)
    if command == "smoke":
        if arguments:
            raise CliError("usage_invalid", "smoke takes no options: %s" % arguments, EXIT_USAGE)
        return command_smoke(layout, json_flag)
    if command == "trust-ca":
        parser = argparse.ArgumentParser(prog="kiarabot.py trust-ca", add_help=False)
        parser.add_argument("--timeout", type=float, default=DEFAULT_TRUST_TIMEOUT_SECONDS)
        parser.add_argument("--dry-run", action="store_true")
        parsed, unknown = parser.parse_known_args(arguments)
        if unknown:
            raise CliError("usage_invalid", "unknown trust-ca options: %s" % unknown, EXIT_USAGE)
        if not 1.0 <= parsed.timeout <= 120.0:
            raise CliError("usage_invalid", "--timeout must be between 1 and 120 seconds", EXIT_USAGE)
        return command_trust_ca(layout, json_flag, parsed.timeout, dry_run=parsed.dry_run)
    if command == "untrust-ca":
        parser = argparse.ArgumentParser(prog="kiarabot.py untrust-ca", add_help=False)
        parser.add_argument("--timeout", type=float, default=DEFAULT_TRUST_TIMEOUT_SECONDS)
        parser.add_argument("--yes", action="store_true", help="actually remove the trust setting")
        parser.add_argument("--dry-run", action="store_true")
        parsed, unknown = parser.parse_known_args(arguments)
        if unknown:
            raise CliError("usage_invalid", "unknown untrust-ca options: %s" % unknown, EXIT_USAGE)
        if not 1.0 <= parsed.timeout <= 120.0:
            raise CliError("usage_invalid", "--timeout must be between 1 and 120 seconds", EXIT_USAGE)
        return command_untrust_ca(layout, json_flag, parsed.timeout,
                                  confirm=parsed.yes, dry_run=parsed.dry_run)
    if command == "publish-configs":
        if arguments:
            raise CliError("usage_invalid", "publish-configs takes no options: %s" % arguments,
                           EXIT_USAGE)
        return command_publish_configs(layout, json_flag)
    raise CliError("usage_invalid", "unknown command: %s" % command, EXIT_USAGE)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return dispatch(argv)
    except CliError as error:
        payload = {"error": {"code": error.code, "detail": error.detail,
                             "needs_attention": error.exit_code == EXIT_NEEDS_ATTENTION}}
        if "--json" in argv:
            print(json.dumps(payload))
        else:
            print("error: %s: %s" % (error.code, error.detail))
        return error.exit_code
    except KeyboardInterrupt:
        return EXIT_FAILURE


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
