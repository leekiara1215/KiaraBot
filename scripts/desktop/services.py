#!/usr/bin/env python3
"""Child-process supervision for the five target services.

Each service is started as an independent child of the desktop CLI, with its
stdout/stderr appended to ``<data>/logs/<service>.log`` (0600). Readiness is
always an observed fact, never a fixed sleep:

* the process must announce itself on stdout
  (``service=<name> probe_port=.. grpc_port=.. bridge_port=.. ready=..``);
* the HTTP probe endpoint ``/health/ready`` on the loopback probe port must
  answer ``{"state":"HEALTHY"}``;
* Control additionally must have accepted its HTTPS listener and converge its
  probe to HEALTHY (which requires a reachable Identity).

Stopping sends SIGTERM to the recorded pid, waits for the process to exit and
only then escalates to SIGKILL. Every pid is verified against the recorded
command line before a signal is sent, so a recycled pid is never signalled.
"""

from __future__ import annotations

import ctypes
import http.client
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import time

import layout as layout_module

STARTUP_TIMEOUT_SECONDS = 45.0
READINESS_TIMEOUT_SECONDS = 90.0
STOP_TIMEOUT_SECONDS = 20.0

STARTUP_LINE = re.compile(r"^service=(?P<service>[a-z-]+)(?P<fields>(?:\s+[a-z_]+=\S+)*)\s*$")
REDACT_HEX = re.compile(r"\b[a-f0-9]{32,}\b")

SERVICE_SPECS = {
    "identity": {
        "binary": "kiarabot-identity",
        "probe": "identity_probe",
        "grpc": "identity_grpc",
        "bridge": None,
    },
    "runtime": {
        "binary": "kiarabot-runtime",
        "probe": "runtime_probe",
        "grpc": "runtime_grpc",
        "bridge": "runtime_bridge",
    },
    "scheduler": {
        "binary": "kiarabot-scheduler",
        "probe": "scheduler_probe",
        "grpc": "scheduler_grpc",
        "bridge": None,
    },
    "model": {
        "binary": "kiarabot-model",
        "probe": "model_probe",
        "grpc": "model_grpc",
        "bridge": None,
    },
    "control": {
        "binary": "kiarabot-control",
        "probe": "control_probe",
        "grpc": None,
        "bridge": None,
        "https": "control_https",
    },
}

START_ORDER = ("identity", "runtime", "scheduler", "model", "control")


def port_owner_map():
    """Map every endpoints.json port name to the process that owns it."""
    owners = {"postgres": "postgres", "gateway": "gateway"}
    for service, spec in SERVICE_SPECS.items():
        for key in ("probe", "grpc", "bridge", "https"):
            port_name = spec.get(key)
            if port_name:
                owners[port_name] = service
    return owners
STOP_ORDER = tuple(reversed(START_ORDER))


class ServiceError(Exception):
    def __init__(self, code, detail, log_tail=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.log_tail = log_tail or []


def clean_environment():
    """Drop ambient libpq overrides; services read only their config files."""
    return {key: value for key, value in os.environ.items() if not key.startswith("PG")}


def read_log_tail(path, lines=20):
    try:
        content = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    tail = content.splitlines()[-lines:]
    return [REDACT_HEX.sub("<redacted>", line) for line in tail]


def parse_startup_line(lines):
    for line in lines:
        match = STARTUP_LINE.match(line.strip())
        if not match:
            continue
        fields = {"service": match.group("service")}
        for item in match.group("fields").split():
            key, _, value = item.partition("=")
            fields[key] = value
        return fields
    return None


ZOMBIE_STATE = 5


def process_state(pid):
    """Raw process state (macOS ``pbi_status`` / Linux ``stat`` state) or ``None``."""
    if sys.platform == "darwin":
        try:
            library = _darwin_libproc()
            buffer = ctypes.create_string_buffer(DARWIN_START_TIME_STRUCT_SIZE)
            if library.proc_pidinfo(int(pid), PROC_PIDTBSDINFO, 0, buffer,
                                    DARWIN_START_TIME_STRUCT_SIZE) <= 0:
                return None
            return struct.unpack_from("I", buffer.raw, 4)[0]
        except (OSError, AttributeError, struct.error):
            return None
    try:
        data = Path("/proc/%d/stat" % int(pid)).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    close = data.rfind(")")
    if close < 0 or close + 2 >= len(data):
        return None
    return data[close + 2: close + 3]


def reap(pid):
    """Reap a zombie that is our own child; harmless for foreign pids."""
    try:
        os.waitpid(int(pid), os.WNOHANG)
    except (ChildProcessError, OSError):
        pass


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    # A child of this interpreter that already exited is a zombie: kill(pid, 0)
    # still succeeds until somebody reaps it, so reap-first is authoritative here.
    try:
        reaped, _status = os.waitpid(int(pid), os.WNOHANG)
        if reaped == int(pid):
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state = process_state(pid)
    if state is None:
        return True
    zombie = state == ZOMBIE_STATE if sys.platform == "darwin" else state == "Z"
    if zombie:
        reap(pid)
        return False
    return True


_DARWIN_LIBPROC = None
PROC_PIDTBSDINFO = 3
DARWIN_START_TIME_STRUCT_SIZE = 136


def _darwin_libproc():
    global _DARWIN_LIBPROC
    if _DARWIN_LIBPROC is None:
        _DARWIN_LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        _DARWIN_LIBPROC.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        _DARWIN_LIBPROC.proc_pidpath.restype = ctypes.c_int
        _DARWIN_LIBPROC.proc_pidinfo.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int
        ]
        _DARWIN_LIBPROC.proc_pidinfo.restype = ctypes.c_int
    return _DARWIN_LIBPROC


