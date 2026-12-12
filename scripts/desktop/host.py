#!/usr/bin/env python3
"""Plugin Host configuration generation and process control for the desktop trial stack.

The Host is the *only* supervisor of plugin child processes (see the launcher plan §3.1); this
module never spawns a plugin directly. It:

* reads the W2-01 installation (instance CA, Host leaf certificate/key, host_id, loopback ports);
* reads the plugin package records produced by :mod:`plugin` (``config/plugin-packages.json``),
  including the canonical ``sha256`` of each ``PluginManifest`` - the Host accepts an apply command
  only when the Runtime-supplied package digest equals its configured digest;
* writes the strict ``plugin-host`` config document consumed by
  ``core/src/runtime/platform/service_config.cpp:277-330`` under ``<data>/config/host.json``
  (0600, owner-only); ports are allocated once and reused by later ``config`` runs;
* starts/stops the owned ``kiarabot-plugin-host`` process with bounded SIGTERM and probes real
  readiness on the Host probe endpoint (``/health/ready``), which becomes HEALTHY after the Host
  registers with the Runtime HostBridge;
* reports the Host SQLite journal facts (command/execution counts) and never claims a plugin is
  running from configuration alone.

Runtime sends a package digest; the Host resolves an empty launch profile only to the
profile already registered for that exact digest, with deployment-owned arguments/environment.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sqlite3
import socket
import stat
import subprocess
import sys
import time
import services
import process_identity
import urllib.error
import urllib.request

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
SDK_PYTHON = (REPO_ROOT / "python" / "bin" / "python3" if (REPO_ROOT / "release.json").is_file()
              else REPO_ROOT / "sdk" / "python" / ".venv" / "bin" / "python")
SDK_SOURCE = REPO_ROOT / "sdk" / "python" / "src"
SDK_GENERATED = REPO_ROOT / "sdk" / "python" / "build" / "generated"

STARTUP_TIMEOUT_SECONDS = 30.0
READINESS_TIMEOUT_SECONDS = 40.0
STOP_TIMEOUT_SECONDS = 15.0

PLUGIN_ENVIRONMENT_NAMES = (
    "PYTHONPATH", "PLUGIN_CORE_ENDPOINT", "PLUGIN_TLS_ROOT", "PLUGIN_IO_TIMEOUT",
    "PLUGIN_HOOK_TIMEOUT", "PLUGIN_HEARTBEAT_INTERVAL", "PLUGIN_RETRY_DELAY",
    "PLUGIN_LEASE_RENEW_INTERVAL", "KIARABOT_PLUGIN_BOOTSTRAP", "KIARABOT_INSTANCE_ID",
    "PLUGIN_DIAGNOSTIC_DIRECTORY",
)
CREDENTIAL_ENVIRONMENT = "KIARABOT_PLUGIN_BOOTSTRAP"


class HostError(Exception):
    """Stable Host deployment failure."""

    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        return value


def free_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _ensure_private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise HostError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise HostError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)
    return path


def _write_private_json(path, document):
    path = Path(path)
    _ensure_private_directory(path.parent)
    temporary = path.parent / (".host-%s" % os.urandom(6).hex())
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_private_json(path, default=None):
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        raise HostError("host_config_malformed", str(path)) from None


def load_packages(data_dir):
    path = Path(data_dir) / "config" / "plugin-packages.json"
    document = _read_private_json(path, {"schema": 1, "packages": []})
    packages = document.get("packages", [])
    if not isinstance(packages, list):
        raise HostError("plugin_registry_invalid", str(path))
    for package in packages:
        for key in ("plugin_type_id", "root", "sha256", "launch_profile"):
            if not package.get(key):
                raise HostError("plugin_registry_invalid", "package is missing %s" % key)
        if not Path(package["root"]).is_dir():
            raise HostError("plugin_root_missing", package["root"])
    return packages


def _python_path(packages):
    parts = [str(SDK_SOURCE), str(SDK_GENERATED)]
    parts.extend(str(package["root"]) for package in packages)
    return os.pathsep.join(parts)


def build_host_config(installation, packages, *, existing=None):
    """Build the strict ``plugin-host`` config document (no secret values inside)."""
    data_dir = Path(installation.data_dir)
    host_dir = _ensure_private_directory(data_dir / "host")
    diagnostics_dir = _ensure_private_directory(data_dir / "logs" / "plugin-events")
    credentials = Path(installation.credentials_dir)
    if not credentials.is_dir():
        raise HostError("credential_directory_missing", str(credentials))
    if not SDK_PYTHON.is_file():
        raise HostError("sdk_python_missing", str(SDK_PYTHON))
    host_certificate = Path(installation.layout.tls("host.pem"))
    host_key = Path(installation.layout.tls("host.key"))
    for label, path in (("host_certificate", host_certificate), ("host_key", host_key)):
        if not path.is_file():
            raise HostError("%s_missing" % label, str(path))
    ports = installation.ports
    existing = existing or {}
    probe_port = existing.get("probe_port") or free_loopback_port()
    grpc_port = existing.get("grpc_port") or free_loopback_port()
    if probe_port == grpc_port:
        grpc_port = free_loopback_port()
    bridge_port = ports.get("runtime_bridge") or installation.runtime_bridge_endpoint.split(":")[-1]
    bridge_endpoint = "127.0.0.1:%s" % bridge_port
    runtime_endpoint = "127.0.0.1:%d" % int(ports["runtime_grpc"])
    identity_endpoint = "127.0.0.1:%d" % int(ports["identity_grpc"])
    profiles = []
    for package in packages:
        profiles.append({
            "name": package["launch_profile"],
            "executable": str(SDK_PYTHON),
            "fixed_arguments": [str(SDK_PYTHON), "-B", "-s", "-m", "kiarabot_sdk",
                                "--manifest", str(Path(package["root"]) / "plugin.json")],
            "allowed_environment_names": list(PLUGIN_ENVIRONMENT_NAMES),
            "credential_environment": CREDENTIAL_ENVIRONMENT,
        })
    environment = {
        "PYTHONPATH": _python_path(packages),
        "PLUGIN_CORE_ENDPOINT": bridge_endpoint,
        "PLUGIN_TLS_ROOT": str(Path(installation.ca_file)),
        "PLUGIN_IO_TIMEOUT": "35",
        "PLUGIN_HOOK_TIMEOUT": "140",
        "PLUGIN_HEARTBEAT_INTERVAL": "5",
        "PLUGIN_RETRY_DELAY": "1",
        "PLUGIN_LEASE_RENEW_INTERVAL": "10",
        "PLUGIN_DIAGNOSTIC_DIRECTORY": str(diagnostics_dir.resolve()),
    }
    document = {
        "schema_version": 1,
        "service": "plugin-host",
        "probe_listen": "127.0.0.1:%d" % probe_port,
        "grpc_listen": "127.0.0.1:%d" % grpc_port,
        "tls": {
            "certificate_file": str(host_certificate),
            "private_key_file": str(host_key),
            "ca_file": str(Path(installation.ca_file)),
        },
        "identity_endpoint": identity_endpoint,
        "host": {
            "host_id": installation.host_id,
            "sqlite_path": str(host_dir / "host.sqlite"),
            "runtime_endpoint": runtime_endpoint,
            "credential_directory": str(credentials.resolve()),
            "packages": [
                {"plugin_type_id": package["plugin_type_id"], "root": package["root"],
                 "sha256": package["sha256"], "launch_profile": package["launch_profile"],
                 "allowed_argument_names": list(package.get("allowed_argument_names") or [])}
                for package in packages
            ],
            "profiles": profiles,
            "environment": environment,
        },
    }
    if not document["host"]["packages"]:
        raise HostError(
            "plugin_packages_missing",
            "run plugin.py package --plugin-root <dir> before generating the Host config",
        )
    return document


def write_host_config(installation, *, packages=None):
    config_path = Path(installation.layout.config_file("host"))
    existing = None
    if config_path.is_file():
        existing = _read_private_json(config_path, None) or None
    existing_ports = {}
    if existing:
        for name in ("probe_listen", "grpc_listen"):
            try:
                existing_ports[name.replace("_listen", "_port")] = int(
                    str(existing.get(name)).split(":")[-1])
            except (TypeError, ValueError):
                pass
    packages = packages if packages is not None else load_packages(installation.data_dir)
    document = build_host_config(installation, packages, existing=existing_ports)
    _write_private_json(config_path, document)
    return {"config": document, "path": str(config_path),
            "packages": len(document["host"]["packages"]),
            "probe_listen": document["probe_listen"],
            "grpc_listen": document["grpc_listen"]}


def probe_readiness(port, timeout=1.5):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health/ready" % int(port),
                                    timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except (OSError, urllib.error.URLError, ValueError) as error:
        return {"ready": False, "error": error.__class__.__name__}


class HostProcess:
    def __init__(self, installation):
        self.installation = installation
        self.config_path = Path(installation.layout.config_file("host"))
        self.binary = Path(installation.layout.service_binary("plugin-host"))
        self.data_dir = Path(installation.data_dir)
        self.pid_file = self.data_dir / "run" / "host.json"
        self.log_path = self.data_dir / "logs" / "plugin-host.log"

    def config(self):
        document = _read_private_json(self.config_path, None)
        if document is None:
            raise HostError("host_config_missing",
                            "run host.py config first: %s" % self.config_path)
        return document

    def probe_port(self):
        try:
            return int(str(self.config()["probe_listen"]).split(":")[-1])
        except (KeyError, TypeError, ValueError):
            raise HostError("host_config_invalid", "probe_listen is missing") from None

    def _record(self):
        return _read_private_json(self.pid_file, None)

    def running(self):
        record = self._record() or {}
        pid = record.get("pid")
        return bool(pid) and process_identity.matches(pid, record, self.binary,
                                                      str(self.config_path), allow_legacy=True)

    def start(self, timeout=STARTUP_TIMEOUT_SECONDS):
        if self.running():
            raise HostError("host_already_running")
        if not self.binary.is_file():
            raise HostError("host_binary_missing", str(self.binary))
        _ensure_private_directory(self.log_path.parent)
        descriptor = os.open(str(self.log_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(descriptor, 0o600)
        log_stream = os.fdopen(descriptor, "wb")
        try:
            process = subprocess.Popen(
                [str(self.binary), "--config", str(self.config_path)],
                cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, stdout=log_stream,
                stderr=subprocess.STDOUT, start_new_session=True,
            )
        finally:
            log_stream.close()
        document = {"pid": process.pid, "started_at_ms": int(time.time() * 1000),
                    "config": str(self.config_path), "log": str(self.log_path),
                    "probe_port": self.probe_port(),
                    "pid_start_unix": services.process_start_unix(process.pid)}
        try:
            _write_private_json(self.pid_file, document)
            # The Host prints its startup line first; readiness is probed, not slept on.
            deadline = time.monotonic() + float(timeout)
            while time.monotonic() < deadline:
                if not _pid_alive(process.pid):
                    raise HostError("host_exited", "see %s" % self.log_path)
                if _probe_tcp(self.probe_port()):
                    return {"outcome": "ok", "pid": process.pid,
                            "probe_port": self.probe_port(), "log": str(self.log_path)}
                time.sleep(0.1)
            raise HostError("host_probe_timeout", "probe %d; see %s" %
                            (self.probe_port(), self.log_path))
        except BaseException:
            # A failed start must not leave the Host child alive without a usable record.
            _stop_pid(process.pid)
            self.pid_file.unlink(missing_ok=True)
            raise

    def wait_ready(self, timeout=READINESS_TIMEOUT_SECONDS, poll=0.2):
        deadline = time.monotonic() + float(timeout)
        last = {}
        while time.monotonic() < deadline:
            record = self._record() or {}
            if record.get("pid") and not _pid_alive(record["pid"]):
                raise HostError("host_exited", "see %s" % self.log_path)
            last = probe_readiness(self.probe_port())
            if last.get("ready") is True or last.get("state") == "HEALTHY":
                return last
            time.sleep(poll)
        raise HostError("host_not_ready", "last=%s" % json.dumps(last)[:200])

    def status(self):
        record = self._record() or {}
        pid = record.get("pid")
        alive = self.running()
        value = {"outcome": "ok", "running": alive, "pid": pid,
                 "probe_port": record.get("probe_port"),
                 "log": record.get("log") or str(self.log_path)}
        if alive:
            value["readiness"] = probe_readiness(self.probe_port())
            value["journal"] = journal_summary(self.config()["host"]["sqlite_path"])
        return value

    def stop(self, timeout=STOP_TIMEOUT_SECONDS):
        record = self._record() or {}
        pid = record.get("pid")
        if not pid or not _pid_alive(pid):
            self.pid_file.unlink(missing_ok=True)
            return {"outcome": "ok", "stopped": False}
        if not process_identity.matches(pid, record, self.binary, str(self.config_path), allow_legacy=True):
            raise HostError("process_not_owned", "Recorded Host PID identity changed")
        try:
            if os.getpgid(pid) == int(pid):
                os.killpg(int(pid), signal.SIGTERM)
            else:
                os.kill(int(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                self.pid_file.unlink(missing_ok=True)
                return {"outcome": "ok", "stopped": True}
            time.sleep(0.1)
        try:
            if os.getpgid(pid) == int(pid):
                os.killpg(int(pid), signal.SIGKILL)
            else:
                os.kill(int(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        for _ in range(50):
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        if _pid_alive(pid):
            raise HostError("host_stop_failed", "Host process remains alive")
        self.pid_file.unlink(missing_ok=True)
        return {"outcome": "ok", "stopped": True, "forced": True}


def journal_summary(sqlite_path):
    path = Path(sqlite_path)
    if not path.is_file():
        return {"present": False, "path": str(path)}
    try:
        with sqlite3.connect(str(path)) as database:
            tables = {row[0] for row in database.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            value = {"present": True, "path": str(path), "tables": sorted(tables)}
            for table in ("command_journal", "managed_executions", "execution_observations"):
                if table in tables:
                    value[table] = database.execute(
                        "SELECT count(*) FROM %s" % table).fetchone()[0]
            return value
    except sqlite3.Error as error:
        return {"present": True, "path": str(path), "error": error.__class__.__name__}


def _pid_alive(pid):
    # kill(pid, 0) reports unreaped children as alive; a zombie is already stopped.
    alive = services.process_alive(int(pid))
    if not alive:
        services.reap(int(pid))
    return alive


def _probe_tcp(port, timeout=0.5):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# -- CLI -----------------------------------------------------------------------------------

def _installation(data_dir):
    from messaging import Installation  # noqa: PLC0415 - sibling module

    return Installation(data_dir)


def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    sub = parser.add_subparsers(dest="command", required=True)
    config = sub.add_parser("config", help="generate <data>/config/host.json")
    config.set_defaults(handler=None)
    for name in ("start", "stop", "status"):
        sub.add_parser(name).set_defaults(handler=name)
    wait = sub.add_parser("wait")
    wait.add_argument("--timeout", type=float, default=READINESS_TIMEOUT_SECONDS)
    wait.set_defaults(handler="wait")
    journal = sub.add_parser("journal")
    journal.set_defaults(handler="journal")
    doctor = sub.add_parser("doctor")
    doctor.set_defaults(handler="doctor")
    args = parser.parse_args(argv)
    try:
        installation = _installation(args.data_dir)
        if args.command == "config":
            _print({"outcome": "ok", **write_host_config(installation)})
        elif args.command == "doctor":
            value = {"outcome": "ok", "config": None, "packages": [], "checks": []}
            try:
                host = HostProcess(installation)
                value["config"] = str(host.config_path)
                value["packages"] = [package["plugin_type_id"]
                                     for package in load_packages(installation.data_dir)]
                value["checks"].append(
                    {"check": "host_binary",
                     "outcome": "ok" if host.binary.is_file() else "missing",
                     "path": str(host.binary)})
                value["checks"].append(
                    {"check": "host_config",
                     "outcome": "ok" if host.config_path.is_file() else "missing",
                     "path": str(host.config_path)})
            except HostError as error:
                value.update(error.as_dict())
                value["outcome"] = "degraded"
            _print(value)
        else:
            host = HostProcess(installation)
            if args.command == "start":
                started = host.start()
                started["readiness"] = host.wait_ready()
                _print(started)
            elif args.command == "stop":
                _print(host.stop())
            elif args.command == "wait":
                _print(host.wait_ready(args.timeout))
            elif args.command == "journal":
                _print({"outcome": "ok",
                        "journal": journal_summary(host.config()["host"]["sqlite_path"])})
            else:
                _print(host.status())
    except HostError as error:
        _print(error.as_dict())
        return 1
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        stable = getattr(error, "as_dict", None)
        if callable(stable) and hasattr(error, "code"):
            _print(stable())
        else:
            _print({"outcome": "failed", "code": "INTERNAL",
                    "detail": error.__class__.__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
