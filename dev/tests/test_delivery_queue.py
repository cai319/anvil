"""投递队列排序：优先级 + 老化，保证普通步骤不会被高优先级流长期饿死。"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from anvil import config
from anvil.services.daemon_common import _Queued
from anvil.services.delivery_queue import order_queue

pytest.importorskip("anvil.graph")


def _item(priority: int, enqueued_at: float) -> _Queued:
    return _Queued(text="x", run_id=None, task_id=None, spec=None,
                   priority=priority, enqueued_at=enqueued_at)


def test_order_queue_priority_first(monkeypatch):
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_SECONDS", 3600)
    now = time.time()
    items = [_item(50, now), _item(10, now), _item(30, now)]
    assert [i.priority for i in order_queue(items, now=now)] == [10, 30, 50]


def test_order_queue_aging_promotes_long_waiting_ordinary_step(monkeypatch):
    """持续到来的 return/delegation 不能永久压住已等待很久的普通 step。"""
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_SECONDS", 60)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_STEP", 10)
    now = time.time()
    fresh_return = _item(10, now)
    aged_step = _item(20, now - 180)  # 等待 180s → 提升 30
    fresh_delegation = _item(30, now)
    ordered = order_queue([fresh_delegation, fresh_return, aged_step], now=now)
    assert ordered[0] is aged_step
    # 同优先级保持 FIFO（稳定排序）
    first, second = _item(30, now), _item(30, now + 1)
    assert order_queue([first, second], now=now) == [first, second]


# ---- resume fallback when the stored session no longer exists ------------


def _fallback_env(tmp_path, monkeypatch):
    from anvil.db import connect
    from anvil.services import daemon as daemon_service
    from anvil.services import runs as runs_service
    from anvil.util import now_iso

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    db_path = str(tmp_path / "fallback.db")
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now_iso(), now_iso()))
    conn.commit()
    now = now_iso()
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug, task_key, task_id, slice_key, slice_id, cycle_key, stage, "
        " session_id, runtime_id, cwd, workspace_path, model_id, status, "
        " context_tokens, last_seen_activity_id, created_at, updated_at) "
        "VALUES ('qa','T1','T1',NULL,NULL,NULL,NULL,'stale-session',"
        " 'claude-code',?,?,NULL,'idle',100,0,?,?)",
        (str(tmp_path), str(tmp_path), now, now))
    conn.commit()
    run = runs_service.create_run(conn, "qa", "T1", prompt="x")
    mgr = daemon_service.DaemonManager(db_path, enabled=False)
    return conn, mgr, run


def test_resume_failure_retries_with_new_session(tmp_path, monkeypatch):
    from anvil.services.daemon_common import _DeliveryError
    from anvil.services import daemon as daemon_service
    from anvil.services import runs as runs_service

    conn, mgr, run = _fallback_env(tmp_path, monkeypatch)
    spawns: list[str | None] = []
    sends: list[str | None] = []

    def fake_spawn(conn, r, spec):
        spawns.append(r.session_id)
        if r.session_id is None:
            r.session_id = "fresh-session"
            r.session_provisional = True
        r.proc = SimpleNamespace(pid=1)

    def fake_send(conn, r, item):
        sends.append(r.session_id)
        if len(sends) == 1:
            raise _DeliveryError("stdin write failed: broken pipe")
        return True

    monkeypatch.setattr(mgr, "_spawn", fake_spawn)
    monkeypatch.setattr(mgr, "_send_locked", fake_send)
    try:
        result = mgr.ensure_and_deliver(
            conn, "qa", executable="claude", args_new=["new"],
            args_resume=["resume"], ctx={}, cwd=str(tmp_path), env={},
            prompt="work", run_id=run["id"], task_id="T1")
        assert result["alive"] is True
        assert spawns == ["stale-session", None]
        assert sends == ["stale-session", "fresh-session"]
        assert mgr._roles["qa"].cic_pending is True
        # 坏槽已被清掉，下一次唤醒不会再 --resume 一个不存在的会话。
        assert conn.execute(
            "SELECT COUNT(*) FROM role_task_sessions WHERE role_slug='qa'"
        ).fetchone()[0] == 0
        audit = conn.execute(
            "SELECT action FROM audit WHERE role_slug='qa' "
            "AND action='session.resume_fallback'").fetchone()
        assert audit is not None
        assert runs_service.is_dispatchable_status(
            conn.execute("SELECT status FROM runs WHERE id=?",
                         (run["id"],)).fetchone()["status"])
    finally:
        conn.close()
        mgr.shutdown()


def _warm_task_env(tmp_path, monkeypatch):
    import io

    from anvil.db import connect
    from anvil.services import daemon as daemon_service
    from anvil.services import runs as runs_service
    from anvil.services.daemon_common import _Role, _SpawnSpec
    from anvil.util import now_iso

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    db_path = str(tmp_path / "warm.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','普通任务','TASKDESCRIPTION 不应重发','in_progress',?,?)",
        (now, now))
    conn.commit()
    run = runs_service.create_run(
        conn, "qa", "T1", prompt="GENERICTASK 完整任务说明与协议")
    runs_service.set_native_session(conn, run["id"], "sess-warm")
    conn.execute("UPDATE runs SET wake_note=? WHERE id=?",
                 ("WAKENOTE 增量唤醒", run["id"]))
    conn.commit()
    mgr = daemon_service.DaemonManager(db_path, enabled=False)
    r = _Role(role="qa")
    r.context_key = "T1"
    r.session_id = "sess-warm"
    r.cic_pending = False
    r.proc = SimpleNamespace(pid=1, poll=lambda: None, stdin=io.BytesIO())
    spec = _SpawnSpec(
        executable="claude", args_new=[], args_resume=[], ctx={},
        cwd=str(tmp_path), env={})
    return conn, mgr, run, r, spec


def test_warm_task_delivery_uses_delta_only(tmp_path, monkeypatch):
    """#373: 已有 Native Session 的普通任务热唤醒只投递增量。"""
    from anvil.graph import render
    from anvil.services.daemon_common import _Queued

    conn, mgr, run, r, spec = _warm_task_env(tmp_path, monkeypatch)
    try:
        item = _Queued(
            text="GENERICTASK 完整任务说明与协议", run_id=run["id"],
            task_id="T1", spec=spec, wake_note="WAKENOTE 增量唤醒")
        assert mgr._send_locked(conn, r, item) is True
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "WAKENOTE 增量唤醒" in sent
        assert "GENERICTASK 完整任务说明与协议" not in sent
        assert "TASKDESCRIPTION 不应重发" not in sent
        assert render.PROTOCOL not in sent
    finally:
        conn.close()
        mgr.shutdown()


