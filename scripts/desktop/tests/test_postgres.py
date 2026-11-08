"""PostgreSQL parameter/state-machine unit tests (no cluster is created)."""

from pathlib import Path
import types

import pytest

import layout as layout_module
import postgres


class FakeCluster:
    """Records SQL instead of executing it; models the idempotent resume rules."""

    def __init__(self, roles=(), databases=(), states=None):
        self.roles = set(roles)
        self.databases = set(databases)
        self.states = dict(states or {})
        self.statements = []
        self.initialized = []
        self.port = 55432
        self.layout = types.SimpleNamespace(
            pg_admin_password=types.SimpleNamespace(read_text=lambda encoding: "admin-secret\n"),
            secret=lambda name: types.SimpleNamespace(
                read_text=lambda encoding, name=name: "role-secret-%s\n" % name
            ),
            data_dir=Path("/tmp/fake"),
        )
        self._environment = lambda database="postgres": {}
        self.psql = self._psql
        self._database_state = lambda service: self.states.get(service, "uninitialized")

    def _psql(self, statement, database="postgres", timeout=30):
        self.statements.append((statement, database))
        for role in self.roles:
            if "pg_roles WHERE rolname = '%s'" % role in statement:
                return "1"
        for name in self.databases:
            if "pg_database WHERE datname = '%s'" % name in statement:
                return "1"
        return ""

    def initialize_database(self, service):
        self.initialized.append(service)
        self.states[service] = "initialized"
        return {"service": service, "initialized": True}


def make_cluster(fake):
    cluster = postgres.Postgres.__new__(postgres.Postgres)
    cluster.layout = fake.layout
    cluster.pg_bin = Path("/nonexistent")
    cluster.cluster = Path("/tmp/fake/cluster")
    cluster.socket_directory = Path("/tmp/fake/run")
    cluster.log_file = Path("/tmp/fake/postgres.log")
    cluster.port = 55432
    cluster.psql = fake.psql
    cluster.initialize_database = fake.initialize_database
    cluster.database_state = fake._database_state
    return cluster


def test_role_constraints_match_install_contract():
    for flag in ("LOGIN", "NOINHERIT", "NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE",
                 "NOREPLICATION", "NOBYPASSRLS"):
        assert flag in postgres.ROLE_CONSTRAINTS


def test_expected_postgres_version_is_pinned():
    assert postgres.EXPECTED_VERSION == "postgres (PostgreSQL) 16.4"
    assert postgres.MAX_SOCKET_DIRECTORY == 100


def test_binary_list_names():
    binaries = postgres.postgres_binaries("/opt/pg/bin")
    assert {path.name for path in binaries} == {"initdb", "pg_ctl", "psql", "postgres"}


def test_ensure_roles_creates_then_alters_with_constraints():
    fake = FakeCluster()
    cluster = make_cluster(fake)
    result = cluster.ensure_roles_and_database("runtime")
    assert result == {"database": "kiarabot_runtime", "created": True,
                      "migration_role": "kiarabot_runtime_migration",
                      "runtime_role": "kiarabot_runtime_runtime"}
    statements = "\n".join(statement for statement, _database in fake.statements)
    assert "CREATE ROLE kiarabot_runtime_migration LOGIN NOINHERIT NOSUPERUSER" in statements
    assert "CREATE DATABASE kiarabot_runtime OWNER kiarabot_runtime_migration" in statements
    assert "REVOKE ALL ON DATABASE kiarabot_runtime FROM PUBLIC" in statements
    assert "GRANT CONNECT ON DATABASE kiarabot_runtime TO kiarabot_runtime_runtime" in statements


def test_ensure_roles_is_idempotent_on_resume():
    fake = FakeCluster(
        roles={"kiarabot_runtime_migration", "kiarabot_runtime_runtime"},
        databases={"kiarabot_runtime"},
    )
    cluster = make_cluster(fake)
    result = cluster.ensure_roles_and_database("runtime")
    assert result["created"] is False
    statements = "\n".join(statement for statement, _database in fake.statements)
    # Existing roles are re-asserted to the recorded passwords, never dropped.
    assert statements.count("ALTER ROLE kiarabot_runtime_migration") == 1
    assert statements.count("ALTER ROLE kiarabot_runtime_runtime") == 1
    assert "DROP" not in statements


def test_database_state_classification_uses_schema_marker(monkeypatch):
    cluster = postgres.Postgres.__new__(postgres.Postgres)
    responses = iter(["1", "5", "runtime"])

    def fake_psql(statement, database="postgres", timeout=30):
        return next(responses)

    cluster.psql = fake_psql
    assert cluster.database_state("runtime") == "initialized"

    cluster = postgres.Postgres.__new__(postgres.Postgres)
    responses = iter(["", None])

    def fake_psql_missing(statement, database="postgres", timeout=30):
        return next(responses)

    cluster.psql = fake_psql_missing
    assert cluster.database_state("model") == "absent"

    cluster = postgres.Postgres.__new__(postgres.Postgres)
    responses = iter(["1", "0"])

    def fake_psql_empty(statement, database="postgres", timeout=30):
        return next(responses)

    cluster.psql = fake_psql_empty
    assert cluster.database_state("scheduler") == "uninitialized"

    cluster = postgres.Postgres.__new__(postgres.Postgres)
    responses = iter(["1", "5", "identity"])

    def fake_psql_partial(statement, database="postgres", timeout=30):
        return next(responses)

    cluster.psql = fake_psql_partial
    assert cluster.database_state("runtime") == "partial"


def test_psql_environment_is_verify_full_with_channel_binding(tmp_path):
    layout = layout_module.Layout(data_dir=tmp_path / "desktop")
    layout.ensure()
    layout_module.write_private_file(layout.pg_admin_password, "secret\n")
    cluster = postgres.Postgres(layout)
    cluster.set_port(55432)
    environment = cluster._environment()
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGCHANNELBINDING"] == "require"
    assert environment["PGSSLROOTCERT"] == str(layout.pg_server_cert)
    assert environment["PGUSER"] == "kiarabot_admin"
    assert environment["PGPORT"] == "55432"
    assert not any(key.startswith("PG") for key in cluster._clean_environment())
