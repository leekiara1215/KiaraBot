#!/usr/bin/env python3
"""Unit tests for scripts/desktop/host.py: strict host config, profiles, journal probe."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

import host  # noqa: E402


class _LayoutStub:
    def __init__(self, root):
        self.root = root

    def tls(self, name):
        return self.root / "tls" / name

    def config_file(self, name):
        return self.root / "config" / ("%s.json" % name)

    def service_binary(self, name):
        return self.root / "bin" / ("kiarabot-%s" % name)


class _InstallationStub:
    def __init__(self, root, packages):
        self.root = root
        self.data_dir = root
        self.layout = _LayoutStub(root)
        self.ports = {"identity_grpc": 56001, "runtime_grpc": 56011, "runtime_bridge": 56013}
        self.host_id = "host-1"
        self.tls_dir = root / "tls"
        (root / "tls").mkdir(parents=True, exist_ok=True)
        (root / "tls" / "ca.pem").write_text("ca")
        (root / "tls" / "host.pem").write_text("cert")
        (root / "tls" / "host.key").write_text("key")
        self.credentials = root / "secrets" / "credentials"
        self.credentials.mkdir(parents=True)
        self.credentials.chmod(0o700)
        self.packages = packages

    @property
    def ca_file(self):
        return self.root / "tls" / "ca.pem"

    @property
    def credentials_dir(self):
        return self.credentials

    @property
    def runtime_bridge_endpoint(self):
        return "127.0.0.1:56013"


def _package(root):
    return {
        "plugin_type_id": "local-reply", "root": str(root),
        "sha256": "a" * 64, "launch_profile": "python", "allowed_argument_names": [],
    }


class HostConfigTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-host-test-")
        self.root = Path(self.directory.name)
        self.plugin_root = self.root / "plugin-root"
        self.plugin_root.mkdir()
        self.package = _package(self.plugin_root)
        self.installation = _InstallationStub(self.root, [dict(self.package)])

    def tearDown(self):
        self.directory.cleanup()

    def test_config_matches_strict_plugin_host_schema(self):
        document = host.build_host_config(self.installation, [dict(self.package)])
        self.assertEqual(set(document),
                         {"schema_version", "service", "probe_listen", "grpc_listen", "tls",
                          "identity_endpoint", "host"})
        self.assertEqual(document["service"], "plugin-host")
        self.assertEqual(set(document["host"]),
                         {"host_id", "sqlite_path", "runtime_endpoint", "credential_directory",
                          "packages", "profiles", "environment"})
        self.assertEqual(document["host"]["host_id"], "host-1")
        self.assertEqual(document["host"]["runtime_endpoint"], "127.0.0.1:56011")
        self.assertEqual(document["host"]["packages"][0]["sha256"], "a" * 64)
        profile = document["host"]["profiles"][0]
        self.assertEqual(set(profile), {"name", "executable", "fixed_arguments",
                                        "allowed_environment_names", "credential_environment"})
        self.assertEqual(profile["credential_environment"], "KIARABOT_PLUGIN_BOOTSTRAP")
        self.assertIn("KIARABOT_PLUGIN_BOOTSTRAP", profile["allowed_environment_names"])
        self.assertIn("PLUGIN_DIAGNOSTIC_DIRECTORY", profile["allowed_environment_names"])
        diagnostic_dir = Path(document["host"]["environment"]["PLUGIN_DIAGNOSTIC_DIRECTORY"])
        self.assertEqual(diagnostic_dir, (Path(self.installation.data_dir) / "logs" / "plugin-events").resolve())
        self.assertEqual(diagnostic_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(document["host"]["environment"]["PLUGIN_CORE_ENDPOINT"],
                         "127.0.0.1:56013")
        self.assertTrue(document["host"]["environment"]["PLUGIN_TLS_ROOT"].endswith("ca.pem"))

    def test_config_requires_at_least_one_package(self):
        with self.assertRaises(host.HostError) as raised:
            host.build_host_config(self.installation, [])
        self.assertEqual(raised.exception.code, "plugin_packages_missing")

    def test_packages_must_have_existing_root(self):
        broken = dict(self.package, root=str(self.root / "missing"))
        # The package registry loader is the gate that rejects missing package roots before a
        # Host config could reference them.
        registry = self.root / "config" / "plugin-packages.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"schema": 1, "packages": [broken]}))
        with self.assertRaises(host.HostError) as loader:
            host.load_packages(self.root)
        self.assertEqual(loader.exception.code, "plugin_root_missing")

    def test_write_config_reuses_allocated_ports(self):
        registry = self.root / "config" / "plugin-packages.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"schema": 1, "packages": [dict(self.package)]}))
        first = host.write_host_config(self.installation)
        second = host.write_host_config(self.installation)
        self.assertEqual(first["probe_listen"], second["probe_listen"])
        self.assertEqual(first["grpc_listen"], second["grpc_listen"])
        path = self.root / "config" / "host.json"
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_journal_summary_counts_rows(self):
        path = self.root / "host" / "host.sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(path)) as database:
            database.executescript(
                "CREATE TABLE command_journal(id TEXT);"
                "CREATE TABLE managed_executions(id TEXT);"
                "CREATE TABLE execution_observations(id TEXT);"
                "INSERT INTO command_journal VALUES ('a'),('b');"
                "INSERT INTO managed_executions VALUES ('a');"
                "INSERT INTO execution_observations VALUES ('a');"
            )
        summary = host.journal_summary(path)
        self.assertTrue(summary["present"])
        self.assertEqual(summary["command_journal"], 2)
        self.assertEqual(summary["managed_executions"], 1)
        self.assertEqual(summary["execution_observations"], 1)

    def test_missing_journal_is_not_a_success_claim(self):
        summary = host.journal_summary(self.root / "host" / "missing.sqlite")
        self.assertFalse(summary["present"])

    def test_loopback_port_allocation_returns_free_port(self):
        port = host.free_loopback_port()
        self.assertTrue(0 < port < 65536)


if __name__ == "__main__":
    unittest.main()
