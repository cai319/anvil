"""持久会话延迟投影：run 创建时不写 CLAUDE.md，实际投递前才写。"""
from __future__ import annotations

from pathlib import Path

from anvil import config
from anvil.db import connect
from anvil.graph import nodes
from anvil.services import runs as runs_service
from anvil.services import task_workspace
from anvil.util import now_iso


def _packet_projection_env(tmp_path, monkeypatch, *, dedupe: bool):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "DEFERRED_PROJECTION", True)
    monkeypatch.setattr(config, "PROJECTION_STABLE_ONLY", False)
    monkeypatch.setattr(config, "CONTEXT_PACKET_DEDUPE", dedupe)
    # 模拟常驻会话：冷唤醒由 daemon 的 Context Packet 投递。
    monkeypatch.setattr(nodes, "_persistent_session", lambda conn, effective: {"ok": True})
    db = str(tmp_path / "p.db")
    conn = connect(db)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','包任务','TASKDESCRIPTION 不应重复注入','in_progress',?,?)",
        (now, now))
    conn.commit()
    run = runs_service.create_run(
        conn, "dev", "T1", prompt="STEPBODY 步骤正文",
        step_id="S1", workflow_id="W1")
    return conn, db, run


def _projected_text(conn, db, run):
    from anvil.services import task_workspace
    assert nodes.project_run_by_path(db, run["id"]) is True
    ws = task_workspace.resolve(conn, "T1")
    assert ws, "task workspace should exist"
    return (Path(ws) / "CLAUDE.md").read_text(encoding="utf-8")


def test_packet_cold_run_projects_stable_l0_only(tmp_path, monkeypatch):
    """#373: 冷包投递的 run 投影只写 L0，易变内容由包单独投递。"""
    conn, db, run = _packet_projection_env(tmp_path, monkeypatch, dedupe=True)
    try:
        text = _projected_text(conn, db, run)
        assert "TASKDESCRIPTION 不应重复注入" not in text
        assert "STEPBODY 步骤正文" not in text
    finally:
        conn.close()


def test_packet_dedupe_off_keeps_legacy_projection(tmp_path, monkeypatch):
    """#373 回滚路径：关闭 CONTEXT_PACKET_DEDUPE 恢复旧投影。"""
    conn, db, run = _packet_projection_env(tmp_path, monkeypatch, dedupe=False)
    try:
        text = _projected_text(conn, db, run)
        assert "TASKDESCRIPTION 不应重复注入" in text
    finally:
        conn.close()


def _stable_flag_env(tmp_path, monkeypatch, *, persistent):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "PROJECTION_STABLE_ONLY", True)
    monkeypatch.setattr(config, "CONTEXT_PACKET_DEDUPE", True)
    monkeypatch.setattr(
        nodes, "_persistent_session",
        lambda conn, effective: {"ok": True} if persistent else None)
    db = str(tmp_path / "stable.db")
    conn = connect(db)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','稳定投影','TASKDESCRIPTION 一次性运行也要看到','in_progress',?,?)",
        (now, now))
    conn.commit()
    run = runs_service.create_run(
        conn, "dev", "T1", prompt="STEPBODY 步骤正文",
        step_id="S1", workflow_id="W1")
    return conn, db, run


def test_stable_flag_keeps_full_projection_for_one_shot_runtime(
        tmp_path, monkeypatch):
    """#373: one-shot runtimes receive no packet, so volatile knowledge stays."""
    conn, db, run = _stable_flag_env(tmp_path, monkeypatch, persistent=False)
    try:
        text = _projected_text(conn, db, run)
        assert "TASKDESCRIPTION 一次性运行也要看到" in text
    finally:
        conn.close()


def test_stable_flag_projects_l0_only_for_persistent_session(
        tmp_path, monkeypatch):
    """The packet path delivers volatile blocks elsewhere, so projection is L0."""
    conn, db, run = _stable_flag_env(tmp_path, monkeypatch, persistent=True)
    try:
        text = _projected_text(conn, db, run)
        assert "TASKDESCRIPTION 一次性运行也要看到" not in text
    finally:
        conn.close()


def test_project_node_defers_then_projects_on_delivery(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "DEFERRED_PROJECTION", True)

    db = str(tmp_path / "t.db")
    conn = connect(db)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','延迟投影','实现功能','in_progress',?,?)", (now, now))
    conn.commit()
    run = runs_service.create_run(conn, "dev", "T1", prompt="做 T1")

    # 模拟持久会话：project_node 只标记 projecting，不写文件。
    monkeypatch.setattr(nodes, "_persistent_session",
                        lambda conn, effective: {"ok": True})
    nodes.project_node({}, {"configurable": {"db_path": db, "thread_id": run["id"]}})
    ws = task_workspace.resolve(conn, "T1")
    assert ws and not (Path(ws) / "CLAUDE.md").exists()
    assert runs_service.get_run(conn, run["id"])["status"] == "projecting"

    # 实际投递前投影：文件出现且包含任务正文。
    assert nodes.project_run_by_path(db, run["id"]) is True
    target = Path(ws) / "CLAUDE.md"
    assert target.exists()
    assert "实现功能" in target.read_text(encoding="utf-8")
    conn.close()
