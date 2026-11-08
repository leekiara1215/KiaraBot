"""PKI unit tests: SAN shape, extended key usage, lifetime and chain."""

from datetime import datetime, timezone
import os
import stat

import pytest

import pki


@pytest.fixture
def tls_tree(openssl, tmp_path):
    pki.generate_ca(openssl, tmp_path)
    for name in pki.SERVICE_IDENTITIES:
        pki.generate_leaf(openssl, tmp_path, name, pki.SAN_PREFIX + name)
    pki.generate_pg_server_certificate(openssl, tmp_path)
    return tmp_path


def test_ca_is_a_private_ca(openssl, tls_tree):
    parsed = pki.parse_certificate(openssl, tls_tree / "ca.pem")
    assert parsed["is_ca"] is True
    assert stat.S_IMODE((tls_tree / "ca.key").stat().st_mode) == 0o600
    assert stat.S_IMODE((tls_tree / "ca.pem").stat().st_mode) == 0o600


def test_leaf_carries_required_sans_and_purposes(openssl, tls_tree):
    info = pki.verify_leaf(openssl, tls_tree, "control", "spiffe://kiarabot/control")
    assert info["ok"], info["problems"]
    assert "URI:spiffe://kiarabot/control" in info["sans"]
    assert "DNS:localhost" in info["sans"]
    assert "IP Address:127.0.0.1" in info["sans"]
    text = pki.certificate_text(openssl, tls_tree / "control.pem")
    # service_config.cpp validates leaves with X509_PURPOSE_SSL_SERVER.
    assert "TLS Web Server Authentication" in text
    assert "TLS Web Client Authentication" in text
    assert "CA:FALSE" in text


def test_leaf_lifetime_is_trial_period(openssl, tls_tree):
    remaining = pki.leaf_days_remaining(openssl, tls_tree / "runtime.pem")
    assert 28 <= remaining.days <= 30
    parsed = pki.parse_certificate(openssl, tls_tree / "runtime.pem")
    assert parsed["not_before"] < datetime.now(timezone.utc) < parsed["not_after"]


def test_leaf_keys_are_owner_only(openssl, tls_tree):
    for name in pki.SERVICE_IDENTITIES:
        key = tls_tree / ("%s.key" % name)
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        assert stat.S_IMODE((tls_tree / ("%s.pem" % name)).stat().st_mode) == 0o600


def test_chain_verifies_against_instance_ca(openssl, tls_tree):
    results = pki.verify_chain(openssl, tls_tree)
    assert set(results) == set(pki.SERVICE_IDENTITIES)
    assert all(results.values())


def test_leaf_reuse_requires_matching_san_and_lifetime(openssl, tls_tree):
    assert pki.is_leaf_valid(openssl, tls_tree, "model", "spiffe://kiarabot/model")
    assert not pki.is_leaf_valid(openssl, tls_tree, "model", "spiffe://kiarabot/other")
    assert not pki.is_leaf_valid(openssl, tls_tree, "missing", "spiffe://kiarabot/missing")


def test_generate_leaf_is_idempotently_reusable(openssl, tls_tree):
    certificate = (tls_tree / "scheduler.pem").read_bytes()
    assert pki.is_leaf_valid(openssl, tls_tree, "scheduler", "spiffe://kiarabot/scheduler")
    # ensure_tls-style reuse must not need to regenerate the same leaf.
    assert (tls_tree / "scheduler.pem").read_bytes() == certificate


def test_pg_server_certificate_is_self_signed_localhost_anchor(openssl, tls_tree):
    parsed = pki.parse_certificate(openssl, tls_tree / "pg-server.pem")
    assert parsed["is_ca"] is True
    assert "DNS:localhost" in parsed["sans"]
    assert stat.S_IMODE((tls_tree / "pg-server.key").stat().st_mode) == 0o600
    from datetime import datetime as _datetime
    assert parsed["not_after"] > _datetime.now(timezone.utc)
    # PostgreSQL requires a private key file it can read; verify-full trusts the cert itself.
    assert (tls_tree / "pg-server.pem").read_text().startswith("-----BEGIN CERTIFICATE-----")


def test_missing_ca_reports_stable_error(openssl, tmp_path):
    with pytest.raises(pki.PkiError) as error:
        pki.generate_leaf(openssl, tmp_path, "identity", "spiffe://kiarabot/identity")
    assert error.value.code == "ca_missing"


def test_openssl_unavailable_reports_stable_error(tmp_path):
    with pytest.raises(pki.PkiError) as error:
        pki.generate_ca(tmp_path / "openssl-does-not-exist", tmp_path)
    assert error.value.code == "openssl_unavailable"