def process_executable(pid):
    """Executable path of a live pid without executing an external tool.

    ``ps`` is intentionally not used: this code runs inside sandboxes that deny
    exec of non-workspace binaries, and macOS exposes the same fact through
    ``libproc`` (stdlib ``ctypes`` only). Linux falls back to ``/proc``.
    """
    if sys.platform == "darwin":
        try:
            library = _darwin_libproc()
            buffer = ctypes.create_string_buffer(4096)
            if library.proc_pidpath(int(pid), buffer, 4096) <= 0:
                return ""
            return buffer.value.decode("utf-8", "replace")
        except (OSError, AttributeError):
            return ""
    try:
        data = Path("/proc/%d/cmdline" % int(pid)).read_bytes()
    except OSError:
        return ""
    if not data:
        return ""
    return data.split(b"\0", 1)[0].decode("utf-8", "replace")


def process_start_unix(pid):
    """Process start time (Unix seconds) used to detect pid reuse; best effort."""
    if sys.platform != "darwin":
        return None
    try:
        library = _darwin_libproc()
        buffer = ctypes.create_string_buffer(DARWIN_START_TIME_STRUCT_SIZE)
        if library.proc_pidinfo(int(pid), PROC_PIDTBSDINFO, 0, buffer,
                                DARWIN_START_TIME_STRUCT_SIZE) <= 0:
            return None
        return float(struct.unpack_from("Q", buffer.raw, 120)[0])
    except (OSError, AttributeError, struct.error):
        return None


def process_arguments(pid):
    """Argument vector of a live pid without spawning any external tool.

    macOS: ``sysctl(KERN_PROCARGS2)``; Linux: ``/proc/<pid>/cmdline``. The argv is
    what proves an own installation owns the pid (it carries our --config path).
    """
    if sys.platform == "darwin":
        return _darwin_arguments(pid)
    try:
        data = Path("/proc/%d/cmdline" % int(pid)).read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in data.split(b"\0") if part]


def _darwin_arguments(pid):
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        mib = (ctypes.c_int * 3)(1, 49, int(pid))  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t(0)
        if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
            return []
        if size.value <= 4:
            return []
        buffer = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
            return []
        raw = buffer.raw[: size.value]
        argc = struct.unpack_from("i", raw, 0)[0]
        if argc < 0 or argc > 4096:
            return []
        rest = raw[4:]
        # Layout: exec_path NUL padding NUL argv[0] NUL argv[1] NUL ...
        end = rest.find(b"\0")
        rest = rest[end + 1:] if end >= 0 else b""
        while rest.startswith(b"\0"):
            rest = rest[1:]
        arguments = []
        for _ in range(argc):
            end = rest.find(b"\0")
            if end < 0:
                arguments.append(rest.decode("utf-8", "replace"))
                break
            arguments.append(rest[:end].decode("utf-8", "replace"))
            rest = rest[end + 1:]
        return arguments
    except (OSError, AttributeError, struct.error):
        return []


def process_commandline(pid):
    if sys.platform == "darwin":
        arguments = process_arguments(pid)
        return " ".join(arguments) if arguments else process_executable(pid)
    try:
        data = Path("/proc/%d/cmdline" % int(pid)).read_bytes()
    except OSError:
        return ""
    return data.replace(b"\0", b" ").decode("utf-8", "replace").strip()


