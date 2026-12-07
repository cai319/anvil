"""Planner Roster 渲染：workspace.repos 支持字符串与 {name, access} 对象。"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import planning, tasks as tasks_service


def _role(conn, slug: str, repos):
    from anvil.services import roles as roles_service

    roles_service.create(conn, slug=slug, display_name=slug, definition={
        "runtime": {"id": "claude-code"},
        "workspace": {"repos": repos},
        "responsibilities": [f"{slug} duty"],
    })


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    c = connect(str(tmp_path / "plan.db"))
    yield c
    c.close()


def test_render_roster_accepts_repo_objects(conn):
    """真实角色配置里的 repos 是 [{name, access}]，不能再让 join 直接炸掉。"""
    _role(conn, "pm", [{"name": "gomoku", "access": "write"}])
    _role(conn, "designer", ["plain-repo"])
    task = tasks_service.create(conn, title="丢骰子", assignees=["pm", "designer"])

    roster = planning.build_roster(conn, task["id"], ["pm", "designer"])
    text = planning.render_roster(conn, task["id"], roster)

    assert "gomoku(write)" in text
    assert "plain-repo" in text


def test_render_empty_roster_explains_binding_is_next(conn):
    """空 Roster 不是澄清阻塞项：提示后续规划会绑定或提交角色建议。"""
    task = tasks_service.create(conn, title="空 Roster 任务")
    text = planning.render_roster(conn, task["id"], [])
    assert "当前未绑定具体角色" in text
    assert "按 Meeple 匹配现有 Role" in text
    assert "工作流模板页" in text


def test_start_planner_run_with_repo_objects_does_not_fail(conn, tmp_path):
    """角色建议批准后的自动重规划必须能真正创建 run（回归 Type 错误）。"""
    _role(conn, "pm", [{"name": "gomoku", "access": "write"}])
    task = tasks_service.create(conn, title="丢骰子", assignees=["pm"])

    run = planning.start_planner_run(
        conn, str(tmp_path / "plan.db"), None, task["id"], "cindy",
        assignees=["pm"], extra_constraint="human 已批准角色建议", replace_active=True,
    )

    assert run["role_slug"] == "cindy"
    assert run["task_id"] == task["id"]
    assert "[anvil:plan]" in (run.get("prompt") or "")
    # Roster 不再冻结在 run prompt 里：由上下文装配器在冷唤醒时实时读取。
    from anvil.services import context_assembler

    packet = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="cindy", task_id=task["id"],
        stage="planning")
    assert "gomoku(write)" in packet.render()


# ---- #293: planner learns the acceptance-step marker only when enabled ----

def test_planner_prompt_includes_acceptance_step_rules_when_enabled(conn, tmp_path):
    config.ACCEPTANCE_STEP_ENABLED = True
    task = tasks_service.create(conn, title="审计任务")
    run = planning.start_planner_run(
        conn, str(tmp_path / "plan.db"), None, task["id"], "cindy",
        assignees=[], replace_active=True)
    prompt = run.get("prompt") or ""
    assert "accepts_task" in prompt
    assert "验收步骤" in prompt
    assert "loop body" in prompt


def test_planner_prompt_omits_acceptance_step_rules_when_disabled(conn, tmp_path):
    config.ACCEPTANCE_STEP_ENABLED = False
    task = tasks_service.create(conn, title="审计任务")
    run = planning.start_planner_run(
        conn, str(tmp_path / "plan.db"), None, task["id"], "cindy",
        assignees=[], replace_active=True)
    assert "accepts_task" not in (run.get("prompt") or "")
