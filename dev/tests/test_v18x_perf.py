"""v1.8x #241: fixed-fixture performance gates.

The measured gate is opt-in (nightly / CI performance job) so the default test
suite stays fast: set ``ANVIL_PERF=1`` and select ``-m perf``::

    cd dev
    ANVIL_PERF=1 python3 -m pytest -m perf tests/test_v18x_perf.py

The fixture, repeat count and cache state are fixed inside
``scripts.benchmarks.v18x_perf`` (see its module docstring). Isolation has its
own independent gate in ``tests/test_v18x_isolation_gate.py``.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

# dev/tests/test_v18x_perf.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import v18x_perf as perf  # noqa: E402

PERF_REQUIRED = pytest.mark.skipif(
    os.environ.get("ANVIL_PERF") != "1",
    reason="performance gate: set ANVIL_PERF=1 (nightly/CI) to run",
)


def _fake_report(p95_by_metric: dict[str, float] | None = None,
                 leaks: int = 0) -> dict:
    p95_by_metric = p95_by_metric or {}
    metrics = {}
    for budget_name, budget in perf.BUDGETS_MS.items():
        metric = budget_name[: -len("_p95_ms")]
        metrics[metric] = {
            "p95_ms": p95_by_metric.get(metric, budget / 2.0)}
    return {
        "metrics": metrics,
        "budgets_ms": dict(perf.BUDGETS_MS),
        "isolation": {"leaks": leaks, "slices_checked": perf.SLICE_COUNT},
    }


# ---- fast checks (always run) --------------------------------------------


def test_plan_document_is_the_fixed_200_slice_fixture():
    plan = perf.plan_document()
    assert len(plan["cycles"]) == perf.CYCLES == 50
    total = sum(len(cycle["logical_steps"]) for cycle in plan["cycles"])
    assert total == perf.SLICE_COUNT == 200
    assert [c["cycle_key"] for c in plan["cycles"]][:2] == ["C000", "C001"]
    # Deterministic: same seed -> same plan every run.
    assert json.dumps(perf.plan_document(), sort_keys=True) == (
        json.dumps(plan, sort_keys=True))
    for cycle in plan["cycles"]:
        assert cycle["entry_logical_step_id"] == "impl"
        assert cycle["materials"] and cycle["materials"][0]["must_read"] is True
        assert cycle["slice_order"] == ["impl", "build", "review", "verify"]


def test_every_budget_has_a_rationale_and_positive_value():
    assert set(perf.BUDGETS_MS) == set(perf.BUDGET_RATIONALE)
    for name, value in perf.BUDGETS_MS.items():
        assert value > 0, name
        assert perf.BUDGET_RATIONALE[name], name


def test_gate_passes_when_all_p95_are_under_budget():
    gate = perf.evaluate_gate(_fake_report())
    assert all(gate.values()), gate
    assert set(gate) == {
        "cold_packet", "warm_packet", "spawn", "resume", "recovery",
        "rework", "isolation"}


def test_gate_fails_on_order_of_magnitude_regression():
    metrics = {name[: -len("_p95_ms")]: budget
               for name, budget in perf.BUDGETS_MS.items()}
    regressed = {metric: value * 10 for metric, value in metrics.items()}
    gate = perf.evaluate_gate(_fake_report(regressed))
    # Every measured gate fails at 10x its budget; nothing is silently waived.
    assert not any(value for name, value in gate.items() if name != "isolation")


def test_isolation_is_a_separate_gate_from_performance():
    # Perfect performance must not offset a leak.
    gate = perf.evaluate_gate(_fake_report(leaks=1))
    assert gate["isolation"] is False
    assert all(value for name, value in gate.items() if name != "isolation")


# ---- measured gates (ANVIL_PERF=1) ---------------------------------------


@pytest.mark.perf
@PERF_REQUIRED
def test_v18x_performance_gates_pass_on_fixed_fixture(tmp_path):
    report = perf.run_benchmarks(tmp_path / "perf.db")
    failed = {
        name: {
            "p95_ms": report["metrics"][name]["p95_ms"],
            "budget_ms": report["budgets_ms"][f"{name}_p95_ms"],
        }
        for name, ok in report["gate"].items()
        if not ok and name != "isolation"
    }
    assert not failed, json.dumps(
        {"failed": failed, "metrics": report["metrics"],
         "meta": report["meta"]}, indent=2)
    assert report["meta"]["fixture"]["slices"] == perf.SLICE_COUNT
    assert report["meta"]["fixture"]["cycles"] == perf.CYCLES
    assert report["meta"]["repeat_rounds"] == perf.REPEAT_ROUNDS
    assert report["meta"]["warmup_rounds"] == perf.WARMUP_ROUNDS
    # Every metric was sampled over all Slices for every measured round.
    expected = perf.SLICE_COUNT * perf.REPEAT_ROUNDS
    for name in ("cold_packet", "warm_packet", "rework"):
        assert report["metrics"][name]["count"] == expected, name
    for name in ("spawn", "resume", "recovery"):
        assert report["metrics"][name]["count"] == perf.SLICE_COUNT, name

    counts = report["counts"]
    assert counts["slices"] == counts["spawns"] == perf.SLICE_COUNT
    assert counts["cycles"] == perf.CYCLES
    assert counts["spawns_per_slice"] == 1.0
    assert counts["spawns_per_cycle"] == perf.SLICES_PER_CYCLE
    assert counts["resumes"] == perf.SLICE_COUNT
    assert counts["recovery_success_rate"] == 1.0
    assert counts["rework_rebuilds"] == perf.SLICE_COUNT * perf.REPEAT_ROUNDS
