#!/usr/bin/env python3
"""Owned PostgreSQL 16.4 private cluster for the desktop installation.

The installation owns exactly one cluster below ``<data>/postgres/cluster``. It is
initialized with SCRAM authentication for local and host (TCP) connections, TLS is
enabled with a dedicated server certificate and every service connects with
``sslmode=verify-full`` plus channel binding. There is no trust/plaintext path and
no connection to any external database.

Per service (identity/runtime/scheduler/model) the install creates one logical
database owned by a ``*_migration`` role and one ``*_runtime`` role that only
receives CONNECT plus table DML through the official empty-database initializer;
the runtime role never has DDL/superuser/cross-database rights.

Resume rules (plan section 5.2): existing roles/databases are never dropped. Roles
are re-asserted to match the recorded password files, a database that already
carries the ``kiarabot.schema_versions`` marker for the expected service is
reported as initialized, and a half-initialized database is a hard conflict that
must be inspected instead of silently reset.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import layout as layout_module

EXPECTED_VERSION = "postgres (PostgreSQL) 16.4"
ROLE_CONSTRAINTS = (
    "LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
)
ADMIN_ROLE = "kiarabot_admin"

#: Longest path PostgreSQL accepts for a Unix socket directory (macOS limit is 103
#: including the trailing NUL and a per-socket suffix).
MAX_SOCKET_DIRECTORY = 100


class PostgresError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _run(command, env=None, timeout=120, cwd=None):
    try:
        return subprocess.run(
            [str(part) for part in command],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd) if cwd is not None else None,
        )
    except OSError as error:
        raise PostgresError("postgres_unavailable", "cannot execute %s: %s" % (command[0], error)) from None
    except subprocess.TimeoutExpired:
        raise PostgresError("postgres_timeout", "postgres command timed out: %s" % command[0]) from None


class Postgres:
    """One owned private PostgreSQL cluster."""

    def __init__(self, layout):
        self.layout = layout
        self.pg_bin = Path(layout.pg_bin)
        self.cluster = Path(layout.cluster_dir)
        self.socket_directory = Path(layout.pg_socket_dir)
        self.log_file = Path(layout.logs_dir / "postgres.log")
        self.port = None

    # -- configuration -------------------------------------------------------
    def set_port(self, port):
        self.port = int(port)

    def require_port(self):
        if self.port is None:
            endpoints = self.layout.load_endpoints()
            if endpoints is None:
                raise PostgresError("endpoints_missing", "endpoints.json is missing; run install")
            self.port = int(endpoints["ports"]["postgres"])
        return self.port

    # -- lifecycle -----------------------------------------------------------
    def binary(self, name):
        return self.pg_bin / name

    def version_ok(self):
        reply = _run([self.binary("postgres"), "--version"], timeout=20)
        return reply.returncode == 0 and reply.stdout.strip() == EXPECTED_VERSION

    def initialized(self):
        return (self.cluster / "PG_VERSION").is_file()

    def status_code(self):
        if not self.initialized():
            return 3
        reply = _run([self.binary("pg_ctl"), "-D", str(self.cluster), "status"], timeout=20)
        return reply.returncode

    def running(self):
        return self.status_code() == 0

    def init_cluster(self):
        """Initialize the owned cluster with SCRAM auth and a TLS server cert."""
        self.require_port()
        if self.initialized():
            return {"created": False, "cluster": str(self.cluster)}
        if len(str(self.socket_directory)) > MAX_SOCKET_DIRECTORY:
            raise PostgresError(
                "socket_path_too_long",
                "data directory path is too long for a PostgreSQL Unix socket (%d > %d)"
                % (len(str(self.socket_directory)), MAX_SOCKET_DIRECTORY),
            )
        if not self.version_ok():
            raise PostgresError("postgres_version", "PostgreSQL 16.4 is required")
        layout_module.ensure_private_directory(self.cluster)
        entry = "%s\n" % self.layout.pg_admin_password.read_text(encoding="utf-8").strip()
        # initdb refuses --auth-local/--auth-host together with -A; both explicit
        # methods are required by the install contract.
        reply = _run(
            [
                self.binary("initdb"),
                "-D", str(self.cluster),
                "--auth-local=scram-sha-256",
                "--auth-host=scram-sha-256",
                "-U", ADMIN_ROLE,
                "--pwfile", str(self.layout.pg_admin_password),
                "--no-locale",
                "--encoding=UTF8",
            ],
            env=self._clean_environment(),
            timeout=180,
        )
        del entry
        if reply.returncode != 0:
            raise PostgresError(
                "pg_initdb_failed", "initdb failed (exit %s); see the install log" % reply.returncode
            )
        # TLS material must be owned by the current user with 0600; verified before start.
        for name in ("pg-server.pem", "pg-server.key"):
            path = self.layout.tls_dir / name
            if not path.is_file():
                raise PostgresError("pg_tls_missing", "PostgreSQL server certificate is missing")
            os.chmod(str(path), 0o600)
        (self.cluster / "pg_hba.conf").write_text(
            "local all all scram-sha-256\n"
            "hostssl all all 127.0.0.1/32 scram-sha-256\n"
            "hostnossl all all 127.0.0.1/32 reject\n"
            "hostssl all all ::1/128 scram-sha-256\n"
            "hostnossl all all ::1/128 reject\n",
            encoding="utf-8",
        )
        os.chmod(str(self.cluster / "pg_hba.conf"), 0o600)
        with (self.cluster / "postgresql.conf").open("a", encoding="utf-8") as stream:
            stream.write(
                "\n# kiara desktop instance overrides\n"
                "listen_addresses = '127.0.0.1'\n"
                "port = %d\n"
                "ssl = on\n"
                "ssl_cert_file = '%s'\n"
                "ssl_key_file = '%s'\n"
                "password_encryption = 'scram-sha-256'\n"
                "unix_socket_directories = '%s'\n"
                "max_connections = 100\n"
                "lc_messages = 'C'\n"
                % (
                    self.require_port(),
                    self.layout.pg_server_cert,
                    self.layout.pg_server_key,
                    self.socket_directory,
                )
            )
        return {"created": True, "cluster": str(self.cluster)}

    def start(self, timeout=30):
        if not self.initialized():
            raise PostgresError("pg_cluster_missing", "the private cluster is not initialized")
        if self.running():
            return {"started": False, "pid": self._postmaster_pid()}
        layout_module.ensure_private_directory(self.socket_directory)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        reply = _run(
            [
                self.binary("pg_ctl"), "-D", str(self.cluster), "-l", str(self.log_file),
                "-w", "-t", str(timeout), "start",
            ],
            env=self._clean_environment(),
            timeout=timeout + 30,
        )
        if reply.returncode != 0 or not self.running():
            raise PostgresError(
                "pg_start_failed",
                "PostgreSQL failed to start; see %s" % self.log_file,
            )
        return {"started": True, "pid": self._postmaster_pid()}

    def stop(self, timeout=30):
        if not self.initialized() or not self.running():
            return {"stopped": False}
        reply = _run(
            [
                self.binary("pg_ctl"), "-D", str(self.cluster), "-m", "fast",
                "-w", "-t", str(timeout), "stop",
            ],
            env=self._clean_environment(),
            timeout=timeout + 30,
        )
        if reply.returncode != 0 and self.running():
            raise PostgresError("pg_stop_failed", "PostgreSQL did not stop cleanly")
        return {"stopped": True}

    def _postmaster_pid(self):
        try:
            content = (self.cluster / "postmaster.pid").read_text(encoding="utf-8").splitlines()
            return int(content[0])
        except (OSError, ValueError, IndexError):
            return None

    # -- SQL helpers ---------------------------------------------------------
    def _clean_environment(self):
        return {key: value for key, value in os.environ.items() if not key.startswith("PG")}

    def _environment(self, database="postgres"):
        environment = self._clean_environment()
        environment.update(
            {
                "PGHOST": "localhost",
                "PGPORT": str(self.require_port()),
                "PGUSER": ADMIN_ROLE,
                "PGDATABASE": database,
                "PGPASSWORD": self.layout.pg_admin_password.read_text(encoding="utf-8").strip(),
                "PGSSLMODE": "verify-full",
                "PGSSLROOTCERT": str(self.layout.pg_server_cert),
                "PGCHANNELBINDING": "require",
                "PGCONNECT_TIMEOUT": "5",
            }
        )
        return environment

    def psql(self, statement, database="postgres", timeout=30):
        try:
            reply = subprocess.run(
                [str(self.binary("psql")), "-X", "-qAt", "-v", "ON_ERROR_STOP=1"],
                input=statement,
                env=self._environment(database),
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(self.layout.data_dir),
            )
        except OSError as error:
            raise PostgresError("psql_unavailable", "cannot execute psql: %s" % error) from None
        except subprocess.TimeoutExpired:
            raise PostgresError("postgres_timeout", "psql timed out") from None
        if reply.returncode != 0:
            raise PostgresError(
                "sql_failed", "PostgreSQL statement failed; diagnostics are not echoed"
            )
        return reply.stdout.strip()

    def ensure_roles_and_database(self, service):
        """Idempotently create roles/database and re-assert the recorded passwords."""
        name = "kiarabot_%s" % service
        migration_role = "%s_migration" % name
        runtime_role = "%s_runtime" % name
        migration_password = self.layout.secret("pg/%s_migration" % service).read_text(
            encoding="utf-8"
        ).strip()
        runtime_password = self.layout.secret("pg/%s_runtime" % service).read_text(
            encoding="utf-8"
        ).strip()
        for role, password in ((migration_role, migration_password), (runtime_role, runtime_password)):
            exists = self.psql("SELECT 1 FROM pg_roles WHERE rolname = '%s';" % role)
            if exists == "1":
                self.psql("ALTER ROLE %s WITH %s PASSWORD '%s';" % (role, ROLE_CONSTRAINTS, password))
            else:
                self.psql("CREATE ROLE %s %s PASSWORD '%s';" % (role, ROLE_CONSTRAINTS, password))
        database_exists = self.psql(
            "SELECT 1 FROM pg_database WHERE datname = '%s';" % name
        )
        created = False
        if database_exists != "1":
            self.psql(
                "CREATE DATABASE %s OWNER %s;" % (name, migration_role)
            )
            created = True
        self.psql(
            "REVOKE ALL ON DATABASE %s FROM PUBLIC;" % name
            + "\nGRANT CONNECT ON DATABASE %s TO %s;" % (name, runtime_role)
        )
        return {"database": name, "created": created, "migration_role": migration_role,
                "runtime_role": runtime_role}

    def database_state(self, service):
        """Return ``absent``, ``uninitialized``, ``initialized`` or ``partial``."""
        name = "kiarabot_%s" % service
        exists = self.psql("SELECT 1 FROM pg_database WHERE datname = '%s';" % name)
        if exists != "1":
            return "absent"
        schema = self.psql(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'kiarabot';",
            database=name,
        )
        if schema == "0":
            return "uninitialized"
        marker = self.psql(
            "SELECT service FROM kiarabot.schema_versions;",
            database=name,
        )
        if marker == service:
            return "initialized"
        return "partial"

    def initialize_database(self, service):
        """Run the official empty-database initializer for one service."""
        name = "kiarabot_%s" % service
        migration_password_file = self.layout.secret("pg/%s_migration" % service)
        reply = subprocess.run(
            [
                str(self.layout.initializer),
                "--initialize-empty",
                service,
                "localhost",
                str(self.require_port()),
                name,
                "%s_migration" % name,
                "%s_runtime" % name,
                str(self.layout.pg_server_cert),
                str(migration_password_file),
            ],
            env=self._clean_environment(),
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(self.layout.data_dir),
        )
        if reply.returncode != 0:
            unknown = "INITIALIZATION_UNKNOWN" in (reply.stderr or "")
            raise PostgresError(
                "db_initialization_unknown" if unknown else "db_initialization_failed",
                "empty-database initialization for %s failed (exit %s); diagnostics are not echoed"
                % (service, reply.returncode),
            )
        return {"service": service, "initialized": True}

    # -- inspection ----------------------------------------------------------
    def check(self):
        problems = []
        if not self.version_ok():
            problems.append({"check": "postgres.version", "detail": "PostgreSQL 16.4 is required"})
        if not self.initialized():
            problems.append({"check": "postgres.cluster", "detail": "cluster is not initialized"})
        return problems

    def summary(self):
        pid = self._postmaster_pid()
        return {
            "cluster": str(self.cluster),
            "initialized": self.initialized(),
            "running": self.running(),
            "pid": pid if self.running() else None,
            "port": self.port,
            "log": str(self.log_file),
        }


def postgres_binaries(pg_bin):
    """Names the install/doctor preflight expects below the PostgreSQL bin directory."""
    return [Path(pg_bin) / name for name in ("initdb", "pg_ctl", "psql", "postgres")]


def postgres_version_text(postgres_binary):
    """``postgres --version`` output, or an empty string when unusable."""
    reply = _run([Path(postgres_binary), "--version"], timeout=20)
    return reply.stdout.strip() if reply.returncode == 0 else ""


pg_binary_version = postgres_version_text


def ensure_removed_cluster_absent(layout):
    """Diagnostic helper: report a leftover cluster instead of deleting it silently."""
    cluster = Path(layout.cluster_dir)
    if not cluster.exists():
        return False
    return True


def remove_cluster(layout):
    """Destructive helper used only by explicit operator recovery (not by install)."""
    cluster = Path(layout.cluster_dir)
    if not cluster.exists():
        return False
    if not layout.data_dir.is_dir():
        return False
    shutil.rmtree(str(cluster))
    return True
