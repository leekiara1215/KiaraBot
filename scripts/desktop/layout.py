#!/usr/bin/env python3
"""Owned desktop install layout: repository resources, data directories, ports.

Design rules (docs/plans/cross-platform-launcher.md sections 4.3 and 5):

* every generated artifact lives below one explicit data directory
  (``<repo>/data/desktop`` by default, ``--data-dir`` overrides it);
* generated directories are ``0700`` and generated files are ``0600``, owned by
  the current user, never symlinks;
* the data directory is *owned*: an existing non-empty directory without our
  ownership marker is refused instead of being adopted or cleaned;
* ports are fixed defaults, allocated at install time from the real bind
  availability and persisted in ``config/endpoints.json`` so ``start``/``status``
  reuse the same values;
* release resources come from the already built target stack (``build/full-locked``,
  ``build/pg-16.4-install``, ``build/openssl-3.5.0-install`` and ``panel/dist``);
  missing resources are reported, never downloaded here.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import time

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_BIN_DIR = REPO_ROOT / "build/full-locked/bin"
DEFAULT_PG_BIN_DIR = REPO_ROOT / "build/pg-16.4-install/bin"
DEFAULT_OPENSSL = REPO_ROOT / "build/openssl-3.5.0-install/bin/openssl"
DEFAULT_INITIALIZER = (
    REPO_ROOT / "build/full-locked/infrastructure/postgres/kiarabot-pg-initialize"
)
DEFAULT_PANEL_DIST = REPO_ROOT / "panel/dist"
DEFAULT_STATE_FILE_NAME = "install-state.json"
OWNER_MARKER_NAME = "desktop-owner.json"

#: Default loopback ports for the six-process target stack (five startable
#: services plus the private PostgreSQL cluster and the local gateway).
DEFAULT_PORTS = {
    "postgres": 55432,
    "identity_grpc": 56001,
    "identity_probe": 56002,
    "runtime_grpc": 56011,
    "runtime_probe": 56012,
    "runtime_bridge": 56013,
    "scheduler_grpc": 56021,
    "scheduler_probe": 56022,
    "model_grpc": 56031,
    "model_probe": 56032,
    "control_probe": 56041,
    "control_https": 18443,
    "gateway": 8443,
}

#: Order in which a preferred port is replaced when it is already bound.
PORT_FALLBACK_WINDOW = 32

SERVICES = ("identity", "runtime", "scheduler", "model", "control")

LOOPBACK = "127.0.0.1"


class LayoutError(Exception):
    """A stable layout/resource problem with an operator-facing code."""

    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def now_ms():
    return int(time.time() * 1000)


def default_data_dir():
    if (REPO_ROOT / "release.json").is_file():
        return Path.home() / "Library/Application Support/KiaraBot Beta"
    return REPO_ROOT / "data" / "desktop"


def _is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_data_directory(raw):
    """Canonicalize legitimately symlinked ancestors (e.g. /tmp) but refuse a
    symlinked final data directory or an existing owner file below it."""
    original = Path(os.path.abspath(str(raw)))
    if original.is_symlink():
        raise LayoutError(
            "path_symlink", "refusing symlinked data directory: %s" % original
        )
    return Path(os.path.realpath(str(original)))


def _require_regular(path, label):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise LayoutError("resource_missing", "%s is missing: %s" % (label, path)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise LayoutError("resource_unusable", "%s is not a regular file: %s" % (label, path))


def write_private_file(path, content, mode=0o600):
    """Atomically write ``content`` to ``path`` with an owner-only mode.

    The temporary file is created in the target directory with the final mode so
    a crash never leaves a world-readable secret behind; the rename is atomic.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".write-%s" % secrets.token_hex(12))
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
    if mode != 0o600:
        os.chmod(str(path), mode)


