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


def _send_and_wait(mgr, conn, r, item):
    with r.lock:
        assert mgr._send_locked(conn, r, item) is True
        receipt = r.pending_write
    assert receipt.done.wait(5), "stdin completion did not settle"


def test_warm_task_delivery_uses_delta_only(tmp_path, monkeypatch):
    """#373: 已有 Native Session 的普通任务热唤醒只投递增量。"""
    from anvil.graph import render
    from anvil.services.daemon_common import _Queued

    conn, mgr, run, r, spec = _warm_task_env(tmp_path, monkeypatch)
    try:
        item = _Queued(
            text="GENERICTASK 完整任务说明与协议", run_id=run["id"],
            task_id="T1", spec=spec, wake_note="WAKENOTE 增量唤醒")
        _send_and_wait(mgr, conn, r, item)
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "WAKENOTE 增量唤醒" in sent
        assert "GENERICTASK 完整任务说明与协议" not in sent
        assert "TASKDESCRIPTION 不应重发" not in sent
        assert render.PROTOCOL not in sent
    finally:
        conn.close()
        mgr.shutdown()


def test_warm_task_delivery_removed_generic_flag_stays_canonical_delta(
        tmp_path, monkeypatch):
    """#482/#494: removed rollback flags are rejected and delivery stays delta."""
    from anvil import config_registry
    from anvil.services.daemon_common import _Queued

    with pytest.raises(config_registry.ConfigValidationError):
        config_registry.validate_env({"ANVIL_WARM_DELTA_GENERIC": "0"})
    conn, mgr, run, r, spec = _warm_task_env(tmp_path, monkeypatch)
    try:
        item = _Queued(
            text="GENERICTASK 完整任务说明与协议", run_id=run["id"],
            task_id="T1", spec=spec, wake_note="WAKENOTE 增量唤醒")
        _send_and_wait(mgr, conn, r, item)
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "WAKENOTE 增量唤醒" in sent
        assert "GENERICTASK 完整任务说明与协议" not in sent
        rows = conn.execute(
            "SELECT kind FROM context_manifests ORDER BY id").fetchall()
        assert [row["kind"] for row in rows] == ["context_packet"]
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
            lambda *a: pytest.fail('stale wake switched context'))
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


