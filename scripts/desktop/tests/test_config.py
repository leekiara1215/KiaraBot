"""Generated configuration/secrets unit tests (strict service config v1 shape)."""

import json
import os
from pathlib import Path
import re
import stat
import uuid

import pytest

import config
import layout as layout_module
import pki

CATALOG_FAMILIES = {"accounts", "installations", "instances", "adapters", "hosts"}
CANONICAL_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


@pytest.fixture
def prepared(openssl, tmp_path):
    layout = layout_module.Layout(data_dir=tmp_path / "desktop")
    layout.ensure()
    config.ensure_secrets(layout)
    config.ensure_tls(layout)
    endpoints = config.ensure_endpoints(layout)
    installation = config.ensure_installation(layout, str(uuid.uuid4()))
    return layout, endpoints, installation


def test_identity_config_shape(prepared):
    layout, endpoints, installation = prepared
    configs = config.build_service_configs(layout, installation, endpoints)
    identity = configs["identity"]
    assert set(identity) == {
        "schema_version", "service", "probe_listen", "grpc_listen", "tls", "database",
        "identity_security",
    }
    assert identity["service"] == "identity"
    assert identity["schema_version"] == 1
    assert identity["probe_listen"].startswith("127.0.0.1:")
    assert identity["grpc_listen"].startswith("127.0.0.1:")
    assert set(identity["tls"]) == {"certificate_file", "private_key_file", "ca_file"}
    assert set(identity["database"]) == {
        "host", "port", "name", "migration_role", "runtime_role", "password_file", "ca_file",
    }
    assert identity["database"]["name"] == "kiarabot_identity"
    material = identity["identity_security"]
    assert set(material) == {
        "token_key", "request_key", "receipt_key", "delegation_key", "issuer", "clock",
        "verification",
    }
    assert material["clock"] == {"trusted": True, "maximum_known_skew_ms": 2000}
    assert material["verification"]["catalog_id"] == installation["verification_catalog_id"]
    for path in (material["token_key"]["file"], material["delegation_key"]["private_key_file"]):
        assert Path(path).is_file()


def test_runtime_config_includes_catalogs_bridge_and_allowlists(prepared):
    layout, endpoints, installation = prepared
    configs = config.build_service_configs(layout, installation, endpoints)
    runtime = configs["runtime"]
    assert runtime["service"] == "runtime"
    assert set(runtime["resource_catalogs"]) == CATALOG_FAMILIES
    for family, identifier in runtime["resource_catalogs"].items():
        assert CANONICAL_UUID4.match(identifier), (family, identifier)
    assert set(runtime["resource_catalogs"]) == set(installation["resource_catalogs"])
    assert runtime["bridge_listen"] == layout_module.Layout.loopback(
        endpoints["ports"]["runtime_bridge"]
    )
    assert runtime["bridge_listen"] not in (runtime["grpc_listen"], runtime["probe_listen"])
    assert runtime["scheduler_endpoint"] == layout_module.Layout.loopback(
        endpoints["ports"]["scheduler_grpc"]
    )
    hosts = runtime["hosts"]
    assert len(hosts) == 1 and SHA256_HEX.match(hosts[0]["certificate_sha256"])
    assert hosts[0]["host_id"] == installation["platform_peers"]["host"]["host_id"]
    peers = runtime["control_runtime_peers"]
    assert len(peers) == 1 and SHA256_HEX.match(peers[0]["certificate_sha256"])


def test_scheduler_and_model_configs(prepared):
    layout, endpoints, installation = prepared
    configs = config.build_service_configs(layout, installation, endpoints)
    scheduler = configs["scheduler"]
    assert scheduler["service"] == "scheduler"
    assert scheduler["runtime_endpoint"].startswith("127.0.0.1:")
    assert scheduler["identity_endpoint"].startswith("127.0.0.1:")
    assert "control_api" not in scheduler
    model = configs["model"]
    assert set(model["model_security"]) == {"root_key_file", "key_version"}
    assert Path(model["model_security"]["root_key_file"]["file"]).is_file()
    assert model["model_security"]["key_version"] == 1


def test_control_config_uses_gateway_origin_and_no_database(prepared):
    layout, endpoints, installation = prepared
    configs = config.build_service_configs(layout, installation, endpoints)
    control = configs["control"]
    assert control["service"] == "control"
    assert "database" not in control
    assert "grpc_listen" not in control
    api = control["control_api"]
    assert api["listen"] == layout_module.Layout.loopback(endpoints["ports"]["control_https"])
    assert api["websocket_origins"] == ["https://localhost:%d" % endpoints["ports"]["gateway"]]
    assert api["websocket_allow_missing_origin"] is False
    assert api["runtime_endpoint"].startswith("127.0.0.1:")
    assert api["scheduler_endpoint"].startswith("127.0.0.1:")
    assert api["model_endpoint"].startswith("127.0.0.1:")


