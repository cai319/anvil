"""v1.70 基准设施：计时脚本输出 tick/读接口/唤醒投递的 JSON 摘要。"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

# dev/tests/test_benchmarks_timing.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import seed as seed_mod  # noqa: E402
from scripts.benchmarks import timing  # noqa: E402

pytest.importorskip("anvil.graph")


def test_percentile_uses_linear_interpolation():
    assert timing.percentile([1, 2, 3, 4, 5], 50) == pytest.approx(3.0)
    assert timing.percentile([1, 2, 3, 4, 5], 95) == pytest.approx(4.8)
    assert timing.percentile([], 95) == 0.0


def test_summarize_shape():
    summary = timing.summarize([1.0, 2.0, 3.0, 4.0])
    assert summary["count"] == 4
    assert summary["min_ms"] == pytest.approx(1.0)
    assert summary["max_ms"] == pytest.approx(4.0)
    assert summary["p50_ms"] == pytest.approx(2.5)
    assert summary["p95_ms"] > summary["p50_ms"]


def test_scheduler_tick_benchmark_records_phases_without_phase_failures(
        tmp_path, caplog, requires_supported_platform):
    db_path = tmp_path / "seed.db"
    seed_mod.build_seed_db(db_path, runs=6, steps=12)

    with caplog.at_level(logging.ERROR, logger="anvil.scheduler"):
        result = timing.benchmark_scheduler_tick(
            db_path, samples=2, warmup=0, workdir=tmp_path / "tick")

    assert result["tick"]["count"] == 2
    assert result["tick"]["p95_ms"] >= 0.0
    assert "recovery.pump_created" in result["phases"]
    assert all(item["count"] == 2 for item in result["phases"].values())
    assert not [
        record for record in caplog.records
        if "scheduler phase" in record.getMessage() and "failed" in record.getMessage()
    ], [record.getMessage() for record in caplog.records]


def test_wake_delivery_benchmark_measures_enqueue_to_delivery(tmp_path):
    db_path = tmp_path / "seed.db"
    seed_mod.build_seed_db(db_path, runs=4, steps=8)

    result = timing.benchmark_wake_delivery(
        db_path, samples=2, warmup=0, workdir=tmp_path / "wake")

    assert result["wake_delivery"]["count"] == 2
    assert result["wake_delivery"]["p95_ms"] >= 0.0
    assert result["delivered"] == 2


def test_run_benchmarks_emits_gate_report(tmp_path, requires_supported_platform):
    db_path = tmp_path / "seed.db"
    seed_mod.build_seed_db(db_path, runs=3, steps=6)

    report = timing.run_benchmarks(
        db_path, samples=1, warmup=0, workdir=tmp_path / "all")

    assert report["meta"]["seed"]["runs"] == 3
    assert set(report["thresholds"]) == {
        "scheduler_tick_p95_ms", "read_api_p95_ms", "wake_delivery_p95_ms"}
    assert set(report["gate"]) == {
        "scheduler_tick", "read_apis", "wake_delivery"}
    assert set(report) >= {
        "meta", "scheduler_tick", "read_apis", "wake_delivery",
        "thresholds", "gate"}


def test_read_api_benchmark_hits_key_endpoints(tmp_path, requires_supported_platform):
    db_path = tmp_path / "seed.db"
    seed_mod.build_seed_db(db_path, runs=4, steps=8)

    result = timing.benchmark_read_apis(
        db_path, samples=1, warmup=0, workdir=tmp_path / "apis")

    assert set(result["apis"]) == {
        "/api/v1/tasks",
        "/api/v1/tasks/{id}",
        "/api/v1/runs",
        "/api/v1/workflows/{id}/slices",
    }
    assert all(item["count"] == 1 for item in result["apis"].values())
    assert result["overall"]["count"] == 4
