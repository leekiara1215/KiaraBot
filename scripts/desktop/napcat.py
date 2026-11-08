#!/usr/bin/env python3
"""Independent NapCat container driver for the desktop trial stack.

This is a *separate* implementation from the reference ``scripts/local/napcat.py`` (which stays a
development-only entry point). It drives one user-owned NapCat container per installation:

* an isolated colima profile derived from an install owner marker (macOS) or an existing Docker
  context (Linux); it never uses ``DOCKER_HOST``/``DOCKER_CONTEXT`` from the ambient environment;
* ``docker run`` with exactly two loopback publications - ``127.0.0.1:6099`` WebUI and
  ``127.0.0.1:3001`` OneBot V11 forward WebSocket - a bind-mounted data tree below an owner-only
  directory, and an ownership label so this tool can never take over a foreign container;
* generated WebUI password and OneBot token kept in 0600 files; values are never printed, never
  placed on argv and never written to logs;
* ``status`` performs an authenticated, read-only ``get_login_info``/``get_status`` probe using
  the locked Adapter interpreter - it does not send messages and does not log the token;
* ``stop`` only stops the container this installation owns and always preserves QQ/NapCat data.

Real QQ login is **manual**: after ``setup`` the user opens the printed WebUI URL, scans the QR
code / completes device verification, and then ``status`` can report the real QQ id. KiaraBot does
not save, fill or emulate QQ credentials and cannot bypass device verification.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "napcat-qq"
DEFAULT_IMAGE = "mlikiowa/napcat-docker:latest"
IMAGE_PATTERN = re.compile(r"mlikiowa/napcat-docker@sha256:[a-f0-9]{64}")
PROFILE_PATTERN = re.compile(r"kiarabot(?:-[a-f0-9]{8})?")
OWNER_LABEL = "io.kiarabot.napcat-owner"
WEBUI_PORT = 6099
ONEBOT_PORT = 3001
ADAPTER_PYTHON = REPO_ROOT / "adapters" / "nonebot" / ".venv" / "bin" / "python"
WEBUI_URL = "http://127.0.0.1:%d/webui/" % WEBUI_PORT
ONEBOT_WS_URL = "ws://127.0.0.1:%d" % ONEBOT_PORT


class NapCatError(Exception):
    """Stable NapCat deployment failure (never carries tokens or QR content)."""

    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        return value


# -- filesystem helpers --------------------------------------------------------------------

def _write_private_file(path, content, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".napcat-%s" % secrets.token_hex(8))
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_private_json(path, document):
    _write_private_file(path, json.dumps(document, indent=2, sort_keys=True) + "\n")


def _read_text(path):
    return Path(path).read_text(encoding="utf-8")


def _ensure_private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise NapCatError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise NapCatError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)
    return path


def _require_private_file(path, label, maximum=4096):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise NapCatError("missing_%s" % label, str(path)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise NapCatError("%s_not_regular" % label, str(path))
    if info.st_uid != os.getuid() or (info.st_mode & 0o077):
        raise NapCatError("%s_not_private" % label, str(path))
    if not 0 < info.st_size <= maximum:
        raise NapCatError("%s_size_invalid" % label, str(path))
    return path


@contextlib.contextmanager
def _instance_lock(path):
    descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        raise NapCatError("instance_locked", "another NapCat driver owns %s" % path) from None
    try:
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


# -- owned state ---------------------------------------------------------------------------

class NapCatState:
    """Owner-only state directory shared by this installation's NapCat container."""

    def __init__(self, data_dir=None):
        self.path = Path(data_dir or DEFAULT_DATA_DIR).absolute()
        self._prepare()

    def _prepare(self):
        import os as os_module

        os_module.umask(0o077)
        _ensure_private_directory(self.path)
        _ensure_private_directory(self.path / "container")
        for name in ("config", "qq", "plugins"):
            _ensure_private_directory(self.path / "container" / name)
        marker = self.owner_marker
        if not marker.is_file():
            _write_private_json(marker, {"format": 1, "kind": "kiarabot-napcat",
                                         "owner": secrets.token_hex(32),
                                         "created_at_ms": int(time.time() * 1000)})
        marker_document = self._load_json(marker, "owner_marker")
        self.owner = marker_document["owner"]
        self._ensure_profile()
        self._ensure_secrets()
        self._ensure_container_config()

    # -- documents ----------------------------------------------------------------------
    def _load_json(self, path, label):
        try:
            return json.loads(_read_text(path))
        except FileNotFoundError:
            raise NapCatError("missing_%s" % label, str(path)) from None
        except ValueError:
            raise NapCatError("%s_malformed" % label, str(path)) from None

    @property
    def owner_marker(self):
        return self.path / "owner.json"

    @property
    def vm_file(self):
        return self.path / "vm.json"

    @property
    def image_lock(self):
        return self.path / "image-lock.json"

    @property
    def webui_password_file(self):
        return self.path / "webui-password"

    @property
    def onebot_token_file(self):
        return self.path / "onebot-token"

    @property
    def lock_file(self):
        return self.path / "lock"

    def _ensure_profile(self):
        if not self.vm_file.is_file():
            _write_private_json(self.vm_file,
                                {"profile": "kiarabot-" + self.owner[:8]})
        document = self._load_json(self.vm_file, "vm")
        profile = document.get("profile")
        if not isinstance(profile, str) or not PROFILE_PATTERN.fullmatch(profile):
            raise NapCatError("invalid_owned_profile", repr(profile))
        self.profile = profile

    def _ensure_secrets(self):
        for path, label in ((self.webui_password_file, "webui_password"),
                            (self.onebot_token_file, "onebot_token")):
            if not path.exists():
                _write_private_file(path, secrets.token_urlsafe(32) + "\n")
            _require_private_file(path, label, maximum=1024)

    def _ensure_container_config(self):
        config = self.path / "container" / "config"
        webui_path = config / "webui.json"
        onebot_path = config / "onebot11.json"
        if not webui_path.is_file():
            _write_private_json(webui_path, {
                "host": "0.0.0.0", "port": WEBUI_PORT,
                "token": _read_text(self.webui_password_file).strip(), "loginRate": 3,
            })
        if not onebot_path.is_file():
            _write_private_json(onebot_path, {
                "network": {
                    "httpServers": [], "httpSseServers": [], "httpClients": [],
                    "websocketServers": [{
                        "enable": True, "name": "kiarabot", "host": "0.0.0.0",
                        "port": ONEBOT_PORT, "messagePostFormat": "array",
                        "token": _read_text(self.onebot_token_file).strip(),
                        "reportSelfMessage": False, "enableForcePushEvent": True,
                        "debug": False, "heartInterval": 30000,
                    }],
                    "websocketClients": [], "plugins": [],
                },
                "musicSignUrl": "", "enableLocalFile2Url": False, "parseMultMsg": False,
            })
        _require_private_file(webui_path, "webui_config", maximum=65536)
        _require_private_file(onebot_path, "onebot_config", maximum=65536)

    def webui_token(self):
        return _read_text(_require_private_file(self.webui_password_file,
                                                "webui_password", maximum=1024)).strip()

    def onebot_token(self):
        return _read_text(_require_private_file(self.onebot_token_file,
                                                "onebot_token", maximum=1024)).strip()

    # -- environment ---------------------------------------------------------------------
    def docker_environment(self):
        """Isolate Docker CLI configuration to this install's profile/context."""
        environment = {key: value for key, value in os.environ.items()
                       if key not in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY",
                                      "DOCKER_CERT_PATH")}
        environment["DOCKER_CONFIG"] = str(self.path / "docker-config")
        _ensure_private_directory(self.path / "docker-config")
        if sys.platform == "darwin":
            socket_path = Path.home() / ".colima" / self.profile / "docker.sock"
            environment["DOCKER_HOST"] = "unix://" + str(socket_path)
        return environment

    @property
    def container_name(self):
        return "kiarabot-napcat-" + self.owner[:12]

    def describe(self):
        return {"outcome": "ok", "data_dir": str(self.path), "profile": self.profile,
                "container": self.container_name, "webui_url": WEBUI_URL,
                "onebot_ws_url": ONEBOT_WS_URL,
                "webui_password_file": str(self.webui_password_file),
                "onebot_token_file": str(self.onebot_token_file),
                "image": _image_reference(self)}