_PYTHON_BASENAMES = frozenset(("python", "python3", "python3.9", "python3.10", "python3.11",
                               "python3.12", "python3.13"))


def _is_python(executable):
    return Path(executable).name.lower() in _PYTHON_BASENAMES or Path(executable).name == "Python"


def owns_process(pid, layout, entry=None):
    """Verify a live pid still runs the recorded program for this installation.

    Arguments are authoritative when the platform exposes them (our ``--config``
    path below the data directory). macOS ``proc_pidpath`` may report either the
    shim or the resolved interpreter for a Python child, so a bare executable
    comparison is only a fallback; the recorded process start time guards against
    pid reuse either way.
    """
    if not process_alive(pid):
        return False
    entry = entry or {}
    recorded_start = entry.get("pid_start_unix")
    if recorded_start is not None:
        actual = process_start_unix(pid)
        if actual is not None and abs(actual - recorded_start) > 15.0:
            return False
    arguments = process_arguments(pid)
    if arguments:
        joined = " ".join(arguments)
        if str(layout.data_dir) in joined:
            return True
        return False
    executable = process_executable(pid)
    if not executable:
        return False
    recorded_binary = entry.get("binary")
    if recorded_binary:
        if os.path.realpath(executable) == os.path.realpath(recorded_binary):
            return True
        return _is_python(executable) and _is_python(recorded_binary)
    return str(layout.data_dir) in process_commandline(pid)


def stop_pid(pid, layout, name, entry=None, timeout=STOP_TIMEOUT_SECONDS):
    if not process_alive(pid):
        return {"stopped": False, "escalated": False}
    if not owns_process(pid, layout, entry):
        raise ServiceError(
            "process_not_owned",
            "pid %s does not belong to this installation; refusing to signal it" % pid,
        )
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return {"stopped": True, "escalated": False}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_alive(pid):
            reap(pid)
            return {"stopped": True, "escalated": False}
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return {"stopped": True, "escalated": True}
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if not process_alive(pid):
            return {"stopped": True, "escalated": True}
        time.sleep(0.1)
    raise ServiceError("process_stuck", "%s pid %s survived SIGKILL" % (name, pid))


def probe(port, path="/health/ready", timeout=1.0):
    connection = None
    try:
        connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
        connection.request("GET", path)
        response = connection.getresponse()
        payload = response.read()
    except (OSError, http.client.HTTPException):
        return None
    finally:
        if connection is not None:
            connection.close()
    try:
        document = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        document = {}
    return {"status": response.status, "document": document}


def wait_ready(port, timeout=READINESS_TIMEOUT_SECONDS, poll=0.1):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = probe(port)
        if last is not None and last["status"] == 200 and last["document"].get("state") == "HEALTHY":
            return True
        time.sleep(poll)
    return False


def tcp_accepts(port, timeout=READINESS_TIMEOUT_SECONDS):
    import socket

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.05)
    return False


class ProcessTable:
    """Durable record of the processes started by this installation."""

    def __init__(self, layout):
        self.path = layout.process_file
        self.document = {"schema_version": 1, "processes": {}}
        try:
            existing = layout_module.read_private_json(self.path, required=False)
        except layout_module.LayoutError:
            existing = None
        if isinstance(existing, dict) and isinstance(existing.get("processes"), dict):
            self.document = existing
            self.document.setdefault("schema_version", 1)

    def entries(self):
        return dict(self.document.get("processes", {}))

    def get(self, name):
        return self.document.get("processes", {}).get(name)

    def record(self, name, entry):
        self.document.setdefault("processes", {})[name] = entry
        self.save()

    def remove(self, name):
        processes = self.document.setdefault("processes", {})
        if name in processes:
            del processes[name]
            self.save()

    def save(self):
        self.document["updated_at_ms"] = int(time.time() * 1000)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        layout_module.write_private_json(self.path, self.document)


def _redacted_tail(path, lines=20):
    return read_log_tail(path, lines=lines)