@pytest.mark.parametrize("when", ["queued", "switching"])
def test_pending_slice_decision_blocks_delivery_before_send(tmp_path, monkeypatch, when):
    from anvil.services import workflow
    conn, mgr = _queue_conn(tmp_path, monkeypatch)
    try:
        wf = workflow.create_workflow(conn, "T-Q", {"steps": [
            {"id": "S1", "title": "s", "role": "qa"}]})
        _seed_queue_run(conn, "R1", status="running", workflow_id=wf["id"], step_id="S1")
        conn.execute("UPDATE workflow_steps SET status='running', run_id='R1' "
                     "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.commit()

        def request_decision():
            conn.execute("INSERT INTO decision_requests "
                         "(id,task_id,workflow_id,slice_id,run_id,created_at) "
                         "VALUES ('D1','T-Q',?,'S1','R1','2026-01-01T00:00:00Z')", (wf["id"],))
            conn.commit()

        def switch(db, role, item):
            if when == "queued":
                pytest.fail("switched context while waiting for a decision")
            request_decision()
            return mgr._send_locked(db, role, item)

        if when == "queued":
            request_decision()
        role = mgr._role("qa")
        role.queue.append(_queue_item("R1"))
        monkeypatch.setattr(mgr, "_switch_context_locked", switch)
        monkeypatch.setattr(mgr, "_project_before_delivery",
                            lambda *a: pytest.fail("projected a blocked wake"))
        mgr._flush_next_locked(conn, role)
        assert conn.execute("SELECT status FROM runs WHERE id='R1'").fetchone()[0] == "running"
        assert conn.execute("SELECT 1 FROM audit WHERE action='queue.dropped'").fetchone()
    finally:
        conn.close()
        mgr.shutdown()


# ---- ContextDelivery facade migration --------------------------------------

_BRIEF = {
    "goal": "让审计员能快速定位 JWT 算法缺陷",
    "true_intent": "降低误报并给出可复现 PoC",
    "acceptance": ["覆盖 alg=none", "给出复现脚本"],
    "constraints": ["只读，不改生产代码"],
    "plan_shape": "loop",
    "weight": "standard",
}
_HANDOFF = "## 你离开任务期间的新进展\n- [human] HANDOFFUNIQUE 进展\n\n"


def _context_send_env(tmp_path, monkeypatch, *, run_id="R1",
                      task_id="T1", role_slug="qa", cic_pending=False,
                      native_session_id=None, stage="work",
                      slice_id=None, with_workflow=True,
                      prompt="QUEUEDBODY", wake_note=None):
    import io
    import json

    from anvil.db import connect
    from anvil.services import daemon as daemon_service
    from anvil.services import roles as roles_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as wf_service
    from anvil.services.daemon_common import (
        _Role, _SpawnSpec, context_key,
    )
    from anvil.util import now_iso

    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    db_path = str(tmp_path / "context_send.db")
    conn = connect(db_path)
    roles_service.create(conn, slug=role_slug, display_name=role_slug.upper(),
                         definition={
                             "runtime": {"id": "claude-code"},
                             "capabilities": {"python": 0.9},
                             "responsibilities": ["实现"],
                             "concurrency": {"max_parallel": 2},
                             "workspace": {"repos": ["repo-a"]},
                         })
    task = tasks_service.create(
        conn, id=task_id, title="Queue Delivery", description="检查上下文投递",
        repo="openssl", tags=["jwt"], acceptance=["覆盖 alg=none"],
        assignees=[role_slug])
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(_BRIEF, ensure_ascii=False), task["id"]))
    conn.commit()
    workflow_id = None
    if with_workflow:
        wf = wf_service.create_workflow(conn, task_id, {
            "steps": [{"id": "S1", "title": "flat slice", "role": role_slug,
                       "acceptance": ["flat ok"]}],
        })
        workflow_id = wf["id"]
        if slice_id is None:
            slice_id = "S1"
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, stage, prompt, wake_note, native_session_id, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, role_slug, task_id, "running", workflow_id, slice_id,
         stage, prompt, wake_note, native_session_id, now))
    if workflow_id and slice_id:
        conn.execute(
            "UPDATE workflow_steps SET status='running', run_id=? "
            "WHERE workflow_id=? AND step_id=?",
            (run_id, workflow_id, slice_id))
    conn.commit()
    mgr = daemon_service.DaemonManager(db_path, enabled=False)
    r = _Role(role=role_slug)
    r.context_key = context_key(task_id, stage=stage, slice_id=slice_id)
    r.current_slice_id = slice_id
    r.session_id = native_session_id
    r.cic_pending = cic_pending
    r.proc = SimpleNamespace(pid=1, poll=lambda: None, stdin=io.BytesIO())
    spec = _SpawnSpec(
        executable="claude", args_new=[], args_resume=[], ctx={},
        cwd=str(tmp_path), env={}, runtime_id="rt-context-delivery")
    return conn, mgr, run_id, r, spec, task["id"], slice_id


def _send_item(run_id, task_id, spec, *, text="QUEUEDBODY",
               slice_key=None, slice_id=None, stage=None, wake_note=None):
    from anvil.services.daemon_common import _Queued
    return _Queued(
        text=text, run_id=run_id, task_id=task_id, spec=spec,
        slice_key=slice_key, slice_id=slice_id, stage=stage,
        wake_note=wake_note)


def test_queue_blocked_context_packet_fails_closed_without_legacy_fallback(
        tmp_path, monkeypatch):
    """冷唤醒必选输入缺失直接阻塞：不回退 legacy、不写 stdin，仅落一条 blocked manifest。"""
    from anvil.services import context_packet

    conn, mgr, run_id, r, spec, task_id, _slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-BLOCK", cic_pending=True,
        stage="planning", with_workflow=False)
    conn.execute(
        "UPDATE tasks SET clarification_status='none', intent_brief_json=NULL "
        "WHERE id=?", (task_id,))
    conn.commit()
    try:
        item = _send_item(
            run_id, task_id, spec, text="BODY-BLOCKED", stage="planning")
        with pytest.raises(context_packet.MissingRequiredInput) as exc:
            mgr._send_locked(conn, r, item)
        assert "intent_brief" in str(exc.value)
        rows = conn.execute(
            "SELECT kind, delivery_status, missing_required_json "
            "FROM context_manifests ORDER BY id").fetchall()
        assert len(rows) == 1
        assert rows[0]["kind"] == "context_packet"
        assert rows[0]["delivery_status"] == "blocked"
        assert "intent_brief" in rows[0]["missing_required_json"]
        assert r.proc.stdin.getvalue() == b""
        audit = conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='context_packet.blocked'").fetchone()
        assert audit is not None
        assert "intent_brief" in audit["payload_json"]
        assert "retry" in audit["payload_json"].lower()
    finally:
        conn.close()
        mgr.shutdown()


