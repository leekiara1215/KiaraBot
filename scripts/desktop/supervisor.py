#!/usr/bin/env python3
"""Whole-stack lifecycle: ordered start with real readiness, reverse-order stop.

Start order: private PostgreSQL → Identity → Runtime → Scheduler/Model → Control →
local HTTPS gateway. Every step waits for the service's own probe to report
``HEALTHY`` (Control additionally for its HTTPS listener, the gateway for a real
TLS ``GET /`` against the instance CA).

Stop order is the reverse and ends with a clean PostgreSQL shutdown. Every pid is
verified as owned by this installation before a signal is sent, and the process
table is emptied, so a stopped stack never leaves a desktop-managed child process
behind.
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time

import config
import layout as layout_module
import postgres
import services
import state as state_module

GATEWAY_MODULE = Path(__file__).resolve().parent / "gateway.py"
GATEWAY_START_TIMEOUT_SECONDS = 20.0

START_ORDER = ("identity", "runtime", "scheduler", "model", "control")
STOP_ORDER = ("control", "model", "scheduler", "runtime", "identity")


class SupervisorError(Exception):
    def __init__(self, code, detail, log_tail=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.log_tail = log_tail or []


def _gateway_ready(layout, timeout=GATEWAY_START_TIMEOUT_SECONDS):
    endpoints = layout.load_endpoints()
    if endpoints is None:
        return False
    port = endpoints["ports"]["gateway"]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(layout.tls_dir / "ca.pem"))
    context.check_hostname = True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        connection = None
        try:
            connection = http.client.HTTPSConnection(
                "localhost", port, context=context, timeout=2
            )
            connection.request("GET", "/")
            response = connection.getresponse()
            body = response.read(4096)
            if response.status == 200 and b'id="root"' in body:
                return True
        except (OSError, http.client.HTTPException, ssl.SSLError):
            time.sleep(0.1)
        finally:
            if connection is not None:
                connection.close()
    return False


class Supervisor:
    def __init__(self, layout):
        self.layout = layout
        self.processes = services.ProcessTable(layout)
        self.pg = postgres.Postgres(layout)

    # -- start ---------------------------------------------------------------
    def start(self, include_gateway=True):
        state = state_module.InstallState.load(self.layout.state_file)
        if state is None or not state.is_complete():
            phase = state.phase if state is not None else "absent"
            raise SupervisorError(
                "install_incomplete",
                "installation is not complete (phase %s); run install first" % phase,
            )
        endpoints = self.layout.load_endpoints()
        if endpoints is None:
            raise SupervisorError("endpoints_missing", "config/endpoints.json is missing")
        problems = config.config_problems(self.layout)
        if problems:
            raise SupervisorError(
                "config_invalid", "published configuration is invalid: %s" % problems
            )
        started = []
        self.pg.set_port(endpoints["ports"]["postgres"])
        self._check_ports(endpoints)
        try:
            if not self.pg.running():
                self.pg.start()
                started.append("postgres")
            # A real TLS+SCRAM round-trip proves the database is usable, not just bound.
            self.pg.psql("SELECT 1;")
            report = {}
            for name in START_ORDER:
                started_at = time.monotonic()
                outcome = self._start_one(name)
                outcome["duration_ms"] = int((time.monotonic() - started_at) * 1000)
                report[name] = outcome
            if include_gateway:
                report["gateway"] = self._start_gateway()
            return {
                "result": "started",
                "started": started,
                "services": report,
                "endpoints": endpoints,
                "urls": {
                    "gateway": endpoints["gateway_url"],
                    "control": endpoints["control_url"],
                },
            }
        except Exception:
            self._stop_quietly()
            raise

    def _check_ports(self, endpoints):
        """Fail fast on a listener we do not own instead of silently failing to bind."""
        tracked = self.processes.entries()

        def owned(name):
            entry = tracked.get(name) or {}
            pid = entry.get("pid")
            return services.process_alive(pid) and services.owns_process(pid, self.layout, entry)

        conflicts = []
        for name in START_ORDER:
            spec = services.SERVICE_SPECS[name]
            for key in ("probe", "grpc", "bridge", "https"):
                port_name = spec.get(key)
                if not port_name:
                    continue
                port = endpoints["ports"][port_name]
                if not layout_module.port_is_free(port) and not owned(name):
                    conflicts.append({"name": port_name, "port": port, "service": name})
        gateway_port = endpoints["ports"]["gateway"]
        if not layout_module.port_is_free(gateway_port) and not owned("gateway"):
            conflicts.append({"name": "gateway", "port": gateway_port, "service": "gateway"})
        postgres_port = endpoints["ports"]["postgres"]
        if not layout_module.port_is_free(postgres_port) and not self.pg.running():
            conflicts.append({"name": "postgres", "port": postgres_port, "service": "postgres"})
        if conflicts:
            raise SupervisorError(
                "port_in_use",
                "recorded install ports are already bound by another process: %s; "
                "stop that process (or a stale desktop stack) before starting" % conflicts,
            )

    def _start_one(self, name):
        entry = self.processes.get(name) or {}
        pid = entry.get("pid")
        probe_port = entry.get("probe_port")
        if services.process_alive(pid) and services.owns_process(pid, self.layout, entry):
            if probe_port is None:
                probe_port = self._probe_port(name)
            if services.wait_ready(probe_port, timeout=3.0):
                return {"started": False, "pid": pid, "probe_ready": True}
            services.stop_pid(pid, self.layout, name, entry)
            self.processes.remove(name)
        return services.start_service(self.layout, name, self.processes)

    def _probe_port(self, name):
        endpoints = self.layout.load_endpoints()
        port_name = services.SERVICE_SPECS[name]["probe"]
        return endpoints["ports"][port_name] if port_name else 0

    def _start_gateway(self):
        entry = self.processes.get("gateway") or {}
        pid = entry.get("pid")
        if services.process_alive(pid) and services.owns_process(pid, self.layout, entry):
            if _gateway_ready(self.layout, timeout=3.0):
                return {"started": False, "pid": pid, "ready": True}
            services.stop_pid(pid, self.layout, "gateway", entry)
            self.processes.remove("gateway")
        gateway_config = config.load_gateway_config(self.layout)
        log_path = self.layout.log_file("gateway")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            child = subprocess.Popen(
                [sys.executable, str(GATEWAY_MODULE), "--config",
                 str(self.layout.config_dir / "gateway.json")],
                stdin=subprocess.DEVNULL,
                stdout=descriptor,
                stderr=descriptor,
                env=services.clean_environment(),
                start_new_session=True,
                cwd=str(self.layout.data_dir),
            )
        finally:
            os.close(descriptor)
        self.processes.record(
            "gateway",
            {
                "name": "gateway",
                "pid": child.pid,
                "pid_start_unix": services.process_start_unix(child.pid),
                "binary": services.process_executable(child.pid) or sys.executable,
                "started_at_ms": int(time.time() * 1000),
                "log": str(log_path),
                "listen": gateway_config["listen"],
                "origin": gateway_config["origin"],
            },
        )
        if not _gateway_ready(self.layout):
            services.stop_pid(child.pid, self.layout, "gateway", self.processes.get("gateway"))
            self.processes.remove("gateway")
            raise SupervisorError(
                "gateway_not_ready",
                "local HTTPS gateway did not serve the panel within %.0fs; see %s"
                % (GATEWAY_START_TIMEOUT_SECONDS, log_path),
                log_tail=services.read_log_tail(log_path),
            )
        return {"started": True, "pid": child.pid, "ready": True}

    # -- stop ----------------------------------------------------------------
    def stop(self):
        results = {}
        failures = []
        for name in STOP_ORDER:
            try:
                results[name] = self._stop_service(name)
            except services.ServiceError as error:
                failures.append({"service": name, "code": error.code, "detail": error.detail})
        try:
            results["gateway"] = self._stop_gateway()
        except services.ServiceError as error:
            failures.append({"service": "gateway", "code": error.code, "detail": error.detail})
        try:
            self.pg.set_port(self._postgres_port())
            results["postgres"] = self.pg.stop()
        except (postgres.PostgresError, layout_module.LayoutError) as error:
            failures.append({"service": "postgres", "code": getattr(error, "code", "pg_stop_failed"),
                             "detail": str(error)})
        leftovers = self.residual_processes()
        if failures or leftovers:
            raise SupervisorError(
                "stop_incomplete",
                "stop did not converge: failures=%s leftovers=%s" % (failures, leftovers),
            )
        return {
            "result": "stopped",
            "stopped": results,
            "postgres_running": self.pg.running() if self.pg.initialized() else False,
        }

    def _postgres_port(self):
        endpoints = self.layout.load_endpoints()
        return int(endpoints["ports"]["postgres"]) if endpoints else None

    def _stop_service(self, name):
        return services.stop_service(self.layout, name, self.processes)

    def _stop_gateway(self):
        entry = self.processes.get("gateway") or {}
        pid = entry.get("pid")
        if not pid:
            return {"stopped": False, "pid": None}
        result = services.stop_pid(pid, self.layout, "gateway", entry)
        self.processes.remove("gateway")
        return dict(result, pid=pid)

    def _stop_quietly(self):
        for name in STOP_ORDER:
            try:
                self._stop_service(name)
            except services.ServiceError:
                pass
        try:
            self._stop_gateway()
        except services.ServiceError:
            pass
        try:
            if self.pg.initialized() and self.pg.running():
                self.pg.stop()
        except postgres.PostgresError:
            pass

    def residual_processes(self):
        """pids still alive from the recorded table; used by stop verification."""
        leftovers = []
        for name, entry in self.processes.entries().items():
            pid = entry.get("pid")
            if services.process_alive(pid):
                leftovers.append({"name": name, "pid": pid})
        return leftovers

    # -- status --------------------------------------------------------------
    def status(self):
        state = state_module.InstallState.load(self.layout.state_file)
        endpoints = self.layout.load_endpoints()
        report = {
            "installed": state is not None and state.is_complete(),
            "install": state.summary() if state is not None else None,
            "data_dir": str(self.layout.data_dir),
            "endpoints": endpoints,
            "urls": None,
            "services": {},
            "gateway": {"running": False, "ready": False},
            "postgres": None,
            "running": False,
        }
        if endpoints is None:
            return report
        report["urls"] = {
            "gateway": endpoints["gateway_url"],
            "control": endpoints["control_url"],
        }
        self.pg.set_port(endpoints["ports"]["postgres"])
        try:
            report["postgres"] = self.pg.summary()
        except postgres.PostgresError as error:
            report["postgres"] = {"error": error.code}
        any_running = False
        for name in START_ORDER:
            observation = services.service_running(self.layout, name, self.processes)
            report["services"][name] = observation
            any_running = any_running or observation.get("running", False)
        entry = self.processes.get("gateway") or {}
        pid = entry.get("pid")
        gateway_running = services.process_alive(pid) and services.owns_process(
            pid, self.layout, entry
        )
        report["gateway"] = {
            "running": bool(gateway_running),
            "pid": pid if gateway_running else None,
            "ready": _gateway_ready(self.layout, timeout=1.0) if gateway_running else False,
            "listen": entry.get("listen"),
            "url": endpoints["gateway_url"],
        }
        postgres_running = bool(report["postgres"] and report["postgres"].get("running"))
        report["running"] = bool(
            report["installed"]
            and postgres_running
            and all(
                report["services"][name].get("running")
                and report["services"][name].get("probe_ready")
                for name in START_ORDER
            )
            and report["gateway"]["ready"]
        )
        return report


def _resolve_layout(data_dir=None):
    return layout_module.Layout(data_dir=data_dir)


def load_configuration(layout):
    return json.loads((layout.config_dir / "gateway.json").read_text(encoding="utf-8"))
