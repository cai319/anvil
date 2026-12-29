"""Same-process workflow recovery may inherit a wait, never a writer or result."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import background_wait, leases, step_recovery, workflow, workflow_state
from anvil.services.daemon import DaemonManager
from anvil.services.daemon_common import _Queued, context_key
from anvil.util import now_iso


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    db = str(tmp_path / "runtime.db")
    conn = connect(db)
    manager = DaemonManager(db, rss_budget_mib=0)
    role = manager._role("dev")
    role.proc = Mock(pid=42)
    role.proc.poll.return_value = None
    role.proc_generation = 2
    role.session_id = "session"
    role.context_key = context_key("T", slice_id="S")
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    now = now_iso()
    conn.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
                 "VALUES ('T','test','in_progress',?,?)", (now, now))
    conn.commit()
    wid = workflow.create_workflow(conn, "T", {"steps": [
        {"id": "S", "role": "dev", "title": "audit"}]})["id"]
    _dispatch(conn, wid, "old")
    _bind(manager, conn, role, "old")
    try:
        yield conn, wid, manager, role
    finally:
        conn.close()


def _dispatch(conn, wid, run_id):
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute("INSERT INTO runs(id,task_id,role_slug,status,workflow_id,step_id,started_at) "
                 "VALUES (?,'T','dev','running',?,'S',?)", (run_id, wid, old))
    lease = leases.acquire(conn, "step", f"{wid}:S", holder="dev", run_id=run_id)
    assert workflow_state.transition_step(
        conn, wid, "S", "running", from_statuses=("pending",),
        fields={"lease_id": lease["id"], "fence_token": lease["fence"],
                "run_id": run_id, "started_at": old})
    conn.commit()


def _bind(manager, conn, role, run_id):
    with role.lock:
        manager._bind_background_wait(conn, role, _Queued(
            run_id=run_id, task_id="T", slice_id="S"))


def _launch(role):
    wait = role.background_wait
    for key in ("C", "D"):
        wait.observe("old", 2, {"type": "system", "subtype": "task_started",
                               "task_type": "local_agent", "tool_use_id": key,
                               "task_id": "job-" + key})
    wait.observe("old", 2, {"type": "result", "is_error": False})
    assert wait.pending("old", 2) == {"C", "D"}


def _recover(conn, wid):
    conn.execute("UPDATE runs SET status='failed', ended_at=? WHERE id='old'", (now_iso(),))
    assert step_recovery.requeue_step(
        conn, wid, "S", cause=step_recovery.AUTO_RETRY, now=now_iso(),
        retry=step_recovery.RetrySchedule(
            summary="stalled", failure_reason="step_stalled",
            recovery_count=2, next_retry_at=now_iso(), failure_note=None))
    _dispatch(conn, wid, "new")


def test_c10_idle_recovery_keeps_wait_without_charging_or_reassigning_results(
        runtime, monkeypatch):
    conn, wid, manager, role = runtime
    _launch(role)
    _recover(conn, wid)
    role.session_id = None  # cold context request, same running process
    _bind(manager, conn, role, "new")
    wait = role.background_wait
    assert wait.pending("new", 2) == {"C", "D"}
    assert not wait.pending("old", 2)
    conn.execute("UPDATE runs SET status='suspended', suspend_kind='idle' WHERE id='new'")
    conn.commit()
    orch = Mock()
    scheduler = Scheduler(manager.db_path, orch)
    monkeypatch.setattr(scheduler, "_get_daemon", lambda: manager)
    for key in ("C", "D"):
        assert manager.waiting_for_background_agents("dev", "new")
        assert manager.background_completion_at("dev", "new") is None
        scheduler._nudge_stalled(conn)
        orch.pump.assert_not_called()
        assert tuple(conn.execute(
            "SELECT status,nudge_count FROM workflow_steps WHERE workflow_id=?", (wid,)
        ).fetchone()) == ("running", 0)
        done = {"type": "system", "subtype": "task_notification",
                "task_id": "job-" + key, "status": "completed"}
        assert wait.observe(None, 2, done) == ("old", key)
        assert wait.observe(None, 2, done) is None
    assert not manager.waiting_for_background_agents("dev", "new")
    assert manager.background_completion_at("dev", "new")
    assert manager.background_completion_at("dev", "old") is None
    assert manager.turn_output_at("dev", "new") is None
    for _ in range(2):
        scheduler._nudge_stalled(conn)
    orch.pump.assert_not_called()
    assert tuple(conn.execute(
        "SELECT status,nudge_count FROM workflow_steps WHERE workflow_id=?", (wid,)
    ).fetchone()) == ("running", 0)
    assert conn.execute(
        "SELECT count(*) FROM wake_requests WHERE idempotency_key='native_background_completed:new'"
    ).fetchone()[0] == 1
    _bind(manager, conn, role, "new")
    assert manager.background_completion_at("dev", "new") is None


@pytest.mark.parametrize("boundary", [
    "session", "context", "process", "generation", "sandbox", "execution",
    "step", "workflow", "role", "task", "lease", "manual", "not_failed"])
def test_recovery_does_not_cross_ownership_boundary(runtime, boundary):
    conn, wid, manager, role = runtime
    _launch(role)
    _recover(conn, wid)
    if boundary == "session":
        role.session_id = "other"
    elif boundary == "context":
        role.context_key = "unrelated"
    elif boundary == "process":
        role.proc = Mock(pid=42)
        role.proc.poll.return_value = None
    elif boundary == "generation":
        role.proc_generation += 1
    elif boundary == "sandbox":
        role.sandbox_instance_id = "other"
    elif boundary == "execution":
        conn.execute("UPDATE workflows SET execution_no=execution_no+1")
    elif boundary == "step":
        conn.execute("UPDATE runs SET step_id='other' WHERE id='new'")
    elif boundary == "workflow":
        conn.execute("UPDATE runs SET workflow_id=NULL WHERE id='new'")
    elif boundary == "role":
        conn.execute("UPDATE runs SET role_slug='other' WHERE id='new'")
    elif boundary == "task":
        conn.execute("UPDATE runs SET task_id=NULL WHERE id='new'")
    elif boundary == "lease":
        conn.execute("UPDATE leases SET status='expired' WHERE run_id='new'")
    elif boundary == "manual":
        workflow_state.update_step_fields(conn, wid, "S", {"last_cause": "human_retry"})
    elif boundary == "not_failed":
        conn.execute("UPDATE runs SET status='completed' WHERE id='old'")
    _bind(manager, conn, role, "new")
    assert not manager.waiting_for_background_agents("dev", "new")


def test_parent_error_and_recovery_do_not_renew_child_deadline(runtime, monkeypatch):
    conn, wid, manager, role = runtime
    clock = 1
    monkeypatch.setattr(background_wait, "monotonic", lambda: clock)
    _launch(role)
    role.background_wait.observe("old", 2, {"type": "result", "is_error": True})
    assert manager.waiting_for_background_agents("dev", "old")
    clock += background_wait.QUIET_SECONDS - 1
    _recover(conn, wid)
    _bind(manager, conn, role, "new")
    assert manager.waiting_for_background_agents("dev", "new")
    clock += 1
    assert manager.background_wait_state("dev", "new") == "quiet_timeout"


def test_reaper_keeps_only_confirmed_children_under_original_run(runtime, monkeypatch):
    conn, wid, manager, role = runtime
    _launch(role)
    stamp = now_iso()
    for key in ("C", "foreground"):
        conn.execute(
            "INSERT INTO run_subagents(id,run_id,role_slug,tool_use_id,started_at,"
            "updated_at,proc_generation,native_session_id) VALUES (?,'old','dev',?,?,?,2,'session')",
            (key, key, stamp, stamp))
    _recover(conn, wid)
    _bind(manager, conn, role, "new")
    scheduler = Scheduler(manager.db_path, Mock())
    monkeypatch.setattr(scheduler, "_get_daemon", lambda: manager)
    scheduler._reap_interrupted_subagents(conn)
    assert dict(conn.execute("SELECT id,status FROM run_subagents")) == {
        "C": "running", "foreground": "interrupted"}
    assert not manager.active_subagent_ids("new")
    event = {"type": "system", "subtype": "task_notification",
             "task_id": "job-C", "status": "completed", "summary": "done"}
    receipt = role.background_wait.observe(None, 2, event)
    assert receipt == ("old", "C")
    manager._record_background_result(*receipt, event, 2, role.session_id)
    assert tuple(conn.execute(
        "SELECT run_id,status,result_summary FROM run_subagents WHERE id='C'"
    ).fetchone()) == ("old", "completed", "done")
    assert manager.waiting_for_background_agents("dev", "new")
    assert conn.execute("SELECT status FROM runs WHERE id='old'").fetchone()[0] == "failed"


def test_real_idle_failure_redispatch_and_delivery_keep_native_jobs(tmp_path, monkeypatch):
    """Only the agent stdin and RSS probes are fake in this recovery chain."""
    import io
    from types import SimpleNamespace
    from anvil.services import roles
    from anvil.services.daemon_common import _SpawnSpec
    from tests.runtime_model.harness import _stub_config
    from tests.test_delivery_queue import _send_and_wait
    from tests.test_workflow_snapshot_map import _starter, _task

    path = tmp_path / "continuation.db"
    _stub_config(monkeypatch, tmp_path / "data", path)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "TECHNICAL_FAILURE_FRESH_CONTEXT", True)
    conn = connect(str(path))
    manager = DaemonManager(str(path), rss_budget_mib=0)
    role = manager._role("dev")
    process = role.proc = SimpleNamespace(pid=123456, poll=lambda: None, stdin=io.BytesIO())
    role.proc_generation = 1
    role.context_key = context_key("T", slice_id="S")
    role.session_id = "native"
    role.cic_pending = False
    spec = _SpawnSpec(executable="claude", args_new=[], args_resume=[], ctx={},
                      cwd=str(tmp_path), env={})
    try:
        roles.create(conn, slug="dev", display_name="dev", definition={})
        _task(conn, "T")
        wid = workflow.create_workflow(conn, "T", {"steps": [
            {"id": "S", "role": "dev", "title": "audit"}]})["id"]

        def dispatch():
            assert workflow.advance(conn, wid, starter=_starter(conn, wid))["started"] == ["S"]
            run_id = workflow.get_workflow(conn, wid)["steps"][0]["run_id"]
            _send_and_wait(manager, conn, role, _Queued(
                text="audit", run_id=run_id, task_id="T", slice_id="S", spec=spec))
            return run_id

        original = dispatch()
        role.background_wait.observe(original, 1, {
            "type": "system", "subtype": "task_started", "task_type": "local_agent",
            "tool_use_id": "C", "task_id": "job-C"})
        manager._on_turn_result(role, {"type": "result"}, process)
        assert role.current_run_id is None
        workflow.fail_step(conn, wid, "S", "watchdog", failure_class="step_stalled",
                           daemon=manager)
        assert role.session_id is None and role.proc is process
        assert workflow.get_workflow(conn, wid)["steps"][0]["status"] == "pending"
        workflow_state.update_step_fields(conn, wid, "S", {"next_retry_at": None})
        conn.commit()
        successor = dispatch()
        assert successor != original
        assert manager.waiting_for_background_agents("dev", successor)
        assert not manager.waiting_for_background_agents("dev", original)
    finally:
        conn.close()


@pytest.mark.parametrize("case", ["child_failed", "cancelled", "generation", "process_exit",
                                  "extra_child", "wrong_session", "unmatched_task"])
def test_invalid_or_stale_notifications_cannot_wake_successor(runtime, case):
    conn, wid, manager, role = runtime
    _launch(role)
    _recover(conn, wid)
    _bind(manager, conn, role, "new")
    wait = role.background_wait
    for key in ("C", "D"):
        event = {"type": "system", "subtype": "task_notification",
                 "tool_use_id": key, "task_id": "job-" + key, "status": "completed"}
        if case == "child_failed" and key == "C":
            event["status"] = "failed"
        if case == "cancelled" and key == "D":
            event["status"] = "cancelled"
        if case == "wrong_session":
            event["session_id"] = "other"
        if case == "unmatched_task":
            event.pop("task_id")
        wait.observe(None, 2, event)
    if case == "generation":
        role.proc_generation += 1
    if case == "process_exit":
        role.proc.poll.return_value = 1
    if case == "extra_child":
        wait.observe("new", 2, {"type": "system", "subtype": "task_started",
                                "task_type": "local_agent", "task_id": "extra"})
    assert manager.background_completion_at("dev", "new") is None


def test_cold_reset_is_transactional_and_never_waits_for_busy_role(runtime, monkeypatch):
    from anvil.services import context_engine, durable_recovery

    conn, wid, manager, role = runtime
    calls = Mock(wraps=context_engine.open_conn)
    monkeypatch.setattr(context_engine, "open_conn", calls)
    manager._slot_persist(role, conn=conn)
    persisted = "SELECT session_id FROM role_task_sessions WHERE role_slug='dev'"
    assert conn.execute(persisted).fetchone()[0] == "session"
    wf = workflow.get_workflow(conn, wid)
    conn.execute("BEGIN IMMEDIATE")
    with role.lock:
        durable_recovery.clear_slice_session(conn, wf, wf["steps"][0], "retry", daemon=manager)
        calls.assert_not_called()
        assert conn.in_transaction
        assert conn.execute(persisted).fetchone() is None
        assert role.session_id == "session"
        manager._apply_context_resets(role)
        assert role.session_id is None and role.cic_pending
    conn.rollback()
    assert conn.execute(persisted).fetchone()[0] == "session"
