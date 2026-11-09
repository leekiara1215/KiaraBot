"""L0-03 unit tests: instance CA trust CLI helpers + gateway /__l0_selftest.

No real keychain change is executed here: the interactive ``security`` calls are
replaced at the module boundary, while the real validation/atomic-write paths are
exercised on tmp directories. One bounded-subprocess test proves that a hanging
authorization cannot hang the CLI.
"""

import asyncio
import json
import os
from pathlib import Path
import sys
import stat

import pytest

import gateway as gateway_module
import kiarabot as cli
import layout as layout_module
import pki


# ---------------------------------------------------------------------------
# /__l0_selftest validation / storage
# ---------------------------------------------------------------------------
def valid_document():
    return {
        "outcome": "passed",
        "gateway_url": "https://localhost:8443",
        "webview_loaded": True,
        "login": {"ok": True, "status": 200, "duration_ms": 17},
        "me": {"ok": True, "status": 200, "user_id_present": True},
        "list_read": {"ok": True, "status": 200, "items": 1},
        "websocket": {"ok": True, "status": 101, "channel": "health"},
        "errors": [],
        "client": {"name": "tauri-selfcheck", "version": "0.1.0"},
        "notes": "L0 webview self-check",
        "duration_ms": 1234,
        "finished_at": "2026-11-09T00:00:00Z",
    }


def test_valid_selftest_document_is_normalized():
    document = gateway_module.validate_selftest_document(valid_document())
    assert document["schema_version"] == 1
    assert document["outcome"] == "passed"
    assert document["login"] == {"ok": True, "status": 200, "duration_ms": 17}
    assert document["errors"] == []


@pytest.mark.parametrize(
    "mutation, fragment",
    [
        (lambda d: d.update(outcome="unknown"), "outcome"),
        (lambda d: d.update(extra="x"), "unsupported fields"),
        (lambda d: d.pop("outcome"), "outcome"),
        (lambda d: d.update(gateway_url="http://localhost:8443"), "gateway_url"),
        (lambda d: d.update(gateway_url="https://evil.example"), "gateway_url"),
        (lambda d: d.update(login={"ok": True, "token": "x"}), "login"),
        (lambda d: d.update(login={"ok": "yes", "status": 200}), "login.ok"),
        (lambda d: d.update(login={"ok": True, "status": 99}), "login.status"),
        (lambda d: d.update(websocket={"ok": True, "channel": "../etc"}),
         "websocket.channel"),
        (lambda d: d.update(errors=["x"] * 21), "errors"),
        (lambda d: d.update(duration_ms=-1), "duration_ms"),
        (lambda d: d.update(webview_loaded="true"), "webview_loaded"),
        (lambda d: d.update(schema_version=2), "schema_version"),
    ],
)
def test_selftest_rejects_out_of_schema_fields(mutation, fragment):
    document = valid_document()
    mutation(document)
    with pytest.raises(gateway_module.GatewayError) as error:
        gateway_module.validate_selftest_document(document)
    assert fragment in error.value.detail


def test_selftest_redacts_credential_looking_text():
    text = "Authorization: Bearer abcdefghijklmnop token=super-secret " + "a" * 64
    redacted = gateway_module.redact_text(text)
    assert "abcdefghijklmnop" not in redacted
    assert "super-secret" not in redacted
    assert redacted.count("<redacted>") >= 2
    document = gateway_module.validate_selftest_document(
        {"outcome": "failed", "errors": [text], "notes": text}
    )
    assert "super-secret" not in json.dumps(document)


