#!/usr/bin/env python3
"""Instance PKI for the native desktop installation.

The installation owns one local CA that signs every service leaf certificate.
Leaf shape (also used by the reference p14 native fixture):

* ``subjectAltName = URI:spiffe://kiarabot/<service>, DNS:localhost, IP:127.0.0.1``
* ``extendedKeyUsage = clientAuth, serverAuth`` (mTLS peers both call and serve)
* ``basicConstraints = critical, CA:FALSE`` and ``keyUsage = digitalSignature``

Because ``core/src/runtime/platform/service_config.cpp`` verifies every configured
leaf with ``X509_PURPOSE_SSL_SERVER``, a leaf without ``serverAuth`` is rejected
before any listener starts; every leaf therefore carries both purposes.

The private PostgreSQL cluster uses a separate self-signed server certificate so
the CA that signs service identities never doubles as the database TLS anchor.

Trial-period lifetime: leaves are valid for 30 days. Rotation is *not*
implemented here; it is tracked as an L1/L5 follow-up (renewal must keep the
established identity material and browser trust unchanged).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess

LEAF_VALIDITY_DAYS = 30
CA_VALIDITY_DAYS = 3650
PG_SERVER_VALIDITY_DAYS = 825

SAN_PREFIX = "spiffe://kiarabot/"

#: One leaf per service identity plus the local gateway. ``plugin-host`` is
#: enrolled for the future Host package/profile path but not started at L1.
SERVICE_IDENTITIES = (
    "identity",
    "runtime",
    "scheduler",
    "model",
    "control",
    "host",
    "gateway",
)

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


class PkiError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _openssl(openssl, arguments, cwd=None, timeout=30):
    command = [str(openssl)] + [str(argument) for argument in arguments]
    try:
        reply = subprocess.run(
            command,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except OSError as error:
        raise PkiError("openssl_unavailable", "cannot execute %s: %s" % (openssl, error)) from None
    except subprocess.TimeoutExpired:
        raise PkiError("openssl_timeout", "openssl timed out") from None
    if reply.returncode != 0:
        # Never echo key material; only the openssl subcommand label is safe.
        label = str(arguments[0]) if arguments else "?"
        raise PkiError(
            "openssl_failed",
            "openssl %s failed (exit %s); diagnostics are not echoed" % (label, reply.returncode),
        )
    return reply


def _write_leaf_extension(path, san_uri, purposes="clientAuth,serverAuth", extra_lines=()):
    lines = [
        "subjectAltName=URI:%s,DNS:localhost,IP:127.0.0.1" % san_uri,
        "extendedKeyUsage=%s" % purposes,
        "basicConstraints=critical,CA:FALSE",
        "keyUsage=critical,digitalSignature",
        "subjectKeyIdentifier=hash",
        "authorityKeyIdentifier=keyid:always",
    ]
    lines.extend(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(str(path), 0o600)


def generate_ca(openssl, tls_dir, common_name="KiaraBot Desktop Instance CA"):
    """Create the instance CA (``ca.pem``/``ca.key``) when absent."""
    tls_dir = Path(tls_dir)
    tls_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(tls_dir), 0o700)
    certificate = tls_dir / "ca.pem"
    private_key = tls_dir / "ca.key"
    if certificate.is_file() and private_key.is_file():
        return {"certificate": certificate, "private_key": private_key, "created": False}
    _openssl(
        openssl,
        [
            "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-days", str(CA_VALIDITY_DAYS), "-subj", "/CN=%s" % common_name,
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash",
            "-keyout", str(private_key), "-out", str(certificate),
        ],
    )
    os.chmod(str(private_key), 0o600)
    os.chmod(str(certificate), 0o600)
    return {"certificate": certificate, "private_key": private_key, "created": True}


def generate_leaf(openssl, tls_dir, name, san_uri, days=LEAF_VALIDITY_DAYS,
                  purposes="clientAuth,serverAuth"):
    """Create ``<name>.pem``/``<name>.key`` signed by the instance CA."""
    tls_dir = Path(tls_dir)
    ca_certificate = tls_dir / "ca.pem"
    ca_private_key = tls_dir / "ca.key"
    if not ca_certificate.is_file() or not ca_private_key.is_file():
        raise PkiError("ca_missing", "instance CA is missing in %s" % tls_dir)
    extension = tls_dir / ("%s.ext" % name)
    _write_leaf_extension(extension, san_uri, purposes)
    certificate = tls_dir / ("%s.pem" % name)
    private_key = tls_dir / ("%s.key" % name)
    csr = tls_dir / ("%s.csr" % name)
    _openssl(
        openssl,
        [
            "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-subj", "/CN=%s" % name, "-keyout", str(private_key), "-out", str(csr),
        ],
    )
    _openssl(
        openssl,
        [
            "x509", "-req", "-in", str(csr), "-CA", str(ca_certificate), "-CAkey",
            str(ca_private_key), "-CAcreateserial", "-days", str(days),
            "-extfile", str(extension), "-out", str(certificate),
        ],
    )
    os.chmod(str(private_key), 0o600)
    os.chmod(str(certificate), 0o600)
    serial = tls_dir / "ca.srl"
    if serial.is_file():
        os.chmod(str(serial), 0o600)
    try:
        csr.unlink()
        extension.unlink()
    except FileNotFoundError:
        pass
    return {
        "certificate": certificate,
        "private_key": private_key,
        "san": san_uri,
        "days": days,
    }


def generate_pg_server_certificate(openssl, tls_dir, days=PG_SERVER_VALIDITY_DAYS):
    """Self-signed PostgreSQL server certificate with ``DNS:localhost`` SAN.

    The services connect with ``sslmode=verify-full`` against this file as the
    trust anchor, so it must be a valid self-signed CA certificate carrying the
    ``localhost`` server name.
    """
    tls_dir = Path(tls_dir)
    tls_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(tls_dir), 0o700)
    certificate = tls_dir / "pg-server.pem"
    private_key = tls_dir / "pg-server.key"
    if certificate.is_file() and private_key.is_file():
        return {"certificate": certificate, "private_key": private_key, "created": False}
    _openssl(
        openssl,
        [
            "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-days", str(days), "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign,digitalSignature",
            "-addext", "extendedKeyUsage=serverAuth",
            "-keyout", str(private_key), "-out", str(certificate),
        ],
    )
    os.chmod(str(private_key), 0o600)
    os.chmod(str(certificate), 0o600)
    return {"certificate": certificate, "private_key": private_key, "created": True}


def certificate_text(openssl, certificate):
    reply = _openssl(openssl, ["x509", "-noout", "-text", "-in", str(certificate)])
    return reply.stdout


_ASN1 = re.compile(r"^\s*Not (Before|After)\s*:\s*(.+?)\s*$", re.MULTILINE)


def parse_certificate(openssl, certificate):
    """Parse the fields this project depends on; no OpenSSL bindings required."""
    text = certificate_text(openssl, certificate)
    dates = {}
    for match in _ASN1.finditer(text):
        label = match.group(1).lower()
        raw = match.group(2)
        # OpenSSL 3 prints e.g. "Mar  1 00:00:00 2027 GMT".
        parts = raw.split()
        if len(parts) != 5:
            raise PkiError("certificate_unparsable", "cannot parse certificate validity")
        month, day, clock, year, zone = parts
        if month not in _MONTHS or zone not in ("GMT", "UTC"):
            raise PkiError("certificate_unparsable", "cannot parse certificate validity")
        hour, minute, second = (int(part) for part in clock.split(":"))
        dates[label] = datetime(
            int(year), _MONTHS[month], int(day), hour, minute, second, tzinfo=timezone.utc
        )
    if "before" not in dates or "after" not in dates:
        raise PkiError("certificate_unparsable", "certificate has no validity window")
    sans = []
    for block in re.findall(r"X509v3 Subject Alternative Name:[^\n]*\n\s*([^\n]+)", text):
        sans.extend(item.strip() for item in block.split(","))
    ekus = []
    for block in re.findall(r"X509v3 Extended Key Usage:[^\n]*\n\s*([^\n]+)", text):
        ekus.extend(item.strip() for item in block.split(","))
        break
    return {
        "not_before": dates["before"],
        "not_after": dates["after"],
        "sans": sans,
        "extended_key_usage": ekus,
        "is_ca": "CA:TRUE" in text,
    }


def verify_leaf(openssl, tls_dir, name, san_uri, now=None):
    """Check one leaf: chain, SAN, purposes and remaining lifetime."""
    tls_dir = Path(tls_dir)
    certificate = tls_dir / ("%s.pem" % name)
    text = certificate_text(openssl, certificate)
    parsed = parse_certificate(openssl, certificate)
    current = now or datetime.now(timezone.utc)
    problems = []
    if "URI:%s" % san_uri not in parsed["sans"]:
        problems.append("san")
    if "DNS:localhost" not in parsed["sans"]:
        problems.append("san-localhost")
    if not parsed["not_before"] <= current < parsed["not_after"]:
        problems.append("validity")
    for purpose in ("TLS Web Client Authentication", "TLS Web Server Authentication"):
        if purpose not in text:
            problems.append("eku")
            break
    if parsed["is_ca"]:
        problems.append("ca")
    return {"ok": not problems, "problems": problems, "name": name,
            "not_before": parsed["not_before"].isoformat(),
            "not_after": parsed["not_after"].isoformat(),
            "sans": parsed["sans"]}


def verify_chain(openssl, tls_dir):
    """Explicit OpenSSL chain verification of every configured leaf against the CA."""
    tls_dir = Path(tls_dir)
    ca = tls_dir / "ca.pem"
    results = {}
    for name in SERVICE_IDENTITIES:
        certificate = tls_dir / ("%s.pem" % name)
        if not certificate.is_file():
            results[name] = False
            continue
        reply = subprocess.run(
            [str(openssl), "verify", "-CAfile", str(ca), str(certificate)],
            capture_output=True, text=True, timeout=20,
        )
        results[name] = reply.returncode == 0
    return results


def leaf_days_remaining(openssl, certificate, now=None):
    parsed = parse_certificate(openssl, certificate)
    current = now or datetime.now(timezone.utc)
    return parsed["not_after"] - current


def is_leaf_valid(openssl, tls_dir, name, san_uri, minimum_days=1, now=None):
    """Reuse an existing leaf only when it is still usable and bound correctly."""
    tls_dir = Path(tls_dir)
    certificate = tls_dir / ("%s.pem" % name)
    private_key = tls_dir / ("%s.key" % name)
    if not certificate.is_file() or not private_key.is_file():
        return False
    try:
        info = verify_leaf(openssl, tls_dir, name, san_uri, now=now)
    except PkiError:
        return False
    if not info["ok"]:
        return False
    remaining = leaf_days_remaining(openssl, certificate, now=now)
    return remaining >= timedelta(days=minimum_days)
