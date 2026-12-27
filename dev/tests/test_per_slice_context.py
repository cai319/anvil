"""Per-slice 独立上下文（issue #24）。

领域模型：``workflow_steps`` 的每一行是一个 slice（``step_id`` 是 slice id）。
每个 slice 首次执行创建独立上下文槽 ``task::slice::<step_id>``；同一 cycle 的
不同 slice 对话互不污染，角色在 slice 间切换时保存/恢复；旧 per-cycle 槽保留，
新 slice 按需从旧槽的 workspace 与 cycle 摘要种子化。
"""
from __future__ import annotations

import io

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import memory as memory_service
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import workflow as workflow_service
from anvil.services.daemon import DaemonManager, _Queued, _SpawnSpec
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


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
    roles_service.create(conn, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "workspace": {"repos": []},
    })
    wf = workflow_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "A.execute", "title": "execute", "role": "dev",
             "acceptance": ["ok"]},
            {"id": "A.verify", "title": "verify", "role": "dev",
             "acceptance": ["ok"]},
        ],
    })
    mgr = DaemonManager(db_path, enabled=False)
    spawned: list[dict] = []
    counter = {"n": 0}

    def fake_spawn(c, r, spec):
        r.proc_generation += 1
        r.proc = _Proc()
        if not r.session_id:
            counter["n"] += 1
            r.session_id = f"sess-{counter['n']}"
        spawned.append({"session_id": r.session_id, "context_key": r.context_key,
                        "spec": spec})

    monkeypatch.setattr(mgr, "_spawn", fake_spawn)
    return conn, mgr, spawned, wf["id"]


def _mark_running(conn, workflow_id: str, step_id: str, run_id: str) -> None:
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=?, updated_at=? "
        "WHERE workflow_id=? AND step_id=?",
        (run_id, now, workflow_id, step_id))
    conn.execute(
        "UPDATE workflow_slices SET status='running', run_id=?, updated_at=? "
        "WHERE workflow_id=? AND slice_id=?",
        (run_id, now, workflow_id, step_id))
    conn.commit()


def _item(run_id: str, step_id: str, cycle: str, text: str = "go") -> _Queued:
    return _Queued(
        text=text, run_id=run_id, task_id="T1",
        spec=_SpawnSpec(executable="x", args_new=["new"], args_resume=["resume"],
                        ctx={}, cwd="/tmp", env={}),
        slice_key=cycle, slice_id=step_id, priority=100,
    )


def _switch(mgr, conn, item: _Queued, target_key: str):
    """模拟一次上下文切换 + 一轮结束（槽回 idle，进程仍在）。"""
    r = mgr._role("dev")
    if r.context_key:
        mgr._slot_persist(r, status="idle", conn=conn)
    with r.lock:
        assert mgr._switch_context_inner(conn, r, item, target_key)
    # A real reader waits for this generation's async write before turn end.
    mgr._wait_for_delivery(r, r.proc)
    with r.lock:
        assert r.pending_write is None
        mgr._slot_persist(r, status="idle", conn=conn)
        r.busy = False
    return r


def _delivered_text(r) -> str:
    return r.proc.stdin.getvalue().decode("utf-8")


def test_context_key_uses_step_id_for_per_slice_context():
    from anvil.services import daemon_common

    assert daemon_common.context_key("T1", "A", slice_id="A.execute") == (
        "T1::slice::A.execute")
    # 非 loop 的平铺步骤也有自己的上下文（不再回退到 task 级）。
    assert daemon_common.context_key("T1", None, slice_id="S1") == "T1::slice::S1"
    # 没有 slice_id 的旧调用保持逐字节兼容。
    assert daemon_common.context_key("T1", "A") == "T1::slice::A"
    assert daemon_common.context_key("T1") == "T1"
    assert daemon_common.context_parts("T1::slice::A.execute") == (
        "T1", "A.execute")