def test_selftest_store_is_atomic_and_owner_only(tmp_path):
    path = tmp_path / "run" / "l0-selftest.json"
    gateway_module.store_selftest(path, {"schema_version": 1, "outcome": "passed"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["outcome"] == "passed"
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["l0-selftest.json"]
    # Overwrite is atomic too (no partially written verdict remains).
    gateway_module.store_selftest(path, {"schema_version": 1, "outcome": "failed"})
    assert json.loads(path.read_text(encoding="utf-8"))["outcome"] == "failed"
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["l0-selftest.json"]


def test_selftest_file_path_derives_from_certificate(tmp_path):
    configuration = {"certificate_file": str(tmp_path / "secrets/tls/gateway.pem")}
    assert gateway_module.selftest_file_path(configuration) == (
        tmp_path / "run" / "l0-selftest.json"
    )
    explicit = tmp_path / "custom.json"
    assert gateway_module.selftest_file_path(
        {**configuration, "selftest_file": str(explicit)}
    ) == explicit


def test_loopback_peer_whitelist():
    for peer in (("127.0.0.1", 1234), ("::1", 1234), ("::ffff:127.0.0.1", 1234)):
        assert gateway_module._loopback_peer(peer) is True
    for peer in (("10.0.0.5", 1234), ("localhost", 1234), None, (), ("127.0.0.1",)):
        if peer == ("127.0.0.1",):
            assert gateway_module._loopback_peer(peer) is True
        else:
            assert gateway_module._loopback_peer(peer) is False


class FakeWriter:
    def __init__(self):
        self.buffer = b""

    def write(self, data):
        self.buffer += data

    async def drain(self):  # pragma: no cover - handler does not await drain
        return None


def make_handler(tmp_path):
    instance = gateway_module.Gateway.__new__(gateway_module.Gateway)
    instance.origin = "https://localhost:8443"
    instance.selftest_file = tmp_path / "run" / "l0-selftest.json"
    return instance


def call_handler(instance, method, body=b"", raw_headers=b"", peer=("127.0.0.1", 50000)):
    writer = FakeWriter()
    headers = gateway_module._headers(raw_headers)
    asyncio.run(instance._handle_selftest(method, headers, body, writer, peer))
    head, _, payload = writer.buffer.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0] if head else b""
    status = int(status_line.split(b" ")[1]) if len(status_line.split(b" ")) > 1 else 0
    document = json.loads(payload) if payload else None
    return status, document


def post_headers():
    return b"Content-Type: application/json"


def test_handler_post_stores_and_get_reads(tmp_path):
    instance = make_handler(tmp_path)
    status, document = call_handler(
        instance, "POST", json.dumps(valid_document()).encode("utf-8"), post_headers()
    )
    assert status == 200
    assert document["stored"] is True and document["schema_version"] == 1
    stored = json.loads(instance.selftest_file.read_text(encoding="utf-8"))
    assert stored["outcome"] == "passed"
    assert "received_at" in stored
    status, fetched = call_handler(instance, "GET", b"", b"")
    assert status == 200 and fetched["outcome"] == "passed"


def test_handler_get_missing_is_404(tmp_path):
    instance = make_handler(tmp_path)
    status, document = call_handler(instance, "GET")
    assert status == 404 and document["code"] == "NOT_FOUND"


def test_handler_rejects_non_loopback_peer(tmp_path):
    instance = make_handler(tmp_path)
    status, document = call_handler(
        instance, "POST", json.dumps(valid_document()).encode("utf-8"), post_headers(),
        peer=("10.1.2.3", 50000),
    )
    assert status == 403 and document["code"] == "PERMISSION_DENIED"
    assert not instance.selftest_file.exists()


def test_handler_rejects_foreign_origin(tmp_path):
    instance = make_handler(tmp_path)
    headers = post_headers() + b"\r\nOrigin: https://evil.example"
    status, document = call_handler(
        instance, "POST", json.dumps(valid_document()).encode("utf-8"), headers
    )
    assert status == 403
    headers = post_headers() + b"\r\nOrigin: https://localhost:8443"
    status, _ = call_handler(instance, "POST", json.dumps(valid_document()).encode("utf-8"), headers)
    assert status == 200


def test_handler_rejects_wrong_content_type_and_oversize(tmp_path):
    instance = make_handler(tmp_path)
    status, document = call_handler(instance, "POST", b"{}", b"Content-Type: text/plain")
    assert status == 415
    oversized = json.dumps({"outcome": "passed", "notes": "x" * (65 * 1024)}).encode("utf-8")
    status, document = call_handler(instance, "POST", oversized, post_headers())
    assert status == 413
    assert not instance.selftest_file.exists()


def test_handler_rejects_bad_method(tmp_path):
    instance = make_handler(tmp_path)
    status, document = call_handler(instance, "PUT", b"", b"")
    assert status == 405


# ---------------------------------------------------------------------------
# trust-ca / untrust-ca
# ---------------------------------------------------------------------------
@pytest.fixture
def ca_layout(openssl, tmp_path):
    layout = layout_module.Layout(data_dir=tmp_path / "desktop")
    layout.ensure()
    pki.generate_ca(openssl, layout.tls_dir)
    pki.generate_leaf(openssl, layout.tls_dir, "gateway", pki.SAN_PREFIX + "gateway")
    return layout


def test_trust_material_validates_owned_instance_ca(ca_layout):
    material = cli.trust_ca_material(ca_layout)
    assert material["valid"] is True
    assert material["ca_subject_cn"] == cli.CA_COMMON_NAME
    assert material["mode"] == "0o600"
    assert len(material["ca_sha256"]) == 64


def test_trust_material_rejects_foreign_ca(ca_layout, tmp_path):
    other = tmp_path / "other-ca.pem"
    other.write_bytes((ca_layout.tls_dir / "ca.pem").read_bytes())
    os.chmod(str(other), 0o600)
    # Replace with a certificate whose CN is not our instance CA.
    import subprocess

    subprocess.run(
        [str(ca_layout.openssl), "req", "-x509", "-newkey", "ec",
         "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "30",
         "-subj", "/CN=Some Other CA", "-out", str(ca_layout.tls_dir / "ca.pem"),
         "-keyout", str(ca_layout.tls_dir / "ca.key")],
        check=True, capture_output=True,
    )
    material = cli.trust_ca_material(ca_layout)
    assert material["valid"] is False
    assert material["result"] == "ca_invalid"
    assert "common name" in material["detail"]


def test_trust_ca_already_trusted_does_not_import(ca_layout, monkeypatch):
    calls = []

    def fake_verify(layout, timeout=10.0):
        return {"available": True, "trusted": True, "output": "...certificate verification successful."}

    def fake_bounded(command, timeout):
        calls.append(command)
        raise AssertionError("must not import an already trusted CA")

    monkeypatch.setattr(cli, "verify_instance_trust", fake_verify)
    monkeypatch.setattr(cli, "run_bounded", fake_bounded)
    document, exit_code = cli.trust_ca(ca_layout, timeout=5)
    assert exit_code == 0
    assert document["result"] == "trusted"
    assert document["trusted_before"] is True and document["trusted_after"] is True
    assert calls == []


def test_trust_ca_interactive_authorization_timeout(ca_layout, monkeypatch):
    monkeypatch.setattr(
        cli, "verify_instance_trust",
        lambda layout, timeout=10.0: {"available": True, "trusted": False,
                                      "output": "CSSMERR_TP_NOT_TRUSTED"},
    )
    monkeypatch.setattr(
        cli, "run_bounded",
        lambda command, timeout: {"ran": True, "timed_out": True, "exit_code": None,
                                  "output": "", "duration_ms": 6000},
    )
    document, exit_code = cli.trust_ca(ca_layout, timeout=6)
    assert exit_code == cli.EXIT_NEEDS_ATTENTION
    assert document["result"] == cli.INTERACTIVE_AUTHORIZATION_REQUIRED
    assert document["trusted_after"] is False
    assert "interactive terminal" in document["detail"]
    assert "add-trusted-cert" in document["suggested_command"]


def test_trust_ca_success_and_failure_paths(ca_layout, monkeypatch):
    results = iter([False, True])

    def fake_verify(layout, timeout=10.0):
        trusted = next(results)
        return {"available": True, "trusted": trusted, "output": "trusted" if trusted else "not"}

    monkeypatch.setattr(cli, "verify_instance_trust", fake_verify)
    monkeypatch.setattr(
        cli, "run_bounded",
        lambda command, timeout: {"ran": True, "timed_out": False, "exit_code": 0,
                                  "output": "", "duration_ms": 100},
    )
    document, exit_code = cli.trust_ca(ca_layout, timeout=5)
    assert exit_code == 0 and document["result"] == "trusted"

    results = iter([False, False])
    document, exit_code = cli.trust_ca(ca_layout, timeout=5)
    assert exit_code == 1 and document["result"] == "failed"
    assert "NOT_TRUSTED" in document["detail"]


def test_trust_ca_dry_run_does_not_execute(ca_layout, monkeypatch):
    monkeypatch.setattr(
        cli, "verify_instance_trust",
        lambda layout, timeout=10.0: {"available": True, "trusted": False, "output": "not"},
    )
    monkeypatch.setattr(cli, "run_bounded",
                        lambda command, timeout: (_ for _ in ()).throw(AssertionError("no execution")))
    document, exit_code = cli.trust_ca(ca_layout, timeout=5, dry_run=True)
    assert exit_code == 0 and document["result"] == "dry_run"
    assert document["trusted_after"] is False


def test_untrust_ca_dry_run_keeps_trust(ca_layout, monkeypatch):
    monkeypatch.setattr(
        cli, "verify_instance_trust",
        lambda layout, timeout=10.0: {"available": True, "trusted": True, "output": "trusted"},
    )
    monkeypatch.setattr(cli, "run_bounded",
                        lambda command, timeout: (_ for _ in ()).throw(AssertionError("no execution")))
    document, exit_code = cli.untrust_ca(ca_layout, timeout=5)
    assert exit_code == 0 and document["result"] == "dry_run"
    assert document["trusted_after"] is True
    assert "remove-trusted-cert" in document["command_hint"]


def test_untrust_ca_not_trusted_is_noop(ca_layout, monkeypatch):
    monkeypatch.setattr(
        cli, "verify_instance_trust",
        lambda layout, timeout=10.0: {"available": True, "trusted": False, "output": "not"},
    )
    document, exit_code = cli.untrust_ca(ca_layout, timeout=5, confirm=True)
    assert exit_code == 0 and document["result"] == "not_trusted"


def test_untrust_ca_confirm_removes_only_after_success(ca_layout, monkeypatch):
    results = iter([True, False])
    monkeypatch.setattr(
        cli, "verify_instance_trust",
        lambda layout, timeout=10.0: {"available": True, "trusted": next(results), "output": "x"},
    )
    monkeypatch.setattr(
        cli, "run_bounded",
        lambda command, timeout: {"ran": True, "timed_out": False, "exit_code": 0,
                                  "output": "", "duration_ms": 100},
    )
    document, exit_code = cli.untrust_ca(ca_layout, timeout=5, confirm=True)
    assert exit_code == 0 and document["result"] == "removed"
    assert document["trusted_before"] is True and document["trusted_after"] is False


def test_run_bounded_terminates_a_hanging_command():
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    result = cli.run_bounded(command, timeout=0.5)
    assert result["ran"] is True
    assert result["timed_out"] is True
    assert result["duration_ms"] < 15000


def test_run_bounded_captures_normal_completion():
    result = cli.run_bounded([sys.executable, "-c", "print('ok')"], timeout=10)
    assert result["ran"] is True and result["timed_out"] is False
    assert result["exit_code"] == 0
    assert "ok" in result["output"]


def test_trust_ca_outside_macos_reports_platform_unsupported(ca_layout, monkeypatch):
    monkeypatch.setattr(cli.sys, "platform", "linux")
    document, exit_code = cli.trust_ca(ca_layout)
    assert exit_code == 1 and document["result"] == "platform_unsupported"
    document, exit_code = cli.untrust_ca(ca_layout)
    assert exit_code == 1 and document["result"] == "platform_unsupported"
