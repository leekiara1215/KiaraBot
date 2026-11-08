"""pytest fixtures for the desktop stack tooling.

All unit tests are local-only: no network, no real service startup. Tests that
need the built stack (Rust launcher, real binaries) are marked ``slow`` and are
skipped unless ``KIARABOT_DESKTOP_SLOW=1`` is set.
"""

import os
from pathlib import Path
import sys

import pytest

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parents[1]
sys.path.insert(0, str(DESKTOP_DIR))

OPENSSL = REPO_ROOT / "build/openssl-3.5.0-install/bin/openssl"
PG_BIN = REPO_ROOT / "build/pg-16.4-install/bin"
LAUNCHER = REPO_ROOT / "build/lt-lead/debug/kiarabot-launcher"

RUN_SLOW = os.environ.get("KIARABOT_DESKTOP_SLOW") == "1"


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: requires built resources or real processes")


def pytest_collection_modifyitems(config, items):
    if RUN_SLOW:
        return
    skip_slow = pytest.mark.skip(reason="set KIARABOT_DESKTOP_SLOW=1 to run integration tests")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)


@pytest.fixture(scope="session")
def repo_root():
    return REPO_ROOT


@pytest.fixture(scope="session")
def openssl():
    if not OPENSSL.is_file():
        pytest.skip("bundled OpenSSL is missing")
    return OPENSSL


@pytest.fixture
def desktop_layout(tmp_path):
    """An isolated, fully owned data directory bound to the real repo resources."""
    import layout as layout_module

    return layout_module.Layout(data_dir=tmp_path / "desktop")
