"""Workflow API：草案批准 → 创建工作流（不生成子任务）、步骤提交、gate 审核、收件箱聚合。"""
from __future__ import annotations

from tests.inbox_support import sync_todos

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from tests.conftest import auth_headers, role_payload, runtime_payload, task_payload, human_headers  # noqa: E402

WF_TREE = {
    "feedback_rules": ["阻塞 @pm"],
    "steps": [
        {"id": "S1", "title": "需求基线", "role": "pm", "depends_on": [], "gate": True,
         "instructions": "产出 PRD", "acceptance": ["PRD"]},
        {"id": "S2", "title": "实现", "role": "developer", "depends_on": ["S1"]},
    ],
}


@pytest.fixture
async def seeded(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "lead"):
        await client.post("/api/v1/roles", json=role_payload(slug), headers=auth_headers())


async def _draft(client):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-WF", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "跳棋", "source_task": "T-WF", "kind": "workflow", "tree": WF_TREE})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_approve_workflow_draft_creates_workflow_not_tasks(client, seeded):
    did = await _draft(client)
    r = await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                          json={"draft_ids": [did]})
    assert r.json()["landed"] == [did]
    wf = await client.get("/api/v1/tasks/T-WF/workflow", headers=auth_headers())
    assert wf.status_code == 200
    body = wf.json()
    assert [s["step_id"] for s in body["steps"]] == ["S1", "S2"]
    assert body["steps"][0]["gate"] is True
    contract = await client.get(
        f"/api/v1/workflows/{body['id']}/contract", headers=auth_headers())
    assert contract.status_code == 200, contract.text
    # human 审批的 revision 必须记录 human，而不是草案作者 pm。
    assert contract.json()["approved_by"] == "human"
    # 不生成子任务（大厅只有高层任务）
    tasks = (await client.get("/api/v1/tasks", headers=auth_headers())).json()
    assert [t["id"] for t in tasks] == ["T-WF"]
    # 任务进入进行中
    assert tasks[0]["status"] == "in_progress"


async def test_workflow_history_marks_waiting_human(client, seeded, app):
    """历史执行行可区分“执行中”和“等待人工回复”。"""
    did = await _draft(client)
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-WF/workflow",
                            headers=auth_headers())).json()["id"]
    conn = open_conn(app.state.db_path)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, "
        "started_at, step_id, workflow_id) VALUES (?,?,?,?,?,?,?,?)",
        ("R-WAIT", "pm", "T-WF", "suspended", "waiting_human",
         "2026-01-01T00:00:00+00:00", "S1", wid))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R-WAIT' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    conn.close()

    history = await client.get("/api/v1/tasks/T-WF/workflows",
                               headers=auth_headers())
    assert history.status_code == 200, history.text
    assert history.json()[0]["waiting_human_count"] == 1


