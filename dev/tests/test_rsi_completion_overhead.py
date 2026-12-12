"""v1.85.1 #336: completion-path RSI p95 overhead + non-blocking guarantee.

The task-completion path may record RSI observations, but it must not wait on
RSI reflection locks, queues, or workers. This file pins:

* a defined p95 overhead target and its measurement/exposure surface;
* that completion records an overhead sample and exposes it via ``rsi.status``;
* that an RSI observation failure degrades to a durable backlog without
  blocking or undoing completion, and that the backlog drains later;
* that completion never dispatches or waits on the RSI reflection worker/queue.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest

from anvil import config, db
from anvil.scheduler_phases.evolution import EvolutionPhases
from anvil.services import rsi, rsi_completion_path, tasks as tasks_service
from anvil.util import now_iso


def _seed_overhead(conn, values, *, roles=("qa-role",)) -> None:
    for ms in values:
        conn.execute(
            "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
            "VALUES (?,?,?,?,?)",
            (now_iso(), rsi_completion_path.OVERHEAD_EVENT, "system", roles[0],
             json.dumps({"elapsed_ms": ms, "ok": True, "roles": list(roles)})))
    conn.commit()


# ---- target + aggregation (pure, always run) ------------------------------


def test_completion_overhead_target_is_defined_with_rationale():
    assert rsi_completion_path.target_p95_ms() > 0
    assert "p95" in rsi_completion_path.TARGET_RATIONALE.lower()


def test_target_reads_config_override(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_COMPLETION_P95_TARGET_MS", 12.5)
    assert rsi_completion_path.target_p95_ms() == 12.5


def test_summary_percentiles_use_independent_literals(tmp_path):
    conn = db.connect(str(tmp_path / "summary.db"))
    try:
        _seed_overhead(conn, [1.0, 2.0, 3.0, 4.0, 100.0])
        summary = rsi_completion_path.summary(conn)
        assert summary["count"] == 5
        assert summary["p50_ms"] == pytest.approx(3.0)
        # Linear interpolation: rank = (5-1) * 0.95 = 3.8 -> 4*0.2 + 100*0.8.
        assert summary["p95_ms"] == pytest.approx(80.8)
        assert summary["max_ms"] == 100.0
        assert summary["target_p95_ms"] == pytest.approx(
            rsi_completion_path.target_p95_ms())
        assert summary["within_target"] is False
        assert rsi_completion_path.evaluate_gate(summary) is False
    finally:
        conn.close()


def test_summary_reports_no_evidence_and_passes_under_target(tmp_path):
    conn = db.connect(str(tmp_path / "summary-under.db"))
    try:
        empty = rsi_completion_path.summary(conn)
        assert empty["count"] == 0
        assert empty["within_target"] is None
        assert rsi_completion_path.evaluate_gate(empty) is False

        _seed_overhead(conn, [5.0, 10.0])
        summary = rsi_completion_path.summary(conn)
        assert summary["count"] == 2
        assert summary["within_target"] is True
        assert rsi_completion_path.evaluate_gate(summary) is True
    finally:
        conn.close()


def test_summary_filters_samples_by_participating_role(tmp_path):
    conn = db.connect(str(tmp_path / "summary-role.db"))
    try:
        _seed_overhead(conn, [10.0], roles=("role-a",))
        _seed_overhead(conn, [20.0], roles=("role-b",))
        assert rsi_completion_path.summary(conn)["count"] == 2
        assert rsi_completion_path.summary(conn, role="role-a")["count"] == 1
    finally:
        conn.close()


# ---- completion wiring + exposure ----------------------------------------


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "KNOWLEDGE_REPOS_DIR", data / "knowledge-repos")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "EXPERIENCE_CAPTURE_ENABLED", False)
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    c = db.connect(str(tmp_path / "completion.db"))
    yield c
    c.close()


def _seed_tasks(conn, count: int = 1) -> list[str]:
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("qa-role", "QA", "/tmp/qa-role", '{"rsi": {"enabled": true}}',
         now, now))
    ids = []
    for index in range(count):
        tid = f"T-{index}"
        ids.append(tid)
        conn.execute(
            "INSERT INTO tasks (id,title,status,assignee,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (tid, f"任务 {index}", "done", "qa-role", now, now))
        conn.execute(
            "INSERT INTO task_assignees (task_id,role_slug,joined_at) "
            "VALUES (?,?,?)", (tid, "qa-role", now))
    conn.commit()
    return ids


def test_completion_records_overhead_sample_and_status_exposes_it(conn):
    _seed_tasks(conn)

    tasks_service.complete_task_side_effects(conn, "T-0", actor="qa-role")

    rows = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=?",
        (rsi_completion_path.OVERHEAD_EVENT,)).fetchall()
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload_json"])
    assert payload["ok"] is True
    assert payload["roles"] == ["qa-role"]
    assert payload["elapsed_ms"] >= 0.0

    exposed = rsi.status(conn, "qa-role")["completion_overhead"]
    assert exposed["count"] == 1
    assert exposed["target_p95_ms"] == pytest.approx(
        rsi_completion_path.target_p95_ms())
    assert exposed["within_target"] is True
    assert exposed["backlog"] == 0


def _raise_locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def test_rsi_observation_failure_degrades_to_backlog_without_blocking(
        conn, monkeypatch):
    _seed_tasks(conn)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-ACTIVE','qa-role','T-0','suspended',?)", (now_iso(),))
    conn.commit()
    monkeypatch.setattr(rsi, "observe_task_done", _raise_locked)

    tasks_service.complete_task_side_effects(conn, "T-0", actor="qa-role")

    # Completion is neither blocked nor undone by the RSI failure.
    assert tasks_service.get(conn, "T-0")["status"] == "done"
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R-ACTIVE'").fetchone()["status"] \
        == "completed"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='rsi.observation'"
    ).fetchone()[0] == 0

    backlog = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=?",
        (rsi_completion_path.BACKLOG_EVENT,)).fetchall()
    assert len(backlog) == 1
    payload = json.loads(backlog[0]["payload_json"])
    assert payload["task_id"] == "T-0"
    assert "database is locked" in payload["error"]

    summary = rsi_completion_path.summary(conn)
    assert summary["failures"] == 1
    assert summary["backlog"] == 1
    # The failure is attributable to the acting role even without a role list.
    assert rsi_completion_path.summary(
        conn, role="qa-role")["failures"] == 1


def test_backlog_drains_idempotently_after_rsi_recovers(conn, monkeypatch):
    _seed_tasks(conn)
    real_observe = rsi.observe_task_done
    monkeypatch.setattr(rsi, "observe_task_done", _raise_locked)
    tasks_service.complete_task_side_effects(conn, "T-0", actor="qa-role")
    assert rsi_completion_path.summary(conn)["backlog"] == 1

    monkeypatch.setattr(rsi, "observe_task_done", real_observe)
    report = rsi_completion_path.drain_backlog(conn)
    assert report == {"attempted": 1, "recovered": 1, "failed": 0}
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='rsi.observation'"
    ).fetchone()[0] == 1
    assert rsi_completion_path.summary(conn)["backlog"] == 0

    # A drained row is never processed twice.
    again = rsi_completion_path.drain_backlog(conn)
    assert again["attempted"] == 0


def test_completion_never_dispatches_or_waits_on_rsi_worker(conn, monkeypatch):
    _seed_tasks(conn)
    # A saturated reflection quota, a busy role, and an active reflection run
    # must not be consulted by task completion.
    monkeypatch.setattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 0)
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, status, origin, started_at) "
        "VALUES (?,?,?,?,?)", ("R-REFLECT", "qa-role", "running",
                               "rsi_reflect", now))
    conn.execute(
        "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
        "VALUES (?,?,?,?,?)",
        (now, "rsi.deferred", "system", "qa-role",
         json.dumps({"role": "qa-role", "reason": "role_busy"})))
    conn.commit()

    def _must_not_run(*_args, **_kwargs):
        raise AssertionError("completion must not dispatch RSI reflection")

    monkeypatch.setattr(EvolutionPhases, "_rsi_dispatch", _must_not_run)
    monkeypatch.setattr(rsi, "start_reflection", _must_not_run)

    started = time.perf_counter()
    tasks_service.complete_task_side_effects(conn, "T-0", actor="qa-role")
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0
    assert tasks_service.get(conn, "T-0")["status"] == "done"
    # Observation still happened inline and did not depend on the worker.
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='rsi.observation'"
    ).fetchone()[0] == 1


def test_completion_side_effects_are_durable_before_rsi_observation(
        conn, monkeypatch):
    """A hung/slow RSI observation cannot delay or undo delivery.

    Completion commits the terminal side effects first; the observation then
    runs against an already-durable state. We prove it by inspecting the task
    from a second connection *inside* the RSI hook.
    """
    _seed_tasks(conn)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-ACTIVE','qa-role','T-0','suspended',?)", (now_iso(),))
    conn.commit()
    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]

    seen: dict[str, str] = {}

    def _observe_from_other_connection(*_args, **_kwargs):
        other = db.open_conn(db_path)
        try:
            seen["run"] = other.execute(
                "SELECT status FROM runs WHERE id='R-ACTIVE'").fetchone()["status"]
            seen["task"] = other.execute(
                "SELECT status FROM tasks WHERE id='T-0'").fetchone()["status"]
        finally:
            other.close()
        return []

    monkeypatch.setattr(rsi, "observe_task_done", _observe_from_other_connection)
    tasks_service.complete_task_side_effects(conn, "T-0", actor="qa-role")

    assert seen == {"run": "completed", "task": "done"}


# ---- measured p95 gate (ANVIL_PERF=1) -------------------------------------

PERF_REQUIRED = pytest.mark.skipif(
    os.environ.get("ANVIL_PERF") != "1",
    reason="performance gate: set ANVIL_PERF=1 (nightly/CI) to run",
)


@pytest.mark.perf
@PERF_REQUIRED
def test_completion_path_rsi_p95_stays_under_target(conn):
    task_ids = _seed_tasks(conn, count=12)

    for tid in task_ids:
        tasks_service.complete_task_side_effects(conn, tid, actor="qa-role")

    summary = rsi_completion_path.summary(conn)
    assert summary["count"] == len(task_ids)
    assert summary["p95_ms"] <= summary["target_p95_ms"], summary
    assert rsi_completion_path.evaluate_gate(summary) is True
