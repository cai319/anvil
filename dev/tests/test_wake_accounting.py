"""Regression: idle resumes with explicit zero usage must not exhaust C10."""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import canonical_steps, run_delivery, wake_accounting as wake, workflow
from anvil.services.daemon import DaemonManager
from anvil.services.daemon_common import _Queued, _SpawnSpec

EMPTY = {"type": "result", "usage": {"input_tokens": 0, "output_tokens": 0}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 0)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    path = str(tmp_path / "wake.db")
    conn = connect(path)
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T','audit','in_progress',?,?)", (old, old))
    conn.commit()
    wid = workflow.create_workflow(conn, "T", {"steps": [
        {"id": "S", "title": "x", "role": "dev"}]})["id"]
    conn.execute("INSERT INTO runs (id,role_slug,task_id,workflow_id,step_id,"
                 "status,suspend_kind,started_at) "
                 "VALUES ('R','dev','T',?,'S','suspended','idle',?)", (wid, old))
    conn.execute("UPDATE workflow_steps SET status='running', run_id='R',"
                 "started_at=? WHERE workflow_id=?", (old, wid))
    conn.commit()
    orch = Mock()
    scheduler = Scheduler(path, orch)
    monkeypatch.setattr(scheduler, "_get_daemon", lambda: None)
    try:
        yield conn, scheduler, orch, wid
    finally:
        conn.close()


def _step(conn, wid):
    return canonical_steps.get_step_row(conn, wid, "S")


def _wake_id(conn):
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R'").fetchone()[0]
    token = wake.receipt_id(note)
    assert token
    return token


@pytest.mark.parametrize("event,expected", [
    (EMPTY, "empty"),
    ({"type": "result"}, "unknown"),
    ({"type": "result", "usage": {"input_tokens": 0}}, "unknown"),
    (dict(EMPTY, is_error=True), "unknown"),
    (dict(EMPTY, parent_tool_use_id="nested"), "unknown"),
    (dict(EMPTY, result="done"), "executed"),
    (dict(EMPTY, usage={"input_tokens": 0, "output_tokens": 1}), "executed"),
    (dict(EMPTY, usage={"input_tokens": 0, "output_tokens": 0,
                        "cache_read_input_tokens": 1}), "executed"),
    (dict(EMPTY, modelUsage={"model": {"inputTokens": 0, "outputTokens": 2}}),
     "unknown"),
])
def test_only_confirmed_empty_result_is_free(event, expected):
    assert wake.classify(event, acted=False) == expected