def test_queue_builds_via_context_delivery_facade_and_applies_ack(
        tmp_path, monkeypatch):
    """队列不自建上下文/不写 manifest：facade 的结果文本与 ack 驱动投递。"""
    from anvil.services import context_delivery as cd

    conn, mgr, run_id, r, spec, task_id, _slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-FACADE", cic_pending=True,
        stage="planning", with_workflow=False)
    try:
        r.handoff_pending = _HANDOFF
        r.handoff_selected_ids = [41, 42]
        calls = []

        def fake_build(self, conn_, request):
            calls.append(request)
            return cd.ContextDeliveryResult(
                path=cd.PATH_CONTEXT_PACKET,
                rendered_text="FACADE-PREFIX\n",
                manifest=cd.ManifestResult(
                    id=77, status="recorded", kind="context_packet",
                    delivery_status="delivered"),
                handoff=cd.HandoffAcknowledgement(
                    injected=True, pending=True, selected_ids=(41, 42)),
                warm=False,
            )

        monkeypatch.setattr(cd.ContextDelivery, "build", fake_build)
        item = _send_item(run_id, task_id, spec, text="BODY-UNIT")
        _send_and_wait(mgr, conn, r, item)

        assert len(calls) == 1
        request = calls[0]
        assert request.role == "qa"
        assert request.run_id == run_id
        assert request.task_id == task_id
        assert request.cic_pending is True
        assert request.handoff == _HANDOFF
        assert request.handoff_selected_ids == (41, 42)
        assert request.task_prefix.startswith("当前任务 ID：")
        assert r.cic_pending is False
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "FACADE-PREFIX" in sent
        assert "BODY-UNIT" not in sent
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM context_manifests").fetchone()["n"] == 0
        assert r.handoff_pending == ""
        assert r.handoff_selected_ids == []
    finally:
        conn.close()
        mgr.shutdown()


@pytest.mark.parametrize("case", [
    pytest.param(
        dict(
            id="cold-planning",
            cic_pending=True, stage="planning", with_workflow=False,
            run_wake="WAKENOTE-PATH",
            markers=["WAKENOTE-PATH"], absent=["QUEUEDBODY-UNIQUE"],
        ), id="cold-planning"),
    pytest.param(
        dict(
            id="cold-slice",
            cic_pending=True, stage="work", with_workflow=True,
            run_wake="WAKENOTE-PCKT",
            markers=["flat slice"], absent=["QUEUEDBODY-UNIQUE"],
        ), id="cold-slice"),
    pytest.param(
        dict(
            id="warm-generic-task",
            cic_pending=False, native="sess-warm", stage="task",
            with_workflow=False, run_wake="WAKENOTE-WARM",
            markers=["WAKENOTE-WARM"], absent=["QUEUEDBODY-UNIQUE"],
        ), id="warm-generic-task"),
    pytest.param(
        dict(
            id="warm-slice",
            cic_pending=False, native="sess-warm", stage="work",
            with_workflow=True, run_wake="WAKENOTE-PWARM",
            markers=["WAKENOTE-PWARM"], absent=["QUEUEDBODY-UNIQUE"],
        ), id="warm-slice"),
])
def test_queue_canonical_context_paths_ignore_legacy_flags(
        tmp_path, monkeypatch, case):
    conn, mgr, run_id, r, spec, task_id, slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-PATH",
        cic_pending=case["cic_pending"],
        native_session_id=case.get("native"),
        stage=case["stage"],
        with_workflow=case.get("with_workflow", False),
        wake_note=case.get("run_wake"))
    try:
        item = _send_item(
            run_id, task_id, spec, text="QUEUEDBODY-UNIQUE",
            slice_id=slice_id if case.get("with_workflow") else None,
            stage=case.get("stage"),
            wake_note=case.get("run_wake"))
        _send_and_wait(mgr, conn, r, item)
        sent = r.proc.stdin.getvalue().decode("utf-8")
        kinds = [row["kind"] for row in conn.execute(
            "SELECT kind FROM context_manifests ORDER BY id").fetchall()]
        assert kinds == ["context_packet"]
        for marker in case["markers"]:
            assert marker in sent
        for marker in case.get("absent", []):
            assert marker not in sent
        assert r.cic_pending is False
    finally:
        conn.close()
        mgr.shutdown()


