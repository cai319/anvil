#!/usr/bin/env bash
# Single repeatable entry point for the deterministic acceptance baseline (#411).
#
# Runs the curated suites in dev/contracts/acceptance_baseline.json and prints
# the coverage checklist (areas ①-⑤) plus a result summary. No real CLI,
# model call, or external network is required. Works from the main checkout and
# from linked git worktrees.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON:-python3}"
exec "$PYTHON_BIN" "$SCRIPT_DIR/verify_acceptance.py" "$@"
