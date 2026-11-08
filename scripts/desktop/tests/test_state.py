"""Install state v1 unit tests, including real Rust launcher compatibility."""

import json
import os
from pathlib import Path
import subprocess

import pytest

import state as state_module

LAUNCHER = Path(__file__).resolve().parents[3] / "build/lt-lead/debug/kiarabot-launcher"


def _fresh():
    return state_module.InstallState.fresh(state_module.new_install_id(), "0.1.0-test")


def test_fresh_document_matches_launcher_projection():
    fresh = _fresh()
    document = fresh.to_document()
    assert document["schema_version"] == 1
    assert document["backend"] == "native"
    assert document["phase"] == "preparing"
    assert [step["id"] for step in document["steps"]] == list(state_module.STEP_IDS)
    assert all("started_at_ms" not in step for step in document["steps"])
    # Phase follows the first non-succeeded step.
    assert fresh.derive_phase() == "preparing"


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / "install-state.json"
    fresh = _fresh()
    fresh.save(path)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    loaded = state_module.InstallState.load(path)
    assert loaded.to_document() == fresh.to_document()


def test_full_success_reaches_complete_phase(tmp_path):
    path = tmp_path / "install-state.json"
    fresh = _fresh()
    for step_id in state_module.STEP_IDS:
        fresh.begin_step(step_id)
        assert fresh.derive_phase() == state_module.STEP_PHASES[step_id]
        fresh.finish_step(step_id, True, detail="ok")
    fresh.save(path)
    loaded = state_module.InstallState.load(path)
    assert loaded.phase == state_module.PHASE_COMPLETE
    assert loaded.is_complete() and not loaded.is_resumable()
    assert loaded.blocked_reason() is None


def test_phase_derivation_tracks_first_non_succeeded_step():
    fresh = _fresh()
    fresh.begin_step("resources.verify")
    fresh.finish_step("resources.verify", True)
    assert fresh.phase == "resources_verified"
    fresh.begin_step("dirs.create")
    fresh.finish_step("dirs.create", True)
    assert fresh.phase == "secrets_ready"
    fresh.begin_step("secrets.generate")
    fresh.finish_step("secrets.generate", True)
    assert fresh.phase == "secrets_ready"
    fresh.begin_step("tls.generate")
    fresh.finish_step("tls.generate", True)
    assert fresh.phase == "cluster_ready"


def test_interrupted_running_step_becomes_unknown_and_blocks(tmp_path):
    path = tmp_path / "install-state.json"
    fresh = _fresh()
    fresh.begin_step("resources.verify")
    fresh.finish_step("resources.verify", True)
    fresh.begin_step("dirs.create")
    fresh.save(path)
    loaded = state_module.InstallState.load(path)
    assert loaded.mark_interrupted_as_unknown()
    loaded.save(path)
    reloaded = state_module.InstallState.load(path)
    assert reloaded.phase == "unknown_outcome"
    assert reloaded.is_blocked()
    assert "do not blindly rerun" in reloaded.blocked_reason()
    with pytest.raises(state_module.StateError):
        reloaded.begin_step("secrets.generate")


def test_failed_step_blocks_and_requires_investigation():
    fresh = _fresh()
    fresh.begin_step("resources.verify")
    fresh.finish_step("resources.verify", False, error_code="resources_missing", detail="x")
    assert fresh.phase == "blocked"
    assert "resources_missing" in fresh.blocked_reason()
    with pytest.raises(state_module.StateError):
        fresh.begin_step("dirs.create")


