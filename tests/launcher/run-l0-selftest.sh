#!/usr/bin/env bash
# W4-01 L0 PoC smoke: run the Tauri desktop-shell self-test and validate the
# result document.
#
# Preconditions: the local target stack + same-origin gateway are running at
# https://localhost:8443 and the instance CA is trusted by the system account
# running the WebView (the shell performs real TLS and never disables checks).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT/launcher/desktop"

export RUSTUP_HOME="${RUSTUP_HOME:-$REPO_ROOT/build/rust-home}"
export CARGO_HOME="${CARGO_HOME:-$REPO_ROOT/build/cargo-home}"
export PATH="$CARGO_HOME/bin:$PATH"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/build/tauri-target}"

RESULT="$REPO_ROOT/data/desktop/run/l0-selftest.json"
rm -f "$RESULT"

set +e
cargo run --quiet -- --self-test
APP_EXIT=$?
set -e

if [[ ! -f "$RESULT" ]]; then
  echo "FAIL: the self-test did not write $RESULT (app exit $APP_EXIT)" >&2
  exit 1
fi

python3 - "$RESULT" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    report = json.load(handle)

required = [
    "outcome", "gateway_url", "webview_loaded", "login", "me",
    "list_read", "websocket", "errors", "started_at", "elapsed_ms",
]
missing = [key for key in required if key not in report]
if missing:
    raise SystemExit("l0-selftest report is missing fields: " + ", ".join(missing))

for key in ("login", "me", "list_read"):
    if not isinstance(report[key], dict) or not isinstance(report[key].get("status"), int):
        raise SystemExit(f"l0-selftest {key} must be an object with an integer status")
websocket = report["websocket"]
if not isinstance(websocket, dict) or not isinstance(websocket.get("status"), str):
    raise SystemExit("l0-selftest websocket must be an object with a status")
if report["outcome"] not in ("passed", "failed", "blocked"):
    raise SystemExit("l0-selftest outcome is invalid: " + repr(report["outcome"]))

if report["outcome"] != "passed":
    print("l0-selftest outcome:", report["outcome"], "errors:", report["errors"])
    raise SystemExit(1)
if websocket.get("session_ready") is not True:
    raise SystemExit("l0-selftest websocket did not reach SESSION_READY")

print(
    "l0-selftest passed: login", report["login"]["status"],
    "me", report["me"]["status"],
    "list_read", report["list_read"]["status"],
    "websocket", websocket.get("channel"),
)
PY
