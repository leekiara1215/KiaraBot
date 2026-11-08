#!/usr/bin/env python3
"""Unit tests for the PID-tracked cleanup guard (provision.py) and the e2e stage runner.

Design rule under test: cleanup never scans/kills by process name. Only PIDs recorded in the
installation's own data directory (supervisor process table, chain record, private PostgreSQL
postmaster pid) are terminated; a parallel test/user stack with another data directory is safe.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

import provision  # noqa: E402


class RecordedProcessTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-cleanup-test-")
        self.data_dir = Path(self.directory.name) / "data"
        (self.data_dir / "run").mkdir(parents=True)
        (self.data_dir / "config").mkdir()
        (self.data_dir / "postgres" / "cluster").mkdir(parents=True)
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        self.directory.cleanup()

    def spawn(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.children.append(child)
        return child

    def write_processes(self, mapping):
        (self.data_dir / "run" / "processes.json").write_text(json.dumps(
            {"schema_version": 1,
             "processes": {name: {"pid": pid} for name, pid in mapping.items()}}))

    def write_chain(self, mapping):
        (self.data_dir / "run" / "trial-chain.json").write_text(json.dumps(
            {"schema_version": 1, "adapter": {"pid": mapping.get("adapter")},
             "plugin": {"pid": mapping.get("plugin")}}))

    def write_postmaster(self, pid):
        (self.data_dir / "postgres" / "cluster" / "postmaster.pid").write_text(
            "%d\n%s\n" % (pid, "x" * 32))

    # -- recording -------------------------------------------------------------------
    def test_records_all_owned_pid_sources(self):
        self.write_processes({"identity": 11111, "control": 22222})
        self.write_chain({"adapter": 33333, "plugin": 44444})
        self.write_postmaster(55555)
        records = provision.recorded_pids(self.data_dir)
        self.assertEqual(records, {"identity": 11111, "control": 22222,
                                   "adapter": 33333, "plugin": 44444,
                                   "postgres": 55555})

    def test_missing_or_malformed_records_are_ignored(self):
        (self.data_dir / "run" / "processes.json").write_text("{not json")
        self.assertEqual(provision.recorded_pids(self.data_dir), {})
        self.write_processes({"control": "not-a-pid"})
        self.assertEqual(provision.recorded_pids(self.data_dir), {})

    # -- terminating -----------------------------------------------------------------
    def test_stop_only_recorded_pids(self):
        recorded = self.spawn()
        unrelated = self.spawn()
        self.write_processes({"control": recorded.pid})
        result = provision.stop_recorded_processes(self.data_dir, timeout=5.0)
        self.assertTrue(result["clean"])
        self.assertIsNotNone(recorded.poll())
        self.assertIsNone(unrelated.poll())  # never touched by name/global scan

    def test_chain_record_is_cleaned_too(self):
        adapter = self.spawn()
        plugin = self.spawn()
        self.write_chain({"adapter": adapter.pid, "plugin": plugin.pid})
        result = provision.stop_recorded_processes(self.data_dir, timeout=5.0)
        self.assertTrue(result["clean"])
        self.assertIsNotNone(adapter.poll())
        self.assertIsNotNone(plugin.poll())

    def test_already_gone_pid_is_not_an_error(self):
        child = self.spawn()
        self.write_processes({"control": child.pid})
        child.kill()
        child.wait(timeout=5)
        result = provision.stop_recorded_processes(self.data_dir, timeout=2.0)
        self.assertTrue(result["clean"])
        self.assertIn({"name": "control", "pid": child.pid}, result["already_gone"])

    # -- ports/verification ----------------------------------------------------------
    def test_used_ports_reads_endpoints(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        (self.data_dir / "config" / "endpoints.json").write_text(json.dumps(
            {"ports": {"control_https": port}}))
        self.assertEqual(provision.used_ports(self.data_dir), [port])

    def test_inspect_clean_state_ignores_baseline_listeners(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            report = provision.inspect_clean_state(
                self.data_dir, ports=[port], baseline={port: True})
        self.assertTrue(report["clean"])  # already listening before the run: not our leak
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            report = provision.inspect_clean_state(
                self.data_dir, ports=[port], baseline={port: False})
        self.assertFalse(report["clean"])
        self.assertEqual(report["listening_ports"], [port])

    def test_inspect_clean_state_reports_alive_recorded_pid(self):
        child = self.spawn()
        self.write_processes({"control": child.pid})
        report = provision.inspect_clean_state(self.data_dir, ports=[])
        self.assertFalse(report["clean"])
        self.assertEqual(report["alive_recorded_pids"],
                         [{"name": "control", "pid": child.pid}])
        with self.assertRaises(provision.ProvisionError) as raised:
            provision.assert_clean_state(self.data_dir, ports=[])
        self.assertEqual(raised.exception.code, "cleanup_not_clean")

    def test_clean_state_when_nothing_recorded(self):
        report = provision.inspect_clean_state(self.data_dir, ports=[])
        self.assertTrue(report["clean"])

    def test_guarded_ports_include_stack_and_fallback(self):
        for port in (8443, 18443, 55432, 56001, 56041, 8445, 18445):
            self.assertIn(port, provision.GUARDED_PORTS)


class StackFallbackTest(unittest.TestCase):
    def test_stop_or_force_uses_recorded_pids_when_supervisor_fails(self):
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-cleanup-stack-")
        try:
            data_dir = Path(directory.name) / "data"
            (data_dir / "run").mkdir(parents=True)
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                (data_dir / "run" / "processes.json").write_text(json.dumps(
                    {"processes": {"control": {"pid": child.pid}}}))
                stack = provision.StackControl(data_dir)
                result = stack.stop_or_force()
                self.assertIn(result["error"]["code"],
                              ("stack_stop_failed", "desktop_cli_missing"))
                self.assertTrue(result["clean"])
                self.assertIsNotNone(child.poll())  # recorded pid was stopped
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
        finally:
            directory.cleanup()


if __name__ == "__main__":
    unittest.main()
