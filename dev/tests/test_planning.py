"""角色感知规划的基础件：Roster、非破坏性绑定、规划标记、workflow supersede。"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.graph import nodes
from anvil.services import planning
from anvil.services import roles as roles_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import now_iso


def test_add_assignees_is_non_destructive(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    conn = connect(str(tmp_path / "t.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','t','todo',?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO task_assignees (task_id,role_slug,joined_at) VALUES ('T1','dev',?)", (now,)
    )
    conn.execute(
        "INSERT INTO task_role_claims (task_id,role_slug,status,updated_at) "
        "VALUES ('T1','dev','working',?)", (now,)
    )
    conn.commit()

    from anvil.services import roles as roles_service
    for slug in ("dev", "tester"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    tasks_service.add_assignees(conn, "T1", ["tester"])
    task = tasks_service.get(conn, "T1")
    assert task["assignees"] == ["dev", "tester"]
    claims = {c["role_slug"]: c["status"] for c in task["role_claims"]}
    assert claims["dev"] == "working"  # 已有 claim 不被清空
    assert claims["tester"] == "pending"


def test_build_roster_includes_capabilities_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    conn = connect(str(tmp_path / "t.db"))
    roles_service.create(conn, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": ["repo-a"]},
    })
    roster = planning.build_roster(conn, "T1", ["dev"])
    assert roster[0]["capabilities"]["python"] == 0.9
    assert roster[0]["max_parallel"] == 2
    assert roster[0]["repos"] == ["repo-a"]
    assert roster[0]["active_runs"] == 0


def test_plan_marker_avoids_reply_protocol(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    out = nodes._prompt_for_run(
        conn,
        {"role_slug": "cindy", "prompt": planning.PLAN_MARKER + "\n请基于 Roster 规划",
         "task_id": None},
        {"title": "t", "description": "d"},
    )
    assert "请基于 Roster 规划" in out
    assert "只做讨论与回复" not in out
    # planner 不应被通用 PROTOCOL 的「必须 claim」覆盖（PLANNING_PROTOCOL 明确禁止 claim）
    assert "第一步必须执行 `anvil task claim" not in out


def test_planning_protocol_uses_runtime_slicing():
    from anvil.graph.render import PLANNING_PROTOCOL

    assert "不要由你预先切片" in PLANNING_PROTOCOL
    assert "plan_slices" in PLANNING_PROTOCOL
    assert "anvil step plan" in PLANNING_PROTOCOL
    assert "loop" in PLANNING_PROTOCOL
    assert "角色分配只能由你" in PLANNING_PROTOCOL
    assert "所有绑定角色都必须参与" in PLANNING_PROTOCOL
    assert "--to cindy" in PLANNING_PROTOCOL


def test_planning_protocol_requires_deliverable_check():
    """Cindy 必须自动识别交付件任务，并把三要素核验落到 check 环节。"""
    from anvil.graph.render import PLANNING_PROTOCOL

    assert "交付件清单" in PLANNING_PROTOCOL
    assert "性质" in PLANNING_PROTOCOL
    assert "内容简介" in PLANNING_PROTOCOL
    assert "绝对路径" in PLANNING_PROTOCOL
    assert "check 环节" in PLANNING_PROTOCOL
    assert "verify/verify2/decide" in PLANNING_PROTOCOL
    assert "不得通过" in PLANNING_PROTOCOL
    assert "无具体交付件" in PLANNING_PROTOCOL


def test_planning_protocol_teaches_plain_human_handoff():
    """Cindy 的 @human 说明与草案 goal 必须让非技术读者直接看懂。"""
    from anvil.graph.render import PLANNING_PROTOCOL, workflow_instruction

    for needle in ("草案 id", "日常语言", "批准后", "驳回后",
                   "本次无具体交付件", "为什么需要这个角色"):
        assert needle in PLANNING_PROTOCOL
    text = workflow_instruction("plan_confirm_execute")
    assert "方案已产出，请确认" not in text
    assert "请确认" in text and "交付件" in text


def test_planning_protocol_keeps_decomposition_with_planner():
    """规划级分解只能由 Cindy 定义；执行角色只能提议或使用委派工单。"""
    from anvil.graph.render import PLANNING_PROTOCOL

    assert "规划级分解" in PLANNING_PROTOCOL
    assert "执行角色" in PLANNING_PROTOCOL
    assert "委派工单" in PLANNING_PROTOCOL
    assert "@cindy" in PLANNING_PROTOCOL


def test_task_size_block_flags_audit_and_wide_scope():
    assert "plan_slices + loop" in planning._task_size_block(
        {"title": "大型项目代码安全审计", "scope_paths": []})
    assert "plan_slices + loop" in planning._task_size_block(
        {"title": "普通任务", "scope_paths": ["a/**", "b/**", "c/**"]})
    assert "交付 loop" in planning._task_size_block(
        {"title": "大型项目代码安全审计", "scope_paths": []})
    assert planning._task_size_block({"title": "普通任务"}) == ""


def test_planning_protocol_teaches_delivery_loop_heuristics():
    """交付 loop：cycles=sub-issues，body 含实现/验证/决策，禁止平级全局 dev/test loop。"""
    from anvil.graph.render import PLANNING_PROTOCOL

    for needle in (
            "交付 loop", "step-level loop", "sub-issues", "cycles",
            "task-split artifact", "实现 + 验证", "slice 内立即",
            "平级", "全局 dev/test", "嵌套", "sub-module",
            "集成 loop", "depends_on", "交付 loop header"):
        assert needle in PLANNING_PROTOCOL, needle


def test_running_workflow_cannot_be_replaced(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','t','todo',?,?)",
        (now, now),
    )
    conn.commit()
    wf1 = workflow_service.create_workflow(
        conn, "T1", {"steps": [{"id": "S1", "title": "a", "role": "dev"}]})
    conn.execute("UPDATE workflow_steps SET status='running' WHERE workflow_id=?",
                 (wf1["id"],))
    conn.commit()

    with pytest.raises(Exception, match="workflow replacement is not allowed"):
        workflow_service.create_workflow(
            conn, "T1", {"steps": [{"id": "S1", "title": "b", "role": "dev"}]})

    old = workflow_service.get_workflow(conn, wf1["id"])
    assert old["status"] == "running"
    assert old["steps"][0]["status"] == "running"


def test_restart_running_workflow_keeps_history(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','t','todo',?,?)",
        (now, now),
    )
    conn.commit()
    wf1 = workflow_service.create_workflow(
        conn, "T1", {"steps": [{"id": "S1", "title": "a", "role": "dev"}]})
    conn.execute("UPDATE workflow_steps SET status='running' WHERE workflow_id=?",
                 (wf1["id"],))
    conn.commit()

    wf2 = workflow_service.create_workflow(
        conn, "T1", {"steps": [{"id": "S1", "title": "b", "role": "dev"}]},
        restart_running=True, restart_reason="范围变了，重新开始",
        restart_note="请沿用上次的报告")
    old = workflow_service.get_workflow(conn, wf1["id"])
    assert old["status"] == "terminated"
    assert old["termination_reason"] == "范围变了，重新开始"
    assert old["terminated_at"]
    assert old["steps"][0]["status"] == "failed"
    assert old["steps"][0]["failure_reason"] == "terminated"
    assert wf2["status"] == "running"
    assert wf2["execution_no"] == 2
    assert wf2["previous_workflow_id"] == wf1["id"]
    history = workflow_service.list_for_task(conn, "T1")
    assert [x["execution_no"] for x in history] == [2, 1]
    assert history[1]["status"] == "terminated"
    [notice] = [a["payload"]["body"] for a in tasks_service.list_activities(conn, "T1")
                if a["payload"].get("event") == "workflow_restarted"]
    assert "旧执行记录保留在任务历史中" in notice
    assert "第 2 次执行从头开始" in notice
    assert "系统会尝试清理旧切片会话" in notice
    assert "不保证继承旧切片计划" in notice
    assert "文件指纹仅用于核对，无法恢复文件" in notice
    assert "用户备注（仅供参考）：请沿用上次的报告" in notice


def test_planning_protocol_handles_brief_commitments_and_blockers():
    from anvil.graph.render import PLANNING_PROTOCOL
    for needle in ("简报 → workflow 交接", "跨轮阻塞处理", "question_decisions",
                   "阻塞性问题", "不得提交 workflow 草案",
                   "逐项核对强制条件", "不执行变量替换", "禁止靠删除必验项"):
        assert needle in PLANNING_PROTOCOL, needle
    assert "[已接受]" not in PLANNING_PROTOCOL
    assert "[阻塞]" not in PLANNING_PROTOCOL


def test_planning_protocol_teaches_template_meeple_workflow_chain():
    """#472: Cindy outputs a v2 Template + meeple_role_binding, not concrete roles."""
    from anvil.graph.render import PLANNING_PROTOCOL

    for needle in (
            "Workflow Template", "meeple_slots", "meeple_slot",
            "meeple_role_binding", "Meeple", "只读投影",
            "role_slots", "role_mapping"):
        assert needle in PLANNING_PROTOCOL, needle
    assert "绑定每个" in PLANNING_PROTOCOL or "每个 Meeple" in PLANNING_PROTOCOL


def test_restart_session_cleanup_failure_logs_identifiers_only(tmp_path, caplog, monkeypatch):
    from anvil.services import daemon
    from anvil.services.workflow_definition.create import _clear_restarted_slice_contexts

    def denied(*args):
        raise PermissionError("sensitive workspace contents")

    monkeypatch.setattr(daemon, "get_manager", lambda: None)
    monkeypatch.setattr(daemon, "clear_slice_sessions", denied)
    conn = connect(str(tmp_path / "sessions.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,task_id,slice_key,session_id,status,created_at,updated_at) "
            "VALUES ('editor','T1::slice::A','T1','A','old','idle',?,?)", (now, now))
        _clear_restarted_slice_contexts(conn, "T1")
        assert "slice_context_cleanup_failed task=T1 role=editor error=PermissionError" in caplog.text
        assert "sensitive workspace contents" not in caplog.text
    finally:
        conn.close()