def test_endpoints_document(prepared):
    layout, endpoints, installation = prepared
    ports = endpoints["ports"]
    assert set(ports) == set(layout_module.DEFAULT_PORTS)
    assert len(set(ports.values())) == len(ports)
    assert endpoints["gateway_url"] == "https://localhost:%d" % ports["gateway"]
    document = json.loads(layout.endpoints_file.read_text(encoding="utf-8"))
    assert document["listen_host"] == "127.0.0.1"
    assert stat.S_IMODE(layout.endpoints_file.stat().st_mode) == 0o600


def test_secrets_are_owner_only_and_not_echoed(prepared):
    layout, _endpoints, _installation = prepared
    for path in layout.secrets_dir.rglob("*"):
        if path.is_file():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    report = config.ensure_secrets(layout)
    # Idempotent: a second call reuses every file and never rewrites material.
    assert report["created"] == []
    assert report["kept"]


def test_installation_identifiers_are_stable(prepared):
    layout, _endpoints, installation = prepared
    again = config.ensure_installation(layout, installation["install_id"])
    assert again == installation
    with pytest.raises(config.ConfigError) as error:
        config.ensure_installation(layout, str(uuid.uuid4()))
    assert error.value.code == "installation_mismatch"


def test_publish_configs_writes_all_files_and_registry(prepared):
    layout, endpoints, installation = prepared
    published = config.publish_configs(layout, installation, endpoints)
    assert set(published["configs"]) == {
        "identity", "runtime", "scheduler", "model", "control",
    }
    for service in ("identity", "runtime", "scheduler", "model", "control"):
        path = layout.config_file(service)
        assert path.is_file()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text(encoding="utf-8"))["service"] == service
    assert (layout.config_dir / "gateway.json").is_file()
    control = json.loads(layout.config_file("control").read_text(encoding="utf-8"))
    registry = Path(control["control_api"]["secret_delivery_recipients"])
    assert registry.is_file()
    document = json.loads(registry.read_text(encoding="utf-8"))
    assert document["schema"] == 1 and len(document["recipients"]) == 1
    recipient = document["recipients"][0]
    assert recipient["resource_kind"] == "instance"
    assert Path(recipient["directory"]).is_dir()
    assert stat.S_IMODE(Path(recipient["directory"]).stat().st_mode) == 0o700
    assert config.config_problems(layout) == []


def test_publish_configs_applies_control_overlay(prepared):
    layout, endpoints, installation = prepared
    layout_module.write_private_json(
        layout.config_dir / "deployment-overlay.json",
        {"control_api": {"host_endpoint": "127.0.0.1:56051"}},
    )
    published = config.publish_configs(layout, installation, endpoints)
    assert published["configs"]["control"]["control_api"]["host_endpoint"] == "127.0.0.1:56051"
    overlay = config.load_deployment_overlay(layout)
    assert overlay["host_endpoint"] == "127.0.0.1:56051"


def test_overlay_rejects_unknown_keys(prepared):
    layout, _endpoints, _installation = prepared
    layout_module.write_private_json(
        layout.config_dir / "deployment-overlay.json",
        {"control_api": {"arbitrary": "value"}},
    )
    with pytest.raises(config.ConfigError) as error:
        config.load_deployment_overlay(layout)
    assert error.value.code == "overlay_invalid"


def test_registry_validation_rejects_empty_and_relative_directory(prepared):
    layout, _endpoints, _installation = prepared
    path = layout.config_dir / "bootstrap-recipients.json"
    layout_module.write_private_json(path, {"schema": 1, "recipients": []})
    with pytest.raises(config.ConfigError):
        config.validate_bootstrap_registry(layout, path)
    layout_module.write_private_json(
        path,
        {"schema": 1, "recipients": [
            {"recipient_id": "x", "resource_kind": "instance",
             "directory": "relative/path", "owner": "501:20"}]},
    )
    with pytest.raises(config.ConfigError):
        config.validate_bootstrap_registry(layout, path)


def test_config_problems_detects_missing_and_loose_permissions(prepared):
    layout, endpoints, installation = prepared
    assert config.config_problems(layout)  # no configs published yet
    config.publish_configs(layout, installation, endpoints)
    assert config.config_problems(layout) == []
    os.chmod(str(layout.config_file("runtime")), 0o644)
    problems = config.config_problems(layout)
    assert problems and problems[0]["config"] == "runtime"
