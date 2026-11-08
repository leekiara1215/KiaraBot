"""Real-stack integration test (slow): install -> start -> login -> panel -> stop.

Skipped by default because it starts the five real services plus the private
PostgreSQL cluster. Run with ``KIARABOT_DESKTOP_SLOW=1``:

    KIARABOT_DESKTOP_SLOW=1 .venv/bin/python -m pytest scripts/desktop/tests -q

The data directory is created under a short temporary prefix because PostgreSQL
bounds Unix socket path length.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
CLI = DESKTOP_DIR / "kiarabot.py"


@pytest.fixture
def short_data_directory():
    directory = tempfile.mkdtemp(prefix="kbd-", dir="/tmp")
    try:
        yield Path(directory)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def run_cli(arguments, timeout=600):
    return subprocess.run(
        [sys.executable, str(CLI)] + list(arguments),
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(DESKTOP_DIR),
        env={key: value for key, value in os.environ.items() if not key.startswith("PG")},
    )


@pytest.mark.slow
def test_install_start_status_stop_cycle(short_data_directory):
    data_dir = str(short_data_directory)
    install = run_cli(["install", "--json", "--data-dir", data_dir])
    assert install.returncode == 0, install.stderr
    document = json.loads(install.stdout)
    assert document["result"] in ("installed", "already_installed")
    assert document["state"]["phase"] == "complete"
    assert (short_data_directory / "install-state.json").is_file()

    second = run_cli(["install", "--json", "--data-dir", data_dir])
    assert second.returncode == 0
    assert json.loads(second.stdout)["result"] == "already_installed"

    start = run_cli(["start", "--json", "--data-dir", data_dir])
    try:
        assert start.returncode == 0, start.stderr
        started = json.loads(start.stdout)
        assert started["result"] == "started"
        assert started["services"]["control"]["probe_ready"] is True
        assert started["services"]["gateway"]["ready"] is True

        status = run_cli(["status", "--json", "--data-dir", data_dir])
        assert status.returncode == 0
        runtime = json.loads(status.stdout)["runtime"]
        assert runtime["running"] is True
        assert all(service["probe_ready"] for service in runtime["services"].values())
        assert runtime["services"]["runtime"]["bridge_port"] > 0

        doctor = run_cli(["doctor", "--json", "--data-dir", data_dir])
        assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    finally:
        stop = run_cli(["stop", "--json", "--data-dir", data_dir])
        assert stop.returncode == 0, stop.stderr
        assert json.loads(stop.stdout)["postgres_running"] is False

    final = run_cli(["status", "--json", "--data-dir", data_dir])
    assert final.returncode == 0
    final_runtime = json.loads(final.stdout)["runtime"]
    assert final_runtime["running"] is False


@pytest.mark.slow
def test_smoke_command_reports_every_stage(short_data_directory):
    reply = run_cli(["smoke", "--json", "--data-dir", str(short_data_directory)])
    document = json.loads(reply.stdout)
    checks = {entry["check"]: entry for entry in document["checks"]}
    for name in ("install", "start", "panel.index", "control.login", "control.health",
                 "gateway.websocket_upgrade", "stop", "cleanup.residual"):
        assert name in checks, (name, sorted(checks))
        assert checks[name]["ok"], (name, checks[name])
    assert document["ok"] is True
    assert reply.returncode == 0
