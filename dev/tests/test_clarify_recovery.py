"""Clarify/run auto-recovery: resume loss, failed clarify runs, orphan suspended runs.

Seams under test:
- ``runs_service.recover_run_after_session_loss`` (same-run retry budget)
- ``clarification.recover_after_failed_run`` (task state reset)
- ``clarification.get_state`` / ``clarification.start`` retryability fallback
- ``Scheduler`` restart-recovery phase for orphan suspended clarify runs
- daemon reader → ``main._pump_role_exit`` resume-unavailable intercept
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import clarification, roles
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError, now_iso

pytest.importorskip("anvil.graph")


# ---- helpers --------------------------------------------------------------


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "recovery.db"))
    roles.ensure_onboarding(c)
    try:
        yield c
    finally:
        c.close()


def _task(conn, tid: str = "T1", *, status: str = "todo",
          clarification_status: str = "in_progress", brief: dict | None = None,
          planner: str = "cindy") -> dict:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,planner,clarification_status,"
        "intent_brief_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (tid, "任务", status, planner, clarification_status,
         None if brief is None else json.dumps(brief),
         now, now))
    conn.commit()
    return tasks_service.get(conn, tid)


def _run(conn, rid: str = "R1", *, status: str = "running",
         task_id: str | None = "T1", role: str = "cindy",
         origin: str | None = "clarify", stage: str | None = "clarify",
         suspend_kind: str | None = None, recovery_count: int = 0,
         started_seconds_ago: int = 120,
         native_session_id: str | None = "pg:999") -> str:
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,origin,stage,"
        "suspend_kind,recovery_count,started_at,native_session_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, role, task_id, status, origin, stage, suspend_kind,
         recovery_count, _iso_ago(started_seconds_ago), native_session_id))
    conn.commit()
    return rid


def _run_row(conn, rid: str):
    return conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()


def _events(conn, event_type: str) -> list:
    return conn.execute(
        "SELECT * FROM events WHERE event_type=?", (event_type,)).fetchall()


# ---- runs.recover_run_after_session_loss ----------------------------------


def test_resume_loss_retries_same_run_then_exhausts(conn):
    _run(conn, "R1", status="running", recovery_count=0)

    outcomes = [
        runs_service.recover_run_after_session_loss(conn, "R1")
        for _ in range(4)
    ]
    assert outcomes == ["retry", "retry", "retry", "failed"]
    row = _run_row(conn, "R1")
    assert row["status"] == "failed"
    assert row["failure_class"] == "resume_unavailable"
    assert int(row["recovery_count"]) == 4


def test_resume_loss_clears_session_and_refreshes_started_at(conn):
    _run(conn, "R1", status="running", native_session_id="pg:9")
    before = _run_row(conn, "R1")["started_at"]
    assert runs_service.recover_run_after_session_loss(conn, "R1") == "retry"
    row = _run_row(conn, "R1")
    assert row["status"] == "created"
    assert row["native_session_id"] is None
    assert row["started_at"] != before
    assert row["ended_at"] is None
    assert int(row["recovery_count"]) == 1


def test_resume_loss_skips_terminal_and_waiting_human(conn):
    _run(conn, "R-TERM", status="failed")
    assert runs_service.recover_run_after_session_loss(conn, "R-TERM") == "skip"
    assert _run_row(conn, "R-TERM")["status"] == "failed"

    _run(conn, "R-HITL", status="suspended", task_id=None, role="qa",
         suspend_kind="waiting_human")
    assert runs_service.recover_run_after_session_loss(conn, "R-HITL") == "skip"
    assert _run_row(conn, "R-HITL")["status"] == "suspended"
    assert int(_run_row(conn, "R-HITL")["recovery_count"]) == 0


# ---- clarification.recover_after_failed_run -------------------------------


def test_failed_clarify_without_brief_resets_to_none(conn):
    _task(conn, "T1", clarification_status="in_progress")
    _run(conn, "R1", status="failed")

    state = clarification.recover_after_failed_run(
        conn, "T1", run_id="R1", reason="delivery_error")
    assert state is not None
    assert state["status"] == "none"
    assert [e["event_type"] for e in _events(conn, "clarification.run_failed")]


def test_failed_clarify_with_brief_marks_stale(conn):
    _task(conn, "T1", clarification_status="in_progress",
          brief={"goal": "g", "true_intent": "i"})
    _run(conn, "R1", status="failed")

    state = clarification.recover_after_failed_run(
        conn, "T1", run_id="R1", reason="resume_unavailable")
    assert state["status"] == "stale"


def test_failed_clarify_keeps_state_when_another_active_run_exists(conn):
    _task(conn, "T1", clarification_status="in_progress")
    _run(conn, "R1", status="failed")
    _run(conn, "R2", status="running")

    assert clarification.recover_after_failed_run(
        conn, "T1", run_id="R1", reason="delivery_error") is None
    assert tasks_service.get(conn, "T1")["clarification_status"] == "in_progress"


def test_failed_clarify_ignored_when_not_in_progress(conn):
    _task(conn, "T1", clarification_status="confirmed")
    _run(conn, "R1", status="failed")
    assert clarification.recover_after_failed_run(
        conn, "T1", run_id="R1", reason="delivery_error") is None


# ---- retryability fallback ------------------------------------------------


def test_can_retry_when_in_progress_without_active_run(conn):
    _task(conn, "T1", status="todo", clarification_status="in_progress")
    state = clarification.get_state(conn, "T1")
    assert state["has_active_run"] is False
    assert state["can_retry"] is True

    restarted = clarification.start(conn, "T1", actor="human")
    assert restarted["status"] == "in_progress"


def test_cannot_retry_while_another_run_is_active(conn):
    _task(conn, "T1", status="todo", clarification_status="in_progress")
    _run(conn, "R1", status="running")
    state = clarification.get_state(conn, "T1")
    assert state["has_active_run"] is True
    assert state["can_retry"] is False
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1", actor="human")


# ---- scheduler: orphan suspended clarify run ------------------------------


class _RecordingOrch:
    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload) -> None:
        self.pumped.append((run_id, event))


def _scheduler(db_path):
    from anvil.scheduler import Scheduler
    return Scheduler(db_path, _RecordingOrch())


def _seed_slot(conn, task_id: str = "T1", role: str = "cindy",
               stage: str | None = None) -> None:
    from anvil.services.daemon_common import context_key

    now = now_iso()
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug, task_key, task_id, slice_key, slice_id, cycle_key, stage, "
        " session_id, runtime_id, cwd, workspace_path, model_id, status, "
        " context_tokens, last_seen_activity_id, created_at, updated_at) "
        "VALUES (?,?,?,NULL,NULL,NULL,?,'stale-session','claude-code',"
        " '.', '.', NULL,'idle',100,0,?,?)",
        (role, context_key(task_id, stage=stage), task_id, stage, now, now))
    conn.commit()


def test_orphan_suspended_clarify_run_is_retried_with_new_session(tmp_path):
    db_path = str(tmp_path / "sched.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="suspended", suspend_kind="idle",
             started_seconds_ago=config.CLARIFY_ORPHAN_SECONDS + 30)
        _seed_slot(conn, stage="clarify")
    finally:
        conn.close()

    sched = _scheduler(db_path)
    sched.tick_once()

    conn = connect(db_path)
    try:
        row = _run_row(conn, "R1")
        assert row["status"] == "created"
        assert int(row["recovery_count"]) == 1
        assert row["native_session_id"] is None
        assert conn.execute(
            "SELECT COUNT(*) FROM role_task_sessions WHERE role_slug='cindy'"
        ).fetchone()[0] == 0
    finally:
        conn.close()
    assert ("R1", "wake") in sched.orchestrator.pumped


def test_orphan_suspended_clarify_run_exhausts_and_resets_task(tmp_path):
    db_path = str(tmp_path / "sched.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="suspended", suspend_kind="idle",
             recovery_count=config.RESUME_FALLBACK_MAX_ATTEMPTS,
             started_seconds_ago=config.CLARIFY_ORPHAN_SECONDS + 30)
    finally:
        conn.close()

    _scheduler(db_path).tick_once()

    conn = connect(db_path)
    try:
        row = _run_row(conn, "R1")
        assert row["status"] == "failed"
        assert row["failure_class"] == "resume_unavailable"
        task = tasks_service.get(conn, "T1")
        assert task["clarification_status"] == "none"
        assert [e["event_type"] for e in _events(
            conn, "clarification.run_failed")]
    finally:
        conn.close()


def test_orphan_clarify_waiting_human_is_not_recovered(tmp_path):
    db_path = str(tmp_path / "sched.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="suspended", suspend_kind="idle",
             started_seconds_ago=config.CLARIFY_ORPHAN_SECONDS + 30)
        tasks_service.mention(conn, "T1", "cindy", "human", "请确认口径",
                              reply_required=True)
        conn.commit()
    finally:
        conn.close()

    sched = _scheduler(db_path)
    sched.tick_once()

    conn = connect(db_path)
    try:
        row = _run_row(conn, "R1")
        assert row["status"] == "suspended"
        assert int(row["recovery_count"]) == 0
    finally:
        conn.close()
    assert not any(run_id == "R1" for run_id, _event in sched.orchestrator.pumped)


def test_orphan_clarify_skipped_while_role_busy(tmp_path):
    db_path = str(tmp_path / "sched.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="suspended", suspend_kind="idle",
             started_seconds_ago=config.CLARIFY_ORPHAN_SECONDS + 30)
        _run(conn, "R-busy", status="running", task_id=None,
             origin=None, stage=None, native_session_id=None)
    finally:
        conn.close()

    _scheduler(db_path).tick_once()

    conn = connect(db_path)
    try:
        assert int(_run_row(conn, "R1")["recovery_count"]) == 0
    finally:
        conn.close()


def test_orphan_clarify_waits_for_age_threshold(tmp_path):
    db_path = str(tmp_path / "sched.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="suspended", suspend_kind="idle",
             started_seconds_ago=1)
    finally:
        conn.close()

    _scheduler(db_path).tick_once()

    conn = connect(db_path)
    try:
        assert int(_run_row(conn, "R1")["recovery_count"]) == 0
    finally:
        conn.close()


# ---- daemon reader detection + main exit intercept ------------------------


class _FakeProc:
    pid = 1
    stdin = None

    def __init__(self, lines: list[bytes], code: int = 1) -> None:
        self.stdout = iter(lines)
        self._code = code
        self.terminated = False

    def poll(self):
        return self._code

    def wait(self, timeout=None):
        return self._code

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


def _reader_env(tmp_path):
    from anvil.services.daemon import DaemonManager
    db_path = str(tmp_path / "reader.db")
    conn = connect(db_path)
    roles.ensure_onboarding(conn)
    conn.close()
    return db_path, DaemonManager(db_path, enabled=False)


def test_reader_flags_resume_unavailable_only_when_resumed(tmp_path):
    db_path, mgr = _reader_env(tmp_path)
    seen: list[tuple] = []
    mgr.on_exit = lambda role, code, run_id, failure_class=None, failure_message=None: (
        seen.append((role, code, run_id, failure_class, failure_message)))
    conn = connect(db_path)
    try:
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _seed_slot(conn)
    finally:
        conn.close()

    r = mgr._role("cindy")
    r.proc = _FakeProc([b"No conversation found with session ID: stale\n"])
    r.spawned_with_resume = True
    r.session_id = "stale-session"
    r.context_key = "T1"
    r.current_run_id = "R1"
    r.current_task_id = "T1"
    r.cic_pending = False
    mgr._reader_loop(r)

    assert seen and seen[0][3] == "resume_unavailable"
    assert r.session_id is None
    assert r.cic_pending is True
    conn = connect(db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM role_task_sessions WHERE role_slug='cindy'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_reader_ignores_resume_marker_when_spawn_was_new(tmp_path):
    db_path, mgr = _reader_env(tmp_path)
    seen: list[tuple] = []
    mgr.on_exit = lambda role, code, run_id, failure_class=None, failure_message=None: (
        seen.append((role, code, run_id, failure_class, failure_message)))
    r = mgr._role("cindy")
    r.proc = _FakeProc([b"No conversation found with session ID: stale\n"])
    r.spawned_with_resume = False
    r.session_id = "something"
    mgr._reader_loop(r)
    assert seen and seen[0][3] is None


def test_pump_role_exit_retries_resume_unavailable_with_wake(tmp_path):
    from anvil.main import _pump_role_exit

    db_path = str(tmp_path / "exit.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="running")
    finally:
        conn.close()

    orch = _RecordingOrch()
    _pump_role_exit(db_path, orch, "cindy", 1, "R1",
                    failure_class="resume_unavailable")
    assert orch.pumped == [("R1", "wake")]
    conn = connect(db_path)
    try:
        assert _run_row(conn, "R1")["status"] == "created"
    finally:
        conn.close()


def test_pump_role_exit_exhaustion_fails_and_resets_clarify(tmp_path):
    from anvil.main import _pump_role_exit

    db_path = str(tmp_path / "exit.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, "T1", status="in_progress",
              clarification_status="in_progress")
        _run(conn, "R1", status="running",
             recovery_count=config.RESUME_FALLBACK_MAX_ATTEMPTS)
    finally:
        conn.close()

    orch = _RecordingOrch()
    _pump_role_exit(db_path, orch, "cindy", 1, "R1",
                    failure_class="resume_unavailable")
    assert orch.pumped == []
    conn = connect(db_path)
    try:
        row = _run_row(conn, "R1")
        assert row["status"] == "failed"
        assert row["failure_class"] == "resume_unavailable"
        assert tasks_service.get(conn, "T1")["clarification_status"] == "none"
    finally:
        conn.close()


# ---- delivery failure integration ----------------------------------------


def test_delivery_failure_resets_clarify_task(conn, tmp_path):
    from anvil.services.daemon import DaemonManager
    from anvil.services.daemon_common import _Queued, _Role, _SpawnSpec

    _task(conn, "T1", status="in_progress",
          clarification_status="in_progress")
    _run(conn, "R1", status="running", origin="clarify")
    mgr = DaemonManager(str(tmp_path / "delivery.db"), enabled=False)
    role = _Role(role="cindy")
    item = _Queued(
        text="x", run_id="R1", task_id="T1",
        spec=_SpawnSpec(executable="x", args_new=[], args_resume=[],
                        ctx={}, cwd=".", env={}))
    mgr._delivery_failed(conn, role, item, RuntimeError("stdin closed"))

    row = _run_row(conn, "R1")
    assert row["status"] == "failed"
    assert row["failure_class"] == "delivery_error"
    assert tasks_service.get(conn, "T1")["clarification_status"] == "none"
    assert [e["event_type"] for e in _events(
        conn, "clarification.run_failed")]
