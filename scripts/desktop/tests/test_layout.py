"""Layout / ownership / permission / port allocation unit tests."""

import json
import os
from pathlib import Path
import socket
import stat

import pytest

import layout as layout_module


def test_default_data_directory_is_repository_scoped():
    resolved = layout_module.default_data_dir()
    assert resolved == layout_module.REPO_ROOT / "data" / "desktop"


def test_data_directory_override_is_made_absolute(tmp_path, monkeypatch):
    layout = layout_module.Layout(data_dir=tmp_path / "instance")
    assert layout.data_dir.is_absolute()
    assert layout.data_dir == Path(os.path.realpath(str(tmp_path / "instance")))
    assert layout.state_file == layout.data_dir / "install-state.json"


def test_resolve_data_directory_rejects_symlinked_final_directory(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(layout_module.LayoutError) as error:
        layout_module.resolve_data_directory(link)
    assert error.value.code == "path_symlink"


def test_resolve_data_directory_accepts_symlinked_ancestor(tmp_path):
    # macOS /tmp is a symlink to /private/tmp; a legitimate ancestor symlink must
    # not be mistaken for a symlinked installation directory.
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "ancestor"
    link.symlink_to(real, target_is_directory=True)
    resolved = layout_module.resolve_data_directory(link / "instance")
    assert resolved == real.resolve() / "instance"


def test_ensure_creates_private_tree_and_owner_marker(desktop_layout):
    desktop_layout.ensure()
    assert desktop_layout.data_dir.is_dir()
    mode = stat.S_IMODE(desktop_layout.data_dir.stat().st_mode)
    assert mode == 0o700
    marker = desktop_layout.load_owner()
    assert marker["format"] == 1
    assert marker["repository"] == str(desktop_layout.repo_root)
    for directory in (
        desktop_layout.config_dir,
        desktop_layout.secrets_dir,
        desktop_layout.tls_dir,
        desktop_layout.logs_dir,
        desktop_layout.run_dir,
    ):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_ensure_refuses_foreign_non_empty_directory(tmp_path):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "important.txt").write_text("user data", encoding="utf-8")
    layout = layout_module.Layout(data_dir=foreign)
    with pytest.raises(layout_module.LayoutError) as error:
        layout.ensure()
    assert error.value.code == "data_dir_unowned"
    assert (foreign / "important.txt").read_text(encoding="utf-8") == "user data"


def test_ensure_adopts_directory_that_only_holds_our_state(tmp_path):
    layout = layout_module.Layout(data_dir=tmp_path / "instance")
    layout.ensure()
    (layout.owner_marker).unlink()
    (layout.state_file).write_text("{}", encoding="utf-8")
    os.chmod(str(layout.state_file), 0o600)
    layout.ensure()
    marker = layout.load_owner()
    assert marker is not None and marker["format"] == 1


def test_owner_marker_from_other_repository_is_rejected(tmp_path, desktop_layout):
    desktop_layout.ensure()
    marker = desktop_layout.load_owner()
    marker["repository"] = "/some/other/repository"
    layout_module.write_private_json(desktop_layout.owner_marker, marker)
    with pytest.raises(layout_module.LayoutError) as error:
        desktop_layout.ensure()
    assert error.value.code == "data_dir_unowned"


def test_private_file_roundtrip_and_permissions(desktop_layout):
    desktop_layout.ensure()
    path = desktop_layout.secret("probe")
    layout_module.write_private_file(path, "value\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert layout_module.read_private_file(path) == "value\n"
    layout_module.write_private_file(path, "next\n")
    assert layout_module.read_private_file(path) == "next\n"


def test_private_file_rejects_group_accessible_mode(desktop_layout):
    desktop_layout.ensure()
    path = desktop_layout.secret("probe")
    layout_module.write_private_file(path, "value\n")
    os.chmod(str(path), 0o644)
    with pytest.raises(layout_module.LayoutError) as error:
        layout_module.read_private_file(path)
    assert error.value.code == "secret_unusable"


def test_private_json_roundtrip(desktop_layout):
    desktop_layout.ensure()
    path = desktop_layout.config_dir / "value.json"
    layout_module.write_private_json(path, {"a": 1})
    assert layout_module.read_private_json(path) == {"a": 1}


def _bound_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock


def test_port_is_free_reflects_real_bind_state():
    sock = _bound_socket()
    try:
        port = sock.getsockname()[1]
        assert layout_module.port_is_free(port) is False
    finally:
        sock.close()
    assert layout_module.port_is_free(port) is True


def test_allocate_ports_replaces_occupied_preferred_port():
    sock = _bound_socket()
    try:
        busy = sock.getsockname()[1]
        ports = layout_module.allocate_ports(
            preferred={"postgres": busy}, reserved={}
        )
        assert ports["postgres"] != busy
        assert ports["postgres"] > busy
    finally:
        sock.close()


def test_allocate_ports_keeps_reserved_values():
    ports = layout_module.allocate_ports(reserved={"postgres": 65432})
    assert ports["postgres"] == 65432
    assert len(set(ports.values())) == len(ports)
    with pytest.raises(layout_module.LayoutError):
        layout_module.allocate_ports(reserved={"unknown_name": 1234})


def test_check_port_map_rejects_missing_duplicate_and_invalid():
    good = dict(layout_module.DEFAULT_PORTS)
    assert layout_module.check_port_map(good) == good
    missing = dict(good)
    del missing["gateway"]
    with pytest.raises(layout_module.LayoutError):
        layout_module.check_port_map(missing)
    duplicate = dict(good)
    duplicate["gateway"] = duplicate["postgres"]
    with pytest.raises(layout_module.LayoutError):
        layout_module.check_port_map(duplicate)
    invalid = dict(good)
    invalid["gateway"] = 0
    with pytest.raises(layout_module.LayoutError):
        layout_module.check_port_map(invalid)


def test_endpoints_roundtrip(desktop_layout):
    desktop_layout.ensure()
    endpoints = {"ports": dict(layout_module.DEFAULT_PORTS), "gateway_url": "https://localhost:8443",
                 "control_url": "https://localhost:18443"}
    layout_module.write_private_json(
        desktop_layout.endpoints_file,
        {"schema_version": 1, "ports": endpoints["ports"],
         "gateway_url": endpoints["gateway_url"], "control_url": endpoints["control_url"]},
    )
    loaded = desktop_layout.load_endpoints()
    assert loaded["ports"] == endpoints["ports"]
    assert loaded["gateway_url"] == endpoints["gateway_url"]
    assert desktop_layout.endpoint("postgres") == endpoints["ports"]["postgres"]


def test_loopback_endpoint_helpers():
    assert layout_module.Layout.loopback(8443) == "127.0.0.1:8443"
    assert layout_module.Layout.host_port(8443) == "localhost:8443"
