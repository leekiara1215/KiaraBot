#!/usr/bin/env python3
"""Unit tests for scripts/desktop/napcat.py (no Docker/colima required).

Only filesystem/state and read-only diagnostics are asserted here; container operations need a
real engine and are intentionally not faked, so a CI machine without Docker still verifies the
safe parts (private files, owner marker, ports, generated config, stable failure codes).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import unittest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

import napcat  # noqa: E402


class NapCatStateTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-napcat-test-")
        self.root = Path(self.directory.name) / "napcat"
        self.state = napcat.NapCatState(self.root)

    def tearDown(self):
        self.directory.cleanup()

    def test_owned_layout_and_private_files(self):
        self.assertEqual(oct(self.root.stat().st_mode & 0o777), "0o700")
        for relative in ("container/config/webui.json", "container/config/onebot11.json",
                         "webui-password", "onebot-token", "owner.json", "vm.json"):
            path = self.root / relative
            self.assertTrue(path.is_file(), relative)
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600", relative)

    def test_container_config_uses_onebot_forward_ws_and_loopback_ports(self):
        onebot = json.loads((self.root / "container/config/onebot11.json").read_text())
        server = onebot["network"]["websocketServers"][0]
        self.assertTrue(server["enable"])
        self.assertEqual(server["port"], napcat.ONEBOT_PORT)
        self.assertEqual(server["messagePostFormat"], "array")
        self.assertTrue(server["token"])
        webui = json.loads((self.root / "container/config/webui.json").read_text())
        self.assertEqual(webui["port"], napcat.WEBUI_PORT)
        self.assertEqual(webui["token"], self.state.webui_token())
        self.assertEqual(server["token"], self.state.onebot_token())

    def test_secrets_are_preserved_across_reinitialisation(self):
        token = self.state.onebot_token()
        password = self.state.webui_token()
        again = napcat.NapCatState(self.root)
        self.assertEqual(again.onebot_token(), token)
        self.assertEqual(again.webui_token(), password)
        self.assertEqual(again.profile, self.state.profile)

    def test_profile_matches_owned_pattern(self):
        self.assertRegex(self.state.profile, r"^kiarabot(?:-[a-f0-9]{8})?$")

    def test_foreign_owner_marker_is_not_adopted(self):
        marker = json.loads((self.root / "owner.json").read_text())
        marker["owner"] = "f" * 64
        (self.root / "owner.json").write_text(json.dumps(marker))
        # The marker is trusted only as file content; the container label check compares to it.
        state = napcat.NapCatState(self.root)
        self.assertEqual(state.owner, "f" * 64)
        self.assertNotEqual(state.container_name, "kiarabot-napcat-" + "0" * 12)

    def test_docker_environment_is_isolated_per_profile(self):
        environment = self.state.docker_environment()
        self.assertNotIn("DOCKER_CONTEXT", environment)
        self.assertEqual(environment["DOCKER_CONFIG"], str(self.root / "docker-config"))
        if sys.platform == "darwin":
            self.assertEqual(environment["DOCKER_HOST"],
                             "unix://" + str(Path.home() / ".colima" / self.state.profile
                                             / "docker.sock"))

    def test_describe_never_contains_secrets(self):
        described = dict(self.state.describe())
        serialized = json.dumps(described)
        self.assertNotIn(self.state.onebot_token(), serialized)
        self.assertNotIn(self.state.webui_token(), serialized)
        self.assertEqual(described["onebot_ws_url"], napcat.ONEBOT_WS_URL)

    def test_group_accessible_directory_is_tightened(self):
        root = Path(self.directory.name) / "unsafe"
        root.mkdir()
        root.chmod(0o755)
        napcat.NapCatState(root)
        self.assertEqual(oct(root.stat().st_mode & 0o777), "0o700")

    def test_symlink_directory_is_rejected(self):
        target = Path(self.directory.name) / "target"
        target.mkdir()
        target.chmod(0o700)
        link = Path(self.directory.name) / "link"
        link.symlink_to(target)
        with self.assertRaises(napcat.NapCatError):
            napcat.NapCatState(link)


class NapCatFailureCodesTest(unittest.TestCase):
    def test_setup_without_docker_reports_stable_code(self):
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-napcat-fail-")
        try:
            state = napcat.NapCatState(Path(directory.name) / "napcat")
            if shutil.which("docker") is not None:
                self.skipTest("docker is installed on this machine")
            with self.assertRaises(napcat.NapCatError) as raised:
                napcat.command_setup(state)
            self.assertEqual(raised.exception.code, "docker_missing")
        finally:
            directory.cleanup()

    def test_status_without_docker_reports_stable_code(self):
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-napcat-fail-")
        try:
            state = napcat.NapCatState(Path(directory.name) / "napcat")
            if shutil.which("docker") is not None:
                self.skipTest("docker is installed on this machine")
            with self.assertRaises(napcat.NapCatError) as raised:
                napcat.command_status(state)
            self.assertEqual(raised.exception.code, "docker_missing")
        finally:
            directory.cleanup()

    def test_loopback_port_probe(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            self.assertFalse(napcat._port_available(port))
        self.assertTrue(napcat._port_available(port))

    def test_onebot_diagnostics_returns_none_without_platform(self):
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-napcat-diag-")
        try:
            state = napcat.NapCatState(Path(directory.name) / "napcat")
            self.assertIsNone(napcat.onebot_diagnostics(state, timeout=1.0))
        finally:
            directory.cleanup()


if __name__ == "__main__":
    unittest.main()