def test_warm_task_delivery_generic_flag_off_keeps_full_prompt(
        tmp_path, monkeypatch):
    """#373 回滚路径：关闭 WARM_DELTA_GENERIC 恢复旧的完整 prompt 投递。"""
    from anvil.services.daemon_common import _Queued

    monkeypatch.setattr(config, "WARM_DELTA_GENERIC", False)
    conn, mgr, run, r, spec = _warm_task_env(tmp_path, monkeypatch)
    try:
        item = _Queued(
            text="GENERICTASK 完整任务说明与协议", run_id=run["id"],
            task_id="T1", spec=spec, wake_note="WAKENOTE 增量唤醒")
        assert mgr._send_locked(conn, r, item) is True
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "GENERICTASK 完整任务说明与协议" in sent
    finally:
        conn.close()
        mgr.shutdown()


def test_new_session_id_is_not_persisted_before_cli_confirmation(
        tmp_path, monkeypatch):
    from anvil.services.daemon_common import _Role

    conn, mgr, _run = _fallback_env(tmp_path, monkeypatch)
    try:
        r = _Role(role="qa")
        r.context_key = "T1"
        r.session_id = "candidate"
        r.session_provisional = True
        mgr._slot_persist(r, status="busy", conn=conn)
        row = conn.execute(
            "SELECT session_id FROM role_task_sessions WHERE role_slug='qa' "
            "AND task_key='T1'").fetchone()
        assert row["session_id"] == ""

        r.session_provisional = False
        mgr._slot_persist(r, status="busy", conn=conn)
        row = conn.execute(
            "SELECT session_id FROM role_task_sessions WHERE role_slug='qa' "
            "AND task_key='T1'").fetchone()
        assert row["session_id"] == "candidate"
    finally:
        conn.close()
        mgr.shutdown()


# ---- Phase 1: suspended queue semantics + structured drop reasons ----------


def _queue_conn(tmp_path, monkeypatch):
    from anvil.db import connect
    from anvil.services import daemon as daemon_service
    from anvil.services import roles as roles_service
    from anvil.services import tasks as tasks_service

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    db_path = str(tmp_path / "queue.db")
    conn = connect(db_path)
    roles_service.create(conn, slug="qa", display_name="QA", definition={})
    tasks_service.create(conn, id="T-Q", title="q", created_by="human")
    conn.commit()
    mgr = daemon_service.DaemonManager(db_path, enabled=False)
    return conn, mgr


