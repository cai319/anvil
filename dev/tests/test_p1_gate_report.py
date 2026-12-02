"""v1.70 P1 gate report shape (#163 review item B10).

The archive must never imply that manual-only frontend checks were measured:
``gate.measured_all_pass`` covers measured criteria only, while first-load /
SSE->UI / request-count are listed under ``manual_pending`` with no numbers.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import p1_gate  # noqa: E402


def _fake_timing() -> dict:
    return {
        "scheduler_tick": {"tick": {"p95_ms": 10.0}},
        "read_apis": {"overall": {"p95_ms": 20.0}},
        "wake_delivery": {"wake_delivery": {"p95_ms": 30.0}},
    }


def test_gate_separates_measured_from_manual_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(p1_gate.seed_mod, "table_counts",
                        lambda _path: {"runs": 1, "steps": 1})
    monkeypatch.setattr(p1_gate.seed_mod, "content_digest", lambda _path: "digest")
    monkeypatch.setattr(p1_gate.timing_mod, "run_benchmarks",
                        lambda *a, **k: _fake_timing())
    monkeypatch.setattr(p1_gate, "idle_cpu_subprocess",
                        lambda *a, **k: {
                            "cpu_percent_single_core": 0.5, "pass": True})

    report = p1_gate.run_gate(
        seed_db=tmp_path / "seed.db", samples=1, warmup=0,
        idle_seconds=1, soak_minutes=None)

    gate = report["gate"]
    assert gate["measured_all_pass"] is True
    assert gate["manual_pending_excluded_from_pass"] is True
    assert gate["manual_pending_criteria"] == [
        "frontend_first_load_ms",
        "frontend_request_count",
        "frontend_sse_to_ui_ms",
    ]
    assert "frontend_first_load_ms" not in gate["measured_criteria"]
    for key in gate["manual_pending_criteria"]:
        criterion = report["criteria"][key]
        assert criterion["measured"] is False
        assert criterion["value"] is None
        assert criterion["pass"] is None
        assert report["manual_pending"][key]["measured"] is False
    assert report["manual_pending"]["frontend_request_count"]["status"] == "static"
    assert report["manual_pending"]["frontend_first_load_ms"]["status"] == "manual-only"
    assert report["manual_pending"]["frontend_sse_to_ui_ms"]["status"] == "manual-only"


def test_gate_measured_failure_only_considers_measured_criteria(
        tmp_path, monkeypatch):
    monkeypatch.setattr(p1_gate.seed_mod, "table_counts", lambda _path: {})
    monkeypatch.setattr(p1_gate.seed_mod, "content_digest", lambda _path: "digest")
    timing = _fake_timing()
    timing["scheduler_tick"]["tick"]["p95_ms"] = 999.0

    def _run(*_a, **_k):
        return timing

    monkeypatch.setattr(p1_gate.timing_mod, "run_benchmarks", _run)
    monkeypatch.setattr(p1_gate, "idle_cpu_subprocess",
                        lambda *a, **k: {
                            "cpu_percent_single_core": 0.5, "pass": True})

    report = p1_gate.run_gate(
        seed_db=tmp_path / "seed.db", samples=1, warmup=0,
        idle_seconds=1, soak_minutes=None)

    assert report["gate"]["measured_all_pass"] is False
    assert report["criteria"]["scheduler_tick_p95_ms"]["pass"] is False
    # Manual-only entries stay null regardless of the measured failure.
    assert report["criteria"]["frontend_first_load_ms"]["pass"] is None
