#!/usr/bin/env bash
# Local entry point for the #492 CI quality gates: drift checks, model/fault
# interleavings, regression coverage audit, flaky/shard governance and the
# fixed perf/soak gate. Mirrors the CI "quality" job.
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

echo "quality-gate.sh: drift checks" >&2
PYTHON="$PYTHON_BIN" "$PYTHON_BIN" "$DEV_DIR/scripts/check_drift.py"

echo "quality-gate.sh: model interleaving and fault-injection suite" >&2
"$DEV_DIR/scripts/test.sh" -q \
  tests/runtime_model/test_random_interleavings.py \
  tests/runtime_model/test_fault_injection_quality.py \
  tests/runtime_model/test_harness.py \
  tests/test_quality_gates_contract.py \
  tests/test_test_sharding.py \
  tests/test_flaky_governance.py \
  tests/test_perf_soak_gate.py \
  tests/test_regression_coverage_audit.py

echo "quality-gate.sh: historical bug -> regression coverage audit" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.check_regression_coverage --check)

echo "quality-gate.sh: flaky quarantine governance" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.flaky_governance --check)

echo "quality-gate.sh: test shard partition" >&2
(cd "$DEV_DIR" && "$PYTHON_BIN" -m scripts.test_shard --check)

echo "quality-gate.sh: fixed perf/soak gate" >&2
PYTHON="$PYTHON_BIN" "$PYTHON_BIN" "$DEV_DIR/scripts/check_perf_gate.py"