async def test_workflow_history_empty_step_waiting_count_is_zero(
        client, seeded, app):
    """v1.68: a workflow with no steps reports waiting_human_count=0, not null."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-EMPTY-WF"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        stamp = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            ("W-EMPTY", "T-EMPTY-WF", "{}", "done", stamp, stamp))
        conn.commit()
    finally:
        conn.close()

    history = await client.get("/api/v1/tasks/T-EMPTY-WF/workflows",
                               headers=auth_headers())
    assert history.status_code == 200, history.text
    rows = history.json()
    assert len(rows) == 1
    assert rows[0]["step_count"] == 0
    assert rows[0]["waiting_human_count"] == 0


async def test_approve_workflow_draft_on_closed_task_is_rejected(client, seeded):
    did = await _draft(client)
    cancelled = await client.post(
        "/api/v1/tasks/T-WF/cancel", headers=human_headers())
    assert cancelled.status_code == 200, cancelled.text
    r = await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                          json={"draft_ids": [did]})
    assert r.status_code == 409, r.text
    assert "terminal" in r.text


async def test_step_submit_gate_and_review(client, seeded, app):
    wid = None
    did = await _draft(client)
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-WF/workflow", headers=auth_headers())).json()["id"]

    # 模拟调度器启动 S1
    conn = open_conn(app.state.db_path)
    conn.execute("UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    conn.close()

    r = await client.post(f"/api/v1/workflows/{wid}/steps/S1/submit", headers=auth_headers("pm"),
                          json={"summary": "PRD 完成"})
    assert r.status_code == 200, r.text
    step = next(s for s in r.json()["steps"] if s["step_id"] == "S1")
    assert step["status"] == "submitted"       # gate 等待人工

    # 收件箱出现 gate 审核项
    sync_todos(client)
    inbox = (await client.get("/api/v1/inbox", headers=auth_headers())).json()
    gates = [i for i in inbox["items"] if i["kind"] == "gate"]
    assert len(gates) == 1

    r = await client.post(f"/api/v1/workflows/{wid}/steps/S1/review", headers=human_headers(),
                          json={"approve": True})
    step = next(s for s in r.json()["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    sync_todos(client)
    inbox = (await client.get("/api/v1/inbox", headers=auth_headers())).json()
    assert all(i["kind"] != "gate" for i in inbox["items"])


async def test_step_submit_quota_maps_to_429(client, seeded, monkeypatch):
    """检查作业配额耗尽时提交端点返回 429，而不是 500。"""
    import anvil.api.workflow as workflow_api
    from anvil.sandbox.errors import QuotaExceeded

    did = await _draft(client)
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-WF/workflow",
                            headers=auth_headers())).json()["id"]

    def quota_exceeded(*args, **kwargs):
        raise QuotaExceeded("task has 20 queued check jobs (limit 20)")

    monkeypatch.setattr(
        workflow_api.services.workflow, "submit_step", quota_exceeded)
    r = await client.post(
        f"/api/v1/workflows/{wid}/steps/S1/submit",
        headers=auth_headers("pm"), json={"summary": "done"})
    assert r.status_code == 429, r.text


async def test_replan_api_forwards_human_approve_flag(client, seeded, monkeypatch):
    """CLI --approve 必须真正传到服务层，而不是被端点丢弃。"""
    import anvil.api.workflow as workflow_api

    did = await _draft(client)
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-WF/workflow",
                            headers=auth_headers())).json()["id"]
    captured: dict = {}

    def fake_replan(conn, wid_, sid, role, reason, **kwargs):
        captured.update({"wid": wid_, "sid": sid, "role": role,
                         "reason": reason, **kwargs})
        return {"id": wid_, "task_id": "T-WF", "steps": []}

    monkeypatch.setattr(
        workflow_api.services.workflow, "replan_slice", fake_replan)
    r = await client.post(
        f"/api/v1/workflows/{wid}/steps/S1/replan", headers=human_headers(),
        json={"reason": "口径调整", "approve": True})
    assert r.status_code == 200, r.text
    assert captured["approve"] is True
    assert captured["actor_is_human"] is True


DECISION_TREE = {
    "steps": [
        {"id": "S1", "title": "修复", "role": "developer"},
        {"id": "S2", "title": "复验", "role": "pm", "depends_on": ["S1"]},
        {"id": "D", "kind": "decision", "title": "决策", "role": "developer",
         "depends_on": ["S2"], "on_reject": ["S1", "S2"]},
    ],
}


async def test_decision_step_api_approve_and_reject(client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-DEC", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "决策", "source_task": "T-DEC", "kind": "workflow", "tree": DECISION_TREE})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-DEC/workflow",
                            headers=auth_headers())).json()["id"]

    conn = open_conn(app.state.db_path)
    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=? "
                 "AND step_id IN ('S1','S2')", (wid,))
    conn.execute("UPDATE workflow_steps SET status='running' "
                 "WHERE workflow_id=? AND step_id='D'", (wid,))
    conn.commit()
    conn.close()

    r = await client.post(f"/api/v1/workflows/{wid}/steps/D/decide",
                          headers=auth_headers("developer"),
                          json={"approve": False, "feedback": "证据不足"})
    assert r.status_code == 200, r.text
    steps = {s["step_id"]: s for s in r.json()["steps"]}
    assert steps["S1"]["status"] == "pending"
    assert steps["S2"]["status"] == "pending"
    assert steps["D"]["status"] == "pending"
    assert steps["D"]["rework_count"] == 1

    conn = open_conn(app.state.db_path)
    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=? "
                 "AND step_id IN ('S1','S2')", (wid,))
    conn.execute("UPDATE workflow_steps SET status='running' "
                 "WHERE workflow_id=? AND step_id='D'", (wid,))
    conn.commit()
    conn.close()

    r = await client.post(f"/api/v1/workflows/{wid}/steps/D/decide",
                          headers=auth_headers("developer"),
                          json={"approve": True, "feedback": "通过"})
    assert r.status_code == 200, r.text
    steps = {s["step_id"]: s for s in r.json()["steps"]}
    assert steps["D"]["status"] == "approved"


async def test_escalate_api_forwards_evidence(client, seeded, app, monkeypatch):
    """POST /escalate must forward body.evidence to the service refresh."""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-ESC", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "升级", "source_task": "T-ESC", "kind": "workflow",
        "tree": DECISION_TREE})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-ESC/workflow",
                            headers=auth_headers())).json()["id"]

    import anvil.api.workflow as workflow_api
    captured: dict = {}

    def fake_escalate(conn, wid_, sid, role, reason, triggers=None,
                      proposed_decision=None, proposed_feedback=None,
                      run_id=None, evidence=None):
        captured.update({"wid": wid_, "sid": sid, "evidence": evidence,
                         "reason": reason})
        return {"id": wid_, "task_id": "T-ESC", "steps": []}

    monkeypatch.setattr(
        workflow_api.services.workflow, "escalate_step", fake_escalate)
    evidence = [{"kind": "test", "ref": "pytest"}]
    r = await client.post(
        f"/api/v1/workflows/{wid}/steps/D/escalate",
        headers=auth_headers("developer"),
        json={"reason": "附证据升级", "evidence": evidence})
    assert r.status_code == 200, r.text
    assert captured["wid"] == wid and captured["sid"] == "D"
    assert captured["reason"] == "附证据升级"
    assert captured["evidence"] == evidence


DYNAMIC_TREE = {
    "steps": [
        {"id": "P1", "title": "项目盘点与切片", "role": "pm", "kind": "plan_slices",
         "instructions": "盘点并切片"},
        {"id": "F1", "title": "最终报告", "role": "pm", "depends_on": ["P1"],
         "instructions": "汇总"},
    ],
    "loop": {
        "from": "P1",
        "execute": {"role": "developer", "subagent_hint": False},
        "verify": {"role": "pm", "subagent_hint": False},
        "fix": {"role": "developer", "subagent_hint": False},
        "verify2": {"role": "pm", "subagent_hint": False},
        # v1.62：新 loop 模板要求 decide.role != verify.role。
        "decide": {"role": "lead", "max_rework": 2, "subagent_hint": False},
    },
}


async def test_task_status_summary_includes_workflow_and_terminal_run(client, seeded, app):
    """大厅批量状态必须能拿到 workflow 与终态 run，而不是只看 active runs。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-SUM", assignees=["pm", "developer"]), headers=auth_headers())
    created = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "状态摘要", "source_task": "T-SUM", "kind": "workflow", "tree": WF_TREE})
    assert created.status_code == 201, created.text
    approved = await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                                 json={"draft_ids": [created.json()["id"]]})
    assert approved.status_code == 200, approved.text

    from anvil.services import runs as runs_service
    conn = open_conn(app.state.db_path)
    try:
        run = runs_service.create_run(conn, "pm", "T-SUM", prompt="状态摘要")
        runs_service.set_status(conn, run["id"], "failed", ended_at="2026-11-13T00:00:00+00:00",
                                failure_class="test")
    finally:
        conn.close()

    r = await client.get("/api/v1/tasks/status-summary?task_ids=T-SUM")
    assert r.status_code == 200, r.text
    item = r.json()[0]
    assert item["task_id"] == "T-SUM"
    assert item["workflow"]["steps"]
    assert item["workflow"]["total_count"] == len(item["workflow"]["steps"])
    assert item["workflow"]["done_count"] == 0
    assert item["workflow"]["aggregate_status"] == "pending"
    assert item["run_statuses"]["pm"]["status"] == "failed"


