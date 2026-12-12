#!/usr/bin/env python3
"""W3-02 real-stack chain supervisor: fake OneBot / NapCat + real adapter + external plugin.

Unlike ``tests/e2e_fake_onebot.py`` (which uses bridge *fixtures*), this module drives the real
target stack:

    fake OneBot WS  <->  real adapter process  <->  real Runtime AdapterBridge (TLS)
                                                          ^
    real local-reply plugin <-> real SDK Runner <-> real Runtime PluginBridge (TLS) -> Action

and, for NapCat mode, the same chain points the adapter at a real NapCat OneBot WebSocket.

Design constraints (W3-02 task + gap report):

* product path only: identities/credentials come from ``provision.py`` (Control API + official
  offline assignment tool); this module never writes Runtime rows or fabricates deliveries;
* the externally-managed (``externally_managed=True``) plugin instance is deliberate: the plugin
  process is started here as the deployment operator would, bypassing the current Runtime->Host
  deployment mapping gap (G5) while exercising the real PluginBridge;
* secrets never reach argv/stdout/logs: the OneBot token is a 0600 file, the plugin bootstrap
  credential is read from its 0600 delivery file into the child environment only;
* failures carry stable codes + bounded redacted log tails; a lost/UNKNOWN response is never
  blindly resent.

Run: ``python3 scripts/desktop/chain.py up|down|status|e2e|napcat [--data-dir ...]``.
The script re-executes itself with the locked Adapter interpreter (which has ``websockets``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "desktop"
DEFAULT_PLUGIN_ROOT = REPO_ROOT / "plugins" / "local-reply"
DEFAULT_NAPCAT_DIR = REPO_ROOT / "data" / "napcat-qq"
ADAPTER_VENV_PYTHON = REPO_ROOT / "adapters" / "nonebot" / ".venv" / "bin" / "python"
SDK_PYTHON = REPO_ROOT / "sdk" / "python" / ".venv" / "bin" / "python"
SDK_SOURCE = REPO_ROOT / "sdk" / "python" / "src"
SDK_GENERATED = REPO_ROOT / "sdk" / "python" / "build" / "generated"
ADAPTER_SOURCE = REPO_ROOT / "adapters" / "nonebot" / "src"

REPLY_PREFIX = "收到："
DEFAULT_MESSAGE_TEXT = "hello-desktop-w3"
FAKE_SELF_ID = "10001"
TRIAL_GROUP_ID = "20001"
TRIAL_USER_ID = "10002"
PROCESS_RECORD_NAME = "trial-chain.json"


class ChainError(Exception):
    """Stable chain failure with an operator-facing code."""

    def __init__(self, code, detail="", *, status=None, request_id=None):
        self.code = code
        self.detail = detail
        self.status = status
        self.request_id = request_id
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        if self.status is not None:
            value["status"] = self.status
        if self.request_id:
            value["request_id"] = self.request_id
        return value


# -- interpreter bootstrap / paths ---------------------------------------------------------

def _with_paths(environment):
    existing = environment.get("PYTHONPATH", "")
    parts = [str(SDK_GENERATED), str(SDK_SOURCE), str(ADAPTER_SOURCE)]
    environment["PYTHONPATH"] = os.pathsep.join(parts + ([existing] if existing else []))
    return environment


def _ensure_interpreter():
    try:
        import websockets  # noqa: F401
        return
    except ImportError:
        if not ADAPTER_VENV_PYTHON.is_file():
            raise SystemExit("adapter venv missing: %s" % ADAPTER_VENV_PYTHON)
        environment = _with_paths(dict(os.environ))
        os.execve(str(ADAPTER_VENV_PYTHON),
                  [str(ADAPTER_VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]],
                  environment)


if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

import adapter as adapter_module  # noqa: E402
import messaging  # noqa: E402
import napcat as napcat_module  # noqa: E402
import plugin as plugin_module  # noqa: E402
import provision as provision_module  # noqa: E402


# -- small helpers -------------------------------------------------------------------------

def _ensure_private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ChainError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise ChainError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)
    return path


def _write_private_json(path, document):
    path = Path(path)
    _ensure_private_directory(path.parent)
    temporary = path.parent / (".chain-%s" % secrets.token_hex(8))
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


def _read_private_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _stop_pid(pid, timeout=10.0):
    if not pid or not _pid_alive(pid):
        return False
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        try:
            if os.getpgid(int(pid)) == int(pid):
                os.killpg(int(pid), signal_number)
            else:
                os.kill(int(pid), signal_number)
        except (ProcessLookupError, PermissionError, OSError):
            return False
        deadline = time.monotonic() + (timeout if signal_number == signal.SIGTERM else 3.0)
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                return True
            time.sleep(0.1)
    return not _pid_alive(pid)


def _log_tail(path, limit=2000):
    try:
        data = Path(path).read_bytes()[-limit:]
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _tcp_probe(port, timeout=0.3):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# -- fake OneBot platform (background asyncio thread) --------------------------------------

def message_event(message_id, text, group_id=TRIAL_GROUP_ID, user_id=TRIAL_USER_ID,
                  self_id=FAKE_SELF_ID):
    now = int(time.time())
    return {
        "time": now, "self_id": int(self_id), "post_type": "message",
        "message_type": "group", "sub_type": "normal", "message_id": message_id,
        "group_id": str(group_id), "user_id": str(user_id), "raw_message": text, "font": 0,
        "sender": {"user_id": int(user_id), "nickname": "trial-user"},
        "message": [{"type": "text", "data": {"text": text}}],
        "original_message": [{"type": "text", "data": {"text": text}}],
    }


class FakeOneBot:
    """Loopback OneBot V11 forward WebSocket platform in a dedicated asyncio thread."""

    def __init__(self, token_file, self_id=FAKE_SELF_ID):
        self.token = Path(token_file).read_text(encoding="utf-8").strip()
        self.self_id = str(self_id)
        self.calls = []
        self.connections = 0
        self.port = 0
        self._sockets = []
        self._ready = threading.Event()
        self._stop = None
        self._loop = None
        self._thread = None

    # -- thread lifecycle ---------------------------------------------------------------
    def start(self, timeout=15.0):
        self._thread = threading.Thread(target=self._thread_main, name="fake-onebot",
                                        daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout) or not self.port:
            raise ChainError("fake_onebot_start_failed")
        return self.port

    def _thread_main(self):
        from websockets.asyncio.server import serve

        async def handler(socket):
            headers = socket.request.headers
            if headers.get("Authorization") != "Bearer " + self.token:
                await socket.close(code=1008)
                return
            self.connections += 1
            self._sockets.append(socket)
            await socket.send(json.dumps({
                "time": int(time.time()), "self_id": int(self.self_id),
                "post_type": "meta_event", "meta_event_type": "lifecycle",
                "sub_type": "connect"}))
            try:
                async for encoded in socket:
                    call = json.loads(encoded)
                    self.calls.append(call)
                    await socket.send(json.dumps(self._answer(call)))
            except Exception:  # noqa: BLE001 - platform disconnect is part of the flow
                pass
            finally:
                if socket in self._sockets:
                    self._sockets.remove(socket)

        async def main():
            self._loop = asyncio.get_running_loop()
            self._stop = asyncio.Event()
            server = await serve(handler, "127.0.0.1", 0, max_size=1 << 20)
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stop.wait()
            server.close()
            await server.wait_closed()

        try:
            asyncio.run(main())
        except Exception:  # noqa: BLE001 - surfaced to the caller via start()
            self._ready.set()

    def _answer(self, call):
        kind = call.get("action")
        echo = call.get("echo")
        if kind == "get_login_info":
            data = {"user_id": int(self.self_id), "nickname": "fake-onebot"}
        elif kind == "get_status":
            data = {"online": True, "good": True}
        elif kind == "get_version_info":
            data = {"app_name": "fake-onebot", "app_version": "1", "protocol_version": "v11"}
        elif kind in ("send_group_msg", "send_private_msg"):
            data = {"message_id": 9000 + len(call.get("params") or {})}
        else:
            return {"status": "failed", "retcode": 1404, "data": None,
                    "message": "unsupported_action", "echo": echo}
        return {"status": "ok", "retcode": 0, "data": data, "echo": echo}

    # -- cross-thread API ----------------------------------------------------------------
    def send_event(self, event, timeout=10.0):
        if self._loop is None or self._stop is None:
            raise ChainError("fake_onebot_not_running")

        async def push():
            sent = 0
            for socket in list(self._sockets):
                try:
                    await socket.send(json.dumps(event))
                    sent += 1
                except Exception:  # noqa: BLE001 - stale socket
                    if socket in self._sockets:
                        self._sockets.remove(socket)
            return sent

        return asyncio.run_coroutine_threadsafe(push(), self._loop).result(timeout=timeout)

    def action_calls(self):
        return [call for call in self.calls
                if call.get("action") in ("send_group_msg", "send_private_msg")]

    def stop(self):
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(timeout=5)


def _reply_text(call):
    message = (call.get("params") or {}).get("message")
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return "".join(
            str((segment.get("data") or {}).get("text", ""))
            for segment in message
            if isinstance(segment, dict) and segment.get("type") == "text"
        )
    return ""


# -- chain supervisor ----------------------------------------------------------------------

class Chain:
    def __init__(self, data_dir=None):
        self.installation = messaging.Installation(data_dir)
        self.data_dir = Path(self.installation.data_dir)
        self.state = provision_module.TrialState(self.data_dir).document
        self.run_dir = _ensure_private_directory(self.data_dir / "run")
        self.chain_dir = _ensure_private_directory(self.data_dir / "chain")
        self.record_path = self.run_dir / PROCESS_RECORD_NAME
        self.process_record = _read_private_json(self.record_path) or {}
        self.fake_onebot = None
        self.adapter = None
        self.plugin_process = None
        self.plugin_log = None

    def reload(self):
        """Re-read the provisioning state after provision.py created/updated it."""
        self.state = provision_module.TrialState(self.data_dir).document
        return self

    # -- ids ---------------------------------------------------------------------------
    def required(self, name):
        value = self.state.get(name)
        if not value:
            raise ChainError("provision_missing_%s" % name,
                             "run provision.py provision first")
        return value

    def plugin_root(self):
        return REPO_ROOT / "plugins" / (self.state.get("plugin_type_id") or "local-reply")

    def _write_record(self):
        self.process_record["updated_at_ms"] = int(time.time() * 1000)
        _write_private_json(self.record_path, self.process_record)

    def _verify_private_file(self, path, label):
        path = Path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise ChainError("%s_missing" % label, str(path)) from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ChainError("%s_not_regular" % label, str(path))
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ChainError("%s_not_private" % label, str(path))
        return path

    # -- fake platform ------------------------------------------------------------------
    def start_fake_onebot(self):
        token_file = self.chain_dir / "fake-onebot-token"
        if not token_file.is_file():
            descriptor = os.open(str(token_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(secrets.token_urlsafe(32) + "\n")
        self.fake_onebot = FakeOneBot(token_file)
        port = self.fake_onebot.start()
        self.process_record["fake_onebot"] = {"port": port, "token_file": str(token_file)}
        return "ws://127.0.0.1:%d" % port, token_file

    # -- real adapter -------------------------------------------------------------------
    def start_adapter(self, onebot_ws_url, token_file, self_id):
        config = adapter_module.AdapterConfig.from_installation(
            self.installation,
            adapter_instance_id=self.required("adapter_instance_id"),
            account_id=self.required("account_id"),
            onebot_ws_url=onebot_ws_url,
            onebot_token_file=token_file,
            onebot_self_id=self_id,
        )
        self.adapter = adapter_module.AdapterProcess(config)
        started = self.adapter.start()
        readiness = self.adapter.wait_ready(timeout=45.0)
        if readiness.get("ready") is not True:
            raise ChainError("adapter_not_ready", json.dumps(readiness)[:300])
        self.process_record["adapter"] = {
            "pid": started["pid"], "health_port": started["health_port"],
            "log": str(config.log_path)}
        self._write_record()  # persist before the next child so a crash still leaves a cleanup hint
        return {"pid": started["pid"], "readiness": readiness}

    # -- real external SDK plugin -------------------------------------------------------
    def plugin_environment(self):
        instance_id = self.required("instance_id")
        credential_path = self._verify_private_file(
            Path(self.installation.credentials_dir) / (instance_id + ".bootstrap"),
            "plugin_credential")
        credential = credential_path.read_text(encoding="utf-8").strip()
        if not credential:
            raise ChainError("plugin_credential_empty", str(credential_path))
        package = plugin_module.load_package(self.plugin_root())
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("PLUGIN_", "KIARABOT_", "PYTHONPATH"))}
        environment.update({
            "PLUGIN_CORE_ENDPOINT": self.installation.runtime_bridge_endpoint,
            "PLUGIN_TLS_ROOT": str(self.installation.ca_file),
            "PLUGIN_INSTANCE_ID": instance_id,
            "PLUGIN_IO_TIMEOUT": "5",
            "PLUGIN_HOOK_TIMEOUT": "45",
            "PLUGIN_HEARTBEAT_INTERVAL": "5",
            "PLUGIN_RETRY_DELAY": "0.5",
            "KIARABOT_PLUGIN_BOOTSTRAP": credential,
            "PYTHONPATH": os.pathsep.join([str(SDK_SOURCE), str(SDK_GENERATED),
                                           str(package.root)]),
            "PYTHONUNBUFFERED": "1",
        })
        return environment

    def start_plugin(self):
        if not SDK_PYTHON.is_file():
            raise ChainError("sdk_python_missing", str(SDK_PYTHON))
        package = plugin_module.load_package(self.plugin_root())
        log_path = self.data_dir / "logs" / "trial-plugin.log"
        _ensure_private_directory(log_path.parent)
        descriptor = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(descriptor, 0o600)
        log_stream = os.fdopen(descriptor, "wb")
        try:
            self.plugin_process = subprocess.Popen(
                [str(SDK_PYTHON), "-m", "kiarabot_sdk",
                 "--manifest", str(package.root / "plugin.json")],
                cwd=str(REPO_ROOT), env=self.plugin_environment(),
                stdin=subprocess.DEVNULL, stdout=log_stream, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_stream.close()
        self.plugin_log = log_path
        self.process_record["plugin"] = {"pid": self.plugin_process.pid,
                                         "log": str(log_path),
                                         "instance_id": self.required("instance_id")}
        self._write_record()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.plugin_process.poll() is not None:
                raise ChainError("plugin_process_exited",
                                 "rc=%s log=%s" % (self.plugin_process.returncode,
                                                   _log_tail(log_path, 600)))
            time.sleep(0.1)
        return {"pid": self.plugin_process.pid, "log": str(log_path)}

    # -- message loop -------------------------------------------------------------------
    def inject_and_wait_reply(self, onebot, text=DEFAULT_MESSAGE_TEXT, timeout=45.0,
                              max_attempts=3):
        group_id = str(self.state.get("trial_group_id") or TRIAL_GROUP_ID)
        attempts = []
        for attempt in range(1, max_attempts + 1):
            message_id = int(time.time() * 1000) % 2_000_000_000 + attempt
            body = "%s-%d" % (text, attempt) if max_attempts > 1 else text
            sent = onebot.send_event(message_event(message_id, body, group_id=group_id))
            attempts.append({"attempt": attempt, "message_id": message_id, "text": body,
                             "platform_connections": sent})
            if sent < 1:
                time.sleep(1.0)
                continue
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if onebot.action_calls():
                    replies = onebot.action_calls()
                    latest = replies[-1]
                    return {"attempt": attempt, "message_id": message_id, "reply": latest,
                            "reply_text": _reply_text(latest), "replies": len(replies),
                            "attempts": attempts}
                if self.plugin_process is not None and self.plugin_process.poll() is not None:
                    raise ChainError(
                        "plugin_process_exited",
                        "rc=%s log=%s" % (self.plugin_process.returncode,
                                          _log_tail(self.plugin_log, 600)))
                if self.adapter is not None and not self.adapter.running():
                    raise ChainError(
                        "adapter_exited",
                        "log=%s" % _log_tail(
                            (self.process_record.get("adapter") or {}).get("log", ""), 600))
                time.sleep(0.05)
        raise ChainError(
            "reply_not_observed",
            "no reply after %d attempts; adapter=%s plugin_alive=%s logs=%s"
            % (len(attempts),
               json.dumps(self.adapter.status())[:300] if self.adapter else None,
               self.plugin_process.poll() is None if self.plugin_process else None,
               _log_tail(self.plugin_log, 500)))

    # -- lifecycle ----------------------------------------------------------------------
    def up(self, *, source="fake", start_stack=True, provision_if_needed=False,
           platform_account_id=None, adapter_only=False):
        if start_stack:
            provision_module.StackControl(self.data_dir).ensure_started()
        if provision_if_needed:
            provision_module.Provisioner(self.data_dir).run(
                platform_account_id or self.state.get("platform_account_id") or FAKE_SELF_ID,
                str(self.plugin_root()), adapter_only=adapter_only)
            self.reload()
        if source == "fake":
            onebot_ws, token_file = self.start_fake_onebot()
            self_id = str(self.state.get("platform_account_id") or FAKE_SELF_ID)
        else:
            info = self.napcat_info()
            if info is None or info.get("online") is not True:
                raise ChainError("napcat_login_required",
                                 "run chain.py napcat and scan the QR code first")
            onebot_ws = napcat_module.ONEBOT_WS_URL
            token_file = napcat_module.NapCatState(DEFAULT_NAPCAT_DIR).onebot_token_file
            self._verify_private_file(token_file, "napcat_onebot_token")
            self_id = str(info["account"])
        adapter = self.start_adapter(onebot_ws, token_file, self_id)
        plugin = None if adapter_only else self.start_plugin()
        self.process_record.update({"source": source,
                                    "platform_account_id": self.state.get(
                                        "platform_account_id")})
        self._write_record()
        return {"outcome": "ok", "source": source, "onebot_ws_url": onebot_ws,
                "adapter_only": adapter_only,
                "adapter": adapter, "plugin": plugin,
                "account_id": self.state.get("account_id"),
                "installation_id": self.state.get("installation_id"),
                "instance_id": self.state.get("instance_id"),
                "adapter_instance_id": self.state.get("adapter_instance_id")}

    def down(self):
        """Best-effort cleanup of every process this chain created; never raises."""
        stopped = {}
        record = dict(self.process_record or _read_private_json(self.record_path) or {})
        if self.adapter is not None:
            try:
                stopped["adapter"] = self.adapter.stop()
            except Exception as error:  # noqa: BLE001 - cleanup continues
                stopped["adapter"] = {"error": error.__class__.__name__}
                self.adapter = None
        adapter_pid = (record.get("adapter") or {}).get("pid")
        if adapter_pid and "adapter" not in stopped:
            stopped["adapter"] = {"stopped": _stop_pid(adapter_pid)}
        elif adapter_pid and not stopped.get("adapter", {}).get("stopped"):
            # AdapterProcess.stop may have dropped its record; sweep the recorded pid as a fallback.
            if _pid_alive(adapter_pid):
                stopped["adapter_pid_sweep"] = {"stopped": _stop_pid(adapter_pid)}
        plugin_pid = (record.get("plugin") or {}).get("pid")
        if plugin_pid:
            stopped["plugin"] = {"stopped": _stop_pid(plugin_pid)}
            if self.plugin_process is not None:
                try:
                    self.plugin_process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                self.plugin_process = None
        if self.fake_onebot is not None:
            try:
                self.fake_onebot.stop()
            finally:
                self.fake_onebot = None
        stopped["fake_onebot"] = {"stopped": True}
        if record:
            for key in ("adapter", "plugin", "fake_onebot"):
                record.pop(key, None)
            self.process_record = record
            try:
                self._write_record()
            except OSError:
                pass
        return {"outcome": "ok", "stopped": stopped}

    def status(self):
        record = _read_private_json(self.record_path) or self.process_record or {}
        value = {"outcome": "ok", "record": record,
                 "account_id": self.state.get("account_id"),
                 "installation_id": self.state.get("installation_id"),
                 "instance_id": self.state.get("instance_id"),
                 "adapter_instance_id": self.state.get("adapter_instance_id"),
                 "deliveries": {
                     "plugin": {"state": self.state.get("plugin_delivery_state"),
                                "credential_version":
                                    self.state.get("plugin_credential_version")},
                     "adapter": {"state": self.state.get("adapter_delivery_state"),
                                 "binding_version": self.state.get("adapter_binding_version")},
                 },
                 "processes": {}}
        adapter_record = record.get("adapter") or {}
        if adapter_record.get("health_port"):
            value["processes"]["adapter"] = {
                "pid": adapter_record.get("pid"),
                "running": _pid_alive(adapter_record.get("pid")),
                "readiness": adapter_module.probe_readiness(adapter_record["health_port"]),
                "log": adapter_record.get("log"),
            }
        plugin_record = record.get("plugin") or {}
        if plugin_record.get("pid"):
            value["processes"]["plugin"] = {
                "pid": plugin_record.get("pid"),
                "running": _pid_alive(plugin_record.get("pid")),
                "log": plugin_record.get("log"),
            }
        fake_record = record.get("fake_onebot") or {}
        if fake_record.get("port"):
            value["processes"]["fake_onebot"] = {
                "port": fake_record.get("port"), "running": _tcp_probe(fake_record["port"])}
        value["adapter_outbox"] = self._adapter_outbox_summary()
        return value

    def _adapter_outbox_summary(self):
        adapter_instance_id = self.state.get("adapter_instance_id")
        if not adapter_instance_id:
            return None
        path = self.data_dir / "adapters" / adapter_instance_id / "outbox.db"
        if not path.is_file():
            return {"present": False}
        import sqlite3
        try:
            with sqlite3.connect(str(path)) as database:
                rows = database.execute(
                    "SELECT status, count(*) FROM outbox GROUP BY status").fetchall()
            return {"present": True, "rows": {str(status): count for status, count in rows}}
        except sqlite3.Error as error:
            return {"present": True, "error": error.__class__.__name__}

    def wait_event_accepted(self, onebot, timeout=20.0, max_attempts=3):
        """Adapter-only mode: prove the event was accepted by the real Runtime AdapterBridge.

        The adapter outbox flips an event row to ``acked`` only after Runtime acknowledged
        persistence, so this is a real ingress proof without a plugin consumer.
        """
        attempts = []
        for attempt in range(1, max_attempts + 1):
            message_id = int(time.time() * 1000) % 2_000_000_000 + attempt
            body = "%s-event-%d" % (DEFAULT_MESSAGE_TEXT, attempt)
            sent = onebot.send_event(message_event(message_id, body))
            attempts.append({"attempt": attempt, "message_id": message_id, "text": body,
                             "platform_connections": sent})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                summary = self._adapter_outbox_summary()
                if summary and (summary.get("rows") or {}).get("acked", 0) >= 1:
                    return {"attempt": attempt, "message_id": message_id,
                            "outbox": summary, "attempts": attempts}
                if self.adapter is not None and not self.adapter.running():
                    raise ChainError("adapter_exited", "log=%s" % _log_tail(
                        (self.process_record.get("adapter") or {}).get("log", ""), 600))
                time.sleep(0.05)
        raise ChainError("event_not_accepted",
                         "adapter outbox never recorded an acked event: %s"
                         % json.dumps(self._adapter_outbox_summary()))

    def napcat_info(self):
        state = napcat_module.NapCatState(DEFAULT_NAPCAT_DIR)
        return napcat_module.onebot_diagnostics(state)


# -- NapCat mode ---------------------------------------------------------------------------

def napcat_flow(data_dir):
    state = napcat_module.NapCatState(DEFAULT_NAPCAT_DIR)
    setup = napcat_module.command_setup(state)
    status = napcat_module.command_status(state)
    result = {"outcome": "ok", "setup": setup, "status": status,
              "data_dir": str(data_dir)}
    if status.get("qq_online") is not True or not status.get("account"):
        result["state"] = "awaiting_user_login"
        result["instructions"] = [
            "1. 打开 %s" % setup["webui_url"],
            "2. WebUI 密码在 %s（0600，勿贴到聊天/日志）" % setup["webui_password_file"],
            "3. 用手机 QQ 扫码或完成设备验证（KiaraBot 不代扫、不保存 QQ 密码）",
            "4. 扫码后运行: python3 scripts/desktop/chain.py napcat --data-dir %s"
            % data_dir,
            "5. 用真实 QQ 号 provision: python3 scripts/desktop/provision.py provision "
            "--platform-account-id <self_id> --data-dir %s" % data_dir,
        ]
        return result
    result["state"] = "qq_online"
    result["self_id"] = status["account"]
    result["nickname"] = status.get("nickname")
    result["next"] = ("python3 scripts/desktop/provision.py provision "
                      "--platform-account-id %s --data-dir %s"
                      % (status["account"], data_dir))
    return result


# -- CLI -----------------------------------------------------------------------------------

def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def _command_up(args):
    chain = Chain(args.data_dir)
    try:
        result = chain.up(source=args.source, start_stack=not args.no_start,
                          provision_if_needed=args.provision,
                          platform_account_id=args.platform_account_id)
    except BaseException:
        # A partially started chain must not keep the adapter/plugin alive.
        try:
            chain.down()
        finally:
            raise
    _print(result)


def _command_down(args):
    chain = Chain(args.data_dir)
    result = chain.down()
    stack = provision_module.StackControl(chain.data_dir)
    if stack.running():
        result["stack"] = "stopped"
        stack.stop()
    _print(result)


def _command_status(args):
    _print(Chain(args.data_dir).status())


def _command_e2e(args):
    chain = Chain(args.data_dir)
    started = time.monotonic()
    report = {"outcome": "ok"}
    try:
        report["provision"] = provision_module.Provisioner(chain.data_dir).run(
            args.platform_account_id, str(DEFAULT_PLUGIN_ROOT),
            adapter_only=args.adapter_only)
        chain.reload()
        report["up"] = chain.up(source="fake", start_stack=False,
                                adapter_only=args.adapter_only)
        if args.adapter_only:
            accepted = chain.wait_event_accepted(chain.fake_onebot, timeout=args.reply_timeout,
                                                 max_attempts=args.max_attempts)
            report["event_accepted"] = accepted
            report["closed_loop"] = False
            report["adapter_only_verified"] = True
            _print(report)
            return 0
        reply = chain.inject_and_wait_reply(chain.fake_onebot, text=args.text,
                                            timeout=args.reply_timeout,
                                            max_attempts=args.max_attempts)
        report["message"] = reply
        text = reply["reply_text"]
        if not text.startswith(REPLY_PREFIX):
            raise ChainError("reply_text_mismatch",
                             "expected prefix %r, got %r" % (REPLY_PREFIX, text[:120]))
        report["reply_text"] = text
        report["closed_loop"] = True
    except (ChainError, provision_module.ProvisionError) as error:
        report.update(error.as_dict())
        report["diagnostics"] = _diagnostics(chain)
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        _print(report)
        return 1
    finally:
        report["down"] = chain.down()
    report["elapsed_seconds"] = round(time.monotonic() - started, 2)
    _print(report)
    return 0


def _diagnostics(chain):
    value = {"stack": None, "processes": {}, "logs": {}}
    try:
        value["stack"] = provision_module.StackControl(chain.data_dir).status()
    except Exception as error:  # noqa: BLE001 - diagnostics only
        value["stack"] = {"error": error.__class__.__name__}
    record = _read_private_json(chain.record_path) or {}
    for name in ("adapter", "plugin"):
        entry = record.get(name) or {}
        log = entry.get("log")
        value["processes"][name] = {"pid": entry.get("pid"),
                                    "running": _pid_alive(entry.get("pid"))}
        if log:
            value["logs"][name] = _log_tail(log, 1200)
    for name in ("control", "runtime"):
        value["logs"][name] = _log_tail(chain.data_dir / "logs" / ("%s.log" % name), 600)
    return value


def _command_napcat(args):
    _print(napcat_flow(args.data_dir))


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("up")
    up.add_argument("--data-dir", default=argparse.SUPPRESS)
    up.add_argument("--source", choices=("fake", "napcat"), default="fake")
    up.add_argument("--platform-account-id")
    up.add_argument("--no-start", action="store_true")
    up.add_argument("--provision", action="store_true")
    up.set_defaults(handler=_command_up)
    down = sub.add_parser("down")
    down.add_argument("--data-dir", default=argparse.SUPPRESS)
    down.set_defaults(handler=_command_down)
    status = sub.add_parser("status")
    status.add_argument("--data-dir", default=argparse.SUPPRESS)
    status.set_defaults(handler=_command_status)
    e2e = sub.add_parser("e2e")
    e2e.add_argument("--data-dir", default=argparse.SUPPRESS)
    e2e.add_argument("--platform-account-id", default="10001")
    e2e.add_argument("--text", default=DEFAULT_MESSAGE_TEXT)
    e2e.add_argument("--reply-timeout", type=float, default=45.0)
    e2e.add_argument("--max-attempts", type=int, default=3)
    e2e.add_argument("--adapter-only", action="store_true",
                     help="verify real-stack adapter ingress only (plugin bootstrap delivery is "
                          "blocked by a target contract gap)")
    e2e.set_defaults(handler=_command_e2e)
    napcat = sub.add_parser("napcat")
    napcat.add_argument("--data-dir", default=argparse.SUPPRESS)
    napcat.set_defaults(handler=_command_napcat)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.data_dir:
        args.data_dir = str(DEFAULT_DATA_DIR)
    try:
        result = args.handler(args)
    except ChainError as error:
        _print(error.as_dict())
        return 1
    except Exception as error:  # noqa: BLE001 - stable/redacted diagnostic
        stable = getattr(error, "as_dict", None)
        if callable(stable) and hasattr(error, "code"):
            _print(stable())
        else:
            _print({"outcome": "failed", "code": "INTERNAL",
                    "detail": error.__class__.__name__})
        return 1
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    # Only the executable needs the Adapter interpreter; importing chain as a library (tests)
    # must not re-exec the current process.
    _ensure_interpreter()
    raise SystemExit(main())