def start_service(layout, name, processes, startup_timeout=STARTUP_TIMEOUT_SECONDS):
    spec = SERVICE_SPECS[name]
    binary = layout.bin_dir / spec["binary"]
    config_path = layout.config_file(name)
    if not binary.is_file():
        raise ServiceError("binary_missing", "service binary is missing: %s" % binary)
    if not config_path.is_file():
        raise ServiceError("config_missing", "service configuration is missing: %s" % config_path)
    log_path = layout.log_file(name)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    existing = processes.get(name) or {}
    pid = existing.get("pid")
    if process_alive(pid) and owns_process(pid, layout, existing):
        return {"started": False, "pid": pid, "log": str(log_path)}
    try:
        child = subprocess.Popen(
            [str(binary), "--config", str(config_path)],
            stdin=subprocess.DEVNULL,
            stdout=descriptor,
            stderr=descriptor,
            env=clean_environment(),
            start_new_session=True,
            cwd=str(layout.data_dir),
        )
    finally:
        os.close(descriptor)
    resolved_binary = process_executable(child.pid) or str(binary)
    entry = {
        "name": name,
        "pid": child.pid,
        "pid_start_unix": process_start_unix(child.pid),
        "started_at_ms": int(time.time() * 1000),
        "log": str(log_path),
        "binary": resolved_binary,
        "config": str(config_path),
        "probe_port": None,
        "grpc_port": None,
        "bridge_port": None,
    }
    processes.record(name, entry)
    deadline = time.monotonic() + startup_timeout
    announced = None
    while time.monotonic() < deadline:
        if child.poll() is not None:
            processes.remove(name)
            raise ServiceError(
                "service_exited",
                "%s exited during startup (status %s); see %s"
                % (name, child.returncode, log_path),
                log_tail=_redacted_tail(log_path),
            )
        announced = parse_startup_line(_redacted_tail(log_path, lines=200))
        if announced is not None and announced.get("service") == name:
            break
        time.sleep(0.05)
    if announced is None or announced.get("service") != name:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
        processes.remove(name)
        raise ServiceError(
            "startup_timeout",
            "%s did not announce startup within %.0fs; see %s"
            % (name, startup_timeout, log_path),
            log_tail=_redacted_tail(log_path),
        )
    for key in ("probe_port", "grpc_port", "bridge_port"):
        if announced.get(key) is not None:
            try:
                entry[key] = int(announced[key])
            except (TypeError, ValueError):
                entry[key] = None
    if entry["probe_port"] is None:
        entry["probe_port"] = _configured_port(layout, spec["probe"])
    processes.record(name, entry)
    if not wait_ready(entry["probe_port"]):
        raise ServiceError(
            "readiness_timeout",
            "%s probe /health/ready never became HEALTHY; see %s" % (name, log_path),
            log_tail=_redacted_tail(log_path),
        )
    if spec.get("https"):
        if not tcp_accepts(_configured_port(layout, spec["https"])):
            raise ServiceError(
                "https_listener_timeout",
                "%s HTTPS listener did not accept; see %s" % (name, log_path),
                log_tail=_redacted_tail(log_path),
            )
    return {"started": True, "pid": child.pid, "log": str(log_path), "probe_ready": True,
            "probe_port": entry["probe_port"], "grpc_port": entry["grpc_port"],
            "bridge_port": entry["bridge_port"]}


def _configured_port(layout, name):
    endpoints = layout.load_endpoints()
    if endpoints is None:
        raise ServiceError("endpoints_missing", "endpoints.json is missing; run install")
    return endpoints["ports"][name]


def stop_service(layout, name, processes):
    entry = processes.get(name) or {}
    pid = entry.get("pid")
    result = stop_pid(pid, layout, name, entry) if pid else {"stopped": False, "escalated": False}
    processes.remove(name)
    return dict(result, pid=pid)


def service_running(layout, name, processes):
    entry = processes.get(name) or {}
    pid = entry.get("pid")
    if not process_alive(pid):
        return {"running": False, "pid": None, "probe_ready": False}
    ready = False
    probe_port = entry.get("probe_port")
    if probe_port is None:
        spec = SERVICE_SPECS[name]
        if spec["probe"]:
            try:
                probe_port = _configured_port(layout, spec["probe"])
            except ServiceError:
                probe_port = None
    if probe_port:
        observation = probe(probe_port)
        ready = bool(
            observation and observation["status"] == 200
            and observation["document"].get("state") == "HEALTHY"
        )
    return {
        "running": True,
        "owned": owns_process(pid, layout, entry),
        "pid": pid,
        "probe_ready": ready,
        "grpc_port": entry.get("grpc_port"),
        "bridge_port": entry.get("bridge_port"),
        "log": entry.get("log"),
    }
