#!/usr/bin/env python3
"""W3-02 full-chain provisioning for the desktop trial stack (product path only).

Idempotently provisions the real business chain through the Control API and the official offline
Identity admin tooling. Nothing here writes business rows with SQL/seed: resources are created via
Control HTTP, fixed-recipient registries are written in the documented Control format, exact
per-resource grants are applied by the official ``kiarabot-identity-bootstrap --assignments FILE``
(W3-01) tool, and every credential is delivered by Control's controlled fixed-recipient sink.

Provisioning phases (each persisted in ``<data>/config/trial-chain.json``, 0600, no secrets):

1. ensure the target stack is started (``scripts/desktop/kiarabot.py``);
2. create the ``qq`` platform account (``POST /api/v1/accounts``, deterministic idempotency key);
3. create the plugin installation from ``plugins/<name>/plugin.json`` (canonical manifest sha256);
4. register the fixed recipients (kind-level INSTANCE default + exact ACCOUNT for the adapter),
   ``publish-configs`` + controlled restart so Control loads them;
5. apply grant set A offline (account + installation exact grants for administrator *and* Control
   peer), then create the ``externally_managed`` plugin instance (no Host needed, bypasses the
   current Runtime->Host deployment gap);
6. apply grant set B (instance exact grants), then reissue/deliver the plugin bootstrap
   credential into the fixed credential directory;
7. bind the adapter (first bind is creation: no ``expected_version`` after the W3-01 fix) and
   verify the adapter bootstrap credential delivery;
8. set the instance desired state to RUNNING and report everything.

Re-running reuses the persisted identities and deterministic idempotency keys; offline assignment
IDs are content-addressed so the official tool sees the same assignments and no-ops. A lost
response is resolved by query/replay with the same key - never by a blind resend.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "desktop"

STATE_NAME = "trial-chain.json"
ASSIGNMENTS_NAME = "trial-assignments.json"
INSTANCE_RECIPIENT_ID = "instance-bootstrap"

#: Exact grant sets applied to both the administrator and the Control platform peer. Start with
#: the documented owner requirements; the e2e converges them if a 403 names a missing permission.
ACCOUNT_PERMISSIONS = ("account.manage", "account.read", "resource.read", "action.inspect",
                       "account.policy.read", "account.policy.manage")
INSTALLATION_PERMISSIONS = ("plugin.manage", "plugin.read")
INSTANCE_PERMISSIONS = ("plugin.manage", "plugin.read", "plugin.config.read", "resource.read")

SET_KIND = {"account": "RESOURCE_ACCOUNT", "installation": "RESOURCE_INSTALLATION",
            "instance": "RESOURCE_INSTANCE"}
SET_PERMISSIONS = {"account": ACCOUNT_PERMISSIONS,
                   "installation": INSTALLATION_PERMISSIONS,
                   "instance": INSTANCE_PERMISSIONS}


class ProvisionError(Exception):
    """Stable provisioning failure with an operator-facing code."""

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


# -- own-process cleanliness (PID-tracked, never name-global) ------------------------------

#: Loopback ports owned by the desktop stack and its fallback window. The e2e only asserts the
#: ports *it actually used* (endpoints.json) plus fallback candidates that were free at baseline.
GUARDED_PORTS = (8443, 18443, 55432, 56001, 56002, 56011, 56012, 56013, 56021, 56022,
                 56031, 56032, 56041, 8445, 18445)


def _signal_owned(pid, signum):
    """Signal a recorded PID, using its process group only when the PID leads that group.

    Children of a test runner/shell share the caller's process group; a blind killpg would kill
    the caller. start_new_session deployments (supervisor/chain) have pgid == pid and are killed
    as a group so their own children die with them.
    """
    try:
        if os.getpgid(pid) == int(pid):
            os.killpg(int(pid), signum)
        else:
            os.kill(int(pid), signum)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _pid_alive(pid):
    pid = int(pid)
    # Reap our own direct child if it already exited; otherwise a zombie still answers kill(0).
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
        if waited == pid:
            return False
    except (ChildProcessError, OSError):
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=5)
        state = (result.stdout or "").strip()
        if state.startswith("Z"):
            return False
    except (OSError, subprocess.TimeoutExpired):
        pass
    return True


def recorded_pids(data_dir):
    """PIDs this installation recorded for processes it started (never a machine-wide scan).

    Sources are files we own in the data directory: the supervisor process table, the chain
    process record and the private PostgreSQL postmaster pid file. A parallel test/user stack has
    its own data directory, so it is never touched.
    """
    data_dir = Path(data_dir)
    records = {}

    def add(name, value):
        try:
            pid = int(value)
        except (TypeError, ValueError):
            return
        if pid > 1:
            records[name] = pid

    processes_file = data_dir / "run" / "processes.json"
    try:
        document = json.loads(processes_file.read_text(encoding="utf-8"))
        for name, entry in (document.get("processes") or {}).items():
            if isinstance(entry, dict):
                add(name, entry.get("pid"))
    except (OSError, ValueError):
        pass
    chain_file = data_dir / "run" / "trial-chain.json"
    try:
        document = json.loads(chain_file.read_text(encoding="utf-8"))
        for name in ("adapter", "plugin"):
            entry = document.get(name) or {}
            if isinstance(entry, dict):
                add(name, entry.get("pid"))
    except (OSError, ValueError):
        pass
    postmaster = data_dir / "postgres" / "cluster" / "postmaster.pid"
    try:
        add("postgres", postmaster.read_text(encoding="utf-8").splitlines()[0].strip())
    except (OSError, IndexError, ValueError):
        pass
    return records


def stop_recorded_processes(data_dir, *, timeout=10.0):
    """Terminate only the PIDs recorded by this installation; verify they are gone.

    Process-group SIGTERM first (supervisor/chain spawn with start_new_session), bounded wait, then
    SIGKILL; a PID that was already gone is reported, not an error.
    """
    records = recorded_pids(data_dir)
    result = {"tracked": records, "terminated": [], "already_gone": [], "remaining": []}
    for name, pid in records.items():
        if not _pid_alive(pid):
            result["already_gone"].append({"name": name, "pid": pid})
            continue
        if not _signal_owned(pid, signal.SIGTERM):
            result["already_gone"].append({"name": name, "pid": pid})
            continue
        result["terminated"].append({"name": name, "pid": pid})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_pid_alive(pid) for pid in records.values()):
            break
        time.sleep(0.1)
    for name, pid in records.items():
        if not _pid_alive(pid):
            continue
        _signal_owned(pid, signal.SIGKILL)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        result["remaining"] = [{"name": name, "pid": pid}
                               for name, pid in records.items() if _pid_alive(pid)]
        if not result["remaining"]:
            break
        time.sleep(0.1)
    result["clean"] = not result["remaining"]
    return result


def used_ports(data_dir):
    """Loopback ports this installation's endpoint document actually used (empty if absent)."""
    try:
        document = json.loads((Path(data_dir) / "config" / "endpoints.json").read_text())
        return sorted({int(port) for port in (document.get("ports") or {}).values()})
    except (OSError, ValueError, TypeError):
        return []


