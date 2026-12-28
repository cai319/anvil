"""stage 作用域上下文重置（ticket #140 / spec #134 P0-3）。

decide 阶段的独立槽 ``task::slice::<step>::stage::decide`` 在 reset 时必须真正
清空该槽的队列、杀掉进程并删除持久 session；不传 stage 的旧调用保持原有精确
槽行为。测试只走服务层公开入口与 HTTP 接缝，断言外部可观察行为。
"""
from __future__ import annotations

import io

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import daemon_common
from anvil.services import runs as runs_service
from anvil.services.daemon import DaemonManager, _Queued, _SpawnSpec
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


DECIDE_KEY = "T1::slice::A.decide::stage::decide"
VERIFY_KEY = "T1::slice::A.verify"


class _Proc:
    """可写 stdin 的假常驻进程。"""

    pid = 101

    def __init__(self) -> None:
        self.stdin = io.BytesIO()

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    (tmp_path / "data" / "agents" / "dev").mkdir(parents=True)
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    mgr = DaemonManager(db_path, enabled=False)
    spawned: list[dict] = []
    counter = {"n": 0}

    def fake_spawn(c, r, spec):
        r.proc_generation += 1
        r.proc = _Proc()
        if not r.session_id:
            counter["n"] += 1
            r.session_id = f"sess-{counter['n']}"
        spawned.append({"session_id": r.session_id, "context_key": r.context_key})

    monkeypatch.setattr(mgr, "_spawn", fake_spawn)
    return conn, mgr, spawned


def _item(run_id: str, step_id: str, cycle: str, stage: str | None = None,
          text: str = "go") -> _Queued:
    return _Queued(
        text=text, run_id=run_id, task_id="T1",
        spec=_SpawnSpec(executable="x", args_new=["new"], args_resume=["resume"],
                        ctx={}, cwd="/tmp", env={}),
        slice_key=cycle, slice_id=step_id, stage=stage, priority=100,
    )


def _switch(mgr, conn, item: _Queued, target_key: str):
    r = mgr._role("dev")
    if r.context_key:
        mgr._slot_persist(r, status="idle", conn=conn)
    mgr._switch_context_inner(conn, r, item, target_key)
    mgr._slot_persist(r, status="idle", conn=conn)
    r.busy = False
    return r


def test_reset_decide_stage_clears_queue_process_and_session(tmp_path, monkeypatch):
    """decide 槽 reset：队列清空、进程被杀、session 清除且不误伤其它槽。"""
    conn, mgr, _spawned = _setup(tmp_path, monkeypatch)
    try:
        run_verify = runs_service.create_run(
            conn, "dev", "T1", step_id="A.verify", slice_key="A", origin="step")
        run_decide = runs_service.create_run(
            conn, "dev", "T1", step_id="A.decide", slice_key="A",
            stage="decide", origin="step")

        # 先建 verify 槽，再切到 decide 槽使其成为当前活动槽。
        _switch(mgr, conn, _item(run_verify["id"], "A.verify", "A"), VERIFY_KEY)
        r = _switch(mgr, conn,
                    _item(run_decide["id"], "A.decide", "A", stage="decide"),
                    DECIDE_KEY)
        decide_session = r.session_id
        assert decide_session
        assert r.context_key == DECIDE_KEY
        # 队列里还有一条属于 decide 槽的消息。
        r.queue.append(_item(run_decide["id"], "A.decide", "A", stage="decide"))

        mgr.reset_session("dev", task_id="T1", cycle_key="A",
                          slice_id="A.decide", stage="decide")

        assert r.queue == []             # 队列清空
        assert r.proc is None            # 进程被杀
        assert r.session_id is None      # session 清除
        assert r.context_key is None

        # decide 槽持久行被删除；非 stage 的 verify 槽原样保留。
        assert mgr._slot_load(conn, "dev", DECIDE_KEY) is None
        verify_row = mgr._slot_load(conn, "dev", VERIFY_KEY)
        assert verify_row is not None and verify_row["session_id"]

        # 下一次唤醒没有可复用的 decide session：重新拉起即新会话。
        r = _switch(mgr, conn,
                    _item(run_decide["id"], "A.decide", "A", stage="decide"),
                    DECIDE_KEY)
        assert r.context_key == DECIDE_KEY
        assert r.session_id is not None
        assert r.session_id != decide_session
    finally:
        conn.close()


