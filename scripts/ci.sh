#!/usr/bin/env bash
#
# Local CI gate — offline stage-ledger checks plus the Rust checks from the
# manual-only .github/workflows/ci.yml.
#
# Run this before pushing to main:
#
#     ./scripts/ci.sh
#
# Requires Python 3.10+ (standard library), the pinned Rust 1.91.0 toolchain and
# `protoc` on PATH — lance-encoding's build.rs generates Rust from .proto:
#   macOS:  brew install protobuf
#   Debian: apt-get install -y protobuf-compiler
#
# Exit code is non-zero on the first failing step.

set -euo pipefail

# Run from the repo root regardless of where the script is invoked.
cd "$(dirname "$0")/.."

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "ERROR: the stage ledger tests require Python 3.10+ (python3 on PATH)." >&2
  exit 1
fi

echo "==> offline stage ledger tests"
python3 -B benchmarks/stage_ledger/test_ledger.py

if ! command -v protoc >/dev/null 2>&1; then
  echo "ERROR: protoc not found on PATH — lance-encoding's build.rs needs it." >&2
  echo "  macOS:  brew install protobuf" >&2
  echo "  Debian: apt-get install -y protobuf-compiler" >&2
  exit 1
fi

echo "==> cargo fmt --all --check"
cargo fmt --all --check

echo "==> cargo clippy --workspace --all-targets -- -D warnings"
cargo clippy --workspace --all-targets -- -D warnings

echo "==> cargo test --workspace"
cargo test --workspace

echo "==> cargo doc --workspace --no-deps (warnings = errors)"
RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps

echo
echo "OK: local CI gate passed — safe to push."