def port_listening(port, host="127.0.0.1", timeout=0.4):
    """True when something is accepting TCP connections on the loopback port."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def port_baseline(ports=None):
    """Snapshot before the run so a parallel test/user stack is never misreported as our leak."""
    ports = tuple(ports or GUARDED_PORTS)
    return {port: port_listening(port) for port in ports}


def inspect_clean_state(data_dir, *, ports=None, baseline=None, wait=0.0):
    """Actionable cleanliness report for this installation only.

    * tracked PIDs recorded by this data directory must be gone;
    * ports this run actually used (endpoints.json) plus free-at-baseline fallback ports must be
      closed. Ports that were already listening before the run are ignored.
    """
    if wait:
        time.sleep(wait)
    records = recorded_pids(data_dir)
    alive = [{"name": name, "pid": pid} for name, pid in records.items() if _pid_alive(pid)]
    candidates = set(ports or used_ports(data_dir))
    candidates.update(port for port in (8445, 18445) if port not in (baseline or {}))
    if baseline:
        listening = [port for port in sorted(candidates)
                     if not baseline.get(port) and port_listening(port)]
    else:
        listening = [port for port in sorted(candidates) if port_listening(port)]
    return {"clean": not alive and not listening, "alive_recorded_pids": alive,
            "listening_ports": listening, "tracked_pids": records,
            "checked_ports": sorted(candidates)}


def assert_clean_state(data_dir, *, ports=None, baseline=None):
    report = inspect_clean_state(data_dir, ports=ports, baseline=baseline)
    if not report["clean"]:
        detail = []
        if report["alive_recorded_pids"]:
            detail.append("alive_recorded_pids=%s" % report["alive_recorded_pids"])
        if report["listening_ports"]:
            detail.append("listening_ports=%s" % report["listening_ports"])
        raise ProvisionError("cleanup_not_clean", "; ".join(detail))
    return report


# -- stack control -------------------------------------------------------------------------# -- stack control -------------------------------------------------------------------------

class StackControl:
    """Controlled start/stop through the W2-01 desktop CLI (never signals processes directly)."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.cli = DESKTOP_DIR / "kiarabot.py"

    def _run(self, *arguments, timeout=240.0):
        if not self.cli.is_file():
            raise ProvisionError("desktop_cli_missing", str(self.cli))
        result = subprocess.run(
            [sys.executable, str(self.cli), *arguments, "--data-dir", str(self.data_dir),
             "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
        )
        try:
            parsed = json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            parsed = None
        return {"returncode": result.returncode, "json": parsed,
                "stderr_tail": (result.stderr or "")[-800:]}

    def running(self):
        try:
            result = self._run("status", timeout=60.0)
        except (ProvisionError, subprocess.TimeoutExpired):
            return False
        document = result.get("json") or {}
        runtime = document.get("runtime") or {}
        if not runtime.get("running"):
            return False
        services = runtime.get("services") or {}
        return bool(services) and all(
            observation.get("running") for observation in services.values())

    def start(self):
        result = self._run("start")
        if result["returncode"] != 0:
            raise ProvisionError("stack_start_failed", "returncode=%d %s" % (
                result["returncode"], result["stderr_tail"]))
        return result["json"]

    def stop(self):
        result = self._run("stop")
        if result["returncode"] != 0:
            raise ProvisionError("stack_stop_failed", "returncode=%d %s" % (
                result["returncode"], result["stderr_tail"]))
        return result["json"]

    def stop_or_force(self, *, timeout=60.0):
        """Stop through the supervisor; if that fails, terminate leftover owned processes."""
        stopped = None
        error = None
        try:
            stopped = self.stop()
        except ProvisionError as failure:
            error = failure
        forced = stop_recorded_processes(self.data_dir)
        return {"supervisor": stopped, "error": None if error is None else error.as_dict(),
                "forced": forced,
                "clean": not forced["remaining"]}

    def publish_configs(self):
        result = self._run("publish-configs")
        if result["returncode"] != 0:
            raise ProvisionError("publish_configs_failed", result["stderr_tail"])
        return result["json"]

    def restart(self):
        self.stop()
        return self.start()

    def ensure_started(self):
        if self.running():
            return {"outcome": "ok", "already_running": True}
        self.start()
        for _ in range(120):
            if self.running():
                return {"outcome": "ok", "already_running": False}
            time.sleep(0.5)
        raise ProvisionError("stack_not_ready", "started but services never became running")

    def status(self):
        return self._run("status", timeout=60.0)["json"]


# -- trial state ---------------------------------------------------------------------------

def ensure_private_directory(path):
    """Create/verify an owner-only directory for generated provisioning artifacts."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ProvisionError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise ProvisionError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)
    return path


class TrialState:
    """Persisted non-secret provisioning state (identities, delivery metadata, fingerprints)."""

    def __init__(self, data_dir, install_id=None, *, state_name=STATE_NAME):
        self.data_dir = Path(data_dir)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json', state_name):
            raise ProvisionError("trial_state_unsafe", "invalid state file name")
        self.path = self.data_dir / "config" / state_name
        self.document = self._load()
        if install_id and not self.document.get("install_id"):
            self.document["install_id"] = install_id
            self.save()

    def _load(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return {"schema_version": 1, "created_at_ms": int(time.time() * 1000),
                    "assignments_applied": []}
        if stat.S_ISLNK(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise ProvisionError("trial_state_unsafe", str(self.path))
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError:
            raise ProvisionError("trial_state_malformed", str(self.path)) from None
        document.setdefault("assignments_applied", [])
        return document

    def get(self, key, default=None):
        return self.document.get(key, default)

    def set(self, key, value, *, save=True):
        if self.document.get(key) == value:
            return
        self.document[key] = value
        if save:
            self.save()

    def pop(self, key, default=None):
        self.document.pop(key, default)
        self.save()

    def save(self):
        self.document["updated_at_ms"] = int(time.time() * 1000)
        path = self.path
        ensure_private_directory(path.parent)
        temporary = path.parent / (".trial-%s" % secrets.token_hex(8))
        descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(self.document, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary), str(path))
        finally:
            if temporary.exists():
                temporary.unlink()


# -- offline identity assignments (official W3-01 tool) -------------------------------------

class AssignmentRow:
    def __init__(self, principal_id, kind, resource_id, permissions):
        self.principal_id = principal_id
        self.kind = kind
        self.resource_id = resource_id
        self.permissions = tuple(sorted(set(permissions)))

    @property
    def scope(self):
        return [{"kind": SET_KIND[self.kind], "id": self.resource_id}]

    @property
    def assignment_id(self):
        # Content-addressed: changing the permission set produces a new assignment identity, and a
        # rerun with the same content always targets the same assignment (tool no-op).
        identity = json.dumps([self.principal_id, self.kind, self.resource_id,
                               list(self.permissions)], separators=(",", ":"))
        digest = bytearray(uuid.uuid5(uuid.NAMESPACE_URL,
                                      "kiarabot-w3-assignment:" + identity).bytes)
        # The wire codec accepts UUID-v4-shaped resource ids only (target_codec uuid_v4). Keep the
        # identity deterministic while forcing the version/variant nibbles into the v4 range.
        digest[6] = (digest[6] & 0x0F) | 0x40
        digest[8] = (digest[8] & 0x3F) | 0x80
        return str(uuid.UUID(bytes=bytes(digest)))

    def to_document(self):
        return {"assignment_id": self.assignment_id, "principal_id": self.principal_id,
                "permissions": list(self.permissions), "scope": self.scope}

    def fingerprint(self):
        payload = json.dumps(self.to_document(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AssignmentsTool:
    """Adapter for the official offline ``kiarabot-identity-bootstrap --assignments FILE`` CLI.

    The CLI/document shape is owned by W3-01; this adapter detects support from ``--help`` so an
    older binary reports a stable ``assignments_tool_missing`` instead of a fabricated success.
    """

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.binary = REPO_ROOT / "build" / "full-locked" / "bin" / "kiarabot-identity-bootstrap"
        self.identity_config = self.data_dir / "config" / "identity.json"

    def availability(self):
        if not self.binary.is_file() or not os.access(str(self.binary), os.X_OK):
            return {"available": False, "code": "assignments_tool_missing",
                    "detail": "binary not built: %s" % self.binary}
        if not self.identity_config.is_file():
            return {"available": False, "code": "identity_config_missing",
                    "detail": str(self.identity_config)}
        try:
            result = subprocess.run([str(self.binary), "--help"], capture_output=True, text=True,
                                    timeout=20)
        except (OSError, subprocess.TimeoutExpired) as error:
            return {"available": False, "code": "assignments_tool_unavailable",
                    "detail": error.__class__.__name__}
        help_text = (result.stdout or "") + (result.stderr or "")
        if "--assignments" not in help_text:
            return {"available": False, "code": "assignments_tool_missing",
                    "detail": "binary does not support --assignments yet (W3-01 pending)"}
        return {"available": True, "help": help_text.strip().splitlines()[:4]}

    def apply(self, rows):
        availability = self.availability()
        if not availability["available"]:
            raise ProvisionError(availability["code"], availability.get("detail", ""))
        document = {"schema_version": 1,
                    "assignments": [row.to_document() for row in rows]}
        path = self.data_dir / "config" / ASSIGNMENTS_NAME
        ensure_private_directory(path.parent)
        temporary = path.parent / (".assignments-%s" % secrets.token_hex(8))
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
        command = [str(self.binary), "--config", str(self.identity_config),
                   "--assignments", str(path)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        # The official tool prints one {"assignment_id","outcome","version"} JSON line per row and
        # a stable {"code","message"} JSON on failure; keep both shapes for the report.
        results = []
        for line in (result.stdout or "").strip().splitlines():
            try:
                parsed_line = json.loads(line.strip())
            except ValueError:
                continue
            if isinstance(parsed_line, dict):
                results.append(parsed_line)
        error_code = None
        error_message = None
        for line in (result.stderr or "").strip().splitlines():
            try:
                parsed_line = json.loads(line.strip())
            except ValueError:
                continue
            if isinstance(parsed_line, dict) and parsed_line.get("code"):
                error_code = parsed_line["code"]
                error_message = str(parsed_line.get("message") or "")[:400]
        if error_code is None:
            for parsed_line in reversed(results):
                if parsed_line.get("code"):
                    error_code = parsed_line["code"]
                    error_message = str(parsed_line.get("message") or "")[:400]
                    break
        output = {"returncode": result.returncode, "document": document,
                  "assignments": len(rows), "results": results,
                  "error_code": error_code, "error_message": error_message,
                  "stdout_tail": (result.stdout or "")[-1200:],
                  "stderr_tail": (result.stderr or "")[-800:]}
        if result.returncode != 0:
            raise ProvisionError(error_code or "assignments_apply_failed",
                                 error_message or ("rc=%d stderr=%s"
                                                   % (result.returncode,
                                                      output["stderr_tail"])))
        outcomes = {item.get("outcome") for item in results if item.get("outcome")}
        if outcomes - {"created", "updated", "unchanged"}:
            raise ProvisionError("assignments_result_invalid",
                                 "unexpected outcomes: %s" % sorted(outcomes))
        output["created"] = sum(1 for item in results if item.get("outcome") == "created")
        output["updated"] = sum(1 for item in results if item.get("outcome") == "updated")
        output["unchanged"] = sum(1 for item in results if item.get("outcome") == "unchanged")
        return output


def build_assignment_rows(installation_document, resources):
    """Grant sets for both the administrator and the Control peer on the provisioned resources."""
    principals = [installation_document["administrator_id"], installation_document["control_id"]]
    rows = []
    for principal in principals:
        for name in ("account", "installation", "instance"):
            resource_id = resources.get(name)
            if not resource_id:
                continue
            rows.append(AssignmentRow(principal, name, resource_id, SET_PERMISSIONS[name]))
    return rows


# -- provisioning --------------------------------------------------------------------------

class Provisioner:
    def __init__(self, data_dir=None, event=None, *, state_name=STATE_NAME):
        from messaging import Installation  # noqa: PLC0415 - sibling module

        self.installation = Installation(data_dir)
        self.data_dir = Path(self.installation.data_dir)
        self.state = TrialState(self.data_dir, self.installation.installation.get("install_id"),
                                state_name=state_name)
        self.client = None
        self.stack = StackControl(self.data_dir)
        self.events = event or (lambda name, detail=None: None)

    def _note(self, name, detail=None):
        entry = {"phase": name, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if detail:
            entry.update(detail)
        self.events(name, entry)

    def _key(self, purpose, suffix=""):
        install_id = self.installation.installation.get("install_id") or "unknown-install"
        identity = "kiarabot-w3:%s:%s:%s" % (install_id, purpose, suffix)
        return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))

    def control(self):
        if self.client is None:
            from messaging import ControlClient  # noqa: PLC0415 - sibling module

            self.client = ControlClient(self.installation)
        return self.client

    # -- individual steps ---------------------------------------------------------------
    def ensure_account(self, platform_account_id):
        account_id = self.state.get("account_id")
        if account_id:
            self._note("account_reused", {"account_id": account_id})
            return account_id
        account = self.control().create_account(
            "qq", platform_account_id, display_name="desktop-trial",
            idempotency_key=self._key("account", platform_account_id),
        )
        account_id = account["account_id"]
        self.state.set("account_id", account_id)
        self.state.set("platform_account_id", platform_account_id)
        self._note("account_created", {"account_id": account_id})
        return account_id

    def ensure_installation(self, plugin_root):
        import plugin  # noqa: PLC0415 - sibling module

        package = plugin.load_package(plugin_root)
        installation_id = self.state.get("installation_id")
        if installation_id:
            self._note("installation_reused", {"installation_id": installation_id})
        else:
            created = self.control().create_installation(
                package.manifest["id"], package.manifest,
                idempotency_key=self._key("installation", package.manifest["id"]),
            )
            installation_id = created["installation_id"]
            self.state.set("installation_id", installation_id)
            self.state.set("plugin_type_id", package.manifest["id"])
            self.state.set("package_sha256", package.sha256)
            self._note("installation_created", {"installation_id": installation_id})
        # Trial-only local package registry consumed by host.py/chain.py (no business side effects).
        plugin.record_package(self.data_dir, package)
        return installation_id, package

    def ensure_adapter_identity(self):
        adapter_instance_id = self.state.get("adapter_instance_id")
        if not adapter_instance_id:
            adapter_instance_id = str(uuid.uuid4())
            self.state.set("adapter_instance_id", adapter_instance_id)
        recipient_id = "adapter-" + adapter_instance_id
        self.state.set("adapter_recipient_id", recipient_id)
        return adapter_instance_id, recipient_id

    def ensure_recipients(self, account_id, adapter_instance_id):
        import messaging  # noqa: PLC0415 - sibling module

        messaging.ensure_instance_recipient(installation=self.installation)
        result = messaging.register_adapter_recipient(
            account_id, adapter_instance_id, installation=self.installation,
        )
        self._note("recipients_written", {"recipient_id": result["recipient_id"],
                                          "registry": result["path"]})
        self.stack.publish_configs()
        return result

    def _with_identity_offline(self, action):
        """Run the offline assignment tool with Control+Identity stopped (PG stays up).

        W3-01 requires the offline tool to run while the Identity process is not attached to the
        database. The desktop supervisor can bounce those two services independently; a failure
        to restore them is a hard provisioning failure (never a silently degraded stack).
        """
        import supervisor as supervisor_module  # noqa: PLC0415 - W2-01 module (read-only use)

        supervisor = supervisor_module.Supervisor(self.installation.layout)
        stopped = []
        restored = []
        try:
            for name in ("control", "identity"):
                try:
                    stopped.append({"service": name, **supervisor._stop_service(name)})
                except Exception as error:  # noqa: BLE001 - ServiceError shapes vary
                    raise ProvisionError("offline_services_stop_failed",
                                         "%s: %s" % (name, error.__class__.__name__)) from None
            result = action()
        finally:
            for name in ("identity", "control"):
                try:
                    restored.append({"service": name, **supervisor._start_one(name)})
                except Exception as error:  # noqa: BLE001 - surfaced below via state check
                    restored.append({"service": name, "started": False,
                                     "error": error.__class__.__name__})
        if any(item.get("started") is False and item.get("error") for item in restored):
            raise ProvisionError("offline_services_restart_failed", repr(restored))
        return {"outcome": "ok", "stopped": stopped, "restored": restored, "result": result}

    def ensure_grants(self, resources, phase):
        rows = build_assignment_rows(self.installation.installation, resources)
        fingerprint = hashlib.sha256("|".join(sorted(row.fingerprint() for row in rows))
                                     .encode()).hexdigest()
        applied = {item.get("fingerprint")
                   for item in self.state.get("assignments_applied") or []}
        if fingerprint in applied:
            self._note("assignments_reused", {"phase": phase, "assignments": len(rows)})
            return {"outcome": "ok", "reused": True, "assignments": len(rows),
                    "fingerprint": fingerprint}
        tool = AssignmentsTool(self.data_dir)
        applied = self._with_identity_offline(lambda: tool.apply(rows))
        output = applied["result"]
        applied_rows = self.state.get("assignments_applied") or []
        applied_rows.append({"phase": phase, "fingerprint": fingerprint,
                             "assignments": len(rows),
                             "assignment_ids": sorted(row.assignment_id for row in rows)})
        self.state.set("assignments_applied", applied_rows)
        self._note("assignments_applied", {"phase": phase, "assignments": len(rows)})
        return {"outcome": "ok", "reused": False, "assignments": len(rows),
                "fingerprint": fingerprint, "result": output,
                "services": {"stopped": applied["stopped"],
                             "restored": applied["restored"]}}

    def ensure_instance(self, installation_id, *, bootstrap_recipient_id=None):
        """Create/reuse the externally-managed plugin instance.

        With ``bootstrap_recipient_id`` the Runtime issues credential v1 inside the create command
        and Control's fixed-recipient sink performs the first delivery (expected sink version 0).
        This is the supported product path after W3-03: the report reuses the create command's
        installation authority, so no instance-scope grant is required before the instance exists.
        """
        instance_id = self.state.get("instance_id")
        if instance_id:
            self._note("instance_reused", {"instance_id": instance_id})
            return instance_id, None
        payload = self.control().create_instance(
            installation_id, externally_managed=True,
            bootstrap_recipient_id=bootstrap_recipient_id,
            idempotency_key=self._key("instance", installation_id),
        )
        instance = payload["instance"]
        instance_id = instance["instance_id"]
        self.state.set("instance_id", instance_id)
        self.state.set("instance_version",
                       str((instance.get("state") or {}).get("version") or "1"))
        self._note("instance_created", {"instance_id": instance_id})
        return instance_id, payload.get("delivery")

    def _sink_receipt(self, instance_id):
        """Read Control's fixed-recipient receipt metadata for this instance (no secret)."""
        directory = Path(self.installation.credentials_dir)
        receipt = directory / (".delivery.%s.receipt" % instance_id)
        try:
            document = json.loads(receipt.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return document if isinstance(document, dict) else None

    def _resolve_existing_plugin_credential(self, instance_id):
        """Reuse the create-time delivery on a later provision run.

        The instance already exists, so the create command is replayed (no new delivery); the
        authoritative no-secret delivery metadata is read back from Control with the instance
        resource.read grant (set B), and the fixed-recipient receipt/file are cross-checked.
        """
        receipt = self._sink_receipt(instance_id)
        file_path = Path(self.installation.credentials_dir) / (instance_id + ".bootstrap")
        if not receipt or not file_path.is_file():
            return {
                "outcome": "blocked",
                "code": "legacy_instance_without_delivery",
                "detail": "the persisted instance has neither a create-with-recipient delivery "
                          "record nor a matching sink receipt/file; recreate the trial "
                          "installation so the supported path can run.",
            }
        state = "BOOTSTRAP_DELIVERY_PENDING"
        try:
            response = self.control().get_plugin_bootstrap_delivery(
                instance_id, str(receipt.get("delivery_id")))
            delivery = (response or {}).get("delivery") or {}
            if delivery.get("state"):
                state = delivery["state"]
            if delivery.get("credential_version"):
                receipt = dict(receipt, credential_version=delivery["credential_version"])
        except Exception as error:  # noqa: BLE001 - authorization/dependency gaps stay explicit
            if getattr(error, "code", None) not in ("PERMISSION_DENIED", "NOT_FOUND"):
                raise
        delivery = {
            "delivery_id": receipt.get("delivery_id"),
            "credential_version": str(receipt.get("credential_version") or "1"),
            "recipient_id": receipt.get("recipient_id"),
            "state": state,
        }
        result = self._verify_plugin_credential_delivery(instance_id, delivery)
        result["reused"] = True
        return result

    def _verify_plugin_credential_delivery(self, instance_id, delivery):
        """Verify the create-with-recipient first delivery and persist its metadata.

        DELIVERED is the contract-complete state. The sink file/receipt may exist while Runtime's
        intent is still PENDING when the report leg is rejected (W3-03 part 2: Runtime report still
        authorizes plugin.manage on the exact instance). In that case the credential is genuinely
        usable (Runtime authenticates the plugin by its stored digest), but the delivery metadata is
        not DELIVERED and must be reported as such - never fabricated.
        """
        file_path = Path(self.installation.credentials_dir) / (instance_id + ".bootstrap")
        if not delivery:
            raise ProvisionError("plugin_bootstrap_delivery_missing",
                                 "create-with-recipient returned no delivery metadata")
        version = str(delivery.get("credential_version") or "1")
        if version != "1":
            raise ProvisionError(
                "plugin_bootstrap_delivery_unexpected_version",
                "first delivery credential version must be 1, got %s" % version,
            )
        state = delivery.get("state")
        verified = self._verify_credential_file(file_path, "plugin_credential")
        receipt = self._sink_receipt(instance_id)
        receipt_matches = bool(
            receipt
            and str(receipt.get("credential_version")) == version
            and receipt.get("delivery_id") == delivery.get("delivery_id")
            and receipt.get("recipient_id") == INSTANCE_RECIPIENT_ID
        )
        if state != "BOOTSTRAP_DELIVERY_DELIVERED":
            if state == "BOOTSTRAP_DELIVERY_PENDING" and receipt_matches:
                delivery_gap = {
                    "known_gap": "runtime_report_authorization",
                    "detail": "Control sink installed the 0600 credential and wrote the receipt, "
                              "but Runtime report was rejected (it still authorizes "
                              "plugin.manage on the exact instance while Control now uses the "
                              "creation command's installation authority). Credential is "
                              "functionally valid (Runtime authenticates by stored digest); "
                              "delivery metadata stays PENDING, not fabricated as DELIVERED.",
                    "receipt_id": receipt.get("receipt_id"),
                }
                self.state.set("plugin_delivery_id", delivery.get("delivery_id"))
                self.state.set("plugin_delivery_state", state)
                self.state.set("plugin_credential_version", version)
                self.state.set("plugin_delivery_gap", delivery_gap["known_gap"])
                self._note("plugin_credential_sink_delivered_report_pending",
                           {"credential_version": version, "state": state})
                return {"outcome": "ok", "reused": False, "file": str(verified),
                        "credential_version": version, "delivery": delivery,
                        "delivery_state": state, "delivery_gap": delivery_gap}
            raise ProvisionError(
                "plugin_bootstrap_delivery_not_delivered",
                "delivery state %s is not DELIVERED and no matching sink receipt was found "
                "(delivery=%s)" % (state, json.dumps(delivery, sort_keys=True)[:300]),
                status=200, request_id=delivery.get("delivery_id"),
            )
        if not receipt_matches:
            raise ProvisionError(
                "plugin_bootstrap_delivery_receipt_mismatch",
                "delivery reports DELIVERED but the sink receipt is missing/mismatched",
                status=200, request_id=delivery.get("delivery_id"),
            )
        self.state.set("plugin_delivery_id", delivery.get("delivery_id"))
        self.state.set("plugin_delivery_state", state)
        self.state.set("plugin_credential_version", version)
        self.state.pop("plugin_delivery_gap", None)
        self._note("plugin_credential_delivered",
                   {"credential_version": version, "state": state})
        return {"outcome": "ok", "reused": False, "file": str(verified),
                "credential_version": version, "delivery": delivery,
                "delivery_state": state}

    def ensure_plugin_credential(self, instance_id):
        """Recovery path: re-deliver a lost plugin credential through an authorized reissue.

        The supported first delivery happens inside ``create instance + bootstrap_recipient_id``
        (credential v1, sink expected 0). A reissue is only valid once the sink holds the previous
        version - it revokes the current credential and advances the version. If the sink never
        held anything (legacy instance created without a recipient), the reissue cannot satisfy the
        sink CAS and this method reports the precise blocked state instead of pretending success.
        """
        credentials = Path(self.installation.credentials_dir)
        file_path = credentials / (instance_id + ".bootstrap")
        if self.state.get("plugin_delivery_state") == "BOOTSTRAP_DELIVERY_DELIVERED" \
                and file_path.is_file() and self.state.get("plugin_credential_version"):
            self._note("plugin_credential_reused",
                       {"credential_version": self.state.get("plugin_credential_version")})
            return {"outcome": "ok", "reused": True, "file": str(file_path),
                    "credential_version": self.state.get("plugin_credential_version")}
        # The instance was created without a recipient, so Runtime issued credential version 1 and
        # discarded the plaintext in the REST layer (by design). An explicit authorized reissue is
        # the only product path that re-delivers it into the fixed recipient directory.
        last_error = None
        for expected in range(1, 6):
            try:
                response = self.control().reissue_plugin_bootstrap(
                    instance_id, recipient_id=INSTANCE_RECIPIENT_ID,
                    expected_credential_version=expected,
                    idempotency_key=self._key("plugin-reissue", "%s:%s" % (instance_id, expected)),
                )
            except Exception as error:  # noqa: BLE001 - stable error classification below
                last_error = error
                code = getattr(error, "code", None)
                if code in ("CONFLICT", "PERMISSION_DENIED", "NOT_FOUND"):
                    # CONFLICT: expected version is stale (credential already advanced); try the
                    # next version. PERMISSION_DENIED means grants/live reload still pending - a
                    # caller-level retry after reload is handled above this method.
                    if code == "CONFLICT":
                        continue
                raise
            delivery = (response or {}).get("delivery") or {}
            version = str(delivery.get("credential_version") or expected)
            if delivery.get("state") != "BOOTSTRAP_DELIVERY_DELIVERED" or not file_path.is_file():
                raise ProvisionError(
                    "plugin_bootstrap_delivery_not_implemented",
                    "Runtime issued credential v%s (delivery=%s id=%s) but the controlled sink "
                    "does not hold it: target plugin-instance bootstrap delivery is "
                    "CONTRACT_STATUS not_implemented (runtime.proto RuntimeCreateInstanceResponse); "
                    "the Control report step needs an instance-scope delegation that cannot exist "
                    "for a server-allocated instance ID, and a plugin reissue after a recipient-less "
                    "create cannot satisfy the sink CAS (credential v2 vs empty sink v0)."
                    % (version, delivery.get("state"), delivery.get("delivery_id")),
                    status=200, request_id=delivery.get("delivery_id"))
            path = self._verify_credential_file(file_path, "plugin_credential")
            self.state.set("plugin_delivery_id", delivery.get("delivery_id"))
            self.state.set("plugin_delivery_state", delivery.get("state"))
            self.state.set("plugin_credential_version", version)
            self._note("plugin_credential_delivered",
                       {"credential_version": version, "state": delivery.get("state")})
            return {"outcome": "ok", "reused": False, "file": str(path),
                    "credential_version": version, "delivery": delivery}
        raise ProvisionError("plugin_credential_not_delivered",
                             "all expected versions were stale: %s"
                             % (getattr(last_error, "detail", "") or ""))

    def ensure_adapter_binding(self, account_id, adapter_instance_id):
        if self.state.get("adapter_binding_version"):
            self._note("adapter_binding_reused",
                       {"version": self.state.get("adapter_binding_version")})
            return {"outcome": "ok", "reused": True,
                    "version": self.state.get("adapter_binding_version")}
        recipient_id = self.state.get("adapter_recipient_id")
        last_error = None
        attempts = [None]
        version = self.state.get("adapter_binding_version")
        if version:
            attempts.append(int(version))
        for expected in attempts:
            try:
                response = self.control().bind_adapter(
                    account_id, adapter_instance_id, expected_version=expected,
                    bootstrap_recipient_id=recipient_id,
                    idempotency_key=self._key("adapter-bind", account_id),
                )
            except Exception as error:  # noqa: BLE001 - stable classification below
                last_error = error
                if getattr(error, "code", None) == "CONFLICT" and expected is None:
                    continue
                raise
            binding = (response or {}).get("binding") or {}
            delivery = (response or {}).get("delivery") or {}
            self.state.set("adapter_binding_version", str(binding.get("version")))
            self.state.set("adapter_delivery_id", delivery.get("delivery_id"))
            self.state.set("adapter_delivery_state", delivery.get("state"))
            file_path = Path(self.installation.credentials_dir) / (adapter_instance_id
                                                                   + ".bootstrap")
            self._verify_credential_file(file_path, "adapter_credential")
            self._note("adapter_bound", {"binding_version": binding.get("version"),
                                         "delivery_state": delivery.get("state")})
            return {"outcome": "ok", "reused": False, "binding": binding,
                    "delivery": delivery, "file": str(file_path)}
        raise ProvisionError("adapter_binding_failed",
                             getattr(last_error, "detail", "no attempt succeeded")
                             if last_error is not None else "")

    def set_instance_running(self, installation_id, instance_id):
        if self.state.get("instance_desired") == "DESIRED_RUNNING":
            return {"outcome": "ok", "reused": True, "desired": "DESIRED_RUNNING"}
        version = self.state.get("instance_version")
        try:
            response = self.control().set_plugin_state(
                installation_id, instance_id, "DESIRED_RUNNING",
                expected_version=int(version or 1),
                idempotency_key=self._key("instance-running", instance_id),
            )
        except Exception as error:  # noqa: BLE001 - classify only
            raise error
        instance = (response or {}).get("instance") or {}
        state = instance.get("state") or {}
        self.state.set("instance_version", str(state.get("version") or version))
        self.state.set("instance_desired", state.get("desired") or "DESIRED_RUNNING")
        self._note("instance_desired", {"desired": self.state.get("instance_desired")})
        return {"outcome": "ok", "reused": False, "desired": self.state.get("instance_desired"),
                "runtime": (response or {}).get("runtime"),
                "host": (response or {}).get("host"),
                "plugin": (response or {}).get("plugin")}

    @staticmethod
    def _verify_credential_file(path, label):
        path = Path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise ProvisionError("%s_file_missing" % label, str(path)) from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ProvisionError("%s_not_regular" % label, str(path))
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ProvisionError("%s_not_private" % label, str(path))
        return path

    # -- full pipeline ------------------------------------------------------------------
    def run(self, platform_account_id, plugin_root, *, converge_retry=True,
            adapter_only=False):
        started = time.monotonic()
        summary = {"outcome": "ok", "steps": [], "phases": []}
        availability = AssignmentsTool(self.data_dir).availability()
        if not availability["available"]:
            raise ProvisionError(availability["code"], availability.get("detail", ""))
        self._note("stack")
        summary["stack"] = self.stack.ensure_started()
        account_id = self.ensure_account(platform_account_id)
        summary["account_id"] = account_id
        installation_id, package = self.ensure_installation(plugin_root)
        summary["installation_id"] = installation_id
        summary["package_sha256"] = package.sha256
        adapter_instance_id, recipient_id = self.ensure_adapter_identity()
        summary["adapter_instance_id"] = adapter_instance_id
        summary["adapter_recipient_id"] = recipient_id
        self.ensure_recipients(account_id, adapter_instance_id)
        # publish-configs above already wrote the registry into the Control config; the offline
        # grant window below bounces Control+Identity, so the restarted Control loads it.
        summary["grants_a"] = self.ensure_grants(
            {"account": account_id, "installation": installation_id}, "A")
        if adapter_only:
            instance_id, _ = self.ensure_instance(installation_id)
            summary["plugin_credential"] = {
                "outcome": "blocked",
                "code": "plugin_bootstrap_delivery_not_implemented",
                "detail": "adapter-only provisioning: plugin instance exists but its bootstrap "
                          "credential delivery is not exercised in this mode",
            }
        else:
            instance_id, first_delivery = self.ensure_instance(
                installation_id, bootstrap_recipient_id=INSTANCE_RECIPIENT_ID)
            if first_delivery is not None:
                summary["plugin_credential"] = self._verify_plugin_credential_delivery(
                    instance_id, first_delivery)
            else:
                # Resolved after grant set B below (needs instance resource.read for the query).
                summary["plugin_credential"] = None
        summary["instance_id"] = instance_id
        # Grant set B (instance exact scope) - required for the plugin bootstrap reissue and the
        # instance desired-state command.
        summary["grants_b"] = self.ensure_grants({"instance": instance_id}, "B")
        if not adapter_only and summary.get("plugin_credential") is None:
            summary["plugin_credential"] = self._resolve_existing_plugin_credential(instance_id)
        summary.setdefault("plugin_credential", {
            "outcome": "blocked", "code": "plugin_bootstrap_delivery_unavailable"})
        binding = self.ensure_adapter_binding(account_id, adapter_instance_id)
        summary["adapter_binding"] = binding
        summary["instance_desired"] = self.set_instance_running(installation_id, instance_id)
        summary["elapsed_seconds"] = round(time.monotonic() - started, 2)
        summary["state_file"] = str(self.state.path)
        summary["credentials_directory"] = str(self.installation.credentials_dir)
        summary["platform_account_id"] = platform_account_id
        return summary


# -- CLI -----------------------------------------------------------------------------------

def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def _default_plugin_root():
    return str(REPO_ROOT / "plugins" / "local-reply")


def _command_provision(args):
    provisioner = Provisioner(args.data_dir)
    result = provisioner.run(args.platform_account_id, args.plugin_root,
                             converge_retry=not args.no_converge_retry,
                             adapter_only=args.adapter_only)
    _print(result)


def _command_status(args):
    from messaging import Installation  # noqa: PLC0415 - sibling module

    installation = Installation(args.data_dir)
    state = TrialState(args.data_dir)
    _print({"outcome": "ok", "data_dir": str(installation.data_dir),
            "state": state.document,
            "assignments_tool": AssignmentsTool(args.data_dir).availability()})


def _command_assignments(args):
    from messaging import Installation  # noqa: PLC0415 - sibling module

    installation = Installation(args.data_dir)
    state = TrialState(args.data_dir)
    resources = {"account": state.get("account_id"),
                 "installation": state.get("installation_id"),
                 "instance": state.get("instance_id")}
    rows = build_assignment_rows(installation.installation, resources)
    document = {"schema_version": 1, "assignments": [row.to_document() for row in rows]}
    if args.apply:
        tool = AssignmentsTool(args.data_dir)
        _print({"outcome": "ok", "document": document, "result": tool.apply(rows)})
    else:
        _print({"outcome": "ok", "document": document,
                "tool": AssignmentsTool(args.data_dir).availability()})


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    sub = parser.add_subparsers(dest="command", required=True)
    provision = sub.add_parser("provision", help="idempotently provision the real business chain")
    provision.add_argument("--data-dir", default=argparse.SUPPRESS)
    provision.add_argument("--platform-account-id", required=True,
                           help="real QQ id (NapCat) or a loopback fake id, e.g. 10001")
    provision.add_argument("--plugin-root", default=_default_plugin_root())
    provision.add_argument("--no-converge-retry", action="store_true")
    provision.add_argument("--adapter-only", action="store_true",
                           help="provision account/installation/instance/grants and the adapter "
                                "binding without the (currently not implemented) plugin bootstrap "
                                "credential delivery")
    provision.set_defaults(handler=_command_provision)
    status = sub.add_parser("status")
    status.add_argument("--data-dir", default=argparse.SUPPRESS)
    status.set_defaults(handler=_command_status)
    assignments = sub.add_parser("assignments", help="print/apply the offline assignment document")
    assignments.add_argument("--data-dir", default=argparse.SUPPRESS)
    assignments.add_argument("--apply", action="store_true")
    assignments.set_defaults(handler=_command_assignments)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.data_dir:
        args.data_dir = str(DEFAULT_DATA_DIR)
    try:
        args.handler(args)
    except ProvisionError as error:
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