def _seed_queue_run(conn, run_id, *, status="suspended", suspend_kind=None,
                    step_id=None, workflow_id=None):
    from anvil.services import runs as runs_service
    from anvil.util import now_iso

    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, "
        "workflow_id, step_id, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, "qa", "T-Q", status, suspend_kind, workflow_id, step_id,
         now_iso()))
    conn.commit()
    return runs_service


def _queue_item(run_id):
    from anvil.services.daemon_common import _Queued, _SpawnSpec
    return _Queued(
        text="x", run_id=run_id, task_id="T-Q",
        spec=_SpawnSpec(executable="true", args_new=[], args_resume=[],
                        ctx={}, cwd=".", env={}))


def test_suspended_idle_run_is_dispatchable_but_waiting_human_is_not(
        tmp_path, monkeypatch):
    conn, mgr = _queue_conn(tmp_path, monkeypatch)
    try:
        _seed_queue_run(conn, "R-IDLE", suspend_kind="idle")
        _seed_queue_run(conn, "R-WAIT", suspend_kind="waiting_human")
        _seed_queue_run(conn, "R-PAUSED", suspend_kind="workflow_paused")
        assert mgr._run_dispatchable(conn, "R-IDLE") is True
        assert mgr._run_dispatchable(conn, "R-WAIT") is False
        assert mgr._run_dispatchable(conn, "R-PAUSED") is False
    finally:
        conn.close()
        mgr.shutdown()


def test_suspended_queued_item_is_not_dropped(tmp_path, monkeypatch):
    conn, mgr = _queue_conn(tmp_path, monkeypatch)
    try:
        _seed_queue_run(conn, "R-IDLE", suspend_kind="idle")
        role = mgr._role("qa")
        role.queue.append(_queue_item("R-IDLE"))
        called = []
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda conn_, r, item: called.append(item.run_id) or True)
        mgr._flush_next_locked(conn, role)
        assert called == ["R-IDLE"]
        dropped = conn.execute(
            "SELECT COUNT(*) AS n FROM audit WHERE action='queue.dropped'"
        ).fetchone()["n"]
        assert dropped == 0
    finally:
        conn.close()
        mgr.shutdown()


def test_waiting_human_queued_item_dropped_with_reason(
        tmp_path, monkeypatch):
    import json
    conn, mgr = _queue_conn(tmp_path, monkeypatch)
    try:
        _seed_queue_run(conn, "R-WAIT", suspend_kind="waiting_human")
        role = mgr._role("qa")
        role.queue.append(_queue_item("R-WAIT"))
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda *a, **k: pytest.fail("waiting_human must not be delivered"))
        mgr._flush_next_locked(conn, role)
        row = conn.execute(
            "SELECT payload_json FROM audit WHERE action='queue.dropped' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        payload = json.loads(row["payload_json"])
        assert payload["run_id"] == "R-WAIT"
        assert payload["reason"] == "run_became_non_dispatchable"
        assert conn.execute(
            "SELECT status FROM runs WHERE id='R-WAIT'").fetchone()[0] == "suspended"
    finally:
        conn.close()
        mgr.shutdown()


def test_stale_step_wake_drop_reason_is_distinct(tmp_path, monkeypatch):
    import json
    from anvil.services import workflow as wf_service
    conn, mgr = _queue_conn(tmp_path, monkeypatch)
    try:
        wf = wf_service.create_workflow(conn, "T-Q", {"steps": [
            {"id": "S1", "title": "s", "role": "qa"}]})
        conn.execute(
            "UPDATE workflow_steps SET status='approved' "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.commit()
        _seed_queue_run(conn, "R-STEP", suspend_kind="idle",
                        workflow_id=wf["id"], step_id="S1")
        role = mgr._role("qa")
        role.queue.append(_queue_item("R-STEP"))
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda conn_, r, item: mgr._send_locked(conn_, r, item))
        mgr._flush_next_locked(conn, role)
        row = conn.execute(
            "SELECT payload_json FROM audit WHERE action='queue.dropped' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        assert json.loads(row["payload_json"])["reason"] == "stale_step_wake"
        assert conn.execute(
            "SELECT 1 FROM audit WHERE action='delivery.stale_step_wake' "
            "AND role_slug='qa'").fetchone() is not None
    finally:
        conn.close()
        mgr.shutdown()