# -- external commands ---------------------------------------------------------------------

def _run(arguments, environment, *, timeout=60, check_code=None):
    result = subprocess.run(arguments, env=environment, capture_output=True, text=True,
                            timeout=timeout)
    if check_code is not None and result.returncode != check_code:
        raise NapCatError(
            "external_command_failed",
            "%s rc=%d" % (Path(arguments[0]).name, result.returncode),
        )
    return result


def _colima_available():
    return shutil.which("colima") is not None


def _docker_available():
    return shutil.which("docker") is not None


def _profile_running(state):
    if sys.platform != "darwin":
        result = _run(["docker", "info"], state.docker_environment(), timeout=20)
        return result.returncode == 0
    result = _run(["colima", "status", "-p", state.profile], state.docker_environment(),
                  timeout=20)
    return result.returncode == 0


def _start_profile(state, timeout=1800):
    if sys.platform != "darwin":
        result = _run(["docker", "info"], state.docker_environment(), timeout=20)
        if result.returncode == 0:
            return
        raise NapCatError("docker_engine_unavailable",
                          "start the Docker engine used by this installation")
    result = _run(["colima", "status", "-p", state.profile], state.docker_environment(),
                  timeout=20)
    if result.returncode == 0:
        return
    container_dir = state.path / "container"
    _run(["colima", "start", state.profile, "--runtime", "docker", "--vm-type", "vz",
          "--cpus", "2", "--memory", "4", "--disk", "20", "--activate=false",
          "--ssh-agent=false", "--ssh-config=false", "--mount", str(container_dir) + ":w"],
         state.docker_environment(), timeout=timeout, check_code=0)