async def test_approve_revalidates_agent_draft_subagent_hint(client, seeded, app):
    """旧草案/人工改过的草案在审批时必须重新检查显式 hint，不能静默按 false 落库。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-HINT", assignees=["pm", "developer"]), headers=auth_headers())
    created = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "运行时切片", "source_task": "T-HINT", "kind": "workflow",
        "tree": DYNAMIC_TREE})
    assert created.status_code == 201, created.text
    did = created.json()["id"]

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute("SELECT tree_json FROM board_drafts WHERE id=?", (did,)).fetchone()
        tree = json.loads(row["tree_json"])
        del tree["loop"]["verify"]["subagent_hint"]
        conn.execute("UPDATE board_drafts SET tree_json=? WHERE id=?",
                     (json.dumps(tree), did))
        conn.commit()
    finally:
        conn.close()

    r = await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                          json={"draft_ids": [did]})
    assert r.status_code == 409, r.text
    assert "subagent_hint" in r.text
    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM workflows").fetchone()["n"] == 0
    finally:
        conn.close()


async def test_plan_slices_api_expands_runtime_plan(client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-DYN", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "运行时切片", "source_task": "T-DYN", "kind": "workflow",
        "tree": DYNAMIC_TREE})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    wid = (await client.get("/api/v1/tasks/T-DYN/workflow",
                            headers=auth_headers())).json()["id"]

    conn = open_conn(app.state.db_path)
    conn.execute("UPDATE workflow_steps SET status='running' "
                 "WHERE workflow_id=? AND step_id='P1'", (wid,))
    conn.commit()
    conn.close()

    plan = {"rationale": "按模块", "slices": [
        {"id": "auth", "title": "认证模块",
         "execute_steps": [{"id": "static", "title": "静态审计"}]},
        {"id": "pay", "title": "支付模块"},
    ]}
    r = await client.post(f"/api/v1/workflows/{wid}/steps/P1/plan",
                          headers=auth_headers("pm"), json=plan)
    assert r.status_code == 200, r.text
    body = r.json()
    steps = {s["step_id"]: s for s in body["steps"]}
    assert steps["P1"]["status"] == "approved"
    assert steps["F1"]["depends_on"] == ["P1.pay.decide"]
    assert steps["P1.auth.decide"]["kind"] == "decision"
    assert steps["P1.auth.decide"]["cycle_key"] == "auth"
    assert "slice_key" not in steps["P1.auth.decide"]

    # 幂等：重复提交不会重复生成
    r = await client.post(f"/api/v1/workflows/{wid}/steps/P1/plan",
                          headers=auth_headers("pm"), json=plan)
    assert r.status_code == 200, r.text
    assert len(r.json()["steps"]) == len(body["steps"])


async def test_mention_cindy_on_fresh_task_starts_clarification(client, seeded, app):
    """首次规划阶段 @cindy → 先澄清，不直接规划。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-MENTION", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/tasks/T-MENTION/mention", headers=auth_headers("pm"),
                          json={"target": "cindy",
                                "message": "这个项目需要增加安全复核阶段，请调整 loop"})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT role_slug, prompt FROM runs WHERE task_id='T-MENTION' "
            "AND role_slug='cindy' ORDER BY started_at DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert "安全复核阶段" in row["prompt"]
    assert "[anvil:clarify]" in row["prompt"]
    assert "[anvil:plan]" not in row["prompt"]


