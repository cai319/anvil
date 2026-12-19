#!/usr/bin/env bash
# Frontend typecheck + unit tests.
#
# Works from the main checkout and from linked git worktrees:
# - prefers the checkout's own dev/frontend/node_modules;
# - otherwise symlinks the main checkout's node_modules into this worktree
#   (node resolution needs a local node_modules directory);
# - otherwise fails with the npm ci instruction.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT_DIR="$(cd "$DEV_DIR/.." && pwd)"
FRONTEND_DIR="$DEV_DIR/frontend"
NODE_MODULES="$FRONTEND_DIR/node_modules"

if [[ ! -d "$NODE_MODULES" ]]; then
  COMMON_GIT_DIR="$(git -C "$ROOT_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [[ -n "$COMMON_GIT_DIR" ]]; then
    MAIN_ROOT="$(dirname "$COMMON_GIT_DIR")"
    MAIN_NODE_MODULES="$MAIN_ROOT/dev/frontend/node_modules"
    if [[ -d "$MAIN_NODE_MODULES" ]]; then
      ln -s "$MAIN_NODE_MODULES" "$NODE_MODULES"
      echo "frontend-check.sh: linked node_modules from $MAIN_NODE_MODULES" >&2
    fi
  fi
fi
if [[ ! -d "$NODE_MODULES" ]]; then
  echo "frontend-check.sh: dev/frontend/node_modules missing; run: cd dev/frontend && npm ci" >&2
  exit 1
fi

TSC="$NODE_MODULES/.bin/tsc"
VITEST="$NODE_MODULES/.bin/vitest"
if [[ ! -x "$TSC" || ! -x "$VITEST" ]]; then
  echo "frontend-check.sh: tsc/vitest not found under $NODE_MODULES; run: cd dev/frontend && npm ci" >&2
  exit 1
fi

cd "$FRONTEND_DIR"
OPENAPI_TYPES="$NODE_MODULES/.bin/openapi-typescript"
OPENAPI_BASELINE="$DEV_DIR/contracts/openapi_baseline.json"
if [[ -x "$OPENAPI_TYPES" && -f "$OPENAPI_BASELINE" ]]; then
  echo "frontend-check.sh: generated API types drift check" >&2
  TMP_SCHEMA="$(mktemp "${TMPDIR:-/tmp}/anvil-schema.XXXXXX.d.ts")"
  trap 'rm -f "$TMP_SCHEMA"' EXIT
  "$OPENAPI_TYPES" "$OPENAPI_BASELINE" -o "$TMP_SCHEMA" >/dev/null 2>&1
  if ! diff -u "$FRONTEND_DIR/src/api/schema.d.ts" "$TMP_SCHEMA" >&2; then
    echo "frontend-check.sh: src/api/schema.d.ts drifted from OpenAPI baseline; run dev/.venv/bin/python dev/scripts/sync_openapi.py" >&2
    exit 1
  fi
  rm -f "$TMP_SCHEMA"
  trap - EXIT
fi
echo "frontend-check.sh: tsc --noEmit" >&2
"$TSC" --noEmit
echo "frontend-check.sh: vitest run" >&2
"$VITEST" run "$@"