def _image_reference(state):
    if state.image_lock.is_file():
        document = state._load_json(state.image_lock, "image_lock")
        image = document.get("image")
        if not isinstance(image, str) or not IMAGE_PATTERN.fullmatch(image):
            raise NapCatError("invalid_image_lock", "pinned image digest is malformed")
        return image
    return None


def _ensure_image(state):
    image = _image_reference(state)
    if image is not None:
        return image
    pull = _run(["docker", "pull", DEFAULT_IMAGE], state.docker_environment(), timeout=1800)
    if pull.returncode != 0:
        raise NapCatError("image_pull_failed", "docker pull failed (network/registry)")
    inspect = _run(["docker", "image", "inspect", DEFAULT_IMAGE],
                   state.docker_environment(), timeout=30, check_code=0)
    try:
        metadata = json.loads(inspect.stdout)[0]
    except (ValueError, IndexError):
        raise NapCatError("image_digest_missing") from None
    digests = [item for item in metadata.get("RepoDigests") or []
               if IMAGE_PATTERN.fullmatch(item)]
    if len(digests) != 1:
        raise NapCatError("image_digest_missing_or_ambiguous")
    _write_private_json(state.image_lock, {"image": digests[0]})
    return digests[0]


def _container_record(state):
    result = _run(["docker", "container", "inspect", state.container_name],
                  state.docker_environment(), timeout=20)
    if result.returncode != 0:
        return None
    try:
        record = json.loads(result.stdout)[0]
    except (ValueError, IndexError):
        raise NapCatError("container_inspect_invalid") from None
    labels = ((record.get("Config") or {}).get("Labels") or {})
    if labels.get(OWNER_LABEL) != state.owner:
        raise NapCatError("foreign_container_refusing_takeover",
                          "container name belongs to a different owner")
    bindings = ((record.get("HostConfig") or {}).get("PortBindings") or {})
    for port in (WEBUI_PORT, ONEBOT_PORT):
        if bindings.get("%d/tcp" % port) != [{"HostIp": "127.0.0.1", "HostPort": str(port)}]:
            raise NapCatError("unexpected_container_port_exposure",
                              "container %d/tcp must publish loopback only" % port)
    return record


