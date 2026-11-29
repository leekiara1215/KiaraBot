"""Installed applications relocate without adopting unrelated development data."""

import json

import pytest

from layout import Layout, LayoutError


def release_at(path):
    path.mkdir()
    (path / "release.json").write_text(json.dumps({
        "schema_version": 1, "product_id": "dev.kiarabot.beta", "version": "0.1.0-beta.1",
    }))
    return path


def test_installed_data_survives_application_move(tmp_path):
    first = release_at(tmp_path / "First App")
    second = release_at(tmp_path / "Updated App")
    data = tmp_path / "data"
    one = Layout(repo_root=first, data_dir=data).ensure()
    original_owner = one.load_owner()["owner"]
    two = Layout(repo_root=second, data_dir=data).ensure()
    assert two.load_owner()["owner"] == original_owner
    assert two.python == second / "python/bin/python3"
    assert two.openssl == second / "build/openssl-3.5.0-install/bin/openssl"


def test_bundle_does_not_adopt_development_instance(tmp_path):
    development = tmp_path / "source"
    development.mkdir()
    data = tmp_path / "data"
    Layout(repo_root=development, data_dir=data).ensure()
    with pytest.raises(LayoutError, match="another repository"):
        Layout(repo_root=release_at(tmp_path / "App"), data_dir=data).ensure()


def test_existing_empty_directory_gets_owner_marker(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    instance = Layout(data_dir=data).ensure()
    assert instance.load_owner()["kind"] == "kiarabot-desktop-install"


def test_invalid_release_identity_fails_closed(tmp_path):
    root = release_at(tmp_path / "App")
    (root / "release.json").write_text('{"schema_version":1,"product_id":"other"}')
    with pytest.raises(LayoutError) as error:
        Layout(repo_root=root, data_dir=tmp_path / "data")
    assert error.value.code == "release_invalid"