async def test_mention_cindy_on_running_workflow_triggers_replan(client, seeded, app):
    """已有 workflow 的任务 @cindy → 不进入澄清，仍拉起 planner 做修订判断。"""
    did = await _draft(client)
    await client.post("/api/v1/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [did]})
    r = await client.post("/api/v1/tasks/T-WF/mention", headers=auth_headers("pm"),
                          json={"target": "cindy",
                                "message": "这个项目需要增加安全复核阶段，请调整 loop"})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT role_slug, prompt FROM runs WHERE task_id='T-WF' "
            "AND role_slug='cindy' ORDER BY started_at DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert "安全复核阶段" in row["prompt"]
    assert "workflow/loop" in row["prompt"]
    assert "[anvil:clarify]" not in row["prompt"]


SLICED_TREE = {
    "feedback_rules": ["审计风险升级 @human"],
    "slices": [{
        "id": "A",
        "title": "认证模块审计",
        "execute_role": "pm",
        "verify_role": "developer",
        "fix_role": "pm",
        "decision_role": "developer",
        "execute_steps": [
            {"id": "static", "title": "静态审计", "acceptance": ["覆盖认证入口"]},
        ],
    }],
}


async def test_slice_draft_expands_to_loop_and_serial_chain_is_rejected(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-SLICE", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "代码审计", "source_task": "T-SLICE", "kind": "workflow",
        "tree": SLICED_TREE})
    assert r.status_code == 201, r.text
    steps = r.json()["tree"]["steps"]
    assert [s["id"] for s in steps] == [
        "A.scope", "A.static", "A.verify", "A.fix", "A.verify2", "A.decide",
    ]
    assert steps[-1]["kind"] == "decision"
    assert steps[-1]["on_reject"] == ["A.fix", "A.verify2"]

    # 同一任务同时只允许一个待审 workflow 草案；先驳回再验证串行结构校验。
    r = await client.post("/api/v1/board/drafts/reject", headers=human_headers(), json={
        "draft_id": r.json()["id"], "feedback": "换串行草案验证校验"})
    assert r.status_code == 200, r.text

    serial = {"steps": [
        {"id": f"S{i}", "title": f"step {i}", "role": ("pm", "developer")[i % 2],
         "depends_on": [f"S{i - 1}"] if i > 1 else []}
        for i in range(1, 9)
    ]}
    r = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "串行草案", "source_task": "T-SLICE", "kind": "workflow", "tree": serial})
    assert r.status_code == 409, r.text
    assert "flat serial chain" in r.text


