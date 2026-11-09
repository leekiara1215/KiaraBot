#!/usr/bin/env python3
"""Same-origin local HTTPS gateway for the desktop trial panel.

``https://localhost:<gateway-port>`` is the only URL a user or browser needs:

* ``/`` and other static paths serve ``panel/dist`` (SPA fallback to
  ``index.html``);
* ``/api/*`` (plus ``/health/live``/``/health/ready``) is reverse-proxied to the
  local Control HTTPS listener over TLS verified against the instance CA and the
  Control leaf SAN;
* ``/ws/*`` upgrades are tunnelled byte-for-byte to the Control WSS endpoint. The
  browser ``Origin`` header is forwarded unchanged (it is the registered
  ``control_api.websocket_origins`` value), while ``Host`` is rewritten to the
  upstream authority.

The gateway caches nothing, stores no business data and never relaxes TLS
verification: upstream certificates are validated against the instance CA with
hostname checking. Standard library only (asyncio + ssl); no third-party package.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import ssl
import sys
import tempfile
import traceback
from urllib.parse import unquote

MAX_HEADER_BYTES = 16 * 1024
MAX_REQUEST_BODY = 2 * 1024 * 1024
IO_TIMEOUT_SECONDS = 30.0

#: PoC-only L0 self-test sink. NOT part of the product surface: it exists so the
#: Tauri/launcher L0 self-check can persist a redacted verdict locally. It is
#: loopback-only, schema-whitelisted, size-bounded and stores no secrets.
SELFTEST_PATH = "/__l0_selftest"
SELFTEST_SCHEMA_VERSION = 1
SELFTEST_MAX_BYTES = 64 * 1024
SELFTEST_MAX_TEXT = 1024
SELFTEST_MAX_ERRORS = 20
SELFTEST_MAX_DURATION_MS = 3 * 60 * 60 * 1000
SELFTEST_OUTCOMES = frozenset(("passed", "failed", "blocked"))
SELFTEST_TOP_LEVEL = frozenset((
    "schema_version", "outcome", "gateway_url", "webview_loaded", "login", "me",
    "list_read", "websocket", "errors", "client", "notes", "duration_ms", "finished_at",
))
SELFTEST_NESTED = {
    "login": frozenset(("ok", "status", "code", "duration_ms")),
    "me": frozenset(("ok", "status", "code", "user_id_present")),
    "list_read": frozenset(("ok", "status", "code", "items")),
    "websocket": frozenset(("ok", "status", "code", "channel")),
    "client": frozenset(("name", "version")),
}
SELFTEST_SECRET_KEYS = frozenset((
    "token", "access_token", "refresh_token", "password", "secret", "authorization",
    "cookie", "set-cookie", "private_key", "credential",
))
_LOOPBACK_PEERS = frozenset(("127.0.0.1", "::1", "::ffff:127.0.0.1"))
_REDACT_PATTERNS = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)(token|password|secret|authorization)[\"']?\s*[:=]\s*\S+"),
    re.compile(r"\b[a-f0-9]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9+/_-]{48,}={0,2}\b"),
)

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".wasm": "application/wasm",
}


class GatewayError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


class GatewayLog:
    def __init__(self, path):
        self.path = Path(path)

    def write(self, message):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            os.write(descriptor, ("%s %s\n" % (stamp, message)).encode("utf-8", "replace"))
        finally:
            os.close(descriptor)


def _headers(raw):
    """Parse header lines into an ordered list of (lower-name, raw-name, value)."""
    headers = []
    for line in raw.split(b"\r\n"):
        if not line:
            continue
        name, separator, value = line.partition(b":")
        if not separator:
            continue
        headers.append(
            (
                name.strip().decode("latin-1").lower(),
                name.strip().decode("latin-1"),
                value.strip().decode("latin-1"),
            )
        )
    return headers


def header_value(headers, name):
    for lower, _raw, value in headers:
        if lower == name:
            return value
    return None


def _filtered_outbound(headers, drop):
    result = []
    for lower, raw, value in headers:
        if lower in drop:
            continue
        result.append((raw, value))
    return result


def _loopback_peer(peer):
    if not isinstance(peer, tuple) or not peer:
        return False
    address = peer[0]
    if not isinstance(address, str):
        return False
    return address in _LOOPBACK_PEERS


def redact_text(value):
    """Strip anything that could be a credential from stored self-test text."""
    text = str(value)
    for pattern in _REDACT_PATTERNS:
        text = pattern.sub("<redacted>", text)
    return text[:SELFTEST_MAX_TEXT]


def selftest_file_path(configuration):
    """Absolute path of the stored L0 verdict below the owned data directory."""
    explicit = configuration.get("selftest_file")
    if explicit:
        return Path(explicit)
    # config/gateway.json -> secrets/tls/gateway.pem: <data>/secrets/tls/<leaf>.pem
    data_dir = Path(configuration["certificate_file"]).resolve().parent.parent.parent
    return data_dir / "run" / "l0-selftest.json"


def _selftest_invalid(message):
    return GatewayError("selftest_invalid", message)


def _selftest_text(value, label, maximum=SELFTEST_MAX_TEXT):
    if not isinstance(value, str) or len(value) > maximum:
        raise _selftest_invalid("%s must be a string of at most %d characters" % (label, maximum))
    return redact_text(value)


def _selftest_bool(value, label):
    if not isinstance(value, bool):
        raise _selftest_invalid("%s must be a boolean" % label)
    return value


def _selftest_status(value, label):
    if not isinstance(value, int) or isinstance(value, bool) or not 100 <= value <= 599:
        raise _selftest_invalid("%s must be an HTTP status" % label)
    return value


def _selftest_optional_code(output, source, label):
    if "code" not in source:
        return
    code = source["code"]
    if code is None:
        output["code"] = None
        return
    output["code"] = _selftest_text(code, label, maximum=128)


def _selftest_nested(name, value):
    allowed = SELFTEST_NESTED[name]
    if not isinstance(value, dict) or set(value) - allowed:
        raise _selftest_invalid("%s has unsupported fields" % name)
    output = {}
    for key, item in value.items():
        if key in SELFTEST_SECRET_KEYS or any(secret in key.lower() for secret in SELFTEST_SECRET_KEYS):
            raise _selftest_invalid("%s must not carry credentials" % name)
        if key == "ok":
            output["ok"] = _selftest_bool(item, "%s.ok" % name)
        elif key == "status":
            output["status"] = _selftest_status(item, "%s.status" % name)
        elif key == "duration_ms":
            if not isinstance(item, int) or isinstance(item, bool) or not 0 <= item <= SELFTEST_MAX_DURATION_MS:
                raise _selftest_invalid("%s.duration_ms is out of range" % name)
            output["duration_ms"] = item
        elif key == "user_id_present":
            output["user_id_present"] = _selftest_bool(item, "%s.user_id_present" % name)
        elif key == "items":
            if not isinstance(item, int) or isinstance(item, bool) or not 0 <= item <= 100000:
                raise _selftest_invalid("%s.items is out of range" % name)
            output["items"] = item
        elif key == "channel":
            channel = item
            if not isinstance(channel, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", channel or ""):
                raise _selftest_invalid("%s.channel is invalid" % name)
            output["channel"] = channel
        elif key in ("code",):
            _selftest_optional_code(output, value, "%s.code" % name)
        elif key == "name" or key == "version":
            output[key] = _selftest_text(item, "%s.%s" % (name, key), maximum=128)
        else:  # pragma: no cover - allowed set is closed above
            raise _selftest_invalid("%s has unsupported fields" % name)
    return output


def validate_selftest_document(document):
    """Validate/normalize a L0 self-test verdict document.

    Strict top-level and nested key whitelists, bounded strings/arrays and an
    explicit outcome enum. The returned document is a freshly built structure so
    unknown or credential-looking input can never be persisted or echoed back.
    """
    if not isinstance(document, dict):
        raise _selftest_invalid("self-test body must be a JSON object")
    unknown = set(document) - SELFTEST_TOP_LEVEL
    if unknown:
        raise _selftest_invalid("unsupported fields: %s" % sorted(unknown))
    if document.get("schema_version", SELFTEST_SCHEMA_VERSION) != SELFTEST_SCHEMA_VERSION:
        raise _selftest_invalid("schema_version must be %d" % SELFTEST_SCHEMA_VERSION)
    outcome = document.get("outcome")
    if outcome not in SELFTEST_OUTCOMES:
        raise _selftest_invalid("outcome must be one of %s" % sorted(SELFTEST_OUTCOMES))
    output = {"schema_version": SELFTEST_SCHEMA_VERSION, "outcome": outcome}
    if "gateway_url" in document:
        url = document["gateway_url"]
        if not isinstance(url, str) or not re.fullmatch(
                r"https://(localhost|127\.0\.0\.1)(:[1-9][0-9]{0,4})?", url):
            raise _selftest_invalid("gateway_url must be a loopback https URL")
        output["gateway_url"] = url
    if "webview_loaded" in document:
        output["webview_loaded"] = _selftest_bool(document["webview_loaded"], "webview_loaded")
    for name in ("login", "me", "list_read", "websocket", "client"):
        if name in document:
            output[name] = _selftest_nested(name, document[name])
    if "errors" in document:
        errors = document["errors"]
        if not isinstance(errors, list) or len(errors) > SELFTEST_MAX_ERRORS:
            raise _selftest_invalid("errors must be an array of at most %d items" % SELFTEST_MAX_ERRORS)
        output["errors"] = [_selftest_text(item, "errors[]", maximum=512) for item in errors]
    if "notes" in document:
        output["notes"] = _selftest_text(document["notes"], "notes")
    if "duration_ms" in document:
        duration = document["duration_ms"]
        if not isinstance(duration, int) or isinstance(duration, bool) or not 0 <= duration <= SELFTEST_MAX_DURATION_MS:
            raise _selftest_invalid("duration_ms is out of range")
        output["duration_ms"] = duration
    if "finished_at" in document:
        output["finished_at"] = _selftest_text(document["finished_at"], "finished_at", maximum=64)
    return output


def store_selftest(path, document):
    """Atomically persist the normalized verdict with an owner-only mode."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    descriptor, temporary = tempfile.mkstemp(prefix=".l0-selftest-", dir=str(path.parent))
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(path))
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    try:
        directory = os.open(str(path.parent), os.O_RDONLY)
    except OSError:
        directory = None
    if directory is not None:
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    os.chmod(str(path), 0o600)
    return path