def _webui_ready(timeout=2.0):
    try:
        with urllib.request.urlopen(WEBUI_URL, timeout=timeout) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _port_available(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


# -- read-only OneBot diagnostics ----------------------------------------------------------

def onebot_diagnostics(state, timeout=6.0):
    """Authenticated read-only ``get_login_info``/``get_status``; never logs the token."""
    _require_private_file(state.onebot_token_file, "onebot_token", maximum=1024)
    probe = r'''
import json, sys
from pathlib import Path
from websockets.sync.client import connect
token = Path(sys.argv[1]).read_text().strip()
with connect("ws://127.0.0.1:3001",
             additional_headers={"Authorization": "Bearer " + token},
             open_timeout=3) as socket:
    def call(action):
        echo = "kiarabot-readonly-" + action
        socket.send(json.dumps({"action": action, "params": {}, "echo": echo}))
        for _ in range(32):
            data = json.loads(socket.recv(timeout=3))
            if data.get("echo") == echo:
                if data.get("status") != "ok" or data.get("retcode") != 0:
                    raise SystemExit(1)
                return data.get("data")
        raise SystemExit(1)
    info = call("get_login_info")
    status = call("get_status")
    account = str(info.get("user_id"))
    if not account.isascii() or not account.isdecimal() or int(account) <= 0:
        raise SystemExit(1)
    print(json.dumps({"account": account, "nickname": str(info.get("nickname") or "")[:64],
                      "online": status.get("online") if isinstance(status.get("online"), bool)
                      else None}))
'''
    if not ADAPTER_PYTHON.is_file():
        raise NapCatError("adapter_python_missing", str(ADAPTER_PYTHON))
    result = subprocess.run([str(ADAPTER_PYTHON), "-c", probe, str(state.onebot_token_file)],
                            capture_output=True, text=True, timeout=timeout + 4)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


# -- commands ------------------------------------------------------------------------------

def command_setup(state):
    if not _docker_available():
        raise NapCatError("docker_missing", "docker CLI is required and not installed")
    if sys.platform == "darwin" and not _colima_available():
        raise NapCatError(
            "colima_missing",
            "install colima/docker with your package manager (this tool never installs tools)",
        )
    _start_profile(state)
    image = _ensure_image(state)
    record = _container_record(state)
    if record is None:
        for port in (WEBUI_PORT, ONEBOT_PORT):
            if not _port_available(port):
                raise NapCatError("local_port_in_use_%d" % port,
                                  "loopback port is already bound by another process")
        container_dir = state.path / "container"
        arguments = [
            "docker", "run", "-d", "--name", state.container_name,
            "--hostname", "kiarabot-qq", "--label", OWNER_LABEL + "=" + state.owner,
            "--restart", "unless-stopped",
            "--publish", "127.0.0.1:%d:%d" % (WEBUI_PORT, WEBUI_PORT),
            "--publish", "127.0.0.1:%d:%d" % (ONEBOT_PORT, ONEBOT_PORT),
            "--env", "MODE=ws", "--env", "NAPCAT_UID=%d" % os.getuid(),
            "--env", "NAPCAT_GID=%d" % os.getgid(), "--ulimit", "core=0",
            "--log-driver", "local", "--log-opt", "max-size=5m", "--log-opt", "max-file=2",
        ]
        for local, remote in (("config", "/app/napcat/config"),
                              ("qq", "/app/.config/QQ"),
                              ("plugins", "/app/napcat/plugins")):
            arguments.extend(["--mount", "type=bind,src=%s,dst=%s"
                              % (container_dir / local, remote)])
        arguments.append(image)
        result = _run(arguments, state.docker_environment(), timeout=180)
        if result.returncode != 0:
            raise NapCatError("container_start_failed", "docker run failed")
    elif not (record.get("State") or {}).get("Running"):
        _run(["docker", "start", state.container_name], state.docker_environment(),
             timeout=60, check_code=0)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        record = _container_record(state)
        if record is None or not (record.get("State") or {}).get("Running"):
            raise NapCatError("napcat_process_exited", "container stopped during setup")
        if _webui_ready():
            break
        time.sleep(1)
    else:
        raise NapCatError("napcat_webui_timeout", "WebUI did not become reachable")
    return {
        "outcome": "ok", "state": "awaiting_user_login",
        "webui_url": WEBUI_URL, "webui_password_file": str(state.webui_password_file),
        "onebot_ws_url": ONEBOT_WS_URL,
        "onebot_token_file": str(state.onebot_token_file),
        "container": state.container_name, "profile": state.profile, "image": image,
        "next": [
            "open %s in a browser and log in with the WebUI token from the password file"
            % WEBUI_URL,
            "scan the QQ QR code / complete device verification yourself (KiaraBot never scans)",
            "then run: %s %s status --data-dir %s"
            % (sys.executable, Path(__file__).name, state.path),
        ],
    }


def command_status(state):
    if not _docker_available():
        raise NapCatError("docker_missing", "docker CLI is not installed")
    running = False
    record = None
    try:
        record = _container_record(state)
    except NapCatError:
        raise
    if record is not None:
        running = bool((record.get("State") or {}).get("Running"))
    info = onebot_diagnostics(state) if running else None
    return {
        "outcome": "ok", "napcat_running": running,
        "webui_available": running and _webui_ready(),
        "onebot_authenticated": info is not None,
        "qq_online": info.get("online") if info else None,
        "account": info.get("account") if info else None,
        "nickname": info.get("nickname") if info else None,
        "webui_url": WEBUI_URL, "onebot_ws_url": ONEBOT_WS_URL,
        "login_required": info is None or info.get("online") is not True,
    }


def command_stop(state):
    if not _docker_available():
        raise NapCatError("docker_missing", "docker CLI is not installed")
    record = _container_record(state)
    if record is None:
        return {"outcome": "ok", "napcat_running": False, "data_preserved": True}
    if (record.get("State") or {}).get("Running"):
        _run(["docker", "stop", "--time", "20", state.container_name],
             state.docker_environment(), timeout=40, check_code=0)
    return {"outcome": "ok", "napcat_running": False, "data_preserved": True}


def command_doctor(state):
    checks = []
    checks.append({"check": "docker_cli", "outcome": "ok" if _docker_available() else "missing"})
    checks.append({"check": "colima_cli",
                   "outcome": "ok" if sys.platform != "darwin" or _colima_available()
                   else "missing"})
    for name, path in (("webui_password", state.webui_password_file),
                       ("onebot_token", state.onebot_token_file),
                       ("owner_marker", state.owner_marker),
                       ("vm_file", state.vm_file)):
        checks.append({"check": name, "outcome": "ok" if Path(path).is_file() else "missing",
                       "path": str(path)})
    checks.append({"check": "adapter_python",
                   "outcome": "ok" if ADAPTER_PYTHON.is_file() else "missing",
                   "path": str(ADAPTER_PYTHON)})
    for port in (WEBUI_PORT, ONEBOT_PORT):
        checks.append({"check": "loopback_port_%d" % port,
                       "outcome": "free" if _port_available(port) else "in_use"})
    if _docker_available():
        try:
            checks.append({"check": "container",
                           "outcome": "present" if _container_record(state) else "absent",
                           "name": state.container_name})
        except NapCatError as error:
            checks.append({"check": "container", "outcome": "unsafe", "code": error.code})
    degraded = any(check["outcome"] in ("missing", "unsafe") for check in checks)
    return {"outcome": "degraded" if degraded else "ok", **state.describe(),
            "checks": checks}


# -- CLI -----------------------------------------------------------------------------------

def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_NAPCAT_DATA"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "status", "stop", "describe"):
        sub.add_parser(name)
    sub.add_parser("doctor")
    args = parser.parse_args(argv)
    state = None
    try:
        state = NapCatState(args.data_dir)
        with _instance_lock(state.lock_file):
            if args.command == "setup":
                _print(command_setup(state))
            elif args.command == "status":
                _print(command_status(state))
            elif args.command == "stop":
                _print(command_stop(state))
            elif args.command == "doctor":
                _print(command_doctor(state))
            else:
                _print(state.describe())
    except NapCatError as error:
        _print(error.as_dict())
        return 1
    except subprocess.TimeoutExpired:
        _print({"outcome": "failed", "code": "EXTERNAL_TIMEOUT"})
        return 1
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        _print({"outcome": "failed", "code": "INTERNAL",
                "detail": error.__class__.__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
