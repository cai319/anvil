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
