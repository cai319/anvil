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


def _profile(chars: float = 500.0, tokens: float = 180.0,
             queries: float = 45.0) -> dict:
    return {
        "packet_chars": {"mean": chars},
        "packet_tokens": {"mean": tokens},
        "assembly_queries": {"mean": queries},
    }


def _fake_report(p95_by_metric: dict[str, float] | None = None,
                 leaks: int = 0,
                 profile: dict | None = None) -> dict:
    p95_by_metric = p95_by_metric or {}
    metrics = {}
    for budget_name, budget in perf.BUDGETS_MS.items():
        metric = budget_name[: -len("_p95_ms")]
        metrics[metric] = {
            "p95_ms": p95_by_metric.get(metric, budget / 2.0)}
    profile = profile or _profile()
    return {
        "metrics": metrics,
        "context_packet": {
            "baseline": dict(perf.CONTEXT_PACKET_BASELINE),
            "targets": dict(perf.CONTEXT_PACKET_TARGETS),
            "metrics": profile,
            "gate": perf.evaluate_context_packet_gate(metrics, profile),
        },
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
        "rework", "packet_size", "token_cost", "assembly_queries",
        "assembly_time", "isolation"}


def test_gate_fails_on_order_of_magnitude_regression():
    metrics = {name[: -len("_p95_ms")]: budget
               for name, budget in perf.BUDGETS_MS.items()}
    regressed = {metric: value * 10 for metric, value in metrics.items()}
    gate = perf.evaluate_gate(_fake_report(regressed))
    # Every measured timing gate fails at 10x its budget; nothing is waived.
    for metric in metrics:
        assert gate[metric] is False, metric
    assert gate["assembly_time"] is False
    assert gate["isolation"] is True
    # Deterministic Context Packet profile regressions fail independently of
    # machine timing.
    oversized = _fake_report(
        profile=_profile(chars=10_000.0, tokens=4_000.0, queries=500.0))
    profile_gate = perf.evaluate_gate(oversized)
    assert profile_gate["packet_size"] is False
    assert profile_gate["token_cost"] is False
    assert profile_gate["assembly_queries"] is False
    assert profile_gate["cold_packet"] is True


def test_context_packet_targets_rationale_and_boundaries():
    baseline = perf.CONTEXT_PACKET_BASELINE
    targets = perf.CONTEXT_PACKET_TARGETS
    assert set(perf.CONTEXT_PACKET_TARGET_RATIONALE) == set(targets)
    for name, value in baseline.items():
        assert value > 0, name
    for name, value in targets.items():
        assert value > 0, name
        assert perf.CONTEXT_PACKET_TARGET_RATIONALE[name], name
    # Size/token ceilings allow at most 5% growth; query target cuts >=35%.
    assert targets["packet_chars_mean_max"] <= (
        baseline["packet_chars_mean"] * 1.05)
    assert targets["packet_tokens_mean_max"] <= (
        baseline["packet_tokens_mean"] * 1.05)
    assert targets["assembly_queries_mean_max"] <= (
        baseline["assembly_queries_mean"] * 0.65)
    assert targets["cold_packet_p95_ms_max"] == (
        perf.BUDGETS_MS["cold_packet_p95_ms"])

    # Each metric fails its own boolean when pushed over the target.
    at_target = _profile(
        chars=targets["packet_chars_mean_max"],
        tokens=targets["packet_tokens_mean_max"],
        queries=targets["assembly_queries_mean_max"])
    metrics = {"cold_packet": {"p95_ms": targets["cold_packet_p95_ms_max"]}}
    assert all(perf.evaluate_context_packet_gate(metrics, at_target).values())
    for key, profile in (
            ("packet_size", _profile(chars=targets["packet_chars_mean_max"] + 1)),
            ("token_cost", _profile(tokens=targets["packet_tokens_mean_max"] + 1)),
            ("assembly_queries", _profile(
                queries=targets["assembly_queries_mean_max"] + 1))):
        assert perf.evaluate_context_packet_gate(metrics, profile)[key] is False
    slow = {"cold_packet": {"p95_ms": (
        targets["cold_packet_p95_ms_max"] * 2.0)}}
    assert perf.evaluate_context_packet_gate(slow, at_target)[
        "assembly_time"] is False


