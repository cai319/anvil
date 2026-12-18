"""#491: SLO baseline capture, comparison and threshold alerts."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from anvil import config, slo_metrics  # noqa: E402
from scripts.benchmarks import slo_baseline  # noqa: E402

BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "results" / "slo-baseline.json"
)


def test_extract_baseline_metrics_covers_required_sections():
    snapshot = slo_metrics.snapshot()
    metrics = slo_metrics.extract_baseline_metrics(snapshot)
    for key in (
        "scheduler_tick_p95_ms",
        "scheduler_phase_failures",
        "recovery_success_rate",
        "recovery_mttr_avg_seconds",
        "lease_fence_violations",
        "human_wait_open_total",
        "human_wait_max_age_hours",
        "context_packet_p95_ms",
        "context_packet_avg_chars",
        "context_packet_avg_tokens",
        "queue_delivery_depth",
        "queue_delivery_oldest_wait_seconds",
        "frontend_p95_ms",
        "frontend_error_rate",
    ):
        assert key in metrics, key


def test_compare_baseline_flags_latency_regression_and_success_drop():
    base = {
        "scheduler_tick_p95_ms": 10.0,
        "recovery_success_rate": 0.8,
        "context_packet_avg_tokens": 1000.0,
        "lease_fence_violations": 0.0,
        "queue_delivery_depth": 5.0,
    }
    same = slo_metrics.compare_baseline(dict(base), base, tolerance=0.5)
    assert same["ok"] is True
    assert same["regressions"] == []

    current = dict(base)
    current["scheduler_tick_p95_ms"] = 25.0       # 2.5x > 1.5x tolerance
    current["recovery_success_rate"] = 0.2       # dropped below 1 - tol
    current["lease_fence_violations"] = 1.0      # zero baseline, positive now
    compared = slo_metrics.compare_baseline(current, base, tolerance=0.5)
    assert compared["ok"] is False
    assert "scheduler_tick_p95_ms" in compared["regressions"]
    assert "recovery_success_rate" in compared["regressions"]
    assert "lease_fence_violations" in compared["regressions"]
    assert compared["deltas"]["scheduler_tick_p95_ms"] == pytest.approx(2.5)
    assert compared["deltas"]["recovery_success_rate"] == pytest.approx(0.25)


def test_threshold_alerts_cover_recovery_lease_wait_context_and_queue(
        tmp_path, monkeypatch):
    from anvil.db import connect
    from anvil.services import leases
    from anvil.util import ConflictError

    slo_metrics.reset()
    monkeypatch.setattr(config, "SLO_RECOVERY_SUCCESS_RATE_MIN", 0.9)
    monkeypatch.setattr(config, "SLO_CONTEXT_PACKET_MAX_TOKENS", 10)
    monkeypatch.setattr(config, "SLO_QUEUE_MAX_WAIT_SECONDS", 0.001)
    try:
        slo_metrics.note_recovery_attempt(kind="step", cause="auto_retry")
        slo_metrics.note_recovery_failed(kind="step", cause="auto_retry")
        slo_metrics.note_context_packet(
            path="context_packet", duration_ms=5.0, chars=200, tokens=120)
        slo_metrics.note_lease("fence_violation", resource_type="step",
                               resource_key="W:S", kind="fence_mismatch")
        conn = connect(str(tmp_path / "alerts.db"))
        try:
            now = slo_metrics.now_iso()
            old = "2020-01-01T00:00:00+00:00"
            later = "2020-01-01T02:00:00+00:00"
            conn.execute(
                "INSERT INTO tasks (id,title,status,created_at,updated_at) "
                "VALUES ('T1','t','todo',?,?)", (now, now))
            conn.execute(
                "INSERT INTO workflows (id,task_id,definition_json,status,"
                "created_at,updated_at) VALUES ('W1','T1','{}','running',?,?)",
                (old, old))
            conn.execute(
                "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,"
                "status,recovery_count,updated_at) VALUES "
                "('W1','S1','a','dev','approved',1,?)", (old,))
            conn.execute(
                "INSERT INTO runs (id,role_slug,task_id,status,started_at,"
                "ended_at,recovery_count,recovery_of_run_id) VALUES "
                "('R0','dev','T1','failed',?,?,0,NULL),('R1','dev','T1','completed',?,?,1,'R0')",
                (old, old, old, later))
            conn.execute(
                "INSERT INTO human_todos (id,object_type,object_id,action,kind,"
                "state,blocking,title,created_at,updated_at) VALUES "
                "('H1','task','T1','review','l1_gate','open',1,'r',?,?)",
                (old, old))
            conn.execute(
                "INSERT INTO run_deliveries (run_id, role_slug, task_id, status, "
                "enqueued_at, updated_at) VALUES ('R9','dev','T1','queued',?,?)",
                (old, old))
            conn.commit()
            slo = slo_metrics.snapshot(conn=conn)
        finally:
            conn.close()
        codes = {alert["code"] for alert in slo["alerts"]}
        assert "recovery_success_rate_low" in codes
        assert "recovery_mttr_high" in codes
        assert "lease_fence_violations" in codes
        assert "human_wait_long" in codes
        assert "context_packet_large" in codes
        assert "queue_wait_long" in codes
        # Persisted readings survive a process reset (they come from SQLite).
        slo_metrics.reset()
        assert _snapshot_without_reset_error()["reset_semantics"][
            "derived_from_db_survive_restart"] is True
    finally:
        slo_metrics.reset()


def _snapshot_without_reset_error() -> dict:
    return slo_metrics.snapshot()


def test_run_baseline_captures_slo_snapshot_and_compares(tmp_path):
    slo_metrics.reset()
    try:
        report = slo_baseline.run_baseline(
            seed_runs=4, seed_steps=12, samples=1, warmup=0,
            workdir=tmp_path / "slo-baseline")
        assert report["meta"]["ticket"] == 491
        assert report["meta"]["seed"]["runs"] == 4
        assert report["meta"]["seed"]["digest"]
        metrics = report["metrics"]
        assert metrics["scheduler_tick_p95_ms"] >= 0.0
        assert metrics["scheduler_phase_failures"] == 0.0
        assert metrics["context_packet_avg_chars"] > 0.0
        assert metrics["context_packet_avg_tokens"] > 0.0
        assert "thresholds" in report
        assert "alerts" in report

        same = slo_baseline.compare_baseline(
            report["metrics"], report["metrics"], tolerance=0.5)
        assert same["ok"] is True

        worse = dict(report["metrics"])
        worse["scheduler_tick_p95_ms"] = (
            report["metrics"]["scheduler_tick_p95_ms"] + 100000.0)
        compared = slo_baseline.compare_baseline(
            worse, report["metrics"], tolerance=0.5)
        assert compared["ok"] is False
        assert "scheduler_tick_p95_ms" in compared["regressions"]

        # Full report envelopes (as used by the CLI) compare their metrics too.
        worse_report = dict(report)
        worse_report["metrics"] = worse
        full = slo_baseline.compare_baseline(
            worse_report, report, tolerance=0.5)
        assert full["ok"] is False
        assert "scheduler_tick_p95_ms" in full["regressions"]
    finally:
        slo_metrics.reset()


def test_committed_slo_baseline_snapshot_is_complete():
    assert BASELINE_PATH.exists(), f"missing baseline snapshot: {BASELINE_PATH}"
    report = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    assert report["meta"]["ticket"] == 491
    assert report["meta"]["seed"]["digest"]
    for key in (
        "scheduler_tick_p95_ms", "recovery_success_rate",
        "context_packet_avg_chars", "context_packet_avg_tokens",
        "queue_delivery_depth", "frontend_p95_ms",
    ):
        assert key in report["metrics"], key
    assert "thresholds" in report
    assert isinstance(report["alerts"], list)
