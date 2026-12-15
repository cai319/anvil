"""#443: deterministic historical-data fixture and opt-in performance gate.

The measured gate is opt-in (``ANVIL_PERF=1`` + ``-m perf``) so the default
suite stays fast. The fixture itself and the gate shape are always tested:

    dev/scripts/test.sh -q tests/test_historical_fixture.py
    ANVIL_PERF=1 dev/scripts/test.sh -q -m perf tests/test_historical_fixture.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

# dev/tests/test_historical_fixture.py -> dev
DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts.benchmarks import historical_perf as hist  # noqa: E402

PERF_REQUIRED = pytest.mark.skipif(
    os.environ.get("ANVIL_PERF") != "1",
    reason="performance gate: set ANVIL_PERF=1 (nightly/CI) to run",
)

BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "results"
    / "historical-baseline.json"
)


@pytest.fixture(scope="module")
def fixture_meta(tmp_path_factory):
    path = tmp_path_factory.mktemp("historical-fixture") / "history.db"
    return hist.build_historical_fixture(path)


def _query(db_path: str | Path, sql: str, params: tuple = ()):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def test_fixture_counts_many_tasks_timelines_runs_and_queued_runs(fixture_meta):
    counts = fixture_meta["counts"]
    planned = fixture_meta["fixture"]
    assert planned["history_tasks"] == hist.HISTORY_TASKS
    assert planned["archived_tasks"] == hist.ARCHIVED_TASKS
    assert planned["heavy_tasks"] == hist.HEAVY_TASKS
    assert planned["queued_runs"] == hist.QUEUED_RUNS

    expected_tasks = (hist.HISTORY_TASKS + hist.ARCHIVED_TASKS
                      + hist.HEAVY_TASKS + hist.QUEUED_RUNS)
    expected_runs = (
        (hist.HISTORY_TASKS + hist.ARCHIVED_TASKS + hist.HEAVY_TASKS)
        * hist.RUNS_PER_HISTORY_TASK
        + hist.QUEUED_RUNS
    )
    assert counts["tasks"] == expected_tasks
    assert counts["runs"] == expected_runs
    assert counts["mention_deliveries"] > 0

    archived = _query(
        fixture_meta["db_path"],
        "SELECT COUNT(*) FROM tasks WHERE archived_at IS NOT NULL")[0][0]
    assert archived == hist.ARCHIVED_TASKS

    # Every heavy task carries the fixed large timeline and human mentions.
    for task_id in fixture_meta["heavy_task_ids"]:
        activities = _query(
            fixture_meta["db_path"],
            "SELECT COUNT(*) FROM activities WHERE task_id=?", (task_id,))[0][0]
        assert activities == hist.HEAVY_ACTIVITIES
        mentions = _query(
            fixture_meta["db_path"],
            "SELECT COUNT(*) FROM activities WHERE task_id=? AND kind='mention' "
            "AND json_extract(payload_json, '$.target')='human'",
            (task_id,))[0][0]
        assert mentions > 0
        assert _query(
            fixture_meta["db_path"],
            "SELECT COUNT(*) FROM activities WHERE task_id=? AND kind='mention'",
            (task_id,))[0][0] >= mentions

    # Queued runs are old projecting runs that the stalled reaper still sees.
    for run_id in fixture_meta["queued_run_ids"]:
        row = _query(
            fixture_meta["db_path"],
            "SELECT status, started_at, native_session_id FROM runs WHERE id=?",
            (run_id,))[0]
        assert row[0] == "projecting"
        assert row[1] < "2026-02-01"
        assert row[2] in (None, "")


def test_fixture_clock_and_content_are_fixed(fixture_meta):
    # Fixed inputs/clock: no real ``now()`` timestamps leak into the fixture.
    stamps = [
        row[0] for row in _query(
            fixture_meta["db_path"],
            "SELECT created_at FROM tasks UNION ALL SELECT started_at FROM runs "
            "UNION ALL SELECT created_at FROM activities UNION ALL "
            "SELECT created_at FROM audit")
    ]
    assert stamps
    assert min(stamps) >= "2026-01-01"
    assert max(stamps) < "2026-02-01"


def test_fixture_is_deterministic_across_builds(tmp_path):
    first = hist.build_historical_fixture(tmp_path / "first.db")
    second = hist.build_historical_fixture(tmp_path / "second.db")

    assert first["digest"] == second["digest"]
    assert first["counts"] == second["counts"]
    assert first["queued_run_ids"] == second["queued_run_ids"]
    assert first["heavy_task_ids"] == second["heavy_task_ids"]


def test_budgets_have_rationale_and_are_positive():
    assert set(hist.BUDGETS) == set(hist.BUDGET_RATIONALE)
    assert set(hist.BUDGETS) == {
        "read_response_bytes_max",
        "read_api_p95_ms",
        "timeline_sql_count",
        "scheduler_tick_p95_ms",
        "queued_run_repumps_per_tick",
        "connection_rss_delta_mib",
    }
    for name, value in hist.BUDGETS.items():
        assert value > 0, name
        assert hist.BUDGET_RATIONALE[name], name
    # #446: the pool/cache/mmap ticket tightens the concurrent-read RSS budget
    # from the pre-pool 2 GiB placeholder to a bounded 256 MiB ceiling.
    assert hist.BUDGETS["connection_rss_delta_mib"] <= 256.0


def _fake_report(values: dict[str, float]) -> dict:
    return {"gate_values": dict(values)}


def test_gate_passes_under_budget_and_fails_on_order_of_magnitude_regression():
    under = {name: value / 2.0 for name, value in hist.BUDGETS.items()}
    gate = hist.evaluate_gate(_fake_report(under))
    assert set(gate) == set(hist.BUDGETS)
    assert all(gate.values()), gate

    over = {name: value * 10.0 for name, value in hist.BUDGETS.items()}
    gate = hist.evaluate_gate(_fake_report(over))
    assert not any(gate.values())


def test_verify_fixture_reports_a_deterministic_digest():
    result = hist.verify_fixture(
        history_tasks=6, archived_tasks=2, heavy_tasks=1,
        heavy_activities=24, queued_runs=2, runs_per_task=2,
    )
    assert result["deterministic"] is True
    assert result["first_digest"] == result["second_digest"] == result["digest"]
    assert result["counts"]["tasks"] == 11
    assert result["counts"]["runs"] == (
        (6 + 2 + 1) * 2 + 2)


def test_recorded_baseline_matches_the_fixed_fixture(fixture_meta):
    assert BASELINE_PATH.is_file(), f"missing baseline report: {BASELINE_PATH}"
    report = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    baseline = report["meta"]["fixture"]
    assert baseline["digest"] == fixture_meta["digest"]
    assert baseline["counts"] == fixture_meta["counts"]
    assert report["budgets"] == hist.BUDGETS
    assert report["gate"] and all(report["gate"].values()), report["gate"]


@pytest.mark.perf
@PERF_REQUIRED
def test_historical_performance_gate_passes_on_fixed_fixture(tmp_path):
    report = hist.run_benchmarks(workdir=tmp_path / "perf")

    failed = {
        name: {
            "value": report["gate_values"].get(name),
            "budget": report["budgets"][name],
        }
        for name, ok in report["gate"].items()
        if not ok
    }
    assert not failed, json.dumps(
        {"failed": failed, "gate_values": report["gate_values"],
         "meta": report["meta"]}, indent=2)

    meta = report["meta"]
    assert meta["fixture"]["history_tasks"] == hist.HISTORY_TASKS
    assert meta["fixture"]["queued_runs"] == hist.QUEUED_RUNS
    assert meta["fixture"]["heavy_activities"] == hist.HEAVY_ACTIVITIES

    metrics = report["metrics"]
    expected_endpoints = {label for label, _ in hist.READ_ENDPOINTS}
    assert set(metrics["read_apis"]["endpoints"]) == expected_endpoints
    for label, summary in metrics["read_apis"]["endpoints"].items():
        assert summary["count"] == hist.READ_SAMPLES, label
    assert set(metrics["read_sql_counts"]) >= {
        "task_list", "timeline", "task_runs", "workflow_history"}
    assert metrics["scheduler_tick"]["tick"]["count"] == (
        hist.TICK_SAMPLES * hist.TICKS_PER_SAMPLE)
    assert metrics["queued_runs"]["queued_runs"] == hist.QUEUED_RUNS
    assert len(metrics["queued_runs"]["pumps_per_tick"]) == (
        hist.TICK_SAMPLES * hist.TICKS_PER_SAMPLE)
    memory = metrics["connection_memory"]
    assert memory["connections"] == hist.MEM_CONNECTIONS
    assert memory["delta_rss_bytes"] >= 0
    assert memory["completed"] == hist.MEM_CONNECTIONS
    assert memory["errors"] == []
    assert 1 <= memory["pool_limit"] <= hist.MEM_CONNECTIONS
    assert memory["acquired_total"] == hist.MEM_CONNECTIONS
    assert memory["peak_active_connections"] <= memory["pool_limit"]
    assert memory["max_open_connections"] <= memory["pool_limit"]
    assert memory["unique_connections"] <= memory["pool_limit"]
    assert memory["wait_count"] >= max(
        0, hist.MEM_CONNECTIONS - memory["pool_limit"])
