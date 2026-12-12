#!/usr/bin/env python3
"""Unit tests for scripts/desktop/messaging.py: stable-code Control client + recipient registry.

The HTTPS fixture is a real TLS server (disposable self-signed certificate) that enforces the
request shapes the Control target handler expects. Tests run with the system Python (stdlib only).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import messaging  # noqa: E402
import layout  # noqa: E402


def generate_self_signed(directory):
    certificate = directory / "server.pem"
    key = directory / "server.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(key), "-out", str(certificate), "-days", "2",
         "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, capture_output=True,
    )
    key.chmod(0o600)
    return certificate


class _Handler(BaseHTTPRequestHandler):
    server_version = "kiarabot-test-control/1"

    def log_message(self, *_arguments):  # noqa: N802 - stdlib API
        return

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else None

    def _send(self, status, payload, *, retry_after=None):
        encoded = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self):  # noqa: N802 - stdlib API
        state = self.server.state
        body = self._body()
        state["requests"].append(("POST", self.path, self.headers.get("Idempotency-Key"), body))
        if self.path == "/api/v1/auth/login":
            if state.get("login_limited"):
                self._send(429, {"code": "RATE_LIMITED"}, retry_after=90)
                return
            self._send(200, {"access_token": state.get("login_token", "test-token"),
                             "expires_in": 600, "refresh_token": "initial-refresh-token"})
            return
        if self.path == "/api/v1/auth/refresh":
            if state.get("refresh_revoked"):
                self._send(401, {"code": "UNAUTHENTICATED"})
                return
            if state.pop("refresh_failure", False):
                self._send(503, {"code": "UPSTREAM_UNAVAILABLE"})
                return
            self._send(200, {"access_token": "rotated-access-token", "expires_in": 600,
                             "refresh_token": "rotated-refresh-token"})
            return
        if self.path == "/api/v1/accepted":
            self._send(202, {"operation": {"operation_id": "op-1"}})
            return
        if self.path == "/api/v1/accounts":
            if state.get("account_failures"):
                state["account_failures"] -= 1
                self._send(503, {"code": "UPSTREAM_UNAVAILABLE", "request_id": "req-forced"})
                return
            self._send(200, {"account": {
                "account_id": "11111111-1111-4111-8111-111111111111",
                "platform": body["platform"],
                "platform_account_id": body["platform_account_id"],
                "version": "1", "state": "LIFECYCLE_ACTIVE",
            }})
            return
        if self.path.endswith("/bootstrap/reissue"):
            self._send(200, {"delivery": {"delivery_id": "del-2",
                                          "state": "BOOTSTRAP_DELIVERY_DELIVERED",
                                          "credential_version": "2"}})
            return
        if state.get("forbidden"):
            self._send(403, {"code": "PERMISSION_DENIED", "request_id": "req-1"})
            return
        self._send(404, {"code": "NOT_FOUND", "request_id": "req-1"})

    def do_PUT(self):  # noqa: N802 - stdlib API
        state = self.server.state
        body = self._body()
        state["requests"].append(("PUT", self.path, self.headers.get("Idempotency-Key"), body))
        state["last_body"] = body
        self._send(200, {"binding": {"account_id": body["binding"]["account_id"],
                                     "adapter_instance_id": body["binding"]["adapter_instance_id"],
                                     "version": "2"},
                         "delivery": {"delivery_id": "del-1",
                                      "state": "BOOTSTRAP_DELIVERY_DELIVERED",
                                      "credential_version": "1",
                                      "recipient_id": body.get("bootstrap_recipient_id")}})

    def do_GET(self):  # noqa: N802 - stdlib API
        state = self.server.state
        state["requests"].append(("GET", self.path, None, None))
        if self.path == "/api/v1/health":
            if self.headers.get("Authorization") == "Bearer " + state.get("revoked", ""):
                self._send(401, {"code": "UNAUTHENTICATED"})
                return
            self._send(200, {"state": "HEALTHY"})
            return
        if "/bootstrap-deliveries/" in self.path:
            self._send(200, {"delivery": {"delivery_id": "del-1",
                                          "state": "BOOTSTRAP_DELIVERY_PENDING",
                                          "credential_version": "1"}})
            return
        self._send(404, {"code": "NOT_FOUND", "request_id": "req-404"})


class ControlFixture:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-messaging-test-")
        self.root = Path(self.directory.name)
        self.certificate = generate_self_signed(self.root)
        self.ca_file = self.root / "ca.pem"
        self.ca_file.write_bytes(self.certificate.read_bytes())
        self.password_file = self.root / "admin-password"
        self.password_file.write_text("super-secret-password\n")
        self.password_file.chmod(0o600)

    def start(self):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(self.certificate), str(self.root / "server.key"))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.state = {"requests": []}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        self.port = port
        return self

    def stop(self):
        if getattr(self, "server", None) is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.directory.cleanup()


def client_for(fixture, *, installation_stub=None):
    return messaging.ControlClient(
        installation=installation_stub or _InstallationStub(fixture),
        base_url="https://localhost:%d" % fixture.port,
        ca_file=fixture.ca_file,
        admin_password_file=fixture.password_file,
    )


class _InstallationStub:
    """Just enough of messaging.Installation for the client (no desktop install needed)."""

    def __init__(self, fixture):
        self.fixture = fixture
        self.data_dir = fixture.root
        self.layout = SimpleNamespace(run_dir=fixture.root / "run")
        self.layout_module = layout
        self.installation = {"install_id": "test-installation"}

    @property
    def control_url(self):
        return "https://localhost:%d" % self.fixture.port

    @property
    def ca_file(self):
        return self.fixture.ca_file

    @property
    def admin_password_file(self):
        return self.fixture.password_file

    def catalog_id(self, family):
        return "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class ControlClientTest(unittest.TestCase):
    def setUp(self):
        self.fixture = ControlFixture().start()
        self.client = client_for(self.fixture)

    def tearDown(self):
        self.fixture.stop()

    def test_login_reads_password_only_from_file(self):
        self.assertEqual(self.client.login()["outcome"], "ok")
        login = self.fixture.server.state["requests"][0]
        self.assertEqual(login[1], "/api/v1/auth/login")
        self.assertIsNotNone(login[2], "login must carry an Idempotency-Key")
        self.assertEqual(login[3]["username"], "administrator")

    def shared_client(self):
        return messaging.ControlClient(_InstallationStub(self.fixture), share_session=True)

    def login_count(self):
        return sum(path == messaging.LOGIN_PATH for _, path, *_ in self.fixture.server.state["requests"])

    def test_fresh_clients_share_one_login_and_replace_a_rejected_token(self):
        first, second = self.shared_client(), self.shared_client()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda client: client.health(), (first, second))),
                             [{"state": "HEALTHY"}] * 2)
        self.assertEqual(self.login_count(), 1)
        state = self.fixture.server.state
        state.update(revoked="test-token", login_token="new-test-token", refresh_revoked=True)
        self.assertEqual(first.health()["state"], "HEALTHY")
        self.assertEqual(second.health()["state"], "HEALTHY")
        self.assertEqual(self.login_count(), 2)
        cache = self.fixture.root / "run" / "control-session.json"
        self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cache.parent.stat().st_mode), 0o700)
        self.assertEqual(layout.read_private_json(cache)["usable_seconds"], 595)
        self.assertEqual(layout.read_private_json(cache)["refresh_token"], "initial-refresh-token")
        session = layout.read_private_json(cache)
        session["issued"] -= 601
        layout.write_private_json(cache, session)
        self.assertEqual(self.shared_client().health()["state"], "HEALTHY")
        self.assertEqual(self.login_count(), 3)

    def test_expiring_access_token_rotates_once_with_same_retry_key_across_processes(self):
        response = self.shared_client().login()
        self.assertNotIn("initial-refresh-token", json.dumps(response))
        cache = self.fixture.root / "run" / "control-session.json"
        session = layout.read_private_json(cache)
        session["issued"] -= 601
        layout.write_private_json(cache, session)
        self.fixture.server.state["refresh_failure"] = True
        with self.assertRaisesRegex(messaging.ControlError, "UPSTREAM_UNAVAILABLE"):
            self.shared_client().health()
        first, second = self.shared_client(), self.shared_client()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda client: client.health(), (first, second))),
                             [{"state": "HEALTHY"}] * 2)
        attempts = [entry for entry in self.fixture.server.state["requests"]
                    if entry[1] == messaging.REFRESH_PATH]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0][2], attempts[1][2])
        self.assertEqual(self.login_count(), 1)
        session = layout.read_private_json(cache)
        self.assertEqual(session["refresh_token"], "rotated-refresh-token")
        self.assertNotIn("refresh_key", session)

    def test_login_rate_limit_is_shared_and_clears_after_cooldown(self):
        self.fixture.server.state["login_limited"] = True
        for _ in range(3):
            with self.assertRaisesRegex(messaging.ControlError, "RATE_LIMITED") as raised:
                self.shared_client().health()
            self.assertEqual(raised.exception.retry_after_seconds, 90)
        self.assertEqual(self.login_count(), 1)
        cache = self.fixture.root / "run" / "control-session.json"
        cooldown = layout.read_private_json(cache)
        self.assertNotIn("token", cooldown)
        cooldown["issued"] = time.time() - 91
        layout.write_private_json(cache, cooldown)
        self.fixture.server.state["login_limited"] = False
        self.assertEqual(self.shared_client().health()["state"], "HEALTHY")
        self.assertEqual(self.login_count(), 2)

    def test_create_account_carries_catalog_and_idempotency_key(self):
        account = self.client.create_account("qq", "10001", display_name="trial")
        self.assertEqual(account["account_id"], "11111111-1111-4111-8111-111111111111")
        request = [entry for entry in self.fixture.server.state["requests"]
                   if entry[1] == "/api/v1/accounts"][-1]
        self.assertEqual(request[3]["catalog"]["kind"], "RESOURCE_CATALOG")
        self.assertEqual(request[3]["platform"], "qq")
        self.assertTrue(request[2])

    def test_retry_uses_same_idempotency_key_only_for_retryable_codes(self):
        self.fixture.server.state["account_failures"] = 1
        account = self.client.create_account("qq", "10001", idempotency_key="fixed-key-1")
        self.assertEqual(account["platform_account_id"], "10001")
        keys = [entry[2] for entry in self.fixture.server.state["requests"]
                if entry[1] == "/api/v1/accounts"]
        self.assertEqual(keys, ["fixed-key-1", "fixed-key-1"])

    def test_retryable_transport_retry_is_opt_in(self):
        self.fixture.server.state["account_failures"] = 1
        try:
            self.client.request("POST", "/api/v1/accounts",
                                body={"catalog": {"kind": "RESOURCE_CATALOG", "id": "x"},
                                      "platform": "qq", "platform_account_id": "1"},
                                token="t", idempotency_key="same-key", retries=1)
        except messaging.ControlError as error:
            self.assertEqual(error.code, "UPSTREAM_UNAVAILABLE")
        keys = [entry[2] for entry in self.fixture.server.state["requests"]
                if entry[1] == "/api/v1/accounts"]
        self.assertEqual(keys, ["same-key", "same-key"])

    def test_stable_error_body_is_propagated(self):
        self.fixture.server.state["forbidden"] = True
        self.client.login()
        with self.assertRaises(messaging.ControlError) as raised:
            self.client.request("POST", "/api/v1/other", body={}, token="t",
                                idempotency_key="k", retries=0)
        self.assertEqual(raised.exception.code, "PERMISSION_DENIED")
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.request_id, "req-1")

    def test_bind_adapter_request_shape(self):
        response = self.client.bind_adapter(
            "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
            expected_version=1, bootstrap_recipient_id="adapter-r1",
        )
        body = self.fixture.server.state["last_body"]
        self.assertEqual(body["expected_version"], "1")
        self.assertEqual(body["bootstrap_recipient_id"], "adapter-r1")
        self.assertEqual(body["binding"]["account_id"],
                         "11111111-1111-4111-8111-111111111111")
        self.assertEqual(response["delivery"]["state"], "BOOTSTRAP_DELIVERY_DELIVERED")

    def test_first_bind_without_expected_version_keeps_it_absent(self):
        self.client.bind_adapter(
            "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
        )
        self.assertNotIn("expected_version", self.fixture.server.state["last_body"])

    def test_202_is_never_reported_as_completed(self):
        with self.assertRaises(messaging.ControlError) as raised:
            self.client.request("POST", "/api/v1/accepted", body={}, token="t",
                                idempotency_key="k", expected=(202,))
        self.assertEqual(raised.exception.code, "ACCEPTED_NOT_COMPLETED")

    def test_non_json_error_gets_http_code(self):
        self.client.login()
        with self.assertRaises(messaging.ControlError) as raised:
            self.client.request("GET", "/api/v1/missing", token="t", expected=(200,))
        self.assertEqual(raised.exception.code, "NOT_FOUND")


class RecipientRegistryTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kiarabot-registry-test-")
        self.root = Path(self.directory.name)
        self.credentials = self.root / "credentials"
        self.credentials.mkdir()
        self.credentials.chmod(0o700)
        self.registry = self.root / "bootstrap-recipients.json"
        self.registry.write_text(json.dumps({
            "schema": 1,
            "recipients": [{"recipient_id": "instance-bootstrap", "resource_kind": "instance",
                            "directory": str(self.credentials),
                            "owner": "%d:%d" % (os.getuid(), os.getgid())}],
        }))
        self.registry.chmod(0o600)

    def tearDown(self):
        self.directory.cleanup()

    def test_adapter_recipient_is_written_atomically_with_required_fields(self):
        result = messaging.register_adapter_recipient(
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
            registry_path=self.registry, directory=self.credentials, write=True,
        )
        document = json.loads(self.registry.read_text())
        entry = [item for item in document["recipients"]
                 if item["recipient_id"] == result["recipient_id"]][0]
        self.assertEqual(entry["resource_kind"], "account")
        self.assertEqual(entry["resource_id"], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(entry["peer_id"], "22222222-2222-4222-8222-222222222222")
        self.assertEqual(entry["directory"], str(self.credentials))
        mode = oct(self.registry.stat().st_mode & 0o777)
        self.assertEqual(mode, "0o600")
        self.assertEqual(len(document["recipients"]), 2)

    def test_registering_twice_replaces_not_duplicates(self):
        for _ in range(2):
            messaging.register_adapter_recipient(
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
                registry_path=self.registry, directory=self.credentials,
            )
        document = json.loads(self.registry.read_text())
        self.assertEqual(len(document["recipients"]), 2)

    def test_missing_registry_reports_stable_code(self):
        with self.assertRaises(messaging.MessagingError) as raised:
            messaging.load_bootstrap_registry(path=self.root / "missing.json")
        self.assertEqual(raised.exception.code, "bootstrap_registry_missing")

    def test_unsafe_delivery_directory_is_rejected(self):
        self.credentials.chmod(0o755)
        with self.assertRaises(messaging.MessagingError) as raised:
            messaging.register_adapter_recipient(
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
                registry_path=self.registry, directory=self.credentials,
            )
        self.assertEqual(raised.exception.code, "directory_unsafe")

    def test_invalid_identifier_is_rejected(self):
        with self.assertRaises(messaging.MessagingError):
            messaging.register_adapter_recipient("bad id", "22222222-2222-4222-8222-222222222222",
                                                 registry_path=self.registry, directory=self.credentials)


if __name__ == "__main__":
    unittest.main()
