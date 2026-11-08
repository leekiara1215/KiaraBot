#!/usr/bin/env python3
"""Unit tests for scripts/desktop/plugin.py: canonical manifest bytes, package validation, registries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

import plugin  # noqa: E402

REPO_ROOT = DESKTOP_DIR.parents[1]
LOCAL_REPLY = REPO_ROOT / "plugins" / "local-reply"
SDK_PYTHON = REPO_ROOT / "sdk" / "python" / ".venv" / "bin" / "python"
SDK_GENERATED = REPO_ROOT / "sdk" / "python" / "build" / "generated"


class ManifestEncodingTest(unittest.TestCase):
    def test_local_reply_package_validates(self):
        package = plugin.load_package(LOCAL_REPLY)
        self.assertEqual(package.manifest["id"], "local-reply")
        self.assertEqual(package.sha256, plugin.manifest_sha256(package.manifest))
        self.assertEqual(len(package.sha256), 64)

    def test_encoding_is_field_order_and_omits_defaults(self):
        manifest = {"id": "p", "name": "n", "version": "1", "api_version": "kiarabot.plugin.v1",
                    "runtime": "python-rpc", "entrypoint": "main:create",
                    "capabilities": ["event.message.received"],
                    "permissions": ["message.read", "message.send"], "ordered": True}
        encoded = plugin.canonical_manifest_bytes(manifest)
        # field 1 (id) starts at tag 0x0a, field 7 (capabilities) at 0x3a, field 12 (ordered) 0x60.
        self.assertEqual(encoded[0], 0x0A)
        self.assertIn(bytes([0x3A]), encoded)
        self.assertIn(bytes([0x60, 0x01]), encoded)
        self.assertNotIn(bytes([0x48]), encoded)  # no dependencies field (9)

    def test_encoding_matches_real_protobuf_serialization(self):
        if not SDK_PYTHON.is_file() or not SDK_GENERATED.is_dir():
            self.skipTest("sdk python/protos unavailable")
        manifest = plugin.load_package(LOCAL_REPLY).manifest
        source = (
            "import json,sys\n"
            "sys.path.insert(0, %r)\n"
            "from google.protobuf import json_format\n"
            "from kiarabot.v1 import plugins_pb2\n"
            "data = json.loads(sys.stdin.read())\n"
            "message = json_format.ParseDict(data, plugins_pb2.PluginManifest())\n"
            "print(message.SerializeToString().hex())\n" % str(SDK_GENERATED)
        )
        result = subprocess.run([str(SDK_PYTHON), "-c", source], input=json.dumps(manifest),
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(result.stdout.strip(),
                         plugin.canonical_manifest_bytes(manifest).hex())

    def test_invalid_manifests_are_rejected(self):
        base = {"id": "p", "name": "n", "version": "1", "api_version": "kiarabot.plugin.v1",
                "runtime": "python-rpc", "entrypoint": "main:create", "capabilities": [],
                "permissions": []}
        cases = [
            ({"api_version": "v0"}, "plugin_manifest_invalid"),
            ({"runtime": "go-rpc"}, "plugin_manifest_invalid"),
            ({"capabilities": ["event.unknown"]}, "plugin_manifest_invalid"),
            ({"permissions": ["admin.everything"]}, "plugin_manifest_invalid"),
            ({"dependencies": ["x"]}, "plugin_manifest_invalid"),
            ({"config_schema": "{\"type\":\"object\"}"}, "plugin_manifest_invalid"),
            ({"entrypoint": "missing_module:create"}, "plugin_entrypoint_missing"),
        ]
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-plugin-test-")
        try:
            root = Path(directory.name)
            (root / "main.py").write_text("def create():\n    return None\n")
            for change, code in cases:
                manifest = dict(base)
                manifest.update(change)
                (root / "plugin.json").write_text(json.dumps(manifest))
                with self.assertRaises(plugin.PluginError) as raised:
                    plugin.load_package(root)
                self.assertEqual(raised.exception.code, code, change)
        finally:
            directory.cleanup()


class PluginRegistryTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-plugin-registry-")
        self.data_dir = Path(self.directory.name)
        self.package = plugin.load_package(LOCAL_REPLY)

    def tearDown(self):
        self.directory.cleanup()

    def test_package_record_matches_host_contract(self):
        record = self.package.package_record()
        self.assertEqual(record["plugin_type_id"], "local-reply")
        self.assertEqual(record["root"], str(LOCAL_REPLY.resolve()))
        self.assertEqual(record["sha256"], self.package.sha256)
        self.assertEqual(record["launch_profile"], "python")
        self.assertEqual(record["allowed_argument_names"], [])

    def test_registry_roundtrip_is_private_and_idempotent(self):
        plugin.record_package(self.data_dir, self.package)
        plugin.record_package(self.data_dir, self.package)
        packages = plugin.load_packages(self.data_dir)
        self.assertEqual(len(packages), 1)
        path = plugin.package_registry_path(self.data_dir)
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct((self.data_dir / "config").stat().st_mode & 0o777), "0o700")

    def test_instance_version_registry(self):
        plugin.record_instance(self.data_dir, installation_id="i-1", instance_id="n-1",
                               version="3", desired="DESIRED_RUNNING")
        self.assertEqual(plugin.recorded_instance_version(self.data_dir, "n-1"), 3)
        self.assertIsNone(plugin.recorded_instance_version(self.data_dir, "missing"))
        # update keeps one row per instance
        plugin.record_instance(self.data_dir, installation_id="i-1", instance_id="n-1",
                               version="4", desired="DESIRED_STOPPED")
        document = json.loads(plugin.instance_registry_path(self.data_dir).read_text())
        self.assertEqual(len(document["instances"]), 1)
        self.assertEqual(plugin.recorded_instance_version(self.data_dir, "n-1"), 4)

    def test_malformed_registry_reports_stable_code(self):
        path = plugin.package_registry_path(self.data_dir)
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        with self.assertRaises(plugin.PluginError) as raised:
            plugin.load_packages(self.data_dir)
        self.assertEqual(raised.exception.code, "registry_malformed")


if __name__ == "__main__":
    unittest.main()
