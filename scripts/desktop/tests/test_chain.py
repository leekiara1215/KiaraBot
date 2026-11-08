#!/usr/bin/env python3
"""Unit tests for scripts/desktop/chain.py (fake OneBot platform + helpers).

The WebSocket tests are skipped unless ``websockets`` is importable (run them with
``adapters/nonebot/.venv/bin/python -m unittest ...``); the pure helpers always run.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

try:
    import websockets  # noqa: F401
    HAVE_WEBSOCKETS = True
except ImportError:  # pragma: no cover - exercised by the system interpreter
    HAVE_WEBSOCKETS = False

import chain  # noqa: E402


class HelperTest(unittest.TestCase):
    def test_reply_text_handles_string_and_segments(self):
        self.assertEqual(chain._reply_text({"params": {"message": "hello"}}), "hello")
        call = {"params": {"message": [
            {"type": "text", "data": {"text": "收到："}},
            {"type": "image", "data": {"url": "http://x"}},
            {"type": "text", "data": {"text": "hi"}},
        ]}}
        self.assertEqual(chain._reply_text(call), "收到：hi")
        self.assertEqual(chain._reply_text({}), "")

    def test_message_event_matches_onebot_v11_shape(self):
        event = chain.message_event(123, "hello")
        for key in ("time", "self_id", "post_type", "message_type", "message_id", "group_id",
                    "user_id", "raw_message", "sender", "message", "original_message"):
            self.assertIn(key, event)
        self.assertEqual(event["post_type"], "message")
        self.assertEqual(event["message"][0]["data"]["text"], "hello")
        self.assertEqual(event["group_id"], chain.TRIAL_GROUP_ID)

    def test_chain_error_is_stable(self):
        error = chain.ChainError("reply_not_observed", "detail", status=403, request_id="r-1")
        self.assertEqual(error.as_dict(), {
            "outcome": "failed", "code": "reply_not_observed", "detail": "detail",
            "status": 403, "request_id": "r-1"})

    def test_tcp_probe_detects_closed_port(self):
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            self.assertTrue(chain._tcp_probe(port))
        self.assertFalse(chain._tcp_probe(port))


@unittest.skipUnless(HAVE_WEBSOCKETS, "websockets is not installed in this interpreter")
class FakeOneBotTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-chain-fake-")
        self.root = Path(self.directory.name)
        self.token_file = self.root / "token"
        self.token_file.write_text("chain-test-token-" + "t" * 32 + "\n")
        self.token_file.chmod(0o600)
        self.server = chain.FakeOneBot(self.token_file)
        self.port = self.server.start()

    def tearDown(self):
        self.server.stop()
        self.directory.cleanup()

    def _connect(self):
        from websockets.sync.client import connect
        socket = connect("ws://127.0.0.1:%d" % self.port,
                         additional_headers={"Authorization": "Bearer " + self.server.token},
                         open_timeout=3)
        # Consume the lifecycle meta event the platform sends on connect.
        lifecycle = json.loads(socket.recv(timeout=3))
        self.assertEqual(lifecycle.get("post_type"), "meta_event")
        return socket

    def test_platform_answers_login_info_and_status(self):
        with self._connect() as socket:
            for action in ("get_login_info", "get_status"):
                socket.send(json.dumps({"action": action, "params": {}, "echo": action}))
                reply = json.loads(socket.recv(timeout=3))
                self.assertEqual(reply["status"], "ok")
                self.assertEqual(reply["retcode"], 0)
                self.assertEqual(reply["echo"], action)

    def test_platform_records_send_group_msg_and_echoes_message_id(self):
        with self._connect() as socket:
            payload = {"action": "send_group_msg", "echo": "1",
                       "params": {"group_id": 20001, "message": [
                           {"type": "text", "data": {"text": "收到：hi"}}]}}
            socket.send(json.dumps(payload))
            reply = json.loads(socket.recv(timeout=3))
            self.assertEqual(reply["status"], "ok")
            self.assertIn("message_id", reply["data"])
            time.sleep(0.1)
        self.assertEqual(len(self.server.action_calls()), 1)
        self.assertEqual(chain._reply_text(self.server.action_calls()[0]), "收到：hi")

    def test_platform_injects_events_to_connected_adapter(self):
        from websockets.sync.client import connect
        event = chain.message_event(4242, "inject-me")
        received = {}

        def client():
            with connect("ws://127.0.0.1:%d" % self.port,
                         additional_headers={"Authorization": "Bearer "
                                             + self.server.token},
                         open_timeout=3) as socket:
                # Skip the lifecycle meta event, then wait for the injected message event.
                while True:
                    frame = json.loads(socket.recv(timeout=5))
                    if frame.get("post_type") == "message":
                        received["frame"] = frame
                        return

        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while self.server.connections < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        sent = self.server.send_event(event)
        self.assertGreaterEqual(sent, 1)
        thread.join(timeout=5)
        self.assertEqual(received["frame"]["message_id"], 4242)
        self.assertEqual(received["frame"]["raw_message"], "inject-me")

    def test_wrong_token_is_closed(self):
        from websockets.sync.client import connect
        from websockets.exceptions import ConnectionClosed
        with self.assertRaises((ConnectionClosed, OSError)):
            with connect("ws://127.0.0.1:%d" % self.port,
                         additional_headers={"Authorization": "Bearer wrong-token"},
                         open_timeout=3) as socket:
                socket.recv(timeout=3)


if __name__ == "__main__":
    unittest.main()
