#!/usr/bin/env python3
"""W3-02 real-stack end-to-end acceptance driver (re-runnable).

Pipeline: clean stop -> real target stack start -> idempotent ``provision.py`` -> real adapter +
real external plugin + fake OneBot closed loop (``chain.py e2e``) -> clean stop.

Everything is the product path: resources are created through Control HTTPS, exact grants are
applied by the official offline assignment tool, credentials are delivered by Control's fixed
recipient sink, and the adapter/plugin are the real processes. No SQL/seed shortcuts and no
fabricated success: a failure prints ``HTTP status + stable code + request_id`` plus bounded log
tails and exits non-zero.

Usage:
    python3 scripts/desktop/tests/e2e_real_stack.py [--data-dir DIR]
        [--platform-account-id 10001] [--keep-running] [--skip-stop-first]

    python3 scripts/desktop/tests/e2e_real_stack.py --napcat-setup
        # container setup / status only; prints WebUI URL + QR-scan instructions

Exit codes: 0 = closed loop verified (or NapCat awaiting manual login), 1 = failure.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

import provision as provision_module  # noqa: E402

E2E_TIMEOUT_SECONDS = 420.0
CHAIN_TIMEOUT_SECONDS = 360.0


class _InjectionComplete(Exception):
    """Raised to fall through to the unified finally/print path after an expected failure."""


class DriverError(Exception):
    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        return value


ACTIVE_CHILDREN = []


def kill_tracked_children(timeout=5.0):
    """Kill only process groups this e2e started (tracked Popen objects), never by name."""
    stopped = []
    for child in list(ACTIVE_CHILDREN):
        if child.poll() is not None:
            ACTIVE_CHILDREN.remove(child)
            continue
        try:
            if os.getpgid(child.pid) == child.pid:
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            stopped.append(child.pid)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        if child in ACTIVE_CHILDREN:
            ACTIVE_CHILDREN.remove(child)
    return stopped


def run_json(command, *, timeout, label):
    """Run one stage and always reap its process group, even on timeout/exception."""
    started = time.monotonic()
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True)
    ACTIVE_CHILDREN.append(child)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
        returncode = child.returncode
    except subprocess.TimeoutExpired:
        try:
            if os.getpgid(child.pid) == child.pid:
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
        except (ProcessLookupError, PermissionError, OSError):
            child.kill()
        stdout, stderr = child.communicate()
        raise
    finally:
        if child in ACTIVE_CHILDREN:
            ACTIVE_CHILDREN.remove(child)
    result = {"returncode": returncode, "stdout": stdout, "stderr": stderr}
    if stdout.strip():
        try:
            parsed = json.loads(stdout)
        except ValueError:
            parsed = None
    return {
        "label": label,
        "command": [str(part) for part in command],
        "returncode": returncode,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "json": parsed,
        "stdout_tail": (stdout or "")[-3000:],
        "stderr_tail": (stderr or "")[-2000:],
    }


def stack_running(data_dir):
    try:
        return provision_module.StackControl(data_dir).running()
    except Exception:  # noqa: BLE001 - diagnosis only
        return False


def fresh_install(data_dir):
    """Explicit, guarded reinstall for reproducible acceptance runs."""
    import shutil
    if data_dir.name != "desktop" and not data_dir.name.startswith("desktop-"):
        raise DriverError("fresh_path_refused", "only <repo>/data/desktop* may be reinstalled")
    if data_dir.parent != REPO_ROOT / "data":
        raise DriverError("fresh_path_refused", "data dir must live directly under <repo>/data")
    stop_stack(data_dir)
    if data_dir.exists():
        shutil.rmtree(data_dir)
    install = run_json([sys.executable, str(DESKTOP_DIR / "kiarabot.py"), "install",
                        "--data-dir", str(data_dir), "--json"],
                       timeout=900.0, label="install")
    if install["returncode"] != 0:
        raise DriverError("fresh_install_failed",
                          (install.get("stderr_tail") or install.get("stdout_tail") or "")[-800:])
    return {"outcome": "ok", "installed": True, "elapsed_seconds": install["elapsed_seconds"]}


def stop_stack(data_dir):
    stack = provision_module.StackControl(data_dir)
    if not stack.running():
        return {"outcome": "ok", "already_stopped": True}
    stack.stop()
    return {"outcome": "ok", "already_stopped": False}


def cleanup_run(data_dir, *, keep_running, baseline=None, napcat_mode=False):
    """Unified finally cleanup for stages this run started (PID-record scoped).

    Only PIDs recorded by this installation's own data directory are stopped; a parallel
    test/user stack (different data dir, same checkout) is never touched. Port checks ignore
    listeners that already existed at baseline.
    """
    if keep_running:
        return {"outcome": "ok", "skipped": True,
                "detail": "explicit --keep-running: stack/processes left running"}
    result = {"outcome": "ok", "tracked": None, "stack": None, "verification": None}
    try:
        killed = kill_tracked_children()
        if killed:
            result["killed_stage_children"] = killed
        if napcat_mode:
            # NapCat setup does not own the stack lifecycle; never stop a running stack here.
            result["stack"] = {"skipped": "napcat mode"}
        else:
            try:
                result["stack"] = provision_module.StackControl(data_dir).stop_or_force()
            except Exception as error:  # noqa: BLE001 - fall through to the PID sweep
                result["stack"] = {"clean": False, "error": error.__class__.__name__}
        result["tracked"] = provision_module.stop_recorded_processes(data_dir)
        verification = provision_module.inspect_clean_state(
            data_dir, baseline=baseline, wait=2.0)
        result["verification"] = verification
        if not verification["clean"]:
            result["outcome"] = "failed"
            result["code"] = "cleanup_not_clean"
            result["detail"] = "alive_recorded_pids=%s listening_ports=%s" % (
                verification["alive_recorded_pids"], verification["listening_ports"])
    except Exception as error:  # noqa: BLE001 - cleanup must report, never mask the stage error
        result["outcome"] = "failed"
        result["code"] = "cleanup_failed"
        result["detail"] = error.__class__.__name__
    return result


def napcat_setup(data_dir):
    command = [sys.executable, str(DESKTOP_DIR / "chain.py"), "napcat",
               "--data-dir", str(data_dir)]
    step = run_json(command, timeout=900.0, label="chain napcat")
    report = {"outcome": "ok" if step["returncode"] == 0 else "failed",
              "mode": "napcat-setup", "data_dir": str(data_dir), "step": step}
    if step["returncode"] != 0:
        report["code"] = (step.get("json") or {}).get("code", "napcat_setup_failed")
    else:
        document = step.get("json") or {}
        report["state"] = document.get("state")
        report["webui_url"] = (document.get("setup") or {}).get("webui_url")
        report["webui_password_file"] = (document.get("setup") or {}).get(
            "webui_password_file")
        report["instructions"] = document.get("instructions")
        report["self_id"] = document.get("self_id")
    return (0 if report["outcome"] == "ok" else 1), report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA")
                        or str(DEFAULT_DATA_DIR))
    parser.add_argument("--platform-account-id", default="10001")
    parser.add_argument("--keep-running", action="store_true",
                        help="leave the target stack running after the run (skips cleanup checks)")
    parser.add_argument("--skip-stop-first", action="store_true",
                        help="reuse an already running stack instead of a clean stop/start")
    parser.add_argument("--fresh", action="store_true",
                        help="remove and reinstall the desktop data directory first (guarded: only "
                             "<repo>/data/desktop* paths are eligible)")
    parser.add_argument("--adapter-only", action="store_true",
                        help="verify only the real-stack adapter ingress leg (plugin bootstrap "
                             "delivery is blocked by a target contract gap; see chain.py e2e)")
    parser.add_argument("--napcat-setup", action="store_true",
                        help="only run NapCat container setup and print QR-scan instructions")
    parser.add_argument("--fail-stage", choices=("provision", "chain"),
                        help="failure-injection: run a stage that must fail, then verify cleanup")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).resolve()
    baseline = None
    started = time.monotonic()
    report = {"outcome": "ok", "data_dir": str(data_dir), "steps": {}}
    if args.napcat_setup:
        baseline = provision_module.port_baseline()
        report["port_baseline_listening"] = sorted(
            port for port, up in baseline.items() if up)
        report["mode"] = "napcat-setup"
        try:
            rc, napcat_report = napcat_setup(data_dir)
            report["napcat"] = napcat_report
            if rc != 0:
                report["outcome"] = "failed"
                report["code"] = napcat_report.get("code", "napcat_setup_failed")
        finally:
            cleanup = cleanup_run(data_dir, keep_running=args.keep_running,
                                  baseline=baseline, napcat_mode=True)
            report["cleanup"] = cleanup
            if cleanup.get("outcome") != "ok" and report["outcome"] == "ok":
                report["outcome"] = "failed"
                report["code"] = cleanup.get("code", "cleanup_not_clean")
                report["detail"] = cleanup.get("detail", "")
            report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["outcome"] == "ok" else 1
    baseline_running = stack_running(data_dir)
    try:
        if args.fresh:
            report["steps"]["fresh"] = fresh_install(data_dir)
        if not args.skip_stop_first:
            report["steps"]["stop_before"] = stop_stack(data_dir)
        # Snapshot the ports that belong to other running stacks/tests *after* our pre-stop: only
        # ports free at this point can be proven to be leaked by our own run.
        baseline = provision_module.port_baseline()
        report["port_baseline_listening"] = sorted(
            port for port, up in baseline.items() if up)
        if args.fail_stage == "provision":
            # Injected failure: the stack is started by provision, then the missing plugin root
            # aborts it mid-way. The finally block must still clean every owned process.
            provision = run_json(
                [sys.executable, str(DESKTOP_DIR / "provision.py"), "provision",
                 "--data-dir", str(data_dir), "--platform-account-id",
                 args.platform_account_id, "--plugin-root",
                 str(data_dir / "missing-plugin-root")],
                timeout=CHAIN_TIMEOUT_SECONDS, label="provision failure injection")
            report["steps"]["failure_injection"] = provision
            if provision["returncode"] == 0:
                raise DriverError("failure_injection_did_not_fail",
                                  "provision unexpectedly succeeded")
            report["failure_injected"] = {
                "stage": "provision",
                "returncode": provision["returncode"],
                "code": (provision.get("json") or {}).get("code"),
            }
            raise _InjectionComplete()
        if args.fail_stage == "chain":
            # Provision normally, then sabotage only the plugin credential: chain startup has
            # already spawned the real adapter + fake platform when the plugin step fails, which
            # is exactly the partial-start leak we must clean.
            provision = run_json(
                [sys.executable, str(DESKTOP_DIR / "provision.py"), "provision",
                 "--data-dir", str(data_dir), "--platform-account-id",
                 args.platform_account_id],
                timeout=CHAIN_TIMEOUT_SECONDS, label="chain failure injection provision")
            report["steps"]["failure_injection_provision"] = provision
            if provision["returncode"] != 0:
                raise DriverError("failure_injection_setup_failed",
                                  (provision.get("json") or {}).get("code", ""))
            state = json.loads((data_dir / "config" / "trial-chain.json").read_text())
            instance_id = state.get("instance_id")
            credential = data_dir / "secrets" / "credentials" / (instance_id + ".bootstrap")
            if not credential.is_file():
                raise DriverError("failure_injection_credential_missing", str(credential))
            parked = credential.parent / (instance_id + ".bootstrap.parked")
            credential.rename(parked)
            try:
                chain = run_json(
                    [sys.executable, str(DESKTOP_DIR / "chain.py"), "e2e",
                     "--data-dir", str(data_dir), "--platform-account-id",
                     args.platform_account_id],
                    timeout=CHAIN_TIMEOUT_SECONDS, label="chain failure injection")
            finally:
                if parked.is_file():
                    parked.rename(credential)
            report["steps"]["failure_injection"] = chain
            if chain["returncode"] == 0:
                raise DriverError("failure_injection_did_not_fail",
                                  "chain unexpectedly succeeded")
            report["failure_injected"] = {
                "stage": "chain",
                "returncode": chain["returncode"],
                "code": (chain.get("json") or {}).get("code"),
            }
            raise _InjectionComplete()

        chain_command = [sys.executable, str(DESKTOP_DIR / "chain.py"), "e2e",
                         "--data-dir", str(data_dir),
                         "--platform-account-id", args.platform_account_id]
        if args.adapter_only:
            chain_command.append("--adapter-only")
        chain = run_json(chain_command, timeout=CHAIN_TIMEOUT_SECONDS, label="chain e2e")
        report["steps"]["chain_e2e"] = chain
        document = chain.get("json") or {}
        verified = document.get("closed_loop") is True or \
            document.get("adapter_only_verified") is True
        if chain["returncode"] != 0 or not verified:
            report["outcome"] = "failed"
            report["code"] = document.get("code") or "CHAIN_E2E_FAILED"
            failed_step = document.get("provision") or {}
            if isinstance(failed_step, dict) and failed_step.get("code"):
                report["code"] = failed_step["code"]
            report["detail"] = document.get("detail") or "chain e2e did not close the loop"
            report["diagnostics"] = document.get("diagnostics") or {
                "stdout_tail": chain["stdout_tail"], "stderr_tail": chain["stderr_tail"]}
        else:
            provision_summary = document.get("provision") or {}
            report["ids"] = {
                "account_id": provision_summary.get("account_id"),
                "installation_id": provision_summary.get("installation_id"),
                "instance_id": provision_summary.get("instance_id"),
                "adapter_instance_id": provision_summary.get("adapter_instance_id"),
                "adapter_recipient_id": provision_summary.get("adapter_recipient_id"),
            }
            report["deliveries"] = {
                "plugin": provision_summary.get("plugin_credential"),
                "adapter": provision_summary.get("adapter_binding"),
            }
            if document.get("adapter_only_verified"):
                report["adapter_only"] = {
                    "event_accepted": document.get("event_accepted"), "closed_loop": False}
                report["provision"] = provision_summary
            else:
                message = document.get("message") or {}
                report["fake_onebot"] = {
                    "reply_text": document.get("reply_text"),
                    "replies": message.get("replies"),
                    "attempts": message.get("attempts"),
                    "platform_reply": message.get("reply"),
                }
                report["provision_steps"] = list(provision_summary.get("steps") or [])
    except subprocess.TimeoutExpired as error:
        report["outcome"] = "failed"
        report["code"] = "E2E_TIMEOUT"
        report["detail"] = "%s after %ss" % (error.cmd, error.timeout)
    except _InjectionComplete:
        pass
    except DriverError as error:
        report["outcome"] = "failed"
        report.update(error.as_dict())
    except Exception as error:  # noqa: BLE001 - bounded diagnosis
        report["outcome"] = "failed"
        report["code"] = "INTERNAL"
        report["detail"] = error.__class__.__name__
    finally:
        cleanup = cleanup_run(data_dir, keep_running=args.keep_running, baseline=baseline)
        report["cleanup"] = cleanup
        if cleanup.get("outcome") != "ok" and report["outcome"] == "ok":
            report["outcome"] = "failed"
            report["code"] = cleanup.get("code", "cleanup_not_clean")
            report["detail"] = cleanup.get("detail", "")
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["outcome"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