async def test_validate_draft_is_a_true_dry_run(client, seeded):
    """board validate 跑与 create 相同的约束，但不写入草案。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-VAL", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts/validate",
                          headers=auth_headers("pm"), json={
        "goal": "跳棋", "source_task": "T-VAL",
        "kind": "workflow", "tree": WF_TREE})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    drafts = (await client.get("/api/v1/board/drafts",
                               params={"source_task": "T-VAL"},
                               headers=auth_headers())).json()
    assert drafts == []


async def test_validate_draft_reports_constraint_errors_without_writing(client, seeded):
    """校验失败返回 409，且不会留下半成品草案；Cindy 先修再提交。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-BAD", assignees=["pm", "developer"]), headers=auth_headers())
    r = await client.post("/api/v1/board/drafts/validate",
                          headers=auth_headers("pm"), json={
        "goal": "坏草案", "source_task": "T-BAD",
        "kind": "workflow", "tree": {"steps": []}})
    assert r.status_code == 409, r.text
    drafts = (await client.get("/api/v1/board/drafts",
                               params={"source_task": "T-BAD"},
                               headers=auth_headers())).json()
    assert drafts == []


async def test_task_list_exposes_planning_active(client, seeded, app):
    """大厅据 planning_active 隐藏已无意义的“启动（Cindy 规划）”。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-PLAN", assignees=["pm", "developer"]), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES (?,?,?,?,?)",
        ("R-PLAN", "cindy", "T-PLAN", "running",
         "2026-01-01T00:00:00+00:00"))
    conn.commit()
    conn.close()
    tasks = (await client.get("/api/v1/tasks", headers=auth_headers())).json()
    row = next(t for t in tasks if t["id"] == "T-PLAN")
    assert row["planning_active"] is True


async def test_workflow_approval_is_the_only_review_authorization(client, seeded, app):
    base = "/api/v1/board/drafts"
    task = "/api/v1/tasks/T-WF"
    h = human_headers()
    proposed = [
        {"title": "确定视频排期", "scope": "只调整可选项", "owner_role": "pm", "mode": "delegated"},
        {"title": "核对交付包", "scope": "核对报告和构建版本", "owner_role": "developer",
         "mode": "independent", "peer_roles": ["pm"], "trigger": "completion"},
    ]
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-WF", assignees=["pm", "developer"]), headers=auth_headers())
    draft = await client.post(base, headers=auth_headers("pm"), json={
        "goal": "交付", "source_task": "T-WF", "kind": "workflow",
        "tree": {**WF_TREE, "quality_review_plan": proposed}})
    assert draft.status_code == 201, draft.text
    data = draft.json()
    url = task + "/quality-reviews"
    assert (await client.get(url, headers=h)).json()["items"] == []
    ids = {"draft_ids": [data["id"]]}
    for body in (ids, {**ids, "expected_draft_revision": "old", "quality_review_plan": proposed}):
        assert (await client.post(base + "/approve", headers=h, json=body)).status_code == 409
    approval = {**ids, "expected_draft_revision": data["draft_revision"]}
    invalid = [dict(proposed[1], peer_roles=["developer"])]
    r = await client.post(base + "/approve", headers=h, json={**approval, "quality_review_plan": invalid})
    assert r.status_code == 409 and "quality_review_plan" in r.text
    assert (await client.get(url, headers=h)).json()["items"] == []
    edited = [dict(proposed[0], scope="只允许延后一天"), proposed[1]]
    payload = {**approval, "quality_review_plan": edited}
    r = await client.post(base + "/approve", headers=h, json=payload)
    assert r.status_code == 200, r.text
    assert (await client.post(base + "/approve", headers=h, json=payload)).status_code == 409
    latest = (await client.get(base + "/" + data["id"], headers=h)).json()
    assert latest["tree"]["quality_review_plan"] == edited
    items = (await client.get(url, headers=h)).json()["items"]
    assert len(items) == 2
    immediate = next(item for item in items if item["mode"] == "delegated")
    assert immediate["scope"] == edited[0]["scope"] and immediate["status"] == "pending"
    assert immediate["history"][0]["actor"] == "human"
    assert next(item for item in items if item["mode"] == "independent")["status"] == "scheduled"
