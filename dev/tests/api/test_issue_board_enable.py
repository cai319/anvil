"""T5（issue #108）：问题板后启用。

公开接缝：POST /tasks/{tid}/issue-board/enable + 后续 reviewer 写入/findings。
语义（按 human 反馈修订）：human 只负责打开问题板；reviewer 由 Cindy/planner
按创建任务流程选择，审查者必须独立于实现者/发现问题者。
覆盖：done 后启用、workflow 运行中启用、启用触发 Cindy 规划、
已启用幂等、非 human/归档拒绝、reviewer 落库后立即写 finding。
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil.db import open_conn
from anvil.services import planning as planning_service
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import agent_headers as _agent_headers

pytestmark = pytest.mark.usefixtures("client")


def _finding(**over) -> dict:
    payload = {
        "title": "问题板后启用后立即补录的问题",
        "risk_type": "injection",
        "severity": "high",
        "module": "backend/api",
        "function_name": "run_command",
        "file_path": "backend/anvil/api/tasks.py",
        "line_numbers": "120-126",
        "preconditions": "攻击者能控制 task title",
        "reasoning_chain": "title 未过滤进入 shell=True。",
        "risk_description": "可执行任意本机命令。",
        "attack_path": "task title -> subprocess(shell=True)",
        "trigger_point": "创建任务时传入 title",
        "poc_status": "not_verified",
        "poc": "尚未构造可复现 PoC",
        "fix_priority": "P0",
        "fix_suggestion": "使用参数数组并禁止 shell=True。",
        "confidence": 80,
    }
    payload.update(over)
    return payload


async def _seed_roles(client) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "auditor", "ops"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _create(client, tid: str, **over) -> dict:
    r = await client.post(
        f"{API}/tasks", json={**task_payload(id_=tid), **over}, headers=human_headers())
    assert r.status_code == 201, r.text
    return r.json()


async def _finish(client, tid: str) -> None:
    patched = await client.patch(f"{API}/tasks/{tid}", json={"status": "in_review"},
                                 headers=human_headers())
    assert patched.status_code == 200, patched.text
    approved = await client.post(f"{API}/tasks/{tid}/review", json={"approve": True},
                                 headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


def _runs(app, tid: str) -> list[dict]:
    conn = open_conn(app.state.db_path)
    try:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM runs WHERE task_id=? ORDER BY rowid", (tid,))]
    finally:
        conn.close()


async def _cindy_sets_reviewers(client, app, tid: str, roles: list[str]):
    return await client.post(
        f"{API}/tasks/{tid}/reviewers", json={"roles": roles},
        headers=_agent_headers(app, "cindy", f"cindy-{tid}"))


async def test_enable_on_done_task_starts_cindy_reviewer_planning(client, app):
    app.state.orchestrator = None  # 测试不真的拉起 agent 进程；run 保持活跃。
    await _seed_roles(client)
    await _create(client, "T-EN-DONE", assignees=["dev"])
    await _finish(client, "T-EN-DONE")

    enabled = await client.post(
        f"{API}/tasks/T-EN-DONE/issue-board/enable", headers=human_headers())
    assert enabled.status_code == 200, enabled.text
    body = enabled.json()
    assert body["reviewers"] == []
    assert body["board"]["status"] == "in_progress"

    task = (await client.get(f"{API}/tasks/T-EN-DONE", headers=human_headers())).json()
    assert task["issue_board_enabled"] is True
    assert task["reviewer_roles"] == []
    assert task["status"] == "done"
    assert task["planner"] == "cindy"

    runs = _runs(app, "T-EN-DONE")
    assert len(runs) == 1
    run = runs[0]
    assert run["role_slug"] == "cindy"
    assert run["stage"] == "planning"
    assert "审查角色" in run["prompt"]
    # 发现问题的人不能审自己的问题；prompt 必须显式约束这一点。
    assert "独立于发现问题" in run["prompt"]
    assert "不要创建或修订 workflow 草案" in run["prompt"]

    # Cindy 用同一评审角色接口落库后，reviewer 可立即写 finding。
    setr = await _cindy_sets_reviewers(client, app, "T-EN-DONE", ["auditor"])
    assert setr.status_code == 200, setr.text
    assert setr.json()["reviewers"] == ["auditor"]
    # 结果评审阶段（done）应自动唤醒 reviewer 整理问题。
    assert any(r["role_slug"] == "auditor"
               and str(r["prompt"]).startswith("[anvil:findings]")
               for r in _runs(app, "T-EN-DONE"))

    reviewer = _agent_headers(app, "auditor", "auditor-enable-token")
    created = await client.post(f"{API}/tasks/T-EN-DONE/findings",
                                json=_finding(), headers=reviewer)
    assert created.status_code == 201, created.text


async def test_enable_allowed_while_workflow_running(client, app):
    app.state.orchestrator = None  # 测试不真的拉起 agent 进程；run 保持活跃。
    await _seed_roles(client)
    await _create(client, "T-EN-WF", assignees=["dev", "auditor"])
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, "T-EN-WF", {"steps": [
            {"id": "S1", "title": "实现", "role": "dev"},
            {"id": "S2", "title": "审核", "role": "auditor", "depends_on": ["S1"]},
        ]})
        conn.commit()
        assert wf["status"] == "running"
    finally:
        conn.close()

    enabled = await client.post(
        f"{API}/tasks/T-EN-WF/issue-board/enable", headers=human_headers())
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["reviewers"] == []
    assert len(_runs(app, "T-EN-WF")) == 1

    covered = await _cindy_sets_reviewers(client, app, "T-EN-WF", ["auditor"])
    assert covered.status_code == 200, covered.text
    # auditor 的 S2 还未完成：等该步骤处理 findings，不立即 wake。
    assert not any(r["role_slug"] == "auditor"
                   and str(r["prompt"]).startswith("[anvil:findings]")
                   for r in _runs(app, "T-EN-WF"))

    # 复用现有 reviewer 校验：运行中 workflow 必须覆盖 reviewer。
    uncovered = await _cindy_sets_reviewers(client, app, "T-EN-WF", ["ops"])
    assert uncovered.status_code == 409, uncovered.text
    assert "workflow" in uncovered.text


async def test_enable_wakes_reviewer_whose_step_already_passed(client, app):
    app.state.orchestrator = None
    await _seed_roles(client)
    await _create(client, "T-EN-PASSED", assignees=["auditor"])
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, "T-EN-PASSED", {"steps": [
            {"id": "S1", "title": "审核", "role": "auditor"},
        ]})
        conn.execute(
            "UPDATE workflow_steps SET status='approved' "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.commit()
    finally:
        conn.close()

    enabled = await client.post(
        f"{API}/tasks/T-EN-PASSED/issue-board/enable", headers=human_headers())
    assert enabled.status_code == 200, enabled.text
    setr = await _cindy_sets_reviewers(client, app, "T-EN-PASSED", ["auditor"])
    assert setr.status_code == 200, setr.text
    # 对应步骤已过：立即唤醒 reviewer 补 findings。
    assert any(r["role_slug"] == "auditor"
               and str(r["prompt"]).startswith("[anvil:findings]")
               for r in _runs(app, "T-EN-PASSED"))


async def test_enable_leaves_reviewers_to_cindy_and_is_idempotent(client, app):
    app.state.orchestrator = None  # 测试不真的拉起 agent 进程；run 保持活跃。
    await _seed_roles(client)
    await _create(client, "T-EN-ATOMIC", assignees=["dev"])

    first = await client.post(
        f"{API}/tasks/T-EN-ATOMIC/issue-board/enable", headers=human_headers())
    assert first.status_code == 200, first.text
    assert first.json()["reviewers"] == []

    task = (await client.get(f"{API}/tasks/T-EN-ATOMIC", headers=human_headers())).json()
    assert task["issue_board_enabled"] is True
    assert task["reviewer_roles"] == []

    # 等待 Cindy 期间再次启用：复用同一个活跃 planner run，不重复规划。
    again = await client.post(
        f"{API}/tasks/T-EN-ATOMIC/issue-board/enable", headers=human_headers())
    assert again.status_code == 200, again.text
    assert len(_runs(app, "T-EN-ATOMIC")) == 1

    setr = await _cindy_sets_reviewers(client, app, "T-EN-ATOMIC", ["auditor"])
    assert setr.status_code == 200, setr.text
    # todo 规划期不自动派 findings（创建任务流程）。
    assert not any(str(r["prompt"]).startswith("[anvil:findings]")
                   for r in _runs(app, "T-EN-ATOMIC"))
    settled = await client.post(
        f"{API}/tasks/T-EN-ATOMIC/issue-board/enable", headers=human_headers())
    assert settled.status_code == 200, settled.text
    assert settled.json()["reviewers"] == ["auditor"]
    assert len(_runs(app, "T-EN-ATOMIC")) == 1


async def test_enable_restarts_planner_that_predates_the_board(client, app):
    app.state.orchestrator = None
    await _seed_roles(client)
    await _create(client, "T-EN-PLAN", assignees=["dev"])
    conn = open_conn(app.state.db_path)
    try:
        old = planning_service.start_planner_run(
            conn, app.state.db_path, None, "T-EN-PLAN", "cindy")
    finally:
        conn.close()
    assert old["prompt"].startswith("[anvil:plan]")

    enabled = await client.post(
        f"{API}/tasks/T-EN-PLAN/issue-board/enable", headers=human_headers())
    assert enabled.status_code == 200, enabled.text

    runs = _runs(app, "T-EN-PLAN")
    assert len(runs) == 2
    by_id = {run["id"]: run for run in runs}
    assert by_id[old["id"]]["status"] == "abandoned"
    new = next(run for run in runs if run["id"] != old["id"])
    assert new["stage"] == "planning"
    assert "审查角色" in new["prompt"]
    assert "独立于发现问题" in new["prompt"]


async def test_suspended_non_findings_reviewer_run_does_not_block_board_wake(client, app):
    """真实回归：reviewer 已有 suspended 的 mention run 时，问题板仍必须唤醒 findings run。"""
    app.state.orchestrator = None
    await _seed_roles(client)
    await _create(client, "T-EN-SUSP", assignees=["dev"])
    await _finish(client, "T-EN-SUSP")

    enabled = await client.post(
        f"{API}/tasks/T-EN-SUSP/issue-board/enable", headers=human_headers())
    assert enabled.status_code == 200, enabled.text

    conn = open_conn(app.state.db_path)
    try:
        old = runs_service.create_run(
            conn, "auditor", "T-EN-SUSP", prompt="[anvil:reply] old mention")
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='idle' WHERE id=?",
            (old["id"],))
        conn.commit()
    finally:
        conn.close()

    setr = await _cindy_sets_reviewers(client, app, "T-EN-SUSP", ["auditor"])
    assert setr.status_code == 200, setr.text
    assert any(
        r["role_slug"] == "auditor"
        and str(r["prompt"]).startswith("[anvil:findings]")
        for r in _runs(app, "T-EN-SUSP")
    ), "board review must not be swallowed by an old suspended mention run"


async def test_enable_rejects_archived_task_and_non_human(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-ARCH", assignees=["dev"])
    await _finish(client, "T-EN-ARCH")
    archived = await client.post(f"{API}/tasks/T-EN-ARCH/archive",
                                 headers=human_headers())
    assert archived.status_code == 200, archived.text

    blocked = await client.post(
        f"{API}/tasks/T-EN-ARCH/issue-board/enable", headers=human_headers())
    assert blocked.status_code == 409, blocked.text
    task = (await client.get(f"{API}/tasks/T-EN-ARCH", headers=human_headers())).json()
    assert task["issue_board_enabled"] is False
    assert _runs(app, "T-EN-ARCH") == []

    await _create(client, "T-EN-AGENT", assignees=["dev"])
    denied = await client.post(
        f"{API}/tasks/T-EN-AGENT/issue-board/enable",
        headers=auth_headers("dev"))
    assert denied.status_code == 403, denied.text
