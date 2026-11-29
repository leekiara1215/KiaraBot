#!/usr/bin/env python3
"""NoneBot adapter process launcher for the desktop trial stack.

The adapter is a real ``python -m kiarabot_adapter_nonebot`` child process; this module only
performs deployment work around it:

* inject the frozen P07 environment variables from the W2-01 installation
  (``BRIDGE_ENDPOINT``/``BRIDGE_CA_FILE``/``BRIDGE_BOOTSTRAP_CREDENTIAL_FILE``/
  ``ADAPTER_INSTANCE_ID``/``ACCOUNT_ID``/``ONEBOT_SELF_ID``/``ONEBOT_WS_URL``/
  ``ONEBOT_ACCESS_TOKEN``/``OUTBOX_PATH``/``HEALTH_PORT``);
* keep every secret out of argv and logs: the bootstrap credential is a Control-delivered 0600
  file read by the adapter itself, and the OneBot token is read from a 0600 file into the child
  environment only (never printed, never in the command line);
* probe *real* readiness (``GET /health/ready`` on the adapter health port) instead of sleeping;
* stop the owned process tree (SIGTERM -> bounded wait -> SIGKILL) and report the fact.

The module is usable without the desktop installation for loopback harnesses by constructing
:class:`AdapterConfig` directly (see ``scripts/desktop/tests/e2e_fake_onebot.py``).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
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
DEFAULT_PYTHON = (REPO_ROOT / "python" / "bin" / "python3" if (REPO_ROOT / "release.json").is_file()
                  else REPO_ROOT / "adapters" / "nonebot" / ".venv" / "bin" / "python")
ADAPTER_PACKAGE = REPO_ROOT / "adapters" / "nonebot"
ADAPTER_SOURCE = ADAPTER_PACKAGE / "src"
SDK_GENERATED = REPO_ROOT / "sdk" / "python" / "build" / "generated"

FORBIDDEN_CHILD_ENV_PREFIXES = ("BRIDGE_", "ADAPTER_", "ACCOUNT_", "OUTBOX_", "HEALTH_",
                                "ONEBOT_", "PYTHON", "PLUGIN_", "KIARABOT_", "P06G_", "PG", "DYLD_", "LD_")
READINESS_TIMEOUT_SECONDS = 40.0
STOP_TIMEOUT_SECONDS = 12.0
LOG_TAIL_BYTES = 4096


class AdapterError(Exception):
    """Stable adapter deployment failure (local code, never a fabricated wire success)."""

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


def _require_private_file(path, label, maximum=4096):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise AdapterError("missing_%s" % label, str(path)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise AdapterError("%s_not_regular" % label, str(path))
    if info.st_uid != os.getuid() or (info.st_mode & 0o077):
        raise AdapterError("%s_not_private" % label, str(path))
    if not 0 < info.st_size <= maximum:
        raise AdapterError("%s_size_invalid" % label, str(path))
    return path


def read_onebot_token(path):
    path = _require_private_file(path, "onebot_token_file", maximum=1024)
    token = path.read_text(encoding="utf-8").strip()
    if not token or len(token) > 512:
        raise AdapterError("onebot_token_invalid", str(path))
    return token


def _ensure_private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise AdapterError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise AdapterError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)
    return path


class AdapterConfig:
    """Everything needed to start one adapter process. Secrets stay in memory/0600 files."""

    def __init__(self, *, adapter_instance_id, account_id, bridge_endpoint, ca_file,
                 bootstrap_file, onebot_ws_url, onebot_token, onebot_self_id, outbox_path,
                 health_port, python=None, data_dir=None, log_path=None, server_name=None):
        for label, value in (("adapter_instance_id", adapter_instance_id),
                             ("account_id", account_id)):
            if not isinstance(value, str) or not value:
                raise AdapterError("invalid_%s" % label)
        if not onebot_ws_url.startswith(("ws://", "wss://")):
            raise AdapterError("invalid_onebot_ws_url", onebot_ws_url)
        if not onebot_token or len(onebot_token) > 512:
            raise AdapterError("invalid_onebot_token")
        if not onebot_self_id:
            raise AdapterError("invalid_onebot_self_id")
        self.adapter_instance_id = adapter_instance_id
        self.account_id = account_id
        self.bridge_endpoint = bridge_endpoint
        self.ca_file = str(ca_file)
        self.bootstrap_file = str(bootstrap_file)
        self.onebot_ws_url = onebot_ws_url
        self.onebot_token = onebot_token
        self.onebot_self_id = str(onebot_self_id)
        self.outbox_path = str(outbox_path)
        self.health_port = int(health_port)
        self.python = Path(python or DEFAULT_PYTHON)
        self.data_dir = Path(data_dir) if data_dir else None
        self.log_path = Path(log_path) if log_path else None
        self.server_name = server_name
        if not 0 < self.health_port < 65536:
            raise AdapterError("invalid_health_port")
        if not self.python.is_file():
            raise AdapterError("adapter_python_missing", str(self.python))

    def __repr__(self):
        # Never include the token or credential path content in reprs.
        return "AdapterConfig(adapter=%r, account=%r, bridge=%r, health_port=%d)" % (
            self.adapter_instance_id, self.account_id, self.bridge_endpoint, self.health_port)

    @classmethod
    def from_installation(cls, installation, *, adapter_instance_id, account_id,
                          onebot_ws_url, onebot_token_file, onebot_self_id,
                          health_port=None, outbox_path=None):
        from messaging import _require_owner_directory  # noqa: PLC0415 - sibling module

        credentials = Path(installation.credentials_dir)
        _require_owner_directory(credentials)
        bootstrap_file = credentials / (adapter_instance_id + ".bootstrap")
        if not bootstrap_file.is_file():
            raise AdapterError(
                "bootstrap_credential_missing",
                "binding delivery has not installed %s" % bootstrap_file,
            )
        _require_private_file(bootstrap_file, "bootstrap_credential")
        token = read_onebot_token(onebot_token_file)
        data_dir = Path(installation.data_dir)
        adapter_dir = _ensure_private_directory(
            data_dir / "adapters" / adapter_instance_id
        )
        if outbox_path is None:
            outbox_path = adapter_dir / "outbox.db"
        if health_port is None:
            health_port = _recorded_health_port(data_dir, adapter_instance_id)
        log_dir = _ensure_private_directory(data_dir / "logs")
        return cls(
            adapter_instance_id=adapter_instance_id, account_id=account_id,
            bridge_endpoint=installation.runtime_bridge_endpoint,
            ca_file=installation.ca_file, bootstrap_file=bootstrap_file,
            onebot_ws_url=onebot_ws_url, onebot_token=token,
            onebot_self_id=onebot_self_id, outbox_path=outbox_path,
            health_port=health_port, python=DEFAULT_PYTHON,
            data_dir=data_dir, log_path=log_dir / ("adapter-%s.log" % adapter_instance_id),
        )

    def child_environment(self):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(FORBIDDEN_CHILD_ENV_PREFIXES)}
        environment.update({
            "BRIDGE_ENDPOINT": self.bridge_endpoint,
            "BRIDGE_CA_FILE": self.ca_file,
            "BRIDGE_BOOTSTRAP_CREDENTIAL_FILE": self.bootstrap_file,
            "ADAPTER_INSTANCE_ID": self.adapter_instance_id,
            "ACCOUNT_ID": self.account_id,
            "ONEBOT_SELF_ID": self.onebot_self_id,
            "ONEBOT_WS_URL": self.onebot_ws_url,
            "ONEBOT_ACCESS_TOKEN": self.onebot_token,
            "OUTBOX_PATH": self.outbox_path,
            "HEALTH_PORT": str(self.health_port),
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": os.pathsep.join(str(path) for path in (ADAPTER_SOURCE, SDK_GENERATED)),
        })
        if self.server_name:
            environment["BRIDGE_SERVER_NAME"] = self.server_name
        return environment

    def as_dict(self):
        return {
            "adapter_instance_id": self.adapter_instance_id,
            "account_id": self.account_id,
            "bridge_endpoint": self.bridge_endpoint,
            "ca_file": self.ca_file,
            "bootstrap_file": self.bootstrap_file,
            "onebot_ws_url": self.onebot_ws_url,
            "onebot_self_id": self.onebot_self_id,
            "outbox_path": self.outbox_path,
            "health_port": self.health_port,
            "python": str(self.python),
            "log_path": None if self.log_path is None else str(self.log_path),
        }


def _recorded_health_port(data_dir, adapter_instance_id):
    path = Path(data_dir) / "run" / ("adapter-%s.json" % adapter_instance_id)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        port = int(document["health_port"])
        if 0 < port < 65536:
            return port
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return free_loopback_port()


def probe_readiness(port, timeout=1.5):
    """True readiness from the adapter health endpoint (200 + ``state == READY``).

    The adapter answers ``503 {"state": "NOT_READY", "components": {...}}`` while it is still
    connecting; ``ready`` is derived from the body, never from a bare HTTP 200 of any route.
    """
    def decode(raw, status):
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        body["status"] = status
        body["ready"] = status == 200 and body.get("state") == "READY"
        return body

    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:%d/health/ready" % int(port), timeout=timeout
        ) as response:
            return decode(response.read(), response.status)
    except urllib.error.HTTPError as error:
        try:
            raw = error.read()
        except OSError:
            raw = b""
        return decode(raw, error.code)
    except (OSError, urllib.error.URLError, ValueError) as error:
        return {"ready": False, "error": error.__class__.__name__}


class AdapterProcess:
    """Owned adapter child process with a pid record and bounded stop."""

    def __init__(self, config):
        self.config = config
        self.data_dir = config.data_dir or (REPO_ROOT / "data" / "desktop")
        self.pid_file = (Path(self.data_dir) / "run"
                         / ("adapter-%s.json" % config.adapter_instance_id))
        self.process = None

    # -- state ---------------------------------------------------------------------------
    def _record(self):
        try:
            return json.loads(self.pid_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write_record(self):
        document = dict(self.config.as_dict())
        document.update({"pid": self.process.pid,
                         "started_at_ms": int(time.time() * 1000),
                         "pid_start_unix": services.process_start_unix(self.process.pid),
                         "state": "running"})
        _ensure_private_directory(self.pid_file.parent)
        _write_private_json(self.pid_file, document)

    def recorded_pid(self):
        record = self._record()
        return record.get("pid") if isinstance(record, dict) else None

    def running(self):
        pid = self.recorded_pid()
        return bool(pid) and process_identity.matches(pid, self._record() or {}, self.config.python,
                                                      "kiarabot_adapter_nonebot")

    # -- lifecycle -----------------------------------------------------------------------
    def start(self):
        if self.running():
            raise AdapterError("adapter_already_running", "pid %s" % self.recorded_pid())
        log_path = self.config.log_path
        if log_path is None:
            log_path = Path(self.data_dir) / "logs" / (
                "adapter-%s.log" % self.config.adapter_instance_id)
        _ensure_private_directory(Path(log_path).parent)
        descriptor = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            log_stream = os.fdopen(descriptor, "wb")
        except BaseException:
            os.close(descriptor)
            raise
        try:
            self.process = subprocess.Popen(
                [str(self.config.python), "-B", "-s", "-m", "kiarabot_adapter_nonebot"],
                cwd=str(ADAPTER_PACKAGE), env=self.config.child_environment(),
                stdin=subprocess.DEVNULL, stdout=log_stream, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_stream.close()
        try:
            self._write_record()
        except BaseException:
            # Never leak a child whose pid record could not be persisted.
            try:
                if os.getpgid(self.process.pid) == self.process.pid:
                    os.killpg(self.process.pid, signal.SIGTERM)
                else:
                    self.process.terminate()
            except (ProcessLookupError, PermissionError, OSError):
                pass
            raise
        return {"outcome": "ok", "pid": self.process.pid,
                "health_port": self.config.health_port, "log": str(log_path)}

    def wait_ready(self, timeout=READINESS_TIMEOUT_SECONDS, poll=0.2):
        deadline = time.monotonic() + float(timeout)
        last = {}
        while time.monotonic() < deadline:
            if not self.running():
                raise AdapterError("adapter_exited", "see %s" % self.config.log_path)
            last = probe_readiness(self.config.health_port)
            if last.get("ready") is True:
                return last
            time.sleep(poll)
        raise AdapterError(
            "adapter_not_ready",
            "readiness timeout; last=%s log=%s" % (json.dumps(last)[:200],
                                                   self.config.log_path))

    def status(self):
        record = self._record() or {}
        pid = record.get("pid")
        alive = bool(pid) and _pid_alive(pid)
        value = {"outcome": "ok", "running": alive, "pid": pid,
                 "health_port": record.get("health_port") or self.config.health_port,
                 "log": record.get("log") or str(self.config.log_path)}
        if alive:
            value["readiness"] = probe_readiness(value["health_port"])
        return value

    def stop(self, timeout=STOP_TIMEOUT_SECONDS):
        pid = self.recorded_pid()
        if not pid:
            return {"outcome": "ok", "stopped": False, "detail": "no recorded pid"}
        if not _pid_alive(pid):
            self.pid_file.unlink(missing_ok=True)
            return {"outcome": "ok", "stopped": False, "detail": "process already gone"}
        if not process_identity.matches(pid, self._record() or {}, self.config.python,
                                        "kiarabot_adapter_nonebot"):
            raise AdapterError("process_not_owned", "Recorded adapter PID identity changed")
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
                self._scan_log_for_secrets()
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
        if self.process is not None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if _pid_alive(pid):
            raise AdapterError("adapter_stop_failed", "Adapter process remains alive")
        self.pid_file.unlink(missing_ok=True)
        return {"outcome": "ok", "stopped": True, "forced": True}

    def _scan_log_for_secrets(self):
        log_path = self.config.log_path
        if log_path is None or not Path(log_path).is_file():
            return
        tail = Path(log_path).read_bytes()[-65536:]
        if self.config.onebot_token.encode() in tail:
            raise AdapterError("secret_leaked_to_log", "onebot token found in adapter log")
        try:
            credential = Path(self.config.bootstrap_file).read_text(encoding="utf-8").strip()
        except OSError:
            return
        if credential and credential.encode() in tail:
            raise AdapterError("secret_leaked_to_log", "bootstrap credential found in log")


def _pid_alive(pid):
    # kill(pid, 0) reports unreaped children as alive; a zombie is already stopped.
    alive = services.process_alive(int(pid))
    if not alive:
        services.reap(int(pid))
    return alive


def _write_private_json(path, document):
    path = Path(path)
    temporary = path.parent / (".adapter-%s" % os.urandom(6).hex())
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


# -- CLI -----------------------------------------------------------------------------------

def _build_config(args):
    if args.bootstrap_file or args.bridge_endpoint:
        missing = [name for name in ("bootstrap_file", "bridge_endpoint", "ca_file",
                                     "onebot_ws_url", "onebot_token_file")
                   if not getattr(args, name)]
        if missing:
            raise AdapterError("loopback_config_incomplete", "missing: " + ",".join(missing))
        if not args.adapter_instance_id or not args.account_id:
            raise AdapterError("loopback_config_incomplete",
                               "--adapter-instance-id/--account-id required")
        token = read_onebot_token(args.onebot_token_file)
        data_dir = Path(args.data_dir or (REPO_ROOT / "data" / "desktop"))
        adapter_dir = _ensure_private_directory(data_dir / "adapters" / args.adapter_instance_id)
        return AdapterConfig(
            adapter_instance_id=args.adapter_instance_id, account_id=args.account_id,
            bridge_endpoint=args.bridge_endpoint, ca_file=args.ca_file,
            bootstrap_file=args.bootstrap_file, onebot_ws_url=args.onebot_ws_url,
            onebot_token=token, onebot_self_id=args.self_id,
            outbox_path=args.outbox_path or adapter_dir / "outbox.db",
            health_port=args.health_port or free_loopback_port(),
            python=args.python, data_dir=data_dir,
            log_path=(data_dir / "logs" / ("adapter-%s.log" % args.adapter_instance_id)),
        )
    from messaging import Installation  # noqa: PLC0415 - sibling module

    installation = Installation(args.data_dir)
    if not args.adapter_instance_id or not args.account_id or not args.onebot_ws_url:
        raise AdapterError(
            "config_incomplete",
            "--adapter-instance-id/--account-id/--onebot-ws-url required",
        )
    if not args.onebot_token_file:
        raise AdapterError("onebot_token_file_required",
                           "--onebot-token-file is required (never pass the token directly)")
    return AdapterConfig.from_installation(
        installation, adapter_instance_id=args.adapter_instance_id, account_id=args.account_id,
        onebot_ws_url=args.onebot_ws_url, onebot_token_file=args.onebot_token_file,
        onebot_self_id=args.self_id or "0", health_port=args.health_port,
        outbox_path=args.outbox_path,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    parser.add_argument("--adapter-instance-id")
    parser.add_argument("--account-id")
    parser.add_argument("--onebot-ws-url")
    parser.add_argument("--onebot-token-file")
    parser.add_argument("--self-id")
    parser.add_argument("--health-port", type=int)
    parser.add_argument("--outbox-path")
    parser.add_argument("--python", default=str(DEFAULT_PYTHON))
    # Loopback-harness overrides: bypass the desktop installation discovery entirely.
    parser.add_argument("--bridge-endpoint")
    parser.add_argument("--ca-file")
    parser.add_argument("--bootstrap-file")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--no-wait", action="store_true")
    start.add_argument("--timeout", type=float, default=READINESS_TIMEOUT_SECONDS)
    sub.add_parser("stop")
    sub.add_parser("status")
    wait = sub.add_parser("wait")
    wait.add_argument("--timeout", type=float, default=READINESS_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    try:
        config = _build_config(args)
        process = AdapterProcess(config)
        if args.command == "start":
            output = process.start()
            if not args.no_wait:
                output["readiness"] = process.wait_ready(args.timeout)
            print(json.dumps(output, indent=2, sort_keys=True))
        elif args.command == "stop":
            print(json.dumps(process.stop(), indent=2, sort_keys=True))
        elif args.command == "wait":
            print(json.dumps(process.wait_ready(args.timeout), indent=2, sort_keys=True))
        else:
            print(json.dumps(process.status(), indent=2, sort_keys=True))
    except AdapterError as error:
        print(json.dumps(error.as_dict(), indent=2, sort_keys=True))
        return 1
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        print(json.dumps({"outcome": "failed", "code": "INTERNAL",
                          "detail": error.__class__.__name__}, indent=2), file=sys.stdout)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