@pytest.mark.parametrize("case", [
    pytest.param(
        dict(
            id="cold-planning",
            cic_pending=True, stage="planning", with_workflow=False,
        ), id="cold-planning"),
    pytest.param(
        dict(
            id="warm-task",
            cic_pending=False, native="sess-warm", stage="task",
            with_workflow=False,
        ), id="warm-task"),
    pytest.param(
        dict(
            id="warm-slice",
            cic_pending=False, native="sess-warm", stage="work",
            with_workflow=True,
        ), id="warm-slice"),
    pytest.param(
        dict(
            id="cold-slice",
            cic_pending=True, stage="work", with_workflow=True,
        ), id="cold-slice"),
])
def test_queue_handoff_injected_exactly_once_across_paths(
        tmp_path, monkeypatch, case):
    conn, mgr, run_id, r, spec, task_id, slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-HANDOFF",
        cic_pending=case["cic_pending"],
        native_session_id=case.get("native"),
        stage=case["stage"],
        with_workflow=case.get("with_workflow", False),
        wake_note="WAKENOTE-HANDOFF")
    try:
        r.handoff_pending = _HANDOFF
        r.handoff_selected_ids = []
        item = _send_item(
            run_id, task_id, spec, text="HANDOFFBODY",
            slice_id=slice_id if case.get("with_workflow") else None,
            stage=case.get("stage"), wake_note="WAKENOTE-HANDOFF")
        _send_and_wait(mgr, conn, r, item)
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert sent.count("## 你离开任务期间的新进展") == 1
        assert "HANDOFFUNIQUE" in sent
        kinds = [row["kind"] for row in conn.execute(
            "SELECT kind FROM context_manifests ORDER BY id").fetchall()]
        assert kinds == ["context_packet"]
        assert r.handoff_pending == ""
    finally:
        conn.close()
        mgr.shutdown()


def _comment_ids(conn, task_id):
    from anvil.services import tasks as tasks_service
    tasks_service.comment(conn, task_id, "human", "HANDOFF-EVENT-ONE")
    tasks_service.comment(conn, task_id, "human", "HANDOFF-EVENT-TWO")
    return [int(row["id"]) for row in conn.execute(
        "SELECT id FROM activities WHERE task_id=? AND kind='comment' "
        "ORDER BY id", (task_id,)).fetchall()]


def test_queue_ack_advances_cursor_and_clears_pending_after_accept(
        tmp_path, monkeypatch):
    conn, mgr, run_id, r, spec, task_id, _slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-ACK-OK", cic_pending=False,
        native_session_id="sess-warm", stage="task", with_workflow=False,
        wake_note="WAKENOTE-ACK")
    try:
        selected_ids = _comment_ids(conn, task_id)
        assert selected_ids
        r.slot_seen_activity = 0
        r.handoff_seen_intervals = []
        r.handoff_pending = _HANDOFF
        r.handoff_selected_ids = list(selected_ids)
        item = _send_item(
            run_id, task_id, spec, text="ACKBODY", stage="task",
            wake_note="WAKENOTE-ACK")
        _send_and_wait(mgr, conn, r, item)

        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert sent.count("## 你离开任务期间的新进展") == 1
        assert r.slot_seen_activity == selected_ids[-1]
        assert r.handoff_pending == ""
        assert r.handoff_selected_ids == []
        slot = conn.execute(
            "SELECT last_seen_activity_id FROM role_task_sessions "
            "WHERE role_slug=? AND task_key=?",
            (r.role, r.context_key)).fetchone()
        assert slot is not None
        assert slot["last_seen_activity_id"] == selected_ids[-1]
    finally:
        conn.close()
        mgr.shutdown()


def test_queue_failed_delivery_keeps_handoff_pending_and_cursor(
        tmp_path, monkeypatch):
    conn, mgr, run_id, r, spec, task_id, _slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-ACK-FAIL", cic_pending=False,
        native_session_id="sess-warm", stage="task", with_workflow=False,
        wake_note="WAKENOTE-FAIL")
    try:
        selected_ids = _comment_ids(conn, task_id)
        assert selected_ids
        r.slot_seen_activity = 0
        r.handoff_seen_intervals = []
        r.handoff_pending = _HANDOFF
        r.handoff_selected_ids = list(selected_ids)

        class _FailingStdin:
            def write(self, _data):
                raise BrokenPipeError("stdin closed")

            def flush(self):
                pass

            def close(self):
                pass

        r.proc.stdin = _FailingStdin()
        monkeypatch.setattr(mgr, "_kill_locked", lambda r_, graceful=True: None)
        item = _send_item(
            run_id, task_id, spec, text="ACKBODY", stage="task",
            wake_note="WAKENOTE-FAIL")
        _send_and_wait(mgr, conn, r, item)
        assert conn.execute("SELECT failure_class FROM runs WHERE id=?",
                            (run_id,)).fetchone()[0] == "delivery_error"

        assert r.handoff_pending == _HANDOFF
        assert r.handoff_selected_ids == selected_ids
        assert r.slot_seen_activity == 0
        slot = conn.execute(
            "SELECT last_seen_activity_id FROM role_task_sessions "
            "WHERE role_slug=? AND task_key=?",
            (r.role, r.context_key)).fetchone()
        assert slot is not None
        assert int(slot["last_seen_activity_id"] or 0) == 0
    finally:
        conn.close()
        mgr.shutdown()


