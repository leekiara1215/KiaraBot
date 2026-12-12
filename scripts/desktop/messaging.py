#!/usr/bin/env python3
"""Desktop business messaging: Control API client and account/adapter/plugin lifecycle.

This module owns the *business* half of the desktop trial stack (W2-02):

* Control HTTPS login with the instance CA + administrator password file;
* platform account creation (``POST /api/v1/accounts``);
* adapter binding with controlled bootstrap delivery
  (``PUT /api/v1/adapter-bindings/{accountId}`` + ``bootstrap_recipient_id``);
* secret-free delivery status (``GET .../bootstrap-deliveries/{deliveryId}``) and the explicit
  authorized reissue path;
* plugin installation/instance/desired-state calls used by ``plugin.py`` (this module only owns
  the transport so the resource flows stay in the modules that name them);
* the offline fixed-recipient registry used by Control's controlled delivery sink.

Rules enforced here (see ``docs/plans/desktop-messaging-gaps.md``):

* stable error codes only: a non-2xx answer is raised as :class:`ControlError` carrying the HTTP
  status, ``code`` and ``request_id`` from the stable body; free text is never fabricated;
* every mutating call carries an ``Idempotency-Key`` supplied by the caller (generated once, kept
  identical across bounded retries); a lost response is retried with the *same* key and never
  bypasses an ``INVALID_ARGUMENT``/``PERMISSION_DENIED``/``CONFLICT`` answer;
* no secret value is written to argv, stdout or logs: the admin password is read from its 0600
  file, and bootstrap plaintext only exists inside Control's controlled sink (fixed file);
* the build is discovered from the W2-01 desktop installation (``data/desktop`` by default) and
  nothing outside the installation is invented; a missing prerequisite is reported as a stable
  ``gap_*``/``*_missing`` diagnostic instead of being silently skipped.

The CLI is intentionally thin and prints JSON (one object per command) so callers can drive it
from scripts/tests without parsing prose.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import http.client
import json
import math
import os
import secrets
import ssl
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "desktop"

#: Stable codes where a bounded retry with the *same* idempotency key is safe. Everything else is
#: surfaced verbatim; UNKNOWN/lost-commit answers must be resolved by an explicit query, not by a
#: blind resend.
RETRYABLE_CODES = frozenset({"UPSTREAM_UNAVAILABLE", "TIMEOUT", "RATE_LIMITED"})

CREDENTIALS_DIRECTORY_NAME = "credentials"
BOOTSTRAP_RECIPIENTS_NAME = "bootstrap-recipients.json"
LOGIN_PATH = "/api/v1/auth/login"
REFRESH_PATH = "/api/v1/auth/refresh"
# The local Identity login window is one minute. Some 429s report only a generic Retry-After.
LOGIN_COOLDOWN_SECONDS = 60


class MessagingError(Exception):
    """A stable, operator-facing failure. ``code`` is a wire code or a local diagnostic code."""

    def __init__(self, code, detail="", *, status=None, request_id=None, retryable=False):
        self.code = code
        self.detail = detail
        self.status = status
        self.request_id = request_id
        self.retryable = retryable
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        if self.status is not None:
            value["status"] = self.status
        if self.request_id:
            value["request_id"] = self.request_id
        value["retryable"] = bool(self.retryable)
        return value


class ControlError(MessagingError):
    """A stable HTTP error from Control (or a transport failure talking to it)."""

    def __init__(self, *args, retry_after_seconds=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.retry_after_seconds = retry_after_seconds


def _load_desktop_modules():
    """Import the W2-01 modules (read-only) that own the installation layout."""
    if str(DESKTOP_DIR) not in sys.path:
        sys.path.insert(0, str(DESKTOP_DIR))
    try:
        import layout as layout_module  # noqa: PLC0415 - same-directory module
        import config as config_module  # noqa: PLC0415
    except ImportError as error:  # pragma: no cover - the stack is a sibling deliverable
        raise MessagingError(
            "desktop_stack_missing",
            "desktop installation modules are unavailable (%s); W2-01 install must run first"
            % error,
        ) from None
    return layout_module, config_module


class Installation:
    """Read-only view of one W2-01 desktop installation."""

    def __init__(self, data_dir=None):
        self.layout_module, self.config_module = _load_desktop_modules()
        self.layout = self.layout_module.Layout(data_dir=data_dir or DEFAULT_DATA_DIR)
        self.data_dir = Path(self.layout.data_dir)

    # -- required material ---------------------------------------------------------------
    @property
    def endpoints(self):
        document = self.layout.load_endpoints()
        if document is None:
            raise MessagingError(
                "endpoints_missing", "config/endpoints.json is missing; run desktop install"
            )
        return document

    @property
    def ports(self):
        return self.endpoints["ports"]

    @property
    def control_url(self):
        return self.endpoints.get("control_url") or "https://localhost:%d" % (
            self.ports["control_https"]
        )

    @property
    def gateway_url(self):
        return self.endpoints.get("gateway_url")

    @property
    def ca_file(self):
        path = Path(self.layout.tls("ca.pem"))
        if not path.is_file():
            raise MessagingError("ca_missing", "instance CA is missing: %s" % path)
        return path

    @property
    def admin_password_file(self):
        path = Path(self.layout.admin_password)
        if not path.is_file():
            raise MessagingError(
                "admin_password_missing", "administrator password file is missing: %s" % path
            )
        return path

    @property
    def installation(self):
        document = self.config_module.load_installation(self.layout)
        if document is None:
            raise MessagingError(
                "installation_missing", "config/installation.json is missing; run desktop install"
            )
        return document

    @property
    def catalogs(self):
        return dict(self.installation.get("resource_catalogs") or {})

    def catalog_id(self, family):
        catalogs = self.catalogs
        if family not in catalogs:
            raise MessagingError(
                "catalog_missing", "installation has no catalog UUID for family %r" % family
            )
        return catalogs[family]

    @property
    def host_id(self):
        peers = self.installation.get("platform_peers") or {}
        host = peers.get("host") or {}
        host_id = host.get("host_id")
        if not host_id:
            raise MessagingError("host_identity_missing", "installation has no host_id")
        return host_id

    @property
    def credentials_dir(self):
        try:
            return Path(self.config_module.credentials_directory(self.layout)).resolve()
        except Exception as error:  # noqa: BLE001 - stack helper may evolve
            raise MessagingError("credentials_directory_invalid", str(error)) from None

    @property
    def bootstrap_recipients_file(self):
        try:
            return Path(self.config_module.bootstrap_recipients_path(self.layout))
        except Exception:  # noqa: BLE001 - fall back to the frozen file convention
            return Path(self.layout.config_dir) / BOOTSTRAP_RECIPIENTS_NAME

    # -- runtime description -------------------------------------------------------------
    @property
    def runtime_bridge_endpoint(self):
        """Runtime AdapterBridge endpoint discovered from the installation."""
        bridge_port = self.ports.get("runtime_bridge")
        processes_file = Path(self.layout.process_file)
        if processes_file.is_file():
            try:
                document = json.loads(processes_file.read_text(encoding="utf-8"))
                recorded = (document.get("services") or {}).get("runtime") or {}
                if recorded.get("bridge_port"):
                    bridge_port = recorded["bridge_port"]
            except (ValueError, OSError):
                pass
        if not bridge_port:
            raise MessagingError(
                "runtime_bridge_missing",
                "Runtime bridge_port is not in endpoints/process state; wait for start",
            )
        return "127.0.0.1:%d" % int(bridge_port)

    def describe(self):
        ports = self.ports
        return {
            "outcome": "ok",
            "data_dir": str(self.data_dir),
            "install_id": self.installation.get("install_id"),
            "control_url": self.control_url,
            "gateway_url": self.gateway_url,
            "ca_file": str(self.ca_file),
            "admin_password_file": str(self.admin_password_file),
            "credentials_directory": str(self.credentials_dir),
            "bootstrap_recipients": str(self.bootstrap_recipients_file),
            "runtime_bridge": self.runtime_bridge_endpoint,
            "host_id": self.host_id,
            "catalogs": self.catalogs,
            "ports": ports,
        }


class ControlClient:
    """Minimal stable-code HTTPS client for the Control REST surface."""

    def __init__(self, installation=None, *, base_url=None, ca_file=None,
                 admin_password_file=None, username="administrator", timeout=20.0,
                 share_session=False):
        self.installation = installation or Installation()
        self.base_url = (base_url or self.installation.control_url).rstrip("/")
        parsed = _parse_https_url(self.base_url)
        self.host, self.port = parsed
        self.ca_file = Path(ca_file or self.installation.ca_file)
        self.admin_password_file = Path(admin_password_file
                                        or self.installation.admin_password_file)
        self.username = username
        self.timeout = float(timeout)
        self._context = ssl.create_default_context(cafile=str(self.ca_file))
        self._token = None
        self._token_deadline = 0.0
        self._shared_session = None
        if share_session:
            if any(value is not None for value in (base_url, ca_file, admin_password_file)):
                raise ValueError("shared Control sessions require installation credentials")
            self._shared_session = self.installation.layout.run_dir / "control-session.json"
            self._session_binding = [self.installation.installation["install_id"],
                                     self.base_url, self.username]

    # -- transport -----------------------------------------------------------------------
    def _connection(self):
        return http.client.HTTPSConnection(
            self.host, self.port, context=self._context, timeout=self.timeout
        )

    def request(self, method, path, *, body=None, token=None, idempotency_key=None,
                expected=(200,), retries=1, allow_accepted=False):
        payload = None
        headers = {"Accept": "application/json"}
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        attempts = max(0, int(retries)) + 1
        last = None
        for attempt in range(attempts):
            connection = self._connection()
            try:
                connection.request(method, path, payload, headers)
                response = connection.getresponse()
                raw = response.read()
                status = response.status
                retry_after = response.getheader("Retry-After", "")
            except (OSError, ssl.SSLError) as error:
                last = ControlError(
                    "UPSTREAM_UNAVAILABLE", "control transport failure: %s" % error.__class__.__name__
                )
                if attempt + 1 < attempts and idempotency_key:
                    time.sleep(min(0.2 * (2 ** attempt), 1.0))
                    continue
                raise last from None
            finally:
                connection.close()
            parsed = None
            if raw:
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
            if status in expected:
                if status == 202 and not allow_accepted:
                    raise ControlError(
                        "ACCEPTED_NOT_COMPLETED",
                        "durably accepted but not completed; inspect the owner operation",
                        status=status,
                    )
                return parsed
            code = None
            request_id = None
            if isinstance(parsed, dict):
                code = parsed.get("code")
                request_id = parsed.get("request_id")
            if not isinstance(code, str) or not code:
                code = "HTTP_%d" % status
            last = ControlError(
                code,
                "control request %s %s failed" % (method, path),
                status=status,
                request_id=request_id,
                retry_after_seconds=int(retry_after) if (
                    status == 429 and retry_after.isascii() and retry_after.isdigit()
                    and len(retry_after) <= 9) else None,
            )
            if attempt + 1 < attempts and idempotency_key and code in RETRYABLE_CODES:
                time.sleep(min(0.2 * (2 ** attempt), 1.0))
                continue
            raise last
        raise last  # pragma: no cover - defensive

    def request_authenticated(self, method, path, **kwargs):
        token = self.token()
        try:
            return self.request(method, path, token=token, **kwargs)
        except ControlError as error:
            if error.status != 401:
                raise
            return self.request(method, path, token=self.token(rejected=token), **kwargs)

    # -- session -------------------------------------------------------------------------
    @staticmethod
    def _valid_token(token):
        return isinstance(token, str) and 0 < len(token) <= 4096 and all(
            "!" <= char <= "~" for char in token)

    def _auth(self, path, body, key):
        parsed = self.request(
            "POST", path, body=body, idempotency_key=key, expected=(200,), retries=0,
        )
        token = parsed.get("access_token") if isinstance(parsed, dict) else None
        if not self._valid_token(token):
            raise MessagingError("login_response_invalid", "Control returned an invalid access token")
        expires = parsed.get("expires_in", 300)
        if type(expires) is not int or not 0 <= expires <= 2147483647:
            raise MessagingError("login_response_invalid", "Control returned an invalid token expiry")
        refresh = parsed.get("refresh_token")
        if self._shared_session is not None and not self._valid_token(refresh):
            raise MessagingError("login_response_invalid", "Control returned an invalid refresh token")
        return token, expires, refresh

    def _login(self):
        password = _read_secret_text(self.admin_password_file)
        body = {"username": self.username, "password": password}
        return self._auth(LOGIN_PATH, body, str(uuid.uuid4()))

    @contextmanager
    def _session_lock(self):
        path = self._shared_session.with_suffix(".lock")
        self.installation.layout_module.ensure_private_directory(path.parent)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(descriptor)
            if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600):
                raise MessagingError("secret_unusable", "Control session lock is not owner-only")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def _read_shared_session(self):
        layout_module = self.installation.layout_module
        try:
            session = layout_module.read_private_json(self._shared_session, required=False)
        except layout_module.LayoutError as error:
            if error.code != "state_malformed":
                raise
            session = None
        if isinstance(session, dict) and session.get("binding") == self._session_binding:
            return session
        return {}

    def _renew_session(self, session):
        refresh = session.get("refresh_token")
        if self._valid_token(refresh):
            # Rotation consumes the old refresh token. Keep its idempotency key
            # across lost responses and process restarts until a new pair is saved.
            if not session.get("refresh_key"):
                session["refresh_key"] = str(uuid.uuid4())
                self.installation.layout_module.write_private_json(self._shared_session, session)
            try:
                return self._auth(REFRESH_PATH, {"refresh_token": refresh}, session["refresh_key"])
            except ControlError as error:
                if error.status != 401:
                    raise
                session.pop("refresh_token")
                session.pop("refresh_key")
                self.installation.layout_module.write_private_json(self._shared_session, session)
        return self._login()

    def _load_shared_token(self, rejected):
        layout_module = self.installation.layout_module
        with self._session_lock():
            session = self._read_shared_session()
            now = time.time()
            issued = session.get("issued")
            if type(issued) in (int, float) and 0 < issued <= now:
                available = session.get("usable_seconds")
                token = session.get("token")
                if (type(available) in (int, float) and now - issued < available <= 2147483647
                        and self._valid_token(token) and token != rejected):
                    self._token_deadline = time.monotonic() + available - (now - issued)
                    return token
                wait = session.get("retry_seconds")
                if type(wait) is int and now - issued < wait:
                    raise ControlError("RATE_LIMITED", "Control login is temporarily rate limited",
                                       status=429, retryable=True,
                                       retry_after_seconds=math.ceil(wait - (now - issued)))
            state = {"binding": self._session_binding}
            try:
                token, expires, refresh = self._renew_session(session)
            except ControlError as error:
                if error.code == "RATE_LIMITED":
                    error.retry_after_seconds = max(LOGIN_COOLDOWN_SECONDS,
                                                    error.retry_after_seconds or 0)
                    if self._valid_token(session.get("refresh_token")):
                        state.update(refresh_token=session["refresh_token"],
                                     refresh_key=session["refresh_key"])
                    state.update(issued=time.time(), retry_seconds=error.retry_after_seconds)
                    layout_module.write_private_json(self._shared_session, state)
                raise
            available = self._usable_seconds(expires)
            state.update(issued=now, usable_seconds=available, token=token, refresh_token=refresh)
            layout_module.write_private_json(self._shared_session, state)
            self._token_deadline = time.monotonic() + max(0, available - (time.time() - now))
            return token

    @staticmethod
    def _usable_seconds(expires):
        return expires - min(5, expires / 2)

    def login(self):
        if self._shared_session is not None:
            self.token()
            expires = max(0, int(self._token_deadline - time.monotonic()))
        else:
            self._token, expires, _ = self._login()
            self._token_deadline = time.monotonic() + self._usable_seconds(expires)
        return {"outcome": "ok", "username": self.username, "expires_hint_seconds": expires}

    def token(self, *, rejected=None):
        if self._token is not None and self._token != rejected and time.monotonic() < self._token_deadline:
            return self._token
        if self._shared_session is not None:
            self._token = self._load_shared_token(rejected)
        else:
            self.login()
        return self._token

    # -- reads ---------------------------------------------------------------------------
    def health(self):
        return self.request_authenticated("GET", "/api/v1/health")

    def list_accounts(self, *, catalog_family="accounts", scope=None, page_size=20):
        return self._list("accounts", "accounts", catalog_family, scope, page_size)

    def list_installations(self, *, catalog_family="installations", scope=None, page_size=20):
        return self._list("installations", "installations", catalog_family, scope, page_size)

    def list_instances(self, *, catalog_family="instances", scope=None, page_size=20):
        return self._list("instances", "instances", catalog_family, scope, page_size)

    def list_adapter_instances(self, *, catalog_family="adapters", scope=None, page_size=20):
        return self._list("adapter-instances", "adapters", catalog_family, scope, page_size)

    def _list(self, route, key, catalog_family, scope, page_size):
        import urllib.parse

        catalog = {"kind": "RESOURCE_CATALOG",
                   "id": self.installation.catalog_id(catalog_family)}
        query = {"catalog": json.dumps(catalog), "page_size": int(page_size)}
        if scope:
            query["scope"] = json.dumps({"resources": [scope]})
        parsed = self.request_authenticated(
            "GET", "/api/v1/%s?%s" % (route, urllib.parse.urlencode(query))
        )
        if isinstance(parsed, dict) and key in parsed:
            return parsed[key]
        return []

    def get_adapter_bootstrap_delivery(self, account_id, delivery_id):
        return self.request_authenticated(
            "GET", "/api/v1/accounts/%s/bootstrap-deliveries/%s" % (account_id, delivery_id)
        )

    def get_plugin_bootstrap_delivery(self, instance_id, delivery_id):
        return self.request_authenticated(
            "GET", "/api/v1/instances/%s/bootstrap-deliveries/%s" % (instance_id, delivery_id)
        )

    def get_action_policy(self, account_id):
        return self.request_authenticated(
            "GET", "/api/v1/accounts/%s/action-policy" % account_id
        )

    # -- mutations -----------------------------------------------------------------------
    def create_account(self, platform, platform_account_id, *, display_name=None,
                       catalog_family="accounts", idempotency_key=None):
        if platform != "qq":
            raise MessagingError("invalid_platform", "desktop trial only supports platform=qq")
        _require_identifier(platform_account_id, "platform_account_id")
        body = {
            "catalog": {"kind": "RESOURCE_CATALOG",
                        "id": self.installation.catalog_id(catalog_family)},
            "platform": platform,
            "platform_account_id": platform_account_id,
        }
        if display_name:
            body["display_name"] = display_name
        key = idempotency_key or str(uuid.uuid4())
        parsed = self.request_authenticated(
            "POST", "/api/v1/accounts", body=body, idempotency_key=key
        )
        account = (parsed or {}).get("account")
        if not isinstance(account, dict) or not account.get("account_id"):
            raise MessagingError("account_response_invalid", "createAccount returned no account")
        return account

    def bind_adapter(self, account_id, adapter_instance_id, *, expected_version=None,
                     bootstrap_recipient_id=None, idempotency_key=None):
        """``PUT /api/v1/adapter-bindings/{accountId}``.

        ``expected_version`` is the *current* binding version; omitting it requests creation.
        Control's target handler currently rejects a missing ``expected_version`` (see the gap
        report G4), and Runtime rejects a supplied version when no binding exists, so a first
        bind from a clean install cannot succeed today; the exact stable answer is propagated.
        """
        _require_identifier(account_id, "account_id")
        _require_identifier(adapter_instance_id, "adapter_instance_id")
        body = {"binding": {"account_id": account_id,
                            "adapter_instance_id": adapter_instance_id}}
        if expected_version is not None:
            body["expected_version"] = str(int(expected_version))
        if bootstrap_recipient_id:
            _require_identifier(bootstrap_recipient_id, "bootstrap_recipient_id")
            body["bootstrap_recipient_id"] = bootstrap_recipient_id
        key = idempotency_key or str(uuid.uuid4())
        return self.request_authenticated(
            "PUT", "/api/v1/adapter-bindings/%s" % account_id, body=body,
            idempotency_key=key,
        )

    def unbind_adapter(self, account_id, adapter_instance_id, *, expected_version,
                       idempotency_key=None):
        body = {"binding": {"account_id": account_id,
                            "adapter_instance_id": adapter_instance_id},
                "expected_version": str(int(expected_version))}
        return self.request_authenticated(
            "DELETE", "/api/v1/adapter-bindings/%s" % account_id, body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    def reissue_bootstrap(self, account_id, *, recipient_id, expected_credential_version,
                          idempotency_key=None):
        body = {"recipient_id": recipient_id,
                "expected_credential_version": str(int(expected_credential_version))}
        return self.request_authenticated(
            "POST", "/api/v1/accounts/%s/bootstrap/reissue" % account_id, body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    def reissue_plugin_bootstrap(self, instance_id, *, recipient_id,
                                 expected_credential_version, idempotency_key=None):
        body = {"recipient_id": recipient_id,
                "expected_credential_version": str(int(expected_credential_version))}
        return self.request_authenticated(
            "POST", "/api/v1/instances/%s/bootstrap/reissue" % instance_id, body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    def create_installation(self, plugin_type_id, manifest, *, catalog_family="installations",
                            idempotency_key=None):
        _require_identifier(plugin_type_id, "plugin_type_id")
        if not isinstance(manifest, dict):
            raise MessagingError("invalid_manifest", "manifest must be an object")
        body = {
            "catalog": {"kind": "RESOURCE_CATALOG",
                        "id": self.installation.catalog_id(catalog_family)},
            "plugin_type_id": plugin_type_id,
            "manifest": manifest,
        }
        parsed = self.request_authenticated(
            "POST", "/api/v1/installations", body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )
        installation = (parsed or {}).get("installation")
        if not isinstance(installation, dict) or not installation.get("installation_id"):
            raise MessagingError(
                "installation_response_invalid", "createInstallation returned no installation"
            )
        return installation

    def create_instance(self, installation_id, *, host_id=None, externally_managed=False,
                        bootstrap_recipient_id=None, idempotency_key=None):
        _require_identifier(installation_id, "installation_id")
        body = {"installation_id": installation_id}
        if externally_managed:
            body["externally_managed"] = True
        else:
            if not host_id:
                raise MessagingError(
                    "host_id_required", "managed instances require the installation host_id"
                )
            body["host_id"] = host_id
        if bootstrap_recipient_id:
            body["bootstrap_recipient_id"] = bootstrap_recipient_id
        parsed = self.request_authenticated(
            "POST", "/api/v1/installations/%s/instances" % installation_id, body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )
        instance = (parsed or {}).get("instance")
        if not isinstance(instance, dict) or not instance.get("instance_id"):
            raise MessagingError("instance_response_invalid", "createInstance returned no instance")
        return parsed

    def set_plugin_state(self, installation_id, instance_id, desired, *, expected_version=None,
                         idempotency_key=None):
        if desired not in ("DESIRED_RUNNING", "DESIRED_STOPPED"):
            raise MessagingError("invalid_desired_state", desired)
        body = {"installation_id": installation_id, "instance_id": instance_id,
                "desired": desired}
        if expected_version is not None:
            body["expected_version"] = str(int(expected_version))
        return self.request_authenticated(
            "PUT",
            "/api/v1/installations/%s/instances/%s/plugin-state"
            % (installation_id, instance_id),
            body=body, idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    def update_action_policy(self, account_id, policy, *, expected_version, idempotency_key=None):
        body = {"policy": policy, "expected_version": str(int(expected_version))}
        return self.request_authenticated(
            "PUT", "/api/v1/accounts/%s/action-policy" % account_id, body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )


# -- fixed recipient registry -------------------------------------------------------------

def _registry_context(installation, registry_path, directory=None):
    """Resolve (registry_path, delivery_directory, installation|None) without inventing files."""
    if registry_path is not None and (directory is not None or installation is not None):
        installation = installation
        resolved_directory = (Path(directory) if directory is not None
                              else Path(installation.credentials_dir))
        return Path(registry_path), resolved_directory, installation
    installation = installation or Installation()
    return (Path(registry_path or installation.bootstrap_recipients_file),
            Path(installation.credentials_dir), installation)


def load_bootstrap_registry(installation=None, path=None):
    registry_path = (Path(path) if path is not None
                     else Path((installation or Installation()).bootstrap_recipients_file))
    try:
        document = json.loads(registry_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MessagingError(
            "bootstrap_registry_missing", "recipient registry is missing: %s" % registry_path
        ) from None
    except ValueError:
        raise MessagingError("bootstrap_registry_malformed", str(registry_path)) from None
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise MessagingError("bootstrap_registry_invalid", "schema must be 1")
    recipients = document.get("recipients")
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= 127:
        raise MessagingError("bootstrap_registry_invalid", "recipients must be 1..127 entries")
    return document


def register_adapter_recipient(account_id, adapter_instance_id, *, installation=None,
                               registry_path=None, directory=None, write=True):
    """Add/replace the exact account recipient used for one adapter bootstrap delivery.

    Returns the *new* registry document. Control loads the registry at startup, so after writing
    the caller must ``publish-configs`` and perform a controlled Control restart (the plan accepts
    this for the first phase; there is no online recipient API yet - gap report §3).
    """
    _require_identifier(account_id, "account_id")
    _require_identifier(adapter_instance_id, "adapter_instance_id")
    registry_path, directory, installation = _registry_context(
        installation, registry_path, directory)
    _require_owner_directory(directory)
    document = load_bootstrap_registry(installation, registry_path)
    recipient_id = "adapter-" + adapter_instance_id
    entry = {
        "recipient_id": recipient_id,
        "resource_kind": "account",
        "resource_id": account_id,
        "peer_id": adapter_instance_id,
        "directory": str(directory),
        "owner": "%d:%d" % (os.getuid(), os.getgid()),
    }
    recipients = [item for item in document["recipients"]
                  if not (item.get("resource_kind") == "account"
                          and (item.get("resource_id") == account_id
                               or item.get("peer_id") == adapter_instance_id))]
    recipients.append(entry)
    if len(recipients) > 127:
        raise MessagingError("bootstrap_registry_invalid", "registry would exceed 127 recipients")
    document = {"schema": 1, "recipients": recipients}
    if write:
        _write_private_json(registry_path, document)
        _validate_registry_with_stack(installation, registry_path)
    return {"registry": document, "path": str(registry_path), "recipient_id": recipient_id}


def ensure_instance_recipient(*, installation=None, registry_path=None, directory=None):
    """Ensure the kind-level INSTANCE recipient exists (file name derived from instance UUID)."""
    registry_path, directory, installation = _registry_context(
        installation, registry_path, directory)
    _require_owner_directory(directory)
    document = load_bootstrap_registry(installation, registry_path)
    for item in document["recipients"]:
        if item.get("recipient_id") == "instance-bootstrap":
            return {"registry": document, "path": str(registry_path),
                    "recipient_id": "instance-bootstrap", "changed": False}
    document["recipients"].append({
        "recipient_id": "instance-bootstrap",
        "resource_kind": "instance",
        "directory": str(directory),
        "owner": "%d:%d" % (os.getuid(), os.getgid()),
    })
    _write_private_json(registry_path, document)
    _validate_registry_with_stack(installation, registry_path)
    return {"registry": document, "path": str(registry_path),
            "recipient_id": "instance-bootstrap", "changed": True}


def _validate_registry_with_stack(installation, registry_path):
    if installation is None:
        return
    validator = getattr(installation.config_module, "validate_bootstrap_registry", None)
    if validator is None:
        return
    try:
        validator(installation.layout, registry_path)
    except Exception as error:  # noqa: BLE001 - stack error types are not part of this contract
        raise MessagingError("bootstrap_registry_invalid", str(error)) from None


def restart_control(installation=None, *, publish=True, timeout=120.0):
    """Controlled restart hook used after a registry/config change.

    This intentionally shells out to the W2-01 CLI (``scripts/desktop/kiarabot.py``) instead of
    re-implementing process control: the supervisor that owns the processes must be the one that
    stops the stale Control and starts the new configuration. A missing CLI is a stable
    diagnostic, never a reason to kill processes by port/name.
    """
    installation = installation or Installation()
    cli = DESKTOP_DIR / "kiarabot.py"
    if not cli.is_file():
        raise MessagingError(
            "desktop_cli_missing",
            "W2-01 CLI %s is not available; run publish-configs/stop/start manually" % cli,
        )
    commands = []
    if publish:
        commands.append(["publish-configs"])
    commands.extend([["stop"], ["start"]])
    output = []
    for arguments in commands:
        result = subprocess.run(
            [sys.executable, str(cli), *arguments, "--data-dir", str(installation.data_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout,
        )
        output.append({"command": " ".join(arguments), "returncode": result.returncode,
                       "tail": (result.stdout or "")[-500:]})
        if result.returncode != 0:
            raise MessagingError(
                "desktop_restart_failed",
                "kiarabot.py %s failed rc=%d" % (" ".join(arguments), result.returncode),
            )
    return {"outcome": "ok", "restarted": True, "steps": output}


# -- helpers -------------------------------------------------------------------------------

_LOG_MAX = 2000


def _parse_https_url(url):
    import urllib.parse

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise MessagingError("control_url_invalid", "control_url must be https://host:port")
    port = parsed.port or 443
    return parsed.hostname, port


def _require_identifier(value, label, maximum=128):
    if not isinstance(value, str) or not 0 < len(value) <= maximum:
        raise MessagingError("invalid_%s" % label, "must be a non-empty string")
    if any(ord(character) < 0x21 or ord(character) > 0x7E for character in value):
        raise MessagingError("invalid_%s" % label, "must be printable ASCII")
    return value


def _read_secret_text(path):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise MessagingError("secret_missing", "secret file is missing: %s" % path) from None
    import stat as stat_module

    if stat_module.S_ISLNK(info.st_mode) or not stat_module.S_ISREG(info.st_mode):
        raise MessagingError("secret_unusable", "secret is not a regular file: %s" % path)
    if info.st_uid != os.getuid():
        raise MessagingError("secret_unusable", "secret has a foreign owner: %s" % path)
    if info.st_mode & 0o077:
        raise MessagingError("secret_unusable", "secret is group/other accessible: %s" % path)
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise MessagingError("secret_unusable", "secret file is empty: %s" % path)
    return value


def _require_owner_directory(path):
    import stat as stat_module

    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise MessagingError("directory_missing", "delivery directory is missing: %s" % path) from None
    if stat_module.S_ISLNK(info.st_mode) or not stat_module.S_ISDIR(info.st_mode):
        raise MessagingError("directory_unsafe", "not a directory: %s" % path)
    if info.st_uid != os.getuid():
        raise MessagingError("directory_unsafe", "foreign directory owner: %s" % path)
    if stat_module.S_IMODE(info.st_mode) != 0o700:
        raise MessagingError("directory_unsafe", "delivery directory must be 0700: %s" % path)


def _write_private_json(path, document):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".messaging-%s" % secrets.token_hex(8))
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def _delivery_summary(delivery):
    if not isinstance(delivery, dict):
        return None
    return {
        "delivery_id": delivery.get("delivery_id"),
        "state": delivery.get("state"),
        "credential_version": delivery.get("credential_version"),
        "recipient_id": delivery.get("recipient_id"),
        "resource": delivery.get("resource"),
        "observed_at": delivery.get("observed_at"),
    }


def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


# -- CLI -----------------------------------------------------------------------------------

def _command_status(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    _print({"session": client.login(), "installation": installation.describe(),
            "health": client.health()})


def _command_create_account(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    account = client.create_account(
        "qq", args.platform_account_id, display_name=args.display_name,
        catalog_family=args.catalog_family, idempotency_key=args.idempotency_key,
    )
    _print({"outcome": "ok", "account": account,
            "next": "register-recipient --account-id <account_id> --adapter-instance-id <uuid>"})


def _command_bind(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    response = client.bind_adapter(
        args.account_id, args.adapter_instance_id,
        expected_version=args.expected_version,
        bootstrap_recipient_id=args.bootstrap_recipient_id,
        idempotency_key=args.idempotency_key,
    )
    delivery = _delivery_summary((response or {}).get("delivery"))
    _print({"outcome": "ok", "binding": (response or {}).get("binding"),
            "delivery": delivery,
            "credential_file": None if delivery is None else
            str(installation.credentials_dir / (args.adapter_instance_id + ".bootstrap"))})


def _command_delivery(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    response = client.get_adapter_bootstrap_delivery(args.account_id, args.delivery_id)
    delivery = _delivery_summary((response or {}).get("delivery"))
    file_path = installation.credentials_dir / (args.adapter_instance_id + ".bootstrap") \
        if args.adapter_instance_id else None
    _print({"outcome": "ok", "delivery": delivery,
            "credential_file_present": None if file_path is None else file_path.is_file()})


def _command_reissue(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    response = client.reissue_bootstrap(
        args.account_id, recipient_id=args.recipient_id,
        expected_credential_version=args.expected_credential_version,
        idempotency_key=args.idempotency_key,
    )
    _print({"outcome": "ok", "delivery": _delivery_summary((response or {}).get("delivery"))})


def _command_register_recipient(args):
    installation = Installation(args.data_dir)
    ensure_instance_recipient(installation=installation)
    result = register_adapter_recipient(
        args.account_id, args.adapter_instance_id, installation=installation
    )
    output = {
        "outcome": "ok",
        "recipient_id": result["recipient_id"],
        "registry": result["path"],
        "restart_required": True,
        "exact_restart": [
            "%s %s publish-configs --data-dir %s"
            % (sys.executable, DESKTOP_DIR / "kiarabot.py", installation.data_dir),
            "%s %s stop --data-dir %s"
            % (sys.executable, DESKTOP_DIR / "kiarabot.py", installation.data_dir),
            "%s %s start --data-dir %s"
            % (sys.executable, DESKTOP_DIR / "kiarabot.py", installation.data_dir),
        ],
    }
    if args.apply_restart:
        output["restart"] = restart_control(installation)
    _print(output)


def _command_restart_control(args):
    _print(restart_control(Installation(args.data_dir)))


def _command_list(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    client.login()
    family = args.catalog_family or args.kind
    if args.kind == "accounts":
        items = client.list_accounts(catalog_family=family)
    elif args.kind == "installations":
        items = client.list_installations(catalog_family=family)
    elif args.kind == "instances":
        items = client.list_instances(catalog_family=family)
    else:
        items = client.list_adapter_instances(catalog_family=family)
    _print({"outcome": "ok", "kind": args.kind, "items": items})


def _command_policy(args):
    installation = Installation(args.data_dir)
    client = ControlClient(installation)
    client.login()
    if args.policy_action == "get":
        _print({"outcome": "ok", "policy": client.get_action_policy(args.account_id)})
        return
    policy = {
        "account_id": args.account_id,
        "mute_enabled": args.mute_enabled,
        "kick_enabled": args.kick_enabled,
        "allowed_group_ids": list(args.allowed_group_ids or []),
        "mute_daily_budget": args.mute_daily_budget,
        "kick_daily_budget": args.kick_daily_budget,
        "version": args.policy_version,
    }
    _print({"outcome": "ok", "policy": client.update_action_policy(
        args.account_id, policy, expected_version=args.expected_version)})


def _command_doctor(args):
    """Read-only installation diagnostics; never contacts Control without credentials."""
    installation = Installation(args.data_dir)
    report = {"outcome": "ok", "installation": installation.describe(), "checks": []}
    checks = report["checks"]
    try:
        registry = load_bootstrap_registry(installation)
        checks.append({"check": "bootstrap_registry", "outcome": "ok",
                       "recipients": len(registry["recipients"]),
                       "path": str(installation.bootstrap_recipients_file)})
    except MessagingError as error:
        checks.append({"check": "bootstrap_registry", "outcome": "failed",
                       "code": error.code, "detail": error.detail})
    for name, path in (("host_certificate", installation.layout.tls("host.pem")),
                       ("host_key", installation.layout.tls("host.key")),
                       ("runtime_binary", installation.layout.service_binary("runtime")),
                       ("host_binary", installation.layout.service_binary("plugin-host"))):
        checks.append({"check": name, "outcome": "ok" if Path(path).is_file() else "missing",
                       "path": str(path)})
    if any(check["outcome"] == "failed" for check in checks):
        report["outcome"] = "degraded"
    _print(report)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="login to Control and print the installation view")
    status.set_defaults(handler=_command_status)

    create = sub.add_parser("create-account", help="create the platform qq account")
    create.add_argument("--platform-account-id", required=True, help="real QQ numeric id")
    create.add_argument("--display-name")
    create.add_argument("--catalog-family", default="accounts")
    create.add_argument("--idempotency-key")
    create.set_defaults(handler=_command_create_account)

    bind = sub.add_parser("bind-adapter", help="bind one adapter instance to an account")
    bind.add_argument("--account-id", required=True)
    bind.add_argument("--adapter-instance-id", required=True)
    bind.add_argument("--expected-version", type=int)
    bind.add_argument("--bootstrap-recipient-id")
    bind.add_argument("--idempotency-key")
    bind.set_defaults(handler=_command_bind)

    delivery = sub.add_parser("delivery", help="read secret-free delivery metadata")
    delivery.add_argument("--account-id", required=True)
    delivery.add_argument("--delivery-id", required=True)
    delivery.add_argument("--adapter-instance-id")
    delivery.set_defaults(handler=_command_delivery)

    reissue = sub.add_parser("reissue", help="explicit authorized credential reissue")
    reissue.add_argument("--account-id", required=True)
    reissue.add_argument("--recipient-id", required=True)
    reissue.add_argument("--expected-credential-version", type=int, required=True)
    reissue.add_argument("--idempotency-key")
    reissue.set_defaults(handler=_command_reissue)

    register = sub.add_parser(
        "register-recipient",
        help="write the fixed recipient registry entry for one adapter (Control restart needed)",
    )
    register.add_argument("--account-id", required=True)
    register.add_argument("--adapter-instance-id", required=True)
    register.add_argument("--apply-restart", action="store_true",
                          help="publish-configs + stop/start through the W2-01 CLI")
    register.set_defaults(handler=_command_register_recipient)

    restart = sub.add_parser("restart-control", help="publish-configs + stop/start via W2-01 CLI")
    restart.set_defaults(handler=_command_restart_control)

    listing = sub.add_parser("list", help="catalog-backed typed list")
    listing.add_argument("kind", choices=("accounts", "installations", "instances", "adapters"))
    listing.add_argument("--catalog-family")
    listing.set_defaults(handler=_command_list)

    policy = sub.add_parser("action-policy", help="read or update the account action policy")
    policy.add_argument("policy_action", choices=("get", "set"))
    policy.add_argument("--account-id", required=True)
    policy.add_argument("--expected-version", type=int, default=0)
    policy.add_argument("--policy-version", default="1")
    policy.add_argument("--mute-enabled", action="store_true")
    policy.add_argument("--kick-enabled", action="store_true")
    policy.add_argument("--allowed-group-ids", nargs="*")
    policy.add_argument("--mute-daily-budget", type=int, default=10)
    policy.add_argument("--kick-daily-budget", type=int, default=10)
    policy.set_defaults(handler=_command_policy)

    doctor = sub.add_parser("doctor", help="read-only prerequisite diagnostics")
    doctor.set_defaults(handler=_command_doctor)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "doctor" and not hasattr(args, "handler"):
        parser.error("unknown command")
    try:
        args.handler(args)
    except MessagingError as error:
        _print(error.as_dict())
        return 1
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        _print({"outcome": "failed", "code": "INTERNAL",
                "detail": error.__class__.__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