def test_validate_rejects_malformed_documents():
    fresh = _fresh()
    document = fresh.to_document()

    bad = json.loads(json.dumps(document))
    bad["phase"] = "complete"
    with pytest.raises(state_module.StateError) as error:
        state_module.InstallState(bad).validate()
    assert error.value.code == "state_malformed"

    bad = json.loads(json.dumps(document))
    bad["steps"][0]["started_at_ms"] = 1
    assert bad["steps"][0]["status"] == "pending"
    with pytest.raises(state_module.StateError):
        state_module.InstallState(bad).validate()

    bad = json.loads(json.dumps(document))
    bad["steps"][0].update({"status": "failed", "started_at_ms": 2, "finished_at_ms": 3})
    bad["phase"] = "blocked"
    with pytest.raises(state_module.StateError) as error:
        state_module.InstallState(bad).validate()
    assert error.value.code == "state_malformed"  # missing stable error_code

    bad = json.loads(json.dumps(document))
    bad["steps"].append(dict(bad["steps"][0]))
    with pytest.raises(state_module.StateError):
        state_module.InstallState(bad).validate()

    bad = json.loads(json.dumps(document))
    bad["schema_version"] = 2
    with pytest.raises(state_module.StateError) as error:
        state_module.InstallState(bad).validate()
    assert error.value.code == "state_unsupported_schema"


def test_load_missing_returns_none_and_corrupt_raises(tmp_path):
    assert state_module.InstallState.load(tmp_path / "absent.json") is None
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    with pytest.raises(state_module.StateError):
        state_module.InstallState.load(corrupt)


@pytest.mark.skipif(not LAUNCHER.is_file(), reason="launcher binary is not built")
def test_rust_launcher_reads_complete_and_blocked_state(tmp_path):
    complete = _fresh()
    for step_id in state_module.STEP_IDS:
        complete.begin_step(step_id)
        complete.finish_step(step_id, True)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    complete.save(data_dir / "install-state.json")
    reply = subprocess.run(
        [str(LAUNCHER), "status", "--json", "--data-dir", str(data_dir)],
        capture_output=True, text=True, timeout=30,
    )
    assert reply.returncode == 0, reply.stderr
    document = json.loads(reply.stdout)
    assert document["installed"] is True
    assert document["state"]["phase"] == "complete"
    assert document["state"]["backend"] == "native"
    assert document["resumable"] is False

    blocked = _fresh()
    blocked.begin_step("resources.verify")
    blocked.finish_step("resources.verify", False, error_code="resources_missing", detail="x")
    blocked.save(data_dir / "install-state.json")
    reply = subprocess.run(
        [str(LAUNCHER), "status", "--json", "--data-dir", str(data_dir)],
        capture_output=True, text=True, timeout=30,
    )
    assert reply.returncode == 3, reply.stderr
    document = json.loads(reply.stdout)
    assert document["state"]["phase"] == "blocked"
    assert document["blocked_reason"]


@pytest.mark.skipif(not LAUNCHER.is_file(), reason="launcher binary is not built")
def test_rust_launcher_reports_interrupted_step_as_unknown(tmp_path):
    fresh = _fresh()
    fresh.begin_step("resources.verify")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    fresh.save(data_dir / "install-state.json")
    original = (data_dir / "install-state.json").read_text(encoding="utf-8")
    reply = subprocess.run(
        [str(LAUNCHER), "status", "--json", "--data-dir", str(data_dir)],
        capture_output=True, text=True, timeout=30,
    )
    assert reply.returncode == 3
    document = json.loads(reply.stdout)
    assert document["state"]["phase"] == "unknown_outcome"
    # Status is read-only: the persisted document is unchanged.
    assert (data_dir / "install-state.json").read_text(encoding="utf-8") == original


def test_new_install_id_is_uuid4_text():
    identifier = state_module.new_install_id()
    assert len(identifier) == 36 and identifier[14] == "4"


def test_write_blocked_state_helper(tmp_path):
    path = tmp_path / "install-state.json"
    state = state_module.write_blocked_state(
        path, state_module.new_install_id(), "0.1.0", "resources.verify",
        "resources_missing", "synthetic",
    )
    assert state.phase == "blocked"
    loaded = state_module.InstallState.load(path)
    assert loaded.step("resources.verify")["error_code"] == "resources_missing"