def write_private_bytes(path, content, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".write-%s" % secrets.token_hex(12))
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def write_private_json(path, value):
    write_private_file(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def read_private_file(path, required=True):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if required:
            raise LayoutError("secret_missing", "required owner file is missing: %s" % path) from None
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise LayoutError("secret_unusable", "owner file is not a regular file: %s" % path)
    if info.st_uid != os.getuid():
        raise LayoutError("secret_unusable", "owner file has a foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise LayoutError("secret_unusable", "owner file is group/other accessible: %s" % path)
    return path.read_text(encoding="utf-8")


def read_private_json(path, required=True):
    raw = read_private_file(path, required=required)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise LayoutError("state_malformed", "owner JSON file is malformed: %s" % path) from None


def ensure_private_directory(path, mode=0o700):
    """Create/verify an owner-only directory, rejecting symlinks."""
    path = Path(path)
    try:
        path.mkdir(parents=True, mode=mode, exist_ok=True)
    except OSError as error:
        raise LayoutError("directory_create_failed", "%s: %s" % (path, error.strerror)) from None
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise LayoutError("directory_unsafe", "not a directory: %s" % path)
    if info.st_uid != os.getuid():
        raise LayoutError("directory_unsafe", "foreign directory owner: %s" % path)
    current = stat.S_IMODE(info.st_mode)
    if current != mode:
        try:
            os.chmod(str(path), mode)
        except OSError as error:
            raise LayoutError(
                "directory_permissions", "%s cannot be restricted: %s" % (path, error.strerror)
            ) from None
    return path


def port_is_free(port, host=LOOPBACK):
    """True when *this process* can bind ``port`` on the loopback interface."""
    if not isinstance(port, int) or not 0 < port < 65536:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as error:
            if error.errno in (errno.EADDRINUSE, errno.EACCES):
                return False
            raise
    return True


def tcp_connect(port, host=LOOPBACK, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def allocate_ports(preferred=None, reserved=None):
    """Resolve the fixed default port map against real bind availability.

    Every port is replaced by the next free port inside a bounded window when the
    preferred one is already bound. Values recorded in ``reserved`` are kept as
    is (they belong to an existing installation and must not drift).
    """
    preferred = dict(DEFAULT_PORTS if preferred is None else preferred)
    reserved = dict(reserved or {})
    result = {}
    used = set()
    for name, port in preferred.items():
        if name in reserved:
            result[name] = int(reserved[name])
            used.add(int(reserved[name]))
            continue
        candidate = int(port)
        limit = candidate + PORT_FALLBACK_WINDOW
        while candidate < limit and (candidate in used or not port_is_free(candidate)):
            candidate += 1
        if candidate >= limit:
            raise LayoutError(
                "port_unavailable",
                "no free loopback port for %s in [%d,%d)" % (name, port, limit),
            )
        result[name] = candidate
        used.add(candidate)
    extra = sorted(set(reserved) - set(preferred))
    if extra:
        raise LayoutError("port_map_invalid", "unknown reserved port names: %s" % extra)
    return result


def check_port_map(ports):
    required = set(DEFAULT_PORTS)
    missing = sorted(required - set(ports))
    extra = sorted(set(ports) - required)
    if missing or extra:
        raise LayoutError(
            "port_map_invalid", "endpoints.json port map mismatch missing=%s extra=%s" % (missing, extra)
        )
    for name, value in ports.items():
        if not isinstance(value, int) or not 0 < value < 65536:
            raise LayoutError("port_map_invalid", "invalid port for %s: %r" % (name, value))
    if len(set(ports.values())) != len(ports):
        raise LayoutError("port_map_invalid", "duplicate port values in endpoints.json")
    return dict(ports)


def find_launcher(repo_root=None):
    """Locate the built Rust launcher used only for install-state compatibility checks."""
    root = Path(repo_root or REPO_ROOT)
    candidates = [
        root / "build/lt-lead/debug/kiarabot-launcher",
        root / "build/lt-backend/debug/kiarabot-launcher",
        root / "build/lt-core/debug/kiarabot-launcher",
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return candidate
    if root.is_dir():
        for candidate in sorted(root.glob("build/*/debug/kiarabot-launcher")):
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return candidate
    return None


class Layout:
    """Resolved resource and data paths for one desktop installation."""

    def __init__(
        self,
        data_dir=None,
        repo_root=None,
        bin_dir=None,
        pg_bin=None,
        openssl=None,
        initializer=None,
        panel_dist=None,
    ):
        self.repo_root = Path(repo_root or REPO_ROOT).resolve()
        self.release = self._load_release()
        self.python = self.repo_root / "python/bin/python3"
        raw_data = Path(data_dir) if data_dir is not None else default_data_dir()
        self.data_dir = resolve_data_directory(raw_data)
        self.bin_dir = Path(bin_dir or (self.repo_root / DEFAULT_BIN_DIR.relative_to(REPO_ROOT)))
        self.pg_bin = Path(pg_bin or (self.repo_root / DEFAULT_PG_BIN_DIR.relative_to(REPO_ROOT)))
        self.openssl = Path(openssl or (self.repo_root / DEFAULT_OPENSSL.relative_to(REPO_ROOT)))
        if openssl is None and not self.openssl.is_file() and self.release is None:
            self.openssl = Path("/usr/bin/openssl")
        self.initializer = Path(
            initializer or (self.repo_root / DEFAULT_INITIALIZER.relative_to(REPO_ROOT))
        )
        self.panel_dist = Path(
            panel_dist or (self.repo_root / DEFAULT_PANEL_DIST.relative_to(REPO_ROOT))
        )
        self.launcher = find_launcher(self.repo_root)

        self.config_dir = self.data_dir / "config"
        self.secrets_dir = self.data_dir / "secrets"
        self.tls_dir = self.secrets_dir / "tls"
        self.postgres_dir = self.data_dir / "postgres"
        self.cluster_dir = self.postgres_dir / "cluster"
        self.pg_socket_dir = self.postgres_dir / "run"
        self.logs_dir = self.data_dir / "logs"
        self.run_dir = self.data_dir / "run"

        self.state_file = self.data_dir / DEFAULT_STATE_FILE_NAME
        self.owner_marker = self.data_dir / OWNER_MARKER_NAME
        self.endpoints_file = self.config_dir / "endpoints.json"
        self.installation_file = self.config_dir / "installation.json"
        self.enrollment_file = self.config_dir / "enrollment.json"
        self.pg_server_cert = self.tls_dir / "pg-server.pem"
        self.pg_server_key = self.tls_dir / "pg-server.key"
        self.pg_admin_password = self.secrets_dir / "pg-admin-password"
        self.admin_password = self.secrets_dir / "admin-password"
        self.process_file = self.run_dir / "processes.json"
        self.gateway_pid_file = self.run_dir / "gateway.json"

    def _load_release(self):
        path = self.repo_root / "release.json"
        if not path.exists():
            return None
        _require_regular(path, "release metadata")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            raise LayoutError("release_invalid", "release metadata cannot be read") from None
        if (not isinstance(document, dict) or document.get("schema_version") != 1
                or document.get("product_id") != "dev.kiarabot.beta"
                or not isinstance(document.get("version"), str)):
            raise LayoutError("release_invalid", "unsupported release identity or schema")
        return document

    # -- discovery -----------------------------------------------------------
    def service_binary(self, service):
        return self.bin_dir / ("kiarabot-%s" % service)

    def bootstrap_binary(self):
        return self.bin_dir / "kiarabot-identity-bootstrap"

    def config_file(self, service):
        return self.config_dir / ("%s.json" % service)

    def log_file(self, name):
        return self.logs_dir / ("%s.log" % name)

    def secret(self, name):
        return self.secrets_dir / name

    def tls(self, name):
        return self.tls_dir / name

    def pg_binary(self, name):
        return self.pg_bin / name

    # -- resource checks -----------------------------------------------------
    def resource_problems(self):
        problems = []
        for service in SERVICES:
            binary = self.service_binary(service)
            if not binary.is_file():
                problems.append({"resource": "binary.%s" % service, "path": str(binary),
                                 "detail": "missing"})
            elif not os.access(str(binary), os.X_OK):
                problems.append({"resource": "binary.%s" % service, "path": str(binary),
                                 "detail": "not executable"})
        bootstrap = self.bootstrap_binary()
        if not bootstrap.is_file():
            problems.append({"resource": "binary.identity-bootstrap", "path": str(bootstrap),
                             "detail": "missing"})
        for name in ("initdb", "pg_ctl", "psql", "postgres"):
            binary = self.pg_binary(name)
            if not binary.is_file():
                problems.append({"resource": "pg.%s" % name, "path": str(binary),
                                 "detail": "missing"})
        if not self.initializer.is_file():
            problems.append({"resource": "pg.initializer", "path": str(self.initializer),
                             "detail": "missing"})
        if not Path(self.openssl).is_file():
            problems.append({"resource": "openssl", "path": str(self.openssl),
                             "detail": "missing"})
        index = self.panel_dist / "index.html"
        if not index.is_file():
            problems.append({"resource": "panel.dist", "path": str(index), "detail": "missing"})
        return problems

    def require_resources(self):
        problems = self.resource_problems()
        if problems:
            raise LayoutError(
                "resources_missing",
                "desktop release resources are incomplete: %s"
                % json.dumps(problems, sort_keys=True),
            )

    # -- ownership -----------------------------------------------------------
    def load_owner(self):
        return read_private_json(self.owner_marker, required=False)

    def _note(self):
        note = {
            "format": 1,
            "kind": "kiarabot-desktop-install",
            "repository": str(self.repo_root),
            "created_at_ms": now_ms(),
            "owner": secrets.token_hex(32),
        }
        if self.release is not None:
            note["product_id"] = self.release["product_id"]
        return note

    def ensure(self):
        """Create the owned data tree, refusing foreign non-empty directories."""
        existed = self.data_dir.exists()
        ensure_private_directory(self.data_dir)
        entries = [entry.name for entry in self.data_dir.iterdir()]
        marker = self.load_owner()
        has_state = self.state_file.exists()
        if marker is None and entries:
            if has_state:
                marker = self._note()
                write_private_json(self.owner_marker, marker)
            else:
                raise LayoutError(
                    "data_dir_unowned",
                    "data directory %s is not empty and has no ownership marker; "
                    "refusing to adopt it" % self.data_dir,
                )
        if marker is not None:
            self._verify_marker(marker)
        else:
            write_private_json(self.owner_marker, self._note())
        for directory in (
            self.config_dir,
            self.secrets_dir,
            self.tls_dir,
            self.postgres_dir,
            self.pg_socket_dir,
            self.logs_dir,
            self.run_dir,
        ):
            ensure_private_directory(directory)
        return self

    def _verify_marker(self, marker):
        if not isinstance(marker, dict) or marker.get("format") != 1:
            raise LayoutError("data_dir_unowned", "ownership marker format is invalid")
        same_product = (self.release is not None
                        and marker.get("product_id") == self.release["product_id"])
        if not same_product and marker.get("repository") != str(self.repo_root):
            raise LayoutError(
                "data_dir_unowned",
                "data directory belongs to another repository: %s" % marker.get("repository"),
            )
        owner = marker.get("owner")
        if not isinstance(owner, str) or not re.fullmatch(r"[a-f0-9]{64}", owner):
            raise LayoutError("data_dir_unowned", "ownership marker is invalid")

    # -- persisted documents -------------------------------------------------
    def load_endpoints(self):
        document = read_private_json(self.endpoints_file, required=False)
        if document is None:
            return None
        ports = check_port_map(document.get("ports", {}))
        return {"schema_version": document.get("schema_version", 1), "ports": ports,
                "gateway_url": document.get("gateway_url"),
                "control_url": document.get("control_url")}

    def endpoint(self, name):
        endpoints = self.load_endpoints()
        if endpoints is None:
            raise LayoutError("endpoints_missing", "config/endpoints.json is missing; run install")
        return endpoints["ports"][name]

    @staticmethod
    def loopback(name_port):
        return "%s:%d" % (LOOPBACK, name_port)

    @staticmethod
    def host_port(name_port):
        return "localhost:%d" % name_port