def test_isolation_is_a_separate_gate_from_performance():
    # Perfect performance must not offset a leak.
    gate = perf.evaluate_gate(_fake_report(leaks=1))
    assert gate["isolation"] is False
    assert all(value for name, value in gate.items() if name != "isolation")


def test_isolated_runtime_data_redirects_and_restores(tmp_path, monkeypatch):
    from anvil import config

    workspace = tmp_path / "workspace"
    agents = workspace / "agents"
    (agents / "developer").mkdir(parents=True)
    (agents / "developer" / "MEMORY.md").write_text(
        "workspace memory\n" * 100, encoding="utf-8")
    monkeypatch.setattr(config, "DATA_DIR", workspace)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setenv("ANVIL_DATA_DIR", str(workspace))
    monkeypatch.setenv("ANVIL_AGENTS_DIR", str(agents))

    with perf._isolated_runtime_data() as isolated:
        assert config.DATA_DIR == isolated
        assert config.AGENTS_DIR == isolated / "agents"
        assert not (config.AGENTS_DIR / "developer" / "MEMORY.md").exists()
        assert os.environ["ANVIL_DATA_DIR"] == str(isolated)
        assert os.environ["ANVIL_AGENTS_DIR"] == str(isolated / "agents")

    assert config.DATA_DIR == workspace
    assert config.AGENTS_DIR == agents
    assert os.environ["ANVIL_DATA_DIR"] == str(workspace)
    assert os.environ["ANVIL_AGENTS_DIR"] == str(agents)


def test_run_benchmarks_ignores_workspace_role_memory(
        tmp_path, monkeypatch):
    from anvil import config

    workspace = tmp_path / "workspace"
    agents = workspace / "agents"
    (agents / "developer").mkdir(parents=True)
    (agents / "developer" / "MEMORY.md").write_text(
        "WORKSPACE-MEMORY-MARKER " * 300, encoding="utf-8")
    monkeypatch.setattr(config, "DATA_DIR", workspace)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setenv("ANVIL_DATA_DIR", str(workspace))
    monkeypatch.setenv("ANVIL_AGENTS_DIR", str(agents))

    report = perf.run_benchmarks(
        tmp_path / "isolated-perf.db", cycles=2, repeats=1, warmup=0)
    assert report["meta"]["runtime_data_isolated"] is True
    chars_mean = report["context_packet"]["metrics"]["packet_chars"]["mean_ms"]
    # The workspace memory alone is >7000 chars; without isolation every
    # packet would include it (or its 2KB header) and blow past this bound.
    assert chars_mean < 2000.0, chars_mean
    assert config.AGENTS_DIR == agents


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

    # #483: 200-Slice packet size / token cost / query count profile compared
    # to the committed baseline and agreed targets.
    context = report["context_packet"]
    assert context["baseline"] == perf.CONTEXT_PACKET_BASELINE
    assert context["targets"] == perf.CONTEXT_PACKET_TARGETS
    assert all(context["gate"].values()), context
    for metric in ("packet_chars", "packet_tokens", "assembly_queries"):
        assert context["metrics"][metric]["count"] == perf.SLICE_COUNT, metric
    assert context["comparison"]["assembly_queries_reduction_pct"] >= 35.0
    assert context["comparison"]["packet_chars_ratio"] <= 1.0
    assert context["comparison"]["packet_tokens_ratio"] <= 1.0
    # The new deterministic gate keys are part of the top-level gate map.
    assert {"packet_size", "token_cost", "assembly_queries",
            "assembly_time"} <= set(report["gate"])

    counts = report["counts"]
    assert counts["slices"] == counts["spawns"] == perf.SLICE_COUNT
    assert counts["cycles"] == perf.CYCLES
    assert counts["spawns_per_slice"] == 1.0
    assert counts["spawns_per_cycle"] == perf.SLICES_PER_CYCLE
    assert counts["resumes"] == perf.SLICE_COUNT
    assert counts["recovery_success_rate"] == 1.0
    assert counts["rework_rebuilds"] == perf.SLICE_COUNT * perf.REPEAT_ROUNDS
