#!/usr/bin/env bash
# Fast contract + quality guardrail for API/model/OpenAPI and quality gates.
#
# Runs:
# - drift checks from dev/contracts/drift_checks.json (#492/#493):
#   contract (OpenAPI digest/breaking/generated docs/client),
#   schema, vocab, SSE, CLI, canonical-name, dependency, state-writer,
#   docs (user guide defaults/flags, CLI docs, frozen notes, local docs digest,
#   state-machine/generated docs freshness);
# - automatic historical bug -> regression coverage audit (#492);
# - flaky quarantine governance and deterministic shard partition checks;
# - fixed perf/soak gate against committed baselines (#492);
# - frontend typecheck/tests.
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

echo "check-contracts.sh: drift checks (contract/schema/vocab/SSE/CLI/canonical-name/dependency/state-writer/docs)" >&2
PYTHON="$PYTHON_BIN" "$PYTHON_BIN" "$DEV_DIR/scripts/check_drift.py"

echo "check-contracts.sh: historical bug -> regression coverage audit" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.check_regression_coverage --check)

echo "check-contracts.sh: flaky quarantine governance" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.flaky_governance --check)

echo "check-contracts.sh: test shard partition check" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.test_shard --check)

echo "check-contracts.sh: fixed perf/soak gate" >&2
PYTHON="$PYTHON_BIN" "$PYTHON_BIN" "$DEV_DIR/scripts/check_perf_gate.py"

echo "check-contracts.sh: frontend checks" >&2
"$SCRIPT_DIR/frontend-check.sh"
