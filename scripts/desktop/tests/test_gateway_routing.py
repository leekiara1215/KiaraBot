"""Same-origin gateway routing/framing unit tests (no sockets, no services)."""

import asyncio
import json
from pathlib import Path

import pytest

import gateway


def make_panel(tmp_path):
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div>'
        '<script src="/assets/app.js"></script></body></html>',
        encoding="utf-8",
    )
    (assets / "app.js").write_text("console.log('panel')", encoding="utf-8")
    (assets / "app.css").write_text("body{}", encoding="utf-8")
    return dist


def make_gateway(tmp_path, **overrides):
    configuration = {
        "listen": "127.0.0.1:18443",
        "control_listen": "127.0.0.1:28443",
        "control_server_name": "localhost",
        "origin": "https://localhost:8443",
        "panel_dist": str(make_panel(tmp_path)),
        "certificate_file": str(tmp_path / "gateway.pem"),
        "private_key_file": str(tmp_path / "gateway.key"),
        "ca_file": str(tmp_path / "ca.pem"),
    }
    configuration.update(overrides)
    instance = gateway.Gateway.__new__(gateway.Gateway)
    instance.configuration = configuration
    instance.listen = configuration["listen"]
    instance.control_listen = configuration["control_listen"]
    instance.control_host, instance.control_port = gateway.Gateway._split(
        instance.control_listen
    )
    instance.control_server_name = configuration["control_server_name"]
    instance.origin = configuration["origin"]
    instance.panel_dist = Path(configuration["panel_dist"]).resolve()
    return instance


def test_split_endpoint():
    assert gateway.Gateway._split("127.0.0.1:8443") == ("127.0.0.1", 8443)
    assert gateway.Gateway._split("localhost:18443") == ("localhost", 18443)


def test_static_target_serves_panel_and_spa_fallback(tmp_path):
    instance = make_gateway(tmp_path)
    assert instance._static_target("/").name == "index.html"
    assert instance._static_target("/assets/app.js").name == "app.js"
    assert instance._static_target("/assets/app.css").name == "app.css"
    # Client-side routes fall back to index.html.
    assert instance._static_target("/accounts").name == "index.html"
    assert instance._static_target("/installations/abc/instances").name == "index.html"
    # A missing asset is a 404 instead of an HTML fallback.
    assert instance._static_target("/assets/missing.js") is None


def test_static_target_rejects_traversal(tmp_path):
    instance = make_gateway(tmp_path)
    assert instance._static_target("/../etc/passwd") is None
    assert instance._static_target("/assets/../../etc/passwd") is None
    assert instance._static_target("/%2e%2e/%2e%2e/etc/passwd") is None


def test_static_response_framing_for_head_and_get(tmp_path):
    instance = make_gateway(tmp_path)

    async def run():
        body = await instance._serve_static("GET", "/")
        head, _, payload = body.partition(b"\r\n\r\n")
        return head, payload

    head, payload = asyncio.run(run())
    text = head.decode("latin-1")
    assert text.startswith("HTTP/1.1 200")
    assert "Content-Type: text/html; charset=utf-8" in text
    assert "Content-Length: %d" % len(payload) in text
    assert "Cache-Control: no-store" in text
    assert "X-Content-Type-Options: nosniff" in text
    assert b'id="root"' in payload


def test_static_response_head_declares_real_length(tmp_path):
    instance = make_gateway(tmp_path)

    async def run():
        return await instance._serve_static("HEAD", "/")

    response = asyncio.run(run())
    head, _, payload = response.partition(b"\r\n\r\n")
    assert payload == b""
    expected = len((tmp_path / "dist" / "index.html").read_bytes())
    assert "Content-Length: %d" % expected in head.decode("latin-1")


def test_missing_static_route_returns_json_404(tmp_path):
    instance = make_gateway(tmp_path)

    async def run():
        return await instance._serve_static("GET", "/assets/missing.js")

    response = asyncio.run(run())
    assert response.startswith(b"HTTP/1.1 404")
    body = json.loads(response.partition(b"\r\n\r\n")[2])
    assert body["code"] == "NOT_FOUND"


def test_header_helpers():
    raw = b"Host: localhost:8443\r\nOrigin: https://localhost:8443\r\nContent-Length: 5"
    parsed = gateway._headers(raw)
    assert gateway.header_value(parsed, "host") == "localhost:8443"
    assert gateway.header_value(parsed, "origin") == "https://localhost:8443"
    assert gateway.header_value(parsed, "missing") is None
    filtered = gateway._filtered_outbound(parsed, gateway.HOP_BY_HOP | {"content-length"})
    names = [name for name, _value in filtered]
    assert names == ["Host", "Origin"]


def test_hop_by_hop_set_covers_connection_headers():
    for name in ("connection", "upgrade", "transfer-encoding", "keep-alive"):
        assert name in gateway.HOP_BY_HOP


def test_bootstrap_registry_document_default_is_valid_shape(tmp_path):
    # The default registry is what keeps Control's controlled-delivery surface
    # enabled with a non-empty registry; it must always be schema 1 + recipients.
    import config
    import layout as layout_module
    import os

    layout = layout_module.Layout(data_dir=tmp_path / "desktop")
    layout.ensure()
    registry = config.bootstrap_recipients_path(layout)
    document = config._default_bootstrap_recipients(layout)
    assert document["schema"] == 1
    assert document["recipients"][0]["resource_kind"] == "instance"
    assert document["recipients"][0]["owner"] == "%d:%d" % (
        os.getuid(), os.getgid()
    )
    # Round trip through the real writer/validator.
    layout_module.write_private_json(registry, document)
    assert config.validate_bootstrap_registry(layout, registry) == document


def test_load_configuration_requires_all_keys(tmp_path):
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps({"listen": "127.0.0.1:8443"}), encoding="utf-8")
    with pytest.raises(gateway.GatewayError) as error:
        gateway.load_configuration(path)
    assert error.value.code == "gateway_config_invalid"