def test_rework_attempt_delivery_forces_fresh_with_handoff_and_packet(
        tmp_path, monkeypatch):
    """#481: a rework Attempt never resumes the Slice's old native session."""
    from anvil.services import context_delivery as cd
    from anvil.util import now_iso

    conn, mgr, run_id, r, spec, task_id, slice_id = _context_send_env(
        tmp_path, monkeypatch, run_id="R-REWORK", cic_pending=False,
        native_session_id="sess-old", stage="work")
    try:
        conn.execute(
            "INSERT INTO rework_packets (packet_id, task_id, workflow_id, "
            "round, human_feedback, created_at) VALUES "
            "('P-REWORK', ?, (SELECT workflow_id FROM runs WHERE id=?), 1, "
            "'修复登录绕过', ?)",
            (task_id, run_id, now_iso()))
        conn.execute(
            "UPDATE runs SET rework_packet_id='P-REWORK', "
            "requested_session_mode='fresh_with_handoff' WHERE id=?",
            (run_id,))
        conn.commit()
        assert mgr._run_forces_fresh(conn, run_id) is True
        calls = []

        def fake_build(self, conn_, request):
            calls.append(request)
            return cd.ContextDeliveryResult(
                path=cd.PATH_CONTEXT_PACKET,
                rendered_text="FRESH-REWORK-PREFIX\n",
                manifest=cd.ManifestResult(
                    id=88, status="recorded", kind="context_packet",
                    delivery_status="delivered"),
                handoff=cd.HandoffAcknowledgement(injected=True, pending=False),
                warm=False,
            )

        monkeypatch.setattr(cd.ContextDelivery, "build", fake_build)
        item = _send_item(run_id, task_id, spec, text="QUEUEDBODY",
                          slice_id=slice_id, stage="work")
        _send_and_wait(mgr, conn, r, item)
        assert len(calls) == 1
        request = calls[0]
        assert request.native_session_id is None
        assert request.cic_pending is True
        assert request.requested_session_mode == "fresh_with_handoff"
        assert request.actual_session_mode == "fresh_with_handoff"
        assert "ReworkPacket" in request.handoff
        assert "修复登录绕过" in request.handoff
        sent = r.proc.stdin.getvalue().decode("utf-8")
        assert "FRESH-REWORK-PREFIX" in sent
        assert "QUEUEDBODY" not in sent
    finally:
        conn.close()
        mgr.shutdown()


def test_decision_during_render_blocks_stdin_until_answer(tmp_path, monkeypatch):
    from anvil.services import context_delivery, slice_decisions

    db, mgr, rid, role, spec, tid, sid = _context_send_env(
        tmp_path, monkeypatch, native_session_id="warm")
    build = context_delivery.ContextDelivery.build

    def interrupt(self, conn, request):
        delivery = build(self, conn, request)
        conn.execute(
            "INSERT INTO decision_requests (id,task_id,workflow_id,slice_id,run_id,created_at) "
            "SELECT 'D1',task_id,workflow_id,step_id,id,started_at FROM runs WHERE id=?", (rid,))
        conn.commit()
        return delivery

    try:
        with monkeypatch.context() as patch:
            patch.setattr(context_delivery.ContextDelivery, "build", interrupt)
            assert not mgr._send_locked(db, role, _send_item(rid, tid, spec, slice_id=sid))
        assert not role.busy and not role.proc.stdin.getvalue()
        slice_decisions.answer(db, "D1", answer_data={"text": "继续"})
        _send_and_wait(mgr, db, role, _send_item(rid, tid, spec, slice_id=sid))
        assert role.busy and role.proc.stdin.getvalue()
    finally:
        db.close()
        mgr.shutdown()
