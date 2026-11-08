"""Install engine idempotency / blocked-state / resume unit tests.

Real resources are not required: every install step handler is replaced by a fake
that records its calls, while the real state machine, persistence and resume rules
are exercised on disk.
"""

import json
import os
from pathlib import Path
import uuid

import pytest

import install as install_module
import layout as layout_module
import state as state_module


class FakeInstaller(install_module.Installer):
    def __init__(self, layout, fail_step=None):
        super().__init__(layout)
        self.calls = []
        self.fail_step = fail_step

    def _run_step(self, step_id):
        self.calls.append(step_id)
        if step_id == self.fail_step:
            self.state.begin_step(step_id)
            self.state.save(self.layout.state_file)
            self.state.finish_step(step_id, False, error_code="synthetic_failure", detail="fake")
            self.state.save(self.layout.state_file)
            raise install_module.InstallError(
                "synthetic_failure", "synthetic failure", blocked=True
            )
        super()._run_step(step_id)


@pytest.fixture
def fake_layout(monkeypatch, tmp_path):
    layout = layout_module.Layout(data_dir=tmp_path / "desktop")
    layout.ensure()
    # The fake installer never uses the real resources/endpoints documents.
    monkeypatch.setattr(layout, "require_resources", lambda: None)
    monkeypatch.setattr(layout, "load_endpoints", lambda: _FakeEndpoints())
    for step_id in state_module.STEP_IDS:
        name = "_step_" + step_id.replace(".", "_")
        monkeypatch.setattr(
            install_module.Installer, name, (lambda handler: lambda self: "ok")(name)
        )
    return layout


def _FakeEndpoints():
    """Minimal endpoints document used only by _endpoints_document in these tests."""
    return {
        "ports": dict(layout_module.DEFAULT_PORTS),
        "gateway_url": "https://localhost:8443",
        "control_url": "https://localhost:18443",
    }


def _installer(layout, fail_step=None):
    return FakeInstaller(layout, fail_step=fail_step)


def test_first_install_runs_every_step_and_completes(fake_layout):
    installer = _installer(fake_layout)
    result = installer.run()
    assert result["result"] == "installed"
    assert installer.calls == list(state_module.STEP_IDS)
    saved = state_module.InstallState.load(fake_layout.state_file)
    assert saved.phase == state_module.PHASE_COMPLETE
    assert saved.install_id == result["state"]["install_id"]


def test_second_install_is_a_noop(fake_layout):
    first = _installer(fake_layout)
    first.run()
    second = _installer(fake_layout)
    result = second.run()
    assert result["result"] == "already_installed"
    assert second.calls == []
    assert result["state"]["phase"] == "complete"


def test_failed_step_blocks_and_requires_explicit_reopen(fake_layout):
    failing = _installer(fake_layout, fail_step="tls.generate")
    with pytest.raises(install_module.InstallError) as error:
        failing.run()
    assert error.value.blocked is True
    assert error.value.code == "synthetic_failure"
    blocked = state_module.InstallState.load(fake_layout.state_file)
    assert blocked.phase == "blocked"
    assert blocked.step("tls.generate")["error_code"] == "synthetic_failure"

    retry = _installer(fake_layout)
    with pytest.raises(install_module.InstallError) as error:
        retry.run()
    assert error.value.blocked is True
    assert retry.calls == []
    assert retry.state.phase == "blocked"

    reopened = _installer(fake_layout)
    result = reopened.run(retry_blocked=True)
    assert result["result"] == "installed"
    # Already-succeeded steps are never re-run; only the reopened remainder runs.
    assert "resources.verify" not in reopened.calls
    saved = state_module.InstallState.load(fake_layout.state_file)
    assert saved.phase == "complete"


def test_interrupted_running_step_blocks_until_operator_reopens(fake_layout):
    fresh = state_module.InstallState.fresh(state_module.new_install_id(), "test")
    fresh.begin_step("resources.verify")
    fresh.finish_step("resources.verify", True)
    fresh.begin_step("dirs.create")
    fresh.save(fake_layout.state_file)

    installer = _installer(fake_layout)
    with pytest.raises(install_module.InstallError) as error:
        installer.run()
    assert error.value.blocked is True
    saved = state_module.InstallState.load(fake_layout.state_file)
    assert saved.phase == "unknown_outcome"
    assert saved.step("dirs.create")["error_code"] == state_module.ERROR_STATE_UNKNOWN_OUTCOME

    reopened = _installer(fake_layout)
    result = reopened.run(retry_blocked=True)
    assert result["result"] == "installed"
    assert reopened.calls == [
        "dirs.create", "secrets.generate", "tls.generate", "pg.cluster.init",
        "db.initialize.identity", "db.initialize.runtime", "db.initialize.scheduler",
        "db.initialize.model", "identity.bootstrap", "config.publish",
    ]


def test_fresh_state_is_not_written_into_foreign_directory(tmp_path, monkeypatch):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("user data", encoding="utf-8")
    layout = layout_module.Layout(data_dir=foreign)
    monkeypatch.setattr(layout, "require_resources", lambda: None)
    installer = _installer(layout)
    with pytest.raises(layout_module.LayoutError) as error:
        installer.run()
    assert error.value.code == "data_dir_unowned"
    assert not layout.state_file.exists()
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "user data"


def test_release_version_comes_from_launcher_manifest():
    version = install_module.release_version()
    assert isinstance(version, str) and version
    assert " " not in version


def test_platform_summary_reports_supported_target():
    summary = install_module.platform_summary()
    assert summary["system"] and summary["machine"]
    assert summary["supported"] is (summary["system"] == "Darwin" and summary["machine"] == "arm64")
