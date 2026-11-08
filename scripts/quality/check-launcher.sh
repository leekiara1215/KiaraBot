#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root/launcher"

cargo_bin="${CARGO:-cargo}"
command -v "$cargo_bin" >/dev/null 2>&1 || {
  echo 'cargo is required by check-launcher (Rust stable 1.99.x; see docs/spec/toolchain.md)' >&2
  exit 1
}

echo 'launcher: cargo fmt --check'
"$cargo_bin" fmt --check
echo 'launcher: cargo clippy --workspace --all-targets --locked -- -D warnings'
"$cargo_bin" clippy --workspace --all-targets --locked -- -D warnings
echo 'launcher: cargo test --workspace --locked'
"$cargo_bin" test --workspace --locked
echo 'launcher: all checks passed'