def _deliver_empty(conn, scheduler, tmp_path, token, *, tool_used=False):
    mgr = DaemonManager(scheduler.db_path, enabled=False, rss_budget_mib=0)
    role = mgr._role("dev")
    role.proc = SimpleNamespace(pid=1234567, poll=lambda: None, stdin=io.BytesIO())
    role.context_key, role.session_id = "T", "active"
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R'").fetchone()[0]
    queued = _Queued(text=note, run_id="R", task_id="T", wake_note=note,
                     spec=_SpawnSpec(executable="claude", args_new=[], args_resume=[],
                                     ctx={}, cwd=str(tmp_path), env={}))
    with role.lock:
        assert mgr._send_locked(conn, role, queued)
        write = role.pending_write
    assert write.done.wait(5)
    generation = role.proc_generation
    if tool_used:
        role.turn_output.observe("R", generation, {
            "type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "call", "name": "Bash"}]}}, None)
    assert role.turn_output.wake_receipt("R", generation) == (token, tool_used)
    assert role.turn_output.wake_receipt("R", generation + 1) == (None, False)
    mgr._on_turn_result(role, EMPTY, role.proc)


@pytest.mark.parametrize("tool_used", [False, True])
def test_watchdog_delivery_and_result(env, tmp_path, tool_used):
    conn, scheduler, _, wid = env
    scheduler._nudge_stalled(conn)
    assert _step(conn, wid)["nudge_count"] == 1
    token = _wake_id(conn)
    _deliver_empty(conn, scheduler, tmp_path, token, tool_used=tool_used)
    assert _step(conn, wid)["nudge_count"] == int(tool_used)
    assert _step(conn, wid)["last_nudge_at"] is not None
    assert not wake.settle(conn, "R", token, "empty")
    assert _step(conn, wid)["nudge_count"] == int(tool_used)


def test_replayed_snapshot_and_late_result_cannot_debit_or_credit_new_work(env):
    conn, scheduler, orch, wid = env
    row, = canonical_steps.watchdog_rows(conn)
    scheduler._nudge_stalled(conn)
    old = _wake_id(conn)
    assert wake.reserve(conn, row, "stale", datetime.now(timezone.utc)) is None
    assert orch.pump.call_count == 1
    scheduler._nudge_stalled(conn)
    assert _wake_id(conn) != old
    assert not wake.settle(conn, "R", old, "empty")
    assert _step(conn, wid)["nudge_count"] == 2
    conn.execute("UPDATE workflow_steps SET run_id='replacement' WHERE workflow_id=?", (wid,))
    conn.commit()
    assert not wake.settle(conn, "R", _wake_id(conn), "empty")
    assert _step(conn, wid)["nudge_count"] == 2


@pytest.mark.parametrize("failed_pump", [False, True])
def test_repeated_non_execution_stops_at_delivery_limit(env, failed_pump, tmp_path):
    conn, scheduler, orch, wid = env
    if failed_pump:
        orch.pump.side_effect = RuntimeError("offline")
    for _ in range(wake.MAX_EMPTY):
        scheduler._nudge_stalled(conn)
        if not failed_pump:
            _deliver_empty(conn, scheduler, tmp_path, _wake_id(conn))
        assert _step(conn, wid)["nudge_count"] == 0
    scheduler._nudge_stalled(conn)
    scheduler._nudge_stalled(conn)
    assert orch.pump.call_count == wake.MAX_EMPTY
    assert _step(conn, wid)["failure_reason"] == wake.DELIVERY_EXHAUSTED
    assert _step(conn, wid)["status"] == "failed"
    todo, = conn.execute("SELECT source, state, context FROM human_todos "
                         "WHERE object_type='workflow_step' AND action='escalate'").fetchall()
    assert (todo["source"], todo["state"]) == ("step_failure", "open")
    assert wake.DELIVERY_EXHAUSTED in todo["context"]
    workflow.retry_step(conn, wid, "S")
    assert _step(conn, wid)["status"] == "pending"
    assert conn.execute("SELECT state FROM human_todos WHERE source='step_failure'").fetchone()[0] == "resolved"


def test_c10_two_empty_resumes_then_work_costs_one_unit(env):
    conn, scheduler, _, wid = env
    for outcome in ("empty", "empty", "executed"):
        scheduler._nudge_stalled(conn)
        assert wake.settle(conn, "R", _wake_id(conn), outcome)
    assert _step(conn, wid)["nudge_count"] == 1
    assert conn.execute("SELECT failures FROM step_wake_requests").fetchone()[0] == 0


def test_active_delivery_cannot_exhaust_reserved_last_wake(env, monkeypatch):
    conn, scheduler, orch, wid = env
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 1)
    competing = Scheduler(scheduler.db_path, Mock())
    monkeypatch.setattr(competing, "_get_daemon", lambda: None)

    def in_pump(*_args):
        # Another scheduler observes the last debit while the first scheduler
        # has not yet enqueued. Once queued, delivery owns the run.
        competing._nudge_stalled(conn)
        assert _step(conn, wid)["status"] == "running"
        run_delivery.enqueue(conn, "R")

    orch.pump.side_effect = in_pump
    scheduler._nudge_stalled(conn)
    key = _wake_id(conn)
    competing._nudge_stalled(conn)
    assert _step(conn, wid)["status"] == "running"
    assert _wake_id(conn) == key
    assert orch.pump.call_count == 1
    competing.orchestrator.pump.assert_not_called()
    assert run_delivery.active_for_run(conn, "R")


def test_existing_v5_db_gets_empty_wake_table_and_retains_history(env):
    conn, scheduler, _, wid = env
    conn.execute("DROP TABLE step_wake_requests")
    conn.commit()
    conn.close()
    upgraded = connect(scheduler.db_path)
    try:
        scheduler._nudge_stalled(upgraded)
        key = _wake_id(upgraded)
    finally:
        upgraded.close()
    reopened = connect(scheduler.db_path)
    try:
        assert wake.settle(reopened, "R", key, "empty")
        assert _step(reopened, wid)["nudge_count"] == 0
        assert not wake.settle(reopened, "R", key, "empty")
    finally:
        reopened.close()


def test_concurrent_scheduler_and_receipt_cas(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from anvil.db import open_conn

    conn, scheduler, _, wid = env
    row, = canonical_steps.watchdog_rows(conn)
    barrier = Barrier(2)
    stamp = datetime.now(timezone.utc)

    def run(operation):
        other = open_conn(scheduler.db_path, pooled=False)
        try:
            barrier.wait(timeout=5)
            return operation(other)
        finally:
            other.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = list(pool.map(run, [
            lambda c: wake.reserve(c, row, "tick", stamp)] * 2))
        assert requests.count(None) == 1
        assert _step(conn, wid)["nudge_count"] == 1
        token = _wake_id(conn)
        settled = list(pool.map(run, [
            lambda c: wake.settle(c, "R", token, "empty")] * 2))
    assert sorted(settled) == [False, True]
    assert _step(conn, wid)["nudge_count"] == 0
    assert conn.execute("SELECT failures FROM step_wake_requests").fetchone()[0] == 1


def test_pump_exception_after_enqueue_does_not_grant_a_free_duplicate(env):
    conn, scheduler, orch, wid = env

    def fail_after_enqueue(*args):
        run_delivery.enqueue(conn, "R")
        raise RuntimeError("ack was lost")

    orch.pump.side_effect = fail_after_enqueue
    scheduler._nudge_stalled(conn)
    scheduler._nudge_stalled(conn)
    assert orch.pump.call_count == 1
    assert _step(conn, wid)["nudge_count"] == 1
    assert wake.settle(conn, "R", _wake_id(conn), "executed")
    assert _step(conn, wid)["nudge_count"] == 1