def test_two_slices_in_one_cycle_are_isolated_and_restore(tmp_path, monkeypatch):
    conn, mgr, spawned, wf_id = _setup(tmp_path, monkeypatch)
    from anvil.db.v18x_evidence import (
        shadow_agent_evidence, shadow_candidate_version)
    shadow_candidate_version(
        conn, workflow_id=wf_id, slice_id="A.verify", kind="artifact",
        ref="artifact:" + "a" * 64, digest="a" * 64, created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf_id, slice_id="A.verify",
        payload=[{"kind": "file", "ref": ".anvil/evidence.md"}],
        submitted_at=now_iso())
    conn.commit()
    run_exec = runs_service.create_run(
        conn, "dev", "T1", step_id="A.execute", slice_key="A", origin="step",
        workflow_id=wf_id)
    run_verify = runs_service.create_run(
        conn, "dev", "T1", step_id="A.verify", slice_key="A", origin="step",
        workflow_id=wf_id)
    _mark_running(conn, wf_id, "A.execute", run_exec["id"])
    _mark_running(conn, wf_id, "A.verify", run_verify["id"])

    r = _switch(mgr, conn, _item(run_exec["id"], "A.execute", "A"),
                "T1::slice::A.execute")
    exec_session = r.session_id
    assert exec_session
    assert r.context_key == "T1::slice::A.execute"

    r = _switch(mgr, conn, _item(run_verify["id"], "A.verify", "A"),
                "T1::slice::A.verify")
    verify_session = r.session_id
    assert verify_session and verify_session != exec_session
    assert r.context_key == "T1::slice::A.verify"

    rows = {
        row["task_key"]: dict(row)
        for row in conn.execute(
            "SELECT task_key, session_id, cycle_key FROM role_task_sessions "
            "WHERE role_slug='dev'").fetchall()
    }
    assert set(rows) == {"T1::slice::A.execute", "T1::slice::A.verify"}
    assert rows["T1::slice::A.execute"]["session_id"] == exec_session
    assert rows["T1::slice::A.verify"]["session_id"] == verify_session
    # cycle 维度仍可查询（同一 cycle 的两个 slice 共享 cycle_key）。
    assert {row["cycle_key"] for row in rows.values()} == {"A"}

    # 切回第一个 slice：恢复原会话，不新建、不串到第二个 slice。
    r = _switch(mgr, conn, _item(run_exec["id"], "A.execute", "A"),
                "T1::slice::A.execute")
    assert r.session_id == exec_session
    assert spawned[-1]["session_id"] == exec_session


def test_new_slice_context_seeds_from_legacy_cycle_slot(tmp_path, monkeypatch):
    conn, mgr, _spawned, wf_id = _setup(tmp_path, monkeypatch)
    now = now_iso()
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug,task_key,task_id,slice_key,session_id,cwd,workspace_path,"
        " status,created_at,updated_at) "
        "VALUES ('dev','T1::slice::A','T1','A','legacy-session','/legacy/cwd',"
        " '/legacy/ws','idle',?,?)", (now, now))
    conn.commit()
    memory_service.write_note(
        conn, "dev", "knowledge/t1/cycle-a-summary.md",
        "LEGACY-CYCLE-SUMMARY：上一个 cycle 的结论", kind="task_snapshot",
        scope="task", task_id="T1", cycle_key="A", tags=["cycle-summary"])
    run = runs_service.create_run(
        conn, "dev", "T1", step_id="A.execute", slice_key="A", origin="step",
        workflow_id=wf_id)
    _mark_running(conn, wf_id, "A.execute", run["id"])

    r = _switch(mgr, conn, _item(run["id"], "A.execute", "A"),
                "T1::slice::A.execute")

    row = conn.execute(
        "SELECT * FROM role_task_sessions WHERE task_key='T1::slice::A.execute'"
    ).fetchone()
    assert row is not None
    # 旧槽不被破坏；新槽不直接复用旧会话（否则两个 slice 会共享对话）。
    legacy = conn.execute(
        "SELECT session_id FROM role_task_sessions "
        "WHERE task_key='T1::slice::A'").fetchone()
    assert legacy["session_id"] == "legacy-session"
    assert row["session_id"] != "legacy-session"
    # workspace/cwd 从旧 cycle 槽继承，保证 --resume 语义和任务工作空间一致。
    assert row["workspace_path"] == "/legacy/ws"
    # 新 slice 的 CIC 由旧 cycle 摘要种子化。
    assert "LEGACY-CYCLE-SUMMARY" in _delivered_text(r)
    audit = conn.execute(
        "SELECT 1 FROM audit WHERE action='context.legacy_seeded' "
        "AND task_id='T1' LIMIT 1").fetchone()
    assert audit is not None
