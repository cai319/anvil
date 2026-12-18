#!/usr/bin/env bash
# Fast contract guardrail for API/model/OpenAPI changes.
#
# Runs the checks that otherwise only show up in the full (~45 min) CI backend
# job, plus the frontend typecheck/tests:
# - OpenAPI digest sync check
# - OpenAPI additive/breaking classification gate (#485)
# - generated API reference / module architecture / CONFIG / client drift checks
# - import layering lint
# - OpenAPI/model/task-contract tests
# - frontend tsc + vitest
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

echo "check-contracts.sh: OpenAPI digest check" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/sync_openapi.py" --check

echo "check-contracts.sh: OpenAPI breaking-change classification" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/check_openapi_breaking.py"

echo "check-contracts.sh: generated API docs drift check" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/gen_api_docs.py" --check

echo "check-contracts.sh: generated module docs drift check" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/gen_module_docs.py" --check

echo "check-contracts.sh: generated CONFIG docs drift check" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/gen_config_docs.py" --check

echo "check-contracts.sh: generated frontend API client drift check" >&2
"$PYTHON_BIN" "$DEV_DIR/scripts/gen_api_client.py" --check

echo "check-contracts.sh: import layering lint" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.import_lint)

echo "check-contracts.sh: contract tests" >&2
"$DEV_DIR/scripts/test.sh" \
  tests/test_import_lint.py \
  tests/test_openapi_contract.py \
  tests/test_openapi_change_contract.py \
  tests/test_api_docs_generation.py \
  tests/test_module_docs_generation.py \
  tests/test_config_docs_generation.py \
  tests/test_api_models_split.py \
  tests/test_canonical_contract.py \
  tests/api/test_task_api_split.py \
  -q

echo "check-contracts.sh: frontend checks" >&2
"$SCRIPT_DIR/frontend-check.sh"
