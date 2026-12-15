#!/usr/bin/env bash
# Unified backend test entrypoint.
#
# Works from the main checkout and from linked git worktrees:
# - prefers the checkout's own dev/.venv;
# - otherwise falls back to the main checkout's dev/.venv;
# - otherwise falls back to python3.
#
# It always runs from dev/ (pytest.ini lives there) and puts the current
# checkout's backend/agentcli first on PYTHONPATH, so a worktree tests its
# own code rather than the editable install in the main checkout.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT_DIR="$(cd "$DEV_DIR/.." && pwd)"

PYTHON_BIN="${PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "$DEV_DIR/.venv/bin/python" ]]; then
    PYTHON_BIN="$DEV_DIR/.venv/bin/python"
  else
    COMMON_GIT_DIR="$(git -C "$ROOT_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    if [[ -n "$COMMON_GIT_DIR" ]]; then
      MAIN_ROOT="$(dirname "$COMMON_GIT_DIR")"
      if [[ -x "$MAIN_ROOT/dev/.venv/bin/python" ]]; then
        PYTHON_BIN="$MAIN_ROOT/dev/.venv/bin/python"
      fi
    fi
  fi
fi
if [[ -z "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

export PYTHONPATH="$DEV_DIR/backend:$DEV_DIR/agentcli${PYTHONPATH:+:$PYTHONPATH}"
# CLI mock-backend contract tests hit loopback; bypass system/global proxies.
export NO_PROXY="${NO_PROXY:+$NO_PROXY,}127.0.0.1,localhost"
export no_proxy="$NO_PROXY"
echo "test.sh: python=$PYTHON_BIN dev=$DEV_DIR" >&2
cd "$DEV_DIR"
exec "$PYTHON_BIN" -m pytest "$@"
