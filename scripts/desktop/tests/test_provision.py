#!/usr/bin/env python3
"""Unit tests for scripts/desktop/provision.py (offline assignment adapter, state, stack CLI).

No network/stack required: fake CLI binaries are disposable scripts in a temporary directory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

import provision  # noqa: E402

INSTALLATION = {
    "administrator_id": "11111111-1111-4111-8111-111111111111",
    "control_id": "22222222-2222-4222-8222-222222222222",
    "install_id": "33333333-3333-4333-8333-333333333333",
}
ACCOUNT = "44444444-4444-4444-8444-444444444444"
INSTALLATION_ID = "55555555-5555-4555-8555-555555555555"
INSTANCE = "66666666-6666-4666-8666-666666666666"


class AssignmentRowTest(unittest.TestCase):
    def test_scope_uses_wire_kind_names(self):
        row = provision.AssignmentRow(INSTALLATION["administrator_id"], "account", ACCOUNT,
                                      provision.ACCOUNT_PERMISSIONS)
        self.assertEqual(row.scope, [{"kind": "RESOURCE_ACCOUNT", "id": ACCOUNT}])

    def test_assignment_id_is_content_addressed(self):
        first = provision.AssignmentRow(INSTALLATION["administrator_id"], "account", ACCOUNT,
                                        provision.ACCOUNT_PERMISSIONS)
        second = provision.AssignmentRow(INSTALLATION["administrator_id"], "account", ACCOUNT,
                                         provision.ACCOUNT_PERMISSIONS)
        changed = provision.AssignmentRow(INSTALLATION["administrator_id"], "account", ACCOUNT,
                                          provision.ACCOUNT_PERMISSIONS + ("message.read",))
        self.assertEqual(first.assignment_id, second.assignment_id)
        self.assertNotEqual(first.assignment_id, changed.assignment_id)
        self.assertRegex(first.assignment_id,
                         r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

    def test_document_and_fingerprint_are_stable(self):
        row = provision.AssignmentRow(INSTALLATION["control_id"], "instance", INSTANCE,
                                      provision.INSTANCE_PERMISSIONS)
        document = row.to_document()
        self.assertEqual(set(document), {"assignment_id", "principal_id", "permissions",
                                         "scope"})
        self.assertEqual(document["permissions"], sorted(set(provision.INSTANCE_PERMISSIONS)))
        self.assertEqual(row.fingerprint(), row.fingerprint())
        self.assertEqual(len(row.fingerprint()), 64)

    def test_build_rows_covers_both_principals(self):
        rows = provision.build_assignment_rows(
            INSTALLATION, {"account": ACCOUNT, "installation": INSTALLATION_ID,
                           "instance": INSTANCE})
        self.assertEqual(len(rows), 6)
        principals = {row.principal_id for row in rows}
        self.assertEqual(principals,
                         {INSTALLATION["administrator_id"], INSTALLATION["control_id"]})
        kinds = {(row.principal_id, row.kind) for row in rows}
        self.assertEqual(len(kinds), 6)
        # Missing resources are skipped (progressive provisioning phases).
        rows_a = provision.build_assignment_rows(INSTALLATION, {"account": ACCOUNT})
        self.assertEqual(len(rows_a), 2)


class TrialStateTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-provision-state-")
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_state_roundtrip_is_private(self):
        state = provision.TrialState(self.root, INSTALLATION["install_id"])
        state.set("account_id", ACCOUNT)
        path = self.root / "config" / "trial-chain.json"
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(path.parent.stat().st_mode & 0o777), "0o700")
        reloaded = provision.TrialState(self.root)
        self.assertEqual(reloaded.get("account_id"), ACCOUNT)
        self.assertEqual(reloaded.get("install_id"), INSTALLATION["install_id"])

    def test_state_never_stores_secret_values(self):
        state = provision.TrialState(self.root, INSTALLATION["install_id"])
        state.set("plugin_delivery_state", "BOOTSTRAP_DELIVERY_DELIVERED")
        state.set("plugin_credential_version", "2")
        text = (self.root / "config" / "trial-chain.json").read_text()
        self.assertNotIn("credential\"", text)
        self.assertNotIn("bootstrap_credential", text)

    def test_unsafe_state_file_is_rejected(self):
        path = self.root / "config" / "trial-chain.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        path.chmod(0o644)
        with self.assertRaises(provision.ProvisionError) as raised:
            provision.TrialState(self.root)
        self.assertEqual(raised.exception.code, "trial_state_unsafe")

    def test_malformed_state_is_rejected(self):
        path = self.root / "config" / "trial-chain.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        path.chmod(0o600)
        with self.assertRaises(provision.ProvisionError) as raised:
            provision.TrialState(self.root)
        self.assertEqual(raised.exception.code, "trial_state_malformed")


class _ToolEnvironment:
    """Temporary data dir + fake identity-bootstrap binary for AssignmentsTool tests."""

    def __init__(self, *, supports_assignments=True):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-provision-tool-")
        self.root = Path(self.directory.name)
        self.binary = self.root / "build" / "full-locked" / "bin" / "kiarabot-identity-bootstrap"
        self.binary.parent.mkdir(parents=True)
        self.calls = self.root / "calls.txt"
        help_line = ("--assignments FILE" if supports_assignments else "--enrollment FILE")
        calls_path = repr(str(self.calls))
        help_line_repr = repr("usage: fake " + help_line)
        script = "\n".join([
            "#!%s" % sys.executable,
            "import json, sys",
            "args = sys.argv[1:]",
            "open(%s, 'a').write(json.dumps(args) + '\\n')" % calls_path,
            "if '--help' in args:",
            "    print(%s)" % help_line_repr,
            "    sys.exit(0)",
            "path = args[args.index('--assignments') + 1]",
            "document = json.load(open(path))",
            "for row in document['assignments']:",
            "    print(json.dumps({'assignment_id': row['assignment_id'],"
            " 'outcome': 'created', 'version': 1}))",
        ])
        self.binary.write_text(script)
        self.binary.chmod(0o755)
        self.data_dir = self.root / "data"
        (self.data_dir / "config").mkdir(parents=True)
        (self.data_dir / "config" / "identity.json").write_text("{}")
        self.original_root = provision.REPO_ROOT
        provision.REPO_ROOT = self.root

    def restore(self):
        provision.REPO_ROOT = self.original_root
        self.directory.cleanup()


class AssignmentsToolTest(unittest.TestCase):
    def setUp(self):
        self.environment = _ToolEnvironment()

    def tearDown(self):
        self.environment.restore()

    def rows(self):
        return provision.build_assignment_rows(
            INSTALLATION, {"account": ACCOUNT, "installation": INSTALLATION_ID,
                           "instance": INSTANCE})

    def test_availability_detects_tool_flag(self):
        tool = provision.AssignmentsTool(self.environment.data_dir)
        availability = tool.availability()
        self.assertTrue(availability["available"])

    def test_apply_writes_private_document_and_parses_output(self):
        tool = provision.AssignmentsTool(self.environment.data_dir)
        result = tool.apply(self.rows())
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["assignments"], 6)
        self.assertEqual(result["created"], 6)
        path = self.environment.data_dir / "config" / "trial-assignments.json"
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        document = json.loads(path.read_text())
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(len(document["assignments"]), 6)
        for row in document["assignments"]:
            self.assertEqual(set(row), {"assignment_id", "principal_id", "permissions",
                                        "scope"})
        calls = self.environment.calls.read_text().strip().splitlines()
        self.assertTrue(any("--assignments" in line for line in calls))

    def test_missing_flag_reports_stable_code(self):
        self.environment.restore()
        self.environment = _ToolEnvironment(supports_assignments=False)
        tool = provision.AssignmentsTool(self.environment.data_dir)
        availability = tool.availability()
        self.assertFalse(availability["available"])
        self.assertEqual(availability["code"], "assignments_tool_missing")
        with self.assertRaises(provision.ProvisionError) as raised:
            tool.apply(self.rows())
        self.assertEqual(raised.exception.code, "assignments_tool_missing")


class _DeliveryState:
    def __init__(self):
        self.document = {}

    def get(self, key, default=None):
        return self.document.get(key, default)

    def set(self, key, value, *, save=True):
        self.document[key] = value


class _DeliveryInstallation:
    def __init__(self, root):
        self.credentials_dir = root / "credentials"
        self.credentials_dir.mkdir()
        self.credentials_dir.chmod(0o700)


class PluginCredentialBlockedTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-delivery-blocked-")
        self.root = Path(self.directory.name)
        self.provisioner = provision.Provisioner.__new__(provision.Provisioner)
        self.provisioner.installation = _DeliveryInstallation(self.root)
        self.provisioner.data_dir = self.root
        self.provisioner.state = _DeliveryState()
        self.provisioner._key = lambda purpose, suffix="": "key-%s" % purpose

    def tearDown(self):
        self.directory.cleanup()

    def test_unknown_sink_delivery_is_reported_as_not_implemented(self):
        class FakeControl:
            def reissue_plugin_bootstrap(self, instance_id, *, recipient_id,
                                         expected_credential_version, idempotency_key=None):
                return {"delivery": {"delivery_id": "del-1",
                                     "state": "BOOTSTRAP_DELIVERY_UNKNOWN",
                                     "credential_version": "2"}}

        self.provisioner.control = lambda: FakeControl()
        instance_id = "77777777-7777-4777-8777-777777777777"
        with self.assertRaises(provision.ProvisionError) as raised:
            self.provisioner.ensure_plugin_credential(instance_id)
        self.assertEqual(raised.exception.code,
                         "plugin_bootstrap_delivery_not_implemented")
        self.assertIn("BOOTSTRAP_DELIVERY_UNKNOWN", raised.exception.detail)
        self.assertIn("del-1", raised.exception.detail)
        self.assertFalse((self.root / "credentials" / (instance_id + ".bootstrap")).exists())

    def test_delivered_state_without_private_file_is_not_claimed(self):
        class FakeControl:
            def reissue_plugin_bootstrap(self, instance_id, *, recipient_id,
                                         expected_credential_version, idempotency_key=None):
                return {"delivery": {"delivery_id": "del-2",
                                     "state": "BOOTSTRAP_DELIVERY_DELIVERED",
                                     "credential_version": "2"}}

        self.provisioner.control = lambda: FakeControl()
        with self.assertRaises(provision.ProvisionError) as raised:
            self.provisioner.ensure_plugin_credential(
                "77777777-7777-4777-8777-777777777777")
        self.assertEqual(raised.exception.code, "plugin_bootstrap_delivery_not_implemented")


class _FakeCliEnvironment:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-provision-cli-")
        self.root = Path(self.directory.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.cli = self.root / "kiarabot.py"
        self.state = {"running": False}
        self.cli.write_text(
            "#!%s\n"
            "import json, sys\n"
            "command = sys.argv[1] if len(sys.argv) > 1 else ''\n"
            "state_path = %r\n"
            "state = json.load(open(state_path)) if __import__('os').path.exists(state_path) else {'running': False}\n"
            "if command in ('start', 'stop'):\n"
            "    state['running'] = command == 'start'\n"
            "    json.dump(state, open(state_path, 'w'))\n"
            "services = {'identity': {'running': True, 'pid': 1}}\n"
            "runtime = {'running': state['running'], 'services': services, 'installed': True}\n"
            "print(json.dumps({'runtime': runtime, 'returncode': 0}))\n"
            % (sys.executable, str(self.root / "state.json"))
        )
        self.cli.chmod(0o755)
        self.original = provision.DESKTOP_DIR
        provision.DESKTOP_DIR = self.root

    def restore(self):
        provision.DESKTOP_DIR = self.original
        self.directory.cleanup()


class StackControlTest(unittest.TestCase):
    def setUp(self):
        self.environment = _FakeCliEnvironment()
        self.stack = provision.StackControl(self.environment.data_dir)

    def tearDown(self):
        self.environment.restore()

    def test_start_stop_tracked_through_cli(self):
        self.assertFalse(self.stack.running())
        self.stack.start()
        self.assertTrue(self.stack.running())
        self.stack.stop()
        self.assertFalse(self.stack.running())
        self.stack.publish_configs()  # rc 0 passthrough
        self.stack.ensure_started()
        self.assertTrue(self.stack.running())

    def test_missing_cli_reports_stable_code(self):
        self.environment.cli.unlink()
        with self.assertRaises(provision.ProvisionError) as raised:
            self.stack.start()
        self.assertEqual(raised.exception.code, "desktop_cli_missing")


if __name__ == "__main__":
    unittest.main()
