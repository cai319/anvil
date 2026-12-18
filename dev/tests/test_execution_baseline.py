"""#468: execution baseline capture (scheduler tick, queries, context, APIs)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts.benchmarks import execution_baseline as baseline  # noqa: E402

pytest.importorskip("anvil.graph")

BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "results"
    / "execution-baseline.json"
)


def test_run_baseline_captures_required_metrics(tmp_path):
    report = baseline.run_baseline(
        seed_runs=4, seed_steps=12, samples=1, warmup=0,
        workdir=tmp_path / "baseline")

    assert report["meta"]["ticket"] == 468
    assert report["meta"]["seed"]["runs"] == 4
    assert report["meta"]["seed"]["steps"] == 12
    assert report["meta"]["seed"]["digest"]

    tick = report["scheduler_tick"]
    assert tick["tick"]["count"] == 1
    assert tick["tick"]["p95_ms"] >= 0.0
    assert tick["queries"]["count"] == 1
    assert tick["queries"]["p50"] > 0.0
    assert "advance.advance_workflows" in tick["phases"]

    context = report["context_assembly"]
    assert context["duration"]["count"] == 1
    assert context["duration"]["p50_ms"] >= 0.0
    assert context["queries"]["count"] == 1
    assert context["queries"]["p50"] > 0.0
    assert context["chars"]["last"] > 0

    apis = report["read_apis"]["apis"]
    assert {
        "GET /api/v1/tasks",
        "GET /api/v1/tasks/{id}",
        "GET /api/v1/runs",
        "GET /api/v1/workflows/{wid}/slices",
        "GET /api/v1/system/invariants",
    } <= set(apis)
    for summary in apis.values():
        assert summary["count"] == 1
        assert summary["p50_ms"] >= 0.0
    assert report["read_apis"]["overall"]["count"] >= 5

    audit = report["invariant_audit"]
    assert audit["duration"]["count"] == 1
    assert audit["queries"]["p50"] > 0.0
    assert audit["ok"] is True
    assert audit["total"] == 0


def test_committed_baseline_snapshot_is_complete():
    assert BASELINE_PATH.exists(), f"missing baseline snapshot: {BASELINE_PATH}"
    report = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))

    assert report["meta"]["ticket"] == 468
    assert report["meta"]["seed"]["runs"] > 0
    assert report["meta"]["seed"]["digest"]
    assert report["scheduler_tick"]["tick"]["count"] > 0
    assert report["scheduler_tick"]["queries"]["mean"] > 0.0
    assert report["context_assembly"]["duration"]["count"] > 0
    assert report["context_assembly"]["queries"]["mean"] > 0.0
    assert report["context_assembly"]["chars"]["last"] > 0
    assert report["read_apis"]["overall"]["count"] > 0
    assert "GET /api/v1/system/invariants" in report["read_apis"]["apis"]
    assert report["invariant_audit"]["duration"]["count"] > 0
    assert report["invariant_audit"]["queries"]["mean"] > 0.0
    assert report["invariant_audit"]["ok"] is True


def test_compare_baseline_flags_regressions_beyond_tolerance():
    baseline_report = {
        "scheduler_tick": {
            "tick": {"p95_ms": 10.0}, "queries": {"mean": 50.0}},
        "context_assembly": {
            "duration": {"p95_ms": 20.0}, "queries": {"mean": 30.0}},
        "read_apis": {"overall": {"p95_ms": 40.0}},
        "invariant_audit": {
            "duration": {"p95_ms": 5.0}, "queries": {"mean": 25.0}},
    }
    current_same = json.loads(json.dumps(baseline_report))
    same = baseline.compare_baseline(
        current_same, baseline_report, tolerance=0.5)
    assert same["ok"] is True
    assert same["regressions"] == []

    current_slow = json.loads(json.dumps(baseline_report))
    current_slow["scheduler_tick"]["tick"]["p95_ms"] = 25.0
    current_slow["scheduler_tick"]["queries"]["mean"] = 60.0
    compared = baseline.compare_baseline(
        current_slow, baseline_report, tolerance=0.5)
    assert compared["ok"] is False
    assert "scheduler_tick.tick.p95_ms" in compared["regressions"]
    # 60 / 50 = 1.2 within the 1.5x tolerance.
    assert "scheduler_tick.queries.mean" not in compared["regressions"]
    assert compared["deltas"]["scheduler_tick.tick.p95_ms"] == pytest.approx(
        2.5)


def test_compare_baseline_handles_zero_baseline():
    base = {
        "scheduler_tick": {
            "tick": {"p95_ms": 0.0}, "queries": {"mean": 0.0}},
        "context_assembly": {
            "duration": {"p95_ms": 0.0}, "queries": {"mean": 0.0}},
        "read_apis": {"overall": {"p95_ms": 0.0}},
        "invariant_audit": {
            "duration": {"p95_ms": 0.0}, "queries": {"mean": 0.0}},
    }
    current = json.loads(json.dumps(base))
    current["read_apis"]["overall"]["p95_ms"] = 1.0
    compared = baseline.compare_baseline(current, base, tolerance=0.5)
    assert compared["ok"] is False
    assert "read_apis.overall.p95_ms" in compared["regressions"]