class Gateway:
    def __init__(self, configuration):
        self.configuration = configuration
        self.listen = configuration["listen"]
        self.control_listen = configuration["control_listen"]
        self.control_host, self.control_port = self._split(self.control_listen)
        self.control_server_name = configuration.get("control_server_name", "localhost")
        self.origin = configuration["origin"]
        self.panel_dist = Path(configuration["panel_dist"]).resolve()
        self.tls_context = self._server_context(configuration)
        self.client_context = self._client_context(configuration)
        self.log = GatewayLog(Path(configuration["certificate_file"]).parent.parent.parent
                              / "logs" / "gateway.log")
        self.selftest_file = selftest_file_path(configuration)

    # -- TLS ----------------------------------------------------------------
    def _server_context(self, configuration):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(
            str(configuration["certificate_file"]), str(configuration["private_key_file"])
        )
        try:
            context.set_alpn_protocols(["http/1.1"])
        except NotImplementedError:  # pragma: no cover - platform dependent
            pass
        return context

    def _client_context(self, configuration):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_verify_locations(cafile=str(configuration["ca_file"]))
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        return context

    @staticmethod
    def _split(endpoint):
        host, _, port = endpoint.rpartition(":")
        return host or "127.0.0.1", int(port)

    # -- HTTP plumbing ------------------------------------------------------
    async def _read_headers(self, reader):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = await asyncio.wait_for(reader.read(4096), timeout=IO_TIMEOUT_SECONDS)
            if not chunk:
                return None
            data += chunk
            if len(data) > MAX_HEADER_BYTES:
                raise GatewayError("headers_too_large", "request headers exceed the gateway limit")
        head, _, rest = data.partition(b"\r\n\r\n")
        return head, rest

    async def _read_body(self, reader, headers, buffered):
        encoding = (header_value(headers, "transfer-encoding") or "").lower()
        length = header_value(headers, "content-length")
        if "chunked" in encoding:
            payload = bytearray(buffered)
            decoded = bytearray()
            while True:
                while b"\r\n" not in payload:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=IO_TIMEOUT_SECONDS)
                    if not chunk:
                        raise GatewayError("body_truncated", "chunked request body ended early")
                    payload += chunk
                line, _, rest = bytes(payload).partition(b"\r\n")
                try:
                    size = int(line.split(b";", 1)[0], 16)
                except ValueError:
                    raise GatewayError("body_invalid", "invalid chunked request body") from None
                needed = size + 2
                payload = bytearray(rest)
                while len(payload) < needed:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=IO_TIMEOUT_SECONDS)
                    if not chunk:
                        raise GatewayError("body_truncated", "chunked request body ended early")
                    payload += chunk
                decoded += payload[:size]
                payload = payload[needed:]
                if size == 0:
                    return bytes(decoded)
                if len(decoded) > MAX_REQUEST_BODY:
                    raise GatewayError("body_too_large", "request body exceeds the gateway limit")
        if length is None:
            return bytes(buffered)
        try:
            size = int(length)
        except ValueError:
            raise GatewayError("body_invalid", "invalid Content-Length") from None
        if size < 0 or size > MAX_REQUEST_BODY:
            raise GatewayError("body_too_large", "request body exceeds the gateway limit")
        body = bytearray(buffered)
        while len(body) < size:
            chunk = await asyncio.wait_for(reader.read(size - len(body)), timeout=IO_TIMEOUT_SECONDS)
            if not chunk:
                raise GatewayError("body_truncated", "request body ended early")
            body += chunk
        return bytes(body[:size])

    @staticmethod
    def _response(status, content_type, body, extra_headers=(), content_length=None):
        length = len(body) if content_length is None else content_length
        lines = [
            "HTTP/1.1 %s" % status,
            "Content-Type: %s" % content_type,
            "Content-Length: %d" % length,
            "Connection: close",
            "X-Content-Type-Options: nosniff",
        ]
        lines.extend(extra_headers)
        head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
        return head + body

    @staticmethod
    def _error(status, code, message):
        body = json.dumps({"code": code, "message": message}).encode("utf-8")
        return Gateway._response(status, "application/json; charset=utf-8", body)

    # -- static panel -------------------------------------------------------
    def _static_target(self, request_path):
        relative = unquote(request_path).lstrip("/") or "index.html"
        candidate = (self.panel_dist / relative).resolve()
        try:
            candidate.relative_to(self.panel_dist)
        except ValueError:
            return None
        if candidate.is_file():
            return candidate
        if "." not in Path(relative).name:
            index = self.panel_dist / "index.html"
            return index if index.is_file() else None
        return None

    async def _serve_static(self, method, request_path):
        target = self._static_target(request_path)
        if target is None:
            return self._error(404, "NOT_FOUND", "static asset not found")
        try:
            payload = target.read_bytes()
        except OSError:
            return self._error(404, "NOT_FOUND", "static asset not readable")
        suffix = target.suffix.lower()
        content_type = CONTENT_TYPES.get(suffix, "application/octet-stream")
        headers = ["Cache-Control: no-store"] if suffix == ".html" else ["Cache-Control: no-cache"]
        body = b"" if method == "HEAD" else payload
        return self._response(200, content_type, body, headers, content_length=len(payload))

    # -- reverse proxy ------------------------------------------------------
    async def _upstream(self):
        try:
            return await asyncio.wait_for(
                asyncio.open_connection(
                    "127.0.0.1",
                    self.control_port,
                    ssl=self.client_context,
                    server_hostname=self.control_server_name,
                ),
                timeout=10.0,
            )
        except (OSError, ssl.SSLError):
            raise GatewayError(
                "upstream_unavailable", "control upstream TLS connection failed"
            ) from None

    async def _proxy(self, method, request_path, headers, body, writer):
        upstream_reader, upstream_writer = await self._upstream()
        try:
            outbound = [
                "%s %s HTTP/1.1" % (method, request_path),
                "Host: %s:%d" % (self.control_server_name, self.control_port),
            ]
            for raw, value in _filtered_outbound(headers, HOP_BY_HOP | {"host", "content-length"}):
                outbound.append("%s: %s" % (raw, value))
            outbound.append("Content-Length: %d" % len(body))
            outbound.append("Connection: close")
            request = ("\r\n".join(outbound) + "\r\n\r\n").encode("latin-1") + body
            upstream_writer.write(request)
            await asyncio.wait_for(upstream_writer.drain(), timeout=IO_TIMEOUT_SECONDS)
            parsed = await self._read_headers(upstream_reader)
            if parsed is None:
                return self._error(502, "UPSTREAM_UNAVAILABLE", "control closed the connection")
            head, rest = parsed
            lines = head.decode("latin-1").split("\r\n")
            status_line = lines[0]
            parts = status_line.split(" ", 2)
            if len(parts) < 2 or not parts[0].startswith("HTTP/"):
                return self._error(502, "UPSTREAM_UNAVAILABLE", "control sent an invalid response")
            response_headers = _headers(("\r\n".join(lines[1:])).encode("latin-1"))
            length = header_value(response_headers, "content-length")
            passthrough = _filtered_outbound(response_headers, HOP_BY_HOP)
            out_lines = ["HTTP/1.1 %s" % " ".join(parts[1:])]
            for raw, value in passthrough:
                out_lines.append("%s: %s" % (raw, value))
            out_lines.append("Connection: close")
            header_block = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1")
            writer.write(header_block)
            if length is not None:
                try:
                    expected = int(length)
                except ValueError:
                    expected = 0
                payload = bytearray(rest[:expected])
                while len(payload) < expected:
                    chunk = await asyncio.wait_for(
                        upstream_reader.read(expected - len(payload)), timeout=IO_TIMEOUT_SECONDS
                    )
                    if not chunk:
                        break
                    payload += chunk
                if method != "HEAD":
                    writer.write(bytes(payload))
            else:
                # No length (or chunked): relay the remaining bytes verbatim and close.
                if rest and method != "HEAD":
                    writer.write(rest)
                while True:
                    chunk = await asyncio.wait_for(
                        upstream_reader.read(65536), timeout=IO_TIMEOUT_SECONDS
                    )
                    if not chunk:
                        break
                    if method != "HEAD":
                        writer.write(chunk)
            await asyncio.wait_for(writer.drain(), timeout=IO_TIMEOUT_SECONDS)
            return b""
        finally:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except (OSError, ssl.SSLError):
                pass

    # -- websocket tunnel ---------------------------------------------------
    async def _websocket(self, method, request_path, headers, reader, writer):
        upstream_reader, upstream_writer = await self._upstream()
        try:
            outbound = [
                "%s %s HTTP/1.1" % (method, request_path),
                "Host: %s:%d" % (self.control_server_name, self.control_port),
            ]
            for raw, value in _filtered_outbound(headers, {"host", "connection", "upgrade"}):
                outbound.append("%s: %s" % (raw, value))
            outbound.append("Connection: Upgrade")
            outbound.append("Upgrade: websocket")
            upstream_writer.write(("\r\n".join(outbound) + "\r\n\r\n").encode("latin-1"))
            await asyncio.wait_for(upstream_writer.drain(), timeout=IO_TIMEOUT_SECONDS)
            parsed = await self._read_headers(upstream_reader)
            if parsed is None:
                return self._error(502, "UPSTREAM_UNAVAILABLE", "control closed the WebSocket upgrade")
            head, buffered = parsed
            lines = head.decode("latin-1").split("\r\n")
            status = lines[0]
            status_code = status.split(" ")[1] if len(status.split(" ")) > 1 else "502"
            if status_code != "101":
                response_headers = _headers(("\r\n".join(lines[1:])).encode("latin-1"))
                length = header_value(response_headers, "content-length")
                out_lines = ["HTTP/1.1 %s" % " ".join(status.split(" ")[1:])]
                for raw, value in _filtered_outbound(response_headers, HOP_BY_HOP):
                    out_lines.append("%s: %s" % (raw, value))
                out_lines.append("Connection: close")
                writer.write(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1"))
                if length is not None:
                    try:
                        expected = int(length)
                    except ValueError:
                        expected = 0
                    payload = bytearray(buffered[:expected])
                    while len(payload) < expected:
                        chunk = await asyncio.wait_for(
                            upstream_reader.read(expected - len(payload)),
                            timeout=IO_TIMEOUT_SECONDS,
                        )
                        if not chunk:
                            break
                        payload += chunk
                    writer.write(bytes(payload))
                await writer.drain()
                return b""
            # Forward the accepted upgrade response verbatim, then tunnel bytes.
            upgrade_lines = [status]
            for raw, value in _filtered_outbound(
                _headers(("\r\n".join(lines[1:])).encode("latin-1")),
                {"connection", "upgrade", "keep-alive"},
            ):
                upgrade_lines.append("%s: %s" % (raw, value))
            upgrade_lines.append("Upgrade: websocket")
            upgrade_lines.append("Connection: Upgrade")
            writer.write(("\r\n".join(upgrade_lines) + "\r\n\r\n").encode("latin-1"))
            if buffered:
                writer.write(buffered)
            await writer.drain()
            await self._tunnel(reader, writer, upstream_reader, upstream_writer)
            return b""
        finally:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except (OSError, ssl.SSLError):
                pass

    async def _tunnel(self, reader, writer, upstream_reader, upstream_writer):
        async def client_to_upstream():
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                upstream_writer.write(chunk)
                await upstream_writer.drain()

        async def upstream_to_client():
            while True:
                chunk = await upstream_reader.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()

        tasks = [asyncio.ensure_future(client_to_upstream()),
                 asyncio.ensure_future(upstream_to_client())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- connection handler -------------------------------------------------
    async def handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        try:
            parsed = await self._read_headers(reader)
            if parsed is None:
                return
            head, buffered = parsed
            lines = head.decode("latin-1").split("\r\n")
            request_line = lines[0].split(" ")
            if len(request_line) < 3:
                writer.write(self._error(400, "INVALID_ARGUMENT", "invalid request line"))
                return
            method, target, _version = request_line[0], request_line[1], request_line[2]
            headers = _headers(("\r\n".join(lines[1:])).encode("latin-1"))
            path = target.split("?", 1)[0]
            upgrade = (header_value(headers, "upgrade") or "").lower()
            if "websocket" in upgrade or path.startswith("/ws/"):
                await self._websocket(method, target, headers, reader, writer)
                await writer.drain()
                self._log(peer, method, path, "ws")
                return
            body = await self._read_body(reader, headers, buffered)
            if path == SELFTEST_PATH:
                await self._handle_selftest(method, headers, body, writer, peer)
                self._log(peer, method, path, "selftest")
                return
            if path.startswith("/api/") or path in ("/health/live", "/health/ready"):
                await self._proxy(method, target, headers, body, writer)
                self._log(peer, method, path, "api")
                return
            if method not in ("GET", "HEAD"):
                writer.write(self._error(405, "INVALID_ARGUMENT", "static routes accept GET/HEAD"))
                return
            response = await self._serve_static(method, path)
            writer.write(response)
            self._log(peer, method, path, "static")
        except GatewayError as error:
            try:
                writer.write(self._error(502, error.code.upper(), error.detail))
            except (OSError, ssl.SSLError):
                pass
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError, OSError):
            pass
        except Exception:  # noqa: BLE001 - local gateway must never leak a traceback to HTTP
            self.log.write("gateway internal error: %s" % traceback.format_exc(limit=2).replace("\n", " | "))
            try:
                writer.write(self._error(500, "INTERNAL", "local gateway failure"))
            except (OSError, ssl.SSLError):
                pass
        finally:
            try:
                writer.close()
            except (OSError, ssl.SSLError):
                pass
            try:
                await writer.wait_closed()
            except (OSError, ssl.SSLError):
                pass

    # -- PoC-only L0 self-test sink -----------------------------------------
    async def _handle_selftest(self, method, headers, body, writer, peer):
        """Loopback-only, whitelisted, size-bounded L0 self-test verdict.

        This endpoint is PoC-only (L0): it stores a redacted self-check verdict
        for the launcher/Tauri proof, never tokens, passwords or message bodies
        (unknown fields are rejected, credential-looking text is redacted).
        """
        if not _loopback_peer(peer):
            writer.write(self._error(403, "PERMISSION_DENIED", "self-test endpoint is loopback-only"))
            return
        origin = header_value(headers, "origin")
        if origin is not None and origin != self.origin:
            writer.write(self._error(403, "PERMISSION_DENIED", "self-test origin is not the gateway origin"))
            return
        if method == "GET":
            try:
                content = self.selftest_file.read_bytes()
            except FileNotFoundError:
                writer.write(self._error(404, "NOT_FOUND", "no L0 self-test verdict stored"))
                return
            except OSError:
                writer.write(self._error(500, "INTERNAL", "stored self-test verdict is unreadable"))
                return
            try:
                document = json.loads(content.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                writer.write(self._error(500, "INTERNAL", "stored self-test verdict is malformed"))
                return
            writer.write(self._response(
                200, "application/json; charset=utf-8",
                json.dumps(document, sort_keys=True).encode("utf-8"),
                ["Cache-Control: no-store"],
            ))
            return
        if method != "POST":
            writer.write(self._error(405, "INVALID_ARGUMENT", "self-test endpoint accepts GET/POST"))
            return
        content_type = (header_value(headers, "content-type") or "").lower()
        if not content_type.split(";", 1)[0].strip() == "application/json":
            writer.write(self._error(415, "INVALID_ARGUMENT", "self-test body must be application/json"))
            return
        if len(body) > SELFTEST_MAX_BYTES:
            writer.write(self._error(
                413, "INVALID_ARGUMENT",
                "self-test body exceeds the %d-byte limit" % SELFTEST_MAX_BYTES,
            ))
            return
        try:
            document = json.loads(body.decode("utf-8"))
            normalized = validate_selftest_document(document)
        except (ValueError, UnicodeDecodeError):
            writer.write(self._error(400, "INVALID_ARGUMENT", "self-test body is not valid JSON"))
            return
        except GatewayError as error:
            writer.write(self._error(400, "INVALID_ARGUMENT", error.detail))
            return
        received_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        normalized["received_at"] = received_at
        try:
            store_selftest(self.selftest_file, normalized)
        except OSError:
            writer.write(self._error(500, "INTERNAL", "cannot store the self-test verdict"))
            return
        response = {
            "stored": True,
            "schema_version": normalized["schema_version"],
            "received_at": received_at,
            "file": "run/l0-selftest.json",
        }
        writer.write(self._response(
            200, "application/json; charset=utf-8",
            json.dumps(response, sort_keys=True).encode("utf-8"),
            ["Cache-Control: no-store"],
        ))

    def _log(self, peer, method, path, route):
        address = peer[0] if isinstance(peer, tuple) else "?"
        self.log.write("%s %s %s %s" % (address, method, path, route))

    # -- serving ------------------------------------------------------------
    async def serve(self):
        host, port = self._split(self.listen)
        server = await asyncio.start_server(
            self.handle, host=host, port=port, ssl=self.tls_context, backlog=64
        )
        sockets = ", ".join("%s:%s" % (sock.getsockname()[0], sock.getsockname()[1])
                            for sock in server.sockets)
        self.log.write("gateway listening on %s origin=%s" % (sockets, self.origin))
        print("gateway listening on %s (origin %s)" % (sockets, self.origin), flush=True)
        stop = asyncio.get_event_loop().create_future()

        def request_stop():
            if not stop.done():
                stop.set_result(None)

        loop = asyncio.get_event_loop()
        for signal_name in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(signal_name, request_stop)
            except (NotImplementedError, RuntimeError):  # pragma: no cover
                signal.signal(signal_name, lambda *_: request_stop())
        async with server:
            await stop
        self.log.write("gateway stopped")


def load_configuration(path):
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    required = (
        "listen",
        "control_listen",
        "origin",
        "panel_dist",
        "certificate_file",
        "private_key_file",
        "ca_file",
    )
    missing = [key for key in required if not document.get(key)]
    if missing:
        raise GatewayError("gateway_config_invalid", "gateway configuration misses %s" % missing)
    return document


def run_gateway(configuration):
    gateway = Gateway(configuration)
    try:
        asyncio.run(gateway.serve())
    except KeyboardInterrupt:  # pragma: no cover - interactive foreground only
        pass
    return 0


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="KiaraBot desktop same-origin gateway")
    parser.add_argument("--config", required=True, help="gateway.json path")
    arguments = parser.parse_args(argv)
    try:
        configuration = load_configuration(arguments.config)
    except (OSError, ValueError, GatewayError) as error:
        print("gateway configuration failed: %s" % error, file=sys.stderr)
        return 1
    return run_gateway(configuration)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