def test_reset_without_stage_keeps_plain_slot_behavior(tmp_path, monkeypatch):
    """不传 stage 的旧调用：只清目标精确槽，decide stage 槽不受影响。"""
    conn, mgr, _spawned = _setup(tmp_path, monkeypatch)
    try:
        run_decide = runs_service.create_run(
            conn, "dev", "T1", step_id="A.decide", slice_key="A",
            stage="decide", origin="step")
        run_verify = runs_service.create_run(
            conn, "dev", "T1", step_id="A.verify", slice_key="A", origin="step")

        _switch(mgr, conn,
                _item(run_decide["id"], "A.decide", "A", stage="decide"),
                DECIDE_KEY)
        r = _switch(mgr, conn, _item(run_verify["id"], "A.verify", "A"), VERIFY_KEY)
        assert r.session_id
        r.queue.append(_item(run_verify["id"], "A.verify", "A"))

        mgr.reset_session("dev", task_id="T1", cycle_key="A",
                          slice_id="A.verify")

        assert r.queue == []
        assert r.proc is None
        assert r.session_id is None
        assert mgr._slot_load(conn, "dev", VERIFY_KEY) is None
        decide_row = mgr._slot_load(conn, "dev", DECIDE_KEY)
        assert decide_row is not None and decide_row["session_id"]
    finally:
        conn.close()


def test_mark_needs_fresh_context_with_stage_clears_decide_session_only(
        tmp_path, monkeypatch):
    """mark_needs_fresh_context 携带 stage 时只清 decide 槽的持久 session。"""
    conn, mgr, _spawned = _setup(tmp_path, monkeypatch)
    try:
        run_verify = runs_service.create_run(
            conn, "dev", "T1", step_id="A.verify", slice_key="A", origin="step")
        run_decide = runs_service.create_run(
            conn, "dev", "T1", step_id="A.decide", slice_key="A",
            stage="decide", origin="step")
        _switch(mgr, conn, _item(run_verify["id"], "A.verify", "A"), VERIFY_KEY)
        r = _switch(mgr, conn,
                    _item(run_decide["id"], "A.decide", "A", stage="decide"),
                    DECIDE_KEY)
        assert r.session_id
        r.queue.append(_item(run_decide["id"], "A.decide", "A", stage="decide"))

        mgr.mark_needs_fresh_context(
            "dev", "run reaped: dead role process",
            task_id="T1", slice_key="A", slice_id="A.decide", stage="decide")

        assert r.session_id is None            # 下次唤醒新建会话
        assert r.proc is not None              # 不杀进程
        assert len(r.queue) == 1               # 不清队列
        decide_row = mgr._slot_load(conn, "dev", DECIDE_KEY)
        assert decide_row is not None and decide_row["session_id"] == ""
        verify_row = mgr._slot_load(conn, "dev", VERIFY_KEY)
        assert verify_row is not None and verify_row["session_id"]
    finally:
        conn.close()


def test_clear_session_deletes_by_task_slice_stage_columns(tmp_path, monkeypatch):
    """clear_session 按 (task, slice_id, stage) 列删除，而非精确 key。"""
    conn, _mgr, _spawned = _setup(tmp_path, monkeypatch)
    try:
        now = now_iso()
        # 旧式 key（slice 段是 cycle）与规范 key 不同，但列标识同一个 decide 槽。
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,task_id,slice_key,slice_id,stage,session_id,"
            " status,created_at,updated_at) "
            "VALUES ('dev','T1::slice::A::stage::decide','T1','A','A.decide',"
            " 'decide','decide-sess','idle',?,?)", (now, now))
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,task_id,slice_key,slice_id,stage,session_id,"
            " status,created_at,updated_at) "
            "VALUES ('dev','T1::slice::A.verify','T1','A','A.verify',"
            " NULL,'verify-sess','idle',?,?)", (now, now))
        conn.commit()

        daemon_common.clear_session(
            conn, "dev", "session reset", task_key_value=DECIDE_KEY,
            task_id="T1", slice_id="A.decide", stage="decide")

        keys = {row["task_key"] for row in conn.execute(
            "SELECT task_key FROM role_task_sessions WHERE role_slug='dev'")}
        assert keys == {VERIFY_KEY}
    finally:
        conn.close()


async def test_run_session_reset_forwards_run_stage(client, app, monkeypatch):
    """run session-reset 调用方把 run.stage 传给 daemon，decide 槽才真正被清。"""
    from anvil.db import open_conn
    from anvil.services import daemon as daemon_service
    from tests.conftest import API, human_headers, role_payload, runtime_payload

    await client.post(f"{API}/runtimes", json=runtime_payload())
    created = await client.post(f"{API}/roles", json=role_payload())
    assert created.status_code == 201, created.text

    conn = open_conn(app.state.db_path)
    try:
        run = runs_service.create_run(
            conn, "qa-role", None, step_id="A.decide", slice_key="A",
            stage="decide", origin="step")
    finally:
        conn.close()

    class FakeMgr:
        enabled = True

        def __init__(self):
            self.calls = []

        def reset_session(self, role, **kwargs):
            self.calls.append((role, kwargs))

    fake = FakeMgr()
    monkeypatch.setattr(daemon_service, "get_manager", lambda: fake)
    app.state.orchestrator = None

    resp = await client.post(
        f"{API}/runs/{run['id']}/session-reset", headers=human_headers())
    assert resp.status_code == 200, resp.text
    assert len(fake.calls) == 1
    role, kwargs = fake.calls[0]
    assert role == "qa-role"
    assert kwargs["stage"] == "decide"
    assert kwargs["cycle_key"] == "A"
    assert kwargs["slice_id"] == "A.decide"
