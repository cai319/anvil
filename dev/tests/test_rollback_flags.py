"""v1.70 rollback flags: new path is default, old path stays reachable.

Covered here:

* restart recovery recurring (default) vs v1.69 one-shot startup recovery;
* strict state CAS (default) vs legacy unguarded transition (runs + tasks);
* SSE event-driven (default) vs legacy unconditional 5s tick + unbounded queue.

The SQLite ``synchronous`` rollback is env-only (``ANVIL_SQLITE_SYNC=FULL``)
and is covered by ``tests/test_sqlite_pragmas.py``. The frontend shared query
cache flag is covered by ``frontend/src/shared/data/queryCache.test.ts``.
The workflow lifecycle-lock scope (``ANVIL_WORKFLOW_LOCK_SCOPE``) is also an
env-only startup rollback flag (``global`` = v1.70 behaviour), covered by
``tests/test_workflow_lock_scope.py``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil import config
from anvil.db import connect, open_conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _seed_task(conn, tid: str = "T-cas", status: str = "in_progress") -> None:
    now = _now()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,'[]','[]',?,?)",
        (tid, "t", status, now, now),
    )
    conn.commit()


class _RecordingOrch:
    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload) -> None:
        self.pumped.append((run_id, event))


def _seed_suspended(app, *, role: str = "dev", seconds_ago: int = 0,
                    task_id: str = "T-cas") -> str:
    from anvil.services import runs as runs_service

    conn = open_conn(app.state.db_path)
    try:
        _seed_task(conn, task_id)
        run = runs_service.create_run(conn, role, task_id)
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='system_restart', "
            "started_at=? WHERE id=?",
            (_iso_ago(seconds_ago), run["id"]))
        conn.commit()
        return run["id"]
    finally:
        conn.close()


def _recovery_count(app, run_id: str) -> int:
    conn = open_conn(app.state.db_path)
    try:
        return int(conn.execute(
            "SELECT recovery_count FROM runs WHERE id=?", (run_id,)).fetchone()[0])
    finally:
        conn.close()


def test_restart_recovery_default_is_recurring(app):
    """Default: the run skipped in tick 1 is recovered in tick 2."""
    from anvil.scheduler import Scheduler

    assert config.RESTART_RECOVERY_RECURRING is True
    first = _seed_suspended(app, role="dev", seconds_ago=10)
    second = _seed_suspended(app, role="dev", seconds_ago=0)

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()
    assert [rid for rid, ev in orch.pumped if ev == "resume"] == [first]

    sched.tick_once()
    assert (second, "resume") in orch.pumped


def test_restart_recovery_legacy_one_shot_stops_after_first_success(app, monkeypatch):
    """Old path: after one successful startup resume, skipped runs are not retried."""
    from anvil.scheduler import Scheduler

    monkeypatch.setattr(config, "RESTART_RECOVERY_RECURRING", False)
    first = _seed_suspended(app, role="dev", seconds_ago=10)
    second = _seed_suspended(app, role="dev", seconds_ago=0)

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()
    assert (first, "resume") in orch.pumped

    sched.tick_once()
    assert (second, "resume") not in orch.pumped
    assert _recovery_count(app, second) == 0


def test_strict_state_cas_is_default_for_runs(app):
    from anvil.services import runs as runs_service

    assert config.STRICT_STATE_CAS is True
    conn = open_conn(app.state.db_path)
    try:
        _seed_task(conn)
        run = runs_service.create_run(conn, "dev", "T-cas")
        assert runs_service.set_status(
            conn, run["id"], "running", from_statuses=("completed",)) is False
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)).fetchone()[0] == "created"
        assert runs_service.set_status(
            conn, run["id"], "running", from_statuses=("created",)) is True
    finally:
        conn.close()


def test_legacy_unguarded_run_transition_when_flag_disabled(app, monkeypatch):
    from anvil.services import runs as runs_service

    monkeypatch.setattr(config, "STRICT_STATE_CAS", False)
    conn = open_conn(app.state.db_path)
    try:
        _seed_task(conn)
        run = runs_service.create_run(conn, "dev", "T-cas")
        # Source status is not in from_statuses, but the legacy path ignores it.
        assert runs_service.set_status(
            conn, run["id"], "running", from_statuses=("completed",)) is True
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)).fetchone()[0] == "running"
    finally:
        conn.close()


def test_strict_state_cas_is_default_for_tasks(app):
    from anvil.services import tasks as tasks_service

    conn = open_conn(app.state.db_path)
    try:
        _seed_task(conn, "T-task", status="todo")
        assert tasks_service.transition_task(
            conn, "T-task", "done", from_statuses=("in_progress",)) is False
        assert tasks_service.transition_task(
            conn, "T-task", "in_progress", from_statuses=("todo",)) is True
    finally:
        conn.close()


def test_legacy_unguarded_task_transition_when_flag_disabled(app, monkeypatch):
    from anvil.services import tasks as tasks_service

    monkeypatch.setattr(config, "STRICT_STATE_CAS", False)
    conn = open_conn(app.state.db_path)
    try:
        _seed_task(conn, "T-task", status="todo")
        assert tasks_service.transition_task(
            conn, "T-task", "done", from_statuses=("in_progress",)) is True
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='T-task'").fetchone()[0] == "done"
    finally:
        conn.close()


async def test_sse_event_driven_default_and_legacy_paths(monkeypatch):
    from anvil.api import events as events_api

    assert config.SSE_EVENT_DRIVEN is True
    sub = events_api.subscribe()
    try:
        assert sub.queue.maxsize == config.SSE_QUEUE_MAX_SIZE
    finally:
        events_api.unsubscribe(sub)
    assert events_api.stats()["mode"] == "event"
    assert "keep-alive" in events_api._timeout_frame(True)

    monkeypatch.setattr(config, "SSE_EVENT_DRIVEN", False)
    sub = events_api.subscribe()
    try:
        # maxsize=0 is asyncio's unbounded queue (v1.69).
        assert sub.queue.maxsize == 0
    finally:
        events_api.unsubscribe(sub)
    assert events_api.stats()["mode"] == "legacy_tick"
    frame = events_api._timeout_frame(False)
    assert '"topic": "tick"' in frame


def test_rollback_flags_are_registered_in_the_feature_catalog(tmp_path):
    from anvil.services import features

    conn = connect(str(tmp_path / "flags.db"))
    try:
        flags = {flag["key"]: flag for flag in features.list_flags(conn)}
    finally:
        conn.close()
    for key in ("restart_recovery_recurring", "strict_state_cas",
                "sse_event_driven", "db_pool", "history_retention",
                "history_retention_vacuum", "history_retention_analyze"):
        assert key in flags, key
        assert flags[key]["category"] == "rollback"
        assert flags[key]["value"] is True


def test_history_retention_disabled_flag_prevents_scheduled_prune(tmp_path,
                                                                  monkeypatch,
                                                                  caplog):
    """ANVIL_HISTORY_RETENTION=0: scheduled prune is a no-op (rollback)."""
    from anvil.services import history_retention
    from anvil.scheduler import Scheduler

    monkeypatch.setattr(config, "HISTORY_RETENTION_ENABLED", False)
    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    db_path = str(tmp_path / "retention-flag.db")
    conn = connect(db_path)
    try:
        old = _iso_ago(400 * 24 * 3600)
        conn.execute(
            "INSERT INTO events (ts, event_type) VALUES (?, 'test.old')",
            (old,))
        conn.commit()
    finally:
        conn.close()

    # Direct prune and scheduled phase both honor the rollback switch.
    conn = open_conn(db_path)
    try:
        result = history_retention.prune(conn)
        assert result["events"] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='test.old'"
        ).fetchone()[0] == 1
    finally:
        conn.close()
    conn = open_conn(db_path)
    try:
        Scheduler(db_path, orchestrator=None)._history_retention(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='test.old'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_db_pool_rollback_flag_disables_pool(tmp_path, monkeypatch):
    """Runtime feature flag db_pool=off matches ANVIL_DB_POOL=0."""
    import sqlite3

    from anvil import db

    monkeypatch.delenv("ANVIL_DB_POOL", raising=False)
    monkeypatch.setattr(config, "DB_POOL_ENABLED", False)
    db.close_pool()
    try:
        path = str(tmp_path / "unpooled-flag.db")
        db.connect(path).close()
        conn = db.open_conn(path)
        conn.close()
        try:
            conn.execute("SELECT 1")
            raised = False
        except sqlite3.ProgrammingError:
            raised = True
        assert raised
        stats = db.pool_stats()
        assert stats["enabled"] is False
        assert stats["open"] == 0
    finally:
        db.close_pool()


def test_scheduler_plan_commit_flag_is_registered_and_rolls_back_both_paths(
        tmp_path, monkeypatch):
    """v1.88.0 #478: plan→commit is default; ANVIL_SCHEDULER_PLAN_COMMIT=0
    restores the legacy inline dispatcher (feature flag + env rollback)."""
    from anvil.services import dispatch_plan, features
    from anvil.services import workflow as wf_service
    from tests.runtime_model import ScenarioHarness

    assert config.SCHEDULER_PLAN_COMMIT_ENABLED is True
    assert dispatch_plan.dispatch_mode() == "plan"
    flag = next(f for f in features.FLAGS if f.key == "scheduler_plan_commit")
    assert flag.category == "rollback"
    assert flag.attr == "SCHEDULER_PLAN_COMMIT_ENABLED"

    # Default plan path commits pending work through the dispatch plan.
    harness = ScenarioHarness(tmp_path / "plan", monkeypatch)
    try:
        tid = harness.create_task("T-PLAN")
        wf = harness.create_workflow(tid, {"steps": [
            {"id": "S1", "title": "dev", "role": "developer"}]})
        plan = dispatch_plan.explain(harness.conn, wf["id"])
        assert plan["mode"] == "plan"
        assert plan["dispatches"][0]["slice_id"] == "S1"
        assert harness.executor.start(harness.conn, wf["id"]) == ["S1"]
    finally:
        harness.close()

    # Rollback: dispatch mode resolves to legacy and the old path still starts.
    monkeypatch.setattr(config, "SCHEDULER_PLAN_COMMIT_ENABLED", False)
    assert dispatch_plan.dispatch_mode() == "legacy"
    harness = ScenarioHarness(tmp_path / "legacy", monkeypatch)
    try:
        tid = harness.create_task("T-LEGACY")
        wf = harness.create_workflow(tid, {"steps": [
            {"id": "S1", "title": "dev", "role": "developer"}]})
        assert harness.executor.start(harness.conn, wf["id"]) == ["S1"]
        # Legacy path does not emit shadow comparison metadata.
        raw = wf_service.advance(
            harness.conn, wf["id"],
            starter=harness.executor._starter_for(harness.conn, wf["id"]))
        assert "shadow" not in raw
    finally:
        harness.close()
