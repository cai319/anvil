"""#444: deterministic regression — queued runs are not re-pumped each tick."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

DEV_ROOT = Path(__file__).resolve().parents[1]
if str(DEV_ROOT) not in sys.path:
    sys.path.insert(0, str(DEV_ROOT))

from scripts.benchmarks import historical_perf as hist  # noqa: E402


def test_historical_fixture_queued_runs_are_not_repumped_on_ticks(tmp_path):
    db = tmp_path / "queued.db"
    fixture = hist.build_historical_fixture(
        db, history_tasks=2, archived_tasks=0, heavy_tasks=0,
        heavy_activities=0, heavy_audits=0, queued_runs=3,
        runs_per_task=1)
    assert len(fixture["queued_run_ids"]) == 3
    result = hist.benchmark_scheduler_tick(
        fixture["db_path"], queued_run_ids=fixture["queued_run_ids"],
        samples=1, warmup=0, ticks_per_sample=3)
    queued = result["queued_runs"]
    assert queued["queued_repumps_per_tick"] == [0, 0, 0]
    assert queued["repumps_per_tick"] == 0.0
    assert queued["projecting_after_ticks"] == [3]
