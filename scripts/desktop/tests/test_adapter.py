#!/usr/bin/env python3
"""Unit tests for scripts/desktop/adapter.py (env injection, secret files, readiness)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import adapter  # noqa: E402

ADAPTER_ID = "22222222-2222-4222-8222-222222222222"
ACCOUNT_ID = "11111111-1111-4111-8111-111111111111"


def _config(root, **overrides):
    bootstrap = root / "bootstrap"
    bootstrap.write_text("b" * 64 + "\n")
    bootstrap.chmod(0o600)
    ca = root / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n")
    token = root / "onebot-token"
    token.write_text("token-" + "t" * 32 + "\n")
    token.chmod(0o600)
    values = dict(
        adapter_instance_id=ADAPTER_ID, account_id=ACCOUNT_ID,
        bridge_endpoint="127.0.0.1:56013", ca_file=ca, bootstrap_file=bootstrap,
        onebot_ws_url="ws://127.0.0.1:3001", onebot_token="token-" + "t" * 32,
        onebot_self_id="10001", outbox_path=root / "outbox.db", health_port=18081,
        python=Path(sys.executable), data_dir=root, log_path=root / "adapter.log",
    )
    values.update(overrides)
    return adapter.AdapterConfig(**values)


class AdapterConfigTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-adapter-test-")
        self.root = Path(self.directory.name)
        self.root.chmod(0o700)

    def tearDown(self):
        self.directory.cleanup()

    def test_environment_contains_exactly_the_frozen_p07_names(self):
        config = _config(self.root)
        environment = config.child_environment()
        for name in ("BRIDGE_ENDPOINT", "BRIDGE_CA_FILE", "BRIDGE_BOOTSTRAP_CREDENTIAL_FILE",
                     "ADAPTER_INSTANCE_ID", "ACCOUNT_ID", "ONEBOT_SELF_ID", "ONEBOT_WS_URL",
                     "ONEBOT_ACCESS_TOKEN", "OUTBOX_PATH", "HEALTH_PORT", "PYTHONPATH"):
            self.assertIn(name, environment)
        self.assertEqual(environment["ADAPTER_INSTANCE_ID"], ADAPTER_ID)
        self.assertEqual(environment["ACCOUNT_ID"], ACCOUNT_ID)
        self.assertTrue(environment["PYTHONPATH"].endswith("build/generated"))
        self.assertIn("adapters/nonebot/src", environment["PYTHONPATH"])

    def test_ambient_bridge_variables_are_not_inherited(self):
        os.environ["BRIDGE_ENDPOINT"] = "attacker:1"
        os.environ["ONEBOT_ACCESS_TOKEN"] = "ambient-token"
        try:
            environment = _config(self.root).child_environment()
        finally:
            os.environ.pop("BRIDGE_ENDPOINT", None)
            os.environ.pop("ONEBOT_ACCESS_TOKEN", None)
        self.assertEqual(environment["BRIDGE_ENDPOINT"], "127.0.0.1:56013")
        self.assertEqual(environment["ONEBOT_ACCESS_TOKEN"], "token-" + "t" * 32)

    def test_repr_never_contains_the_token(self):
        config = _config(self.root)
        self.assertNotIn(config.onebot_token, repr(config))
        self.assertNotIn("token-", repr(config))

    def test_secret_file_must_be_owner_only(self):
        path = self.root / "bad-token"
        path.write_text("x" * 40 + "\n")
        path.chmod(0o644)
        with self.assertRaises(adapter.AdapterError) as raised:
            adapter.read_onebot_token(path)
        self.assertEqual(raised.exception.code, "onebot_token_file_not_private")

    def test_symlink_token_file_is_rejected(self):
        target = self.root / "real-token"
        target.write_text("x" * 40 + "\n")
        target.chmod(0o600)
        link = self.root / "link-token"
        link.symlink_to(target)
        with self.assertRaises(adapter.AdapterError) as raised:
            adapter.read_onebot_token(link)
        self.assertEqual(raised.exception.code, "onebot_token_file_not_regular")

    def test_missing_credential_file_reports_stable_code(self):
        config = _config(self.root)
        adapter._require_private_file(config.bootstrap_file, "bootstrap_credential")
        with self.assertRaises(adapter.AdapterError) as raised:
            adapter._require_private_file(self.root / "missing", "bootstrap_credential")
        self.assertEqual(raised.exception.code, "missing_bootstrap_credential")

    def test_invalid_health_port_is_rejected(self):
        with self.assertRaises(adapter.AdapterError):
            _config(self.root, health_port=70000)


class _HealthHandler(BaseHTTPRequestHandler):
    state = {"status": 503, "state": "NOT_READY"}

    def log_message(self, *_arguments):  # noqa: N802
        return

    def do_GET(self):  # noqa: N802
        body = json.dumps({"state": self.state["state"], "components": {}}).encode()
        self.send_response(self.state["status"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), _HealthHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_not_ready_503_is_not_reported_ready(self):
        _HealthHandler.state = {"status": 503, "state": "NOT_READY"}
        probe = adapter.probe_readiness(self.port)
        self.assertFalse(probe["ready"])
        self.assertEqual(probe["state"], "NOT_READY")

    def test_ready_200_is_reported_ready(self):
        _HealthHandler.state = {"status": 200, "state": "READY"}
        probe = adapter.probe_readiness(self.port)
        self.assertTrue(probe["ready"])

    def test_adapter_not_ready_raises_stable_code(self):
        class FakeProcess(adapter.AdapterProcess):
            def __init__(self, config):  # noqa: D401 - test double
                super().__init__(config)
                self.calls = 0

            def running(self):
                return True

        _HealthHandler.state = {"status": 503, "state": "NOT_READY"}
        directory = tempfile.TemporaryDirectory(prefix="kiarabot-adapter-ready-")
        try:
            root = Path(directory.name)
            config = _config(root)
            process = FakeProcess(config)
            with self.assertRaises(adapter.AdapterError) as raised:
                process.wait_ready(timeout=0.4, poll=0.1)
            self.assertEqual(raised.exception.code, "adapter_not_ready")
        finally:
            directory.cleanup()


if __name__ == "__main__":
    unittest.main()
