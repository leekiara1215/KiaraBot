"""Corruption and escape rejection at the installed resource boundary."""

import hashlib
import json

import pytest

from layout import LayoutError
import resources


def prepare(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    (root / "program").write_bytes(b"known-binary")
    entry = {"path": "program", "size": 12, "sha256": hashlib.sha256(b"known-binary").hexdigest()}
    (root / "resource-manifest.json").write_text(json.dumps({"schema_version": 1, "files": [entry]}))
    return root, entry


def test_verifies_runtime_and_rejects_same_size_tampering(tmp_path):
    root, _ = prepare(tmp_path)
    assert resources.verify(root)["files_verified"] == 1
    (root / "program").write_bytes(b"evil--binary")
    with pytest.raises(LayoutError) as error:
        resources.verify(root)
    assert error.value.code == "manifest_hash_mismatch"


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd", "dir/../program", "a//b", "a\\b"])
def test_rejects_unsafe_manifest_paths(tmp_path, path):
    root, entry = prepare(tmp_path)
    entry["path"] = path
    (root / "resource-manifest.json").write_text(json.dumps({"schema_version": 1, "files": [entry]}))
    with pytest.raises(LayoutError) as error:
        resources.verify(root)
    assert error.value.code == "manifest_path_unsafe"


def test_rejects_file_replaced_by_link(tmp_path):
    root, _ = prepare(tmp_path)
    (tmp_path / "outside").write_bytes(b"known-binary")
    (root / "program").unlink()
    (root / "program").symlink_to(tmp_path / "outside")
    with pytest.raises(LayoutError):
        resources.verify(root)


def test_accepts_only_recorded_internal_symlink(tmp_path):
    root, entry = prepare(tmp_path)
    (root / "alias").symlink_to("program")
    (root / "resource-manifest.json").write_text(json.dumps({"schema_version": 1, "files": [
        entry, {"path": "alias", "link": "program"},
    ]}))
    assert resources.verify(root)["files_verified"] == 2
    (root / "alias").unlink()
    (root / "alias").symlink_to("../outside")
    with pytest.raises(LayoutError):
        resources.verify(root)
