"""端到端验收（ticket #31）：48 slice + slice 级决策 + 重启恢复 + 旧 workflow。

可重复验收场景（只走 HTTP API + scheduler 接缝，断言外部可观察行为）：

1. **48 slice 展开**：一个交付 loop 的 cycles = 8 个 sub-issue（S1..S8），
   body = 6 个逻辑步骤（实现 → 单测 → 验证 → 文档 → 复核 → 收口），
   展开为 8 × 6 = 48 个 slice；每个 slice 有独立 per-slice 上下文 key
   ``<task>::slice::<step_id>``。
2. **48 slice 运行**：串行计划下 48 个 slice 依序派发/提交，loop header 与
   cycle 按 slice 状态聚合，最终 workflow 收口。
3. **S3 决策隔离**：并行计划下在 S3 路径的 slice 上发起人工决策。该 slice 的
   submit 返回 409，S3 的依赖后继保持等待；S1/S2 等其它 cycle 的 slice 继续
   提交、推进。human 用 ``reply_to`` 答复后 S3 解阻塞并继续。
4. **重启中途恢复**：模拟后端重启（``suspend_active``）后首个调度 tick 自动
   resume 运行中的 slice run，``recovery_count`` +1，且不记失败；连续恢复达到
   上限后转 ``environment``、写系统通知，且不再无限重启。
5. **旧 workflow 兼容**：旧 ``plan_slices + loop`` workflow 仍由读模型展示为
   plain slice（旧 ``slice_key`` 分组为 cycle，不冒充 step 级 loop），并且调度器
   仍能派发其运行期切片的 run。

运行：``cd dev && pytest tests/api/test_e2e_acceptance.py -q``
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.scheduler import Scheduler  # noqa: E402
from anvil.services import runs as runs_service  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import create_workflow as _create_workflow, list_slices as _slices

API = "/api/v1"
CYCLE_IDS = [f"S{i}" for i in range(1, 9)]
ROLES = ("developer", "tester", "qa", "writer", "lead", "pm")
STEP_ROLES = {
    "implement": "developer",
    "unit_test": "tester",
    "verify": "qa",
    "docs": "writer",
    "review": "lead",
    "close": "pm",
}
BODY_STEP_IDS = ["implement", "unit_test", "verify", "docs", "review", "close"]

VALID_BLOCK = {
    "questions": [
        {
            "id": "q1",
            "text": "S3 是否按方案 A 继续？",
            "options": [
                {"key": "A", "text": "按 A 继续"},
                {"key": "B", "text": "按 B 返工"},
            ],
            "recommend": "A",
        }
    ]
}


def _body() -> list[dict]:
    """6 个逻辑步骤的交付 body：实现后立即在同一个 cycle 内测试/验证。"""
    return [
        {"id": "implement", "title": "实现", "role": "developer"},
        {"id": "unit_test", "title": "单元测试", "role": "tester",
         "depends_on": ["implement"]},
        {"id": "verify", "title": "验证", "role": "qa", "depends_on": ["unit_test"]},
        {"id": "docs", "title": "文档", "role": "writer", "depends_on": ["verify"]},
        {"id": "review", "title": "复核", "role": "lead", "depends_on": ["docs"]},
        {"id": "close", "title": "收口", "role": "pm", "depends_on": ["review"]},
    ]


def delivery_definition(concurrency: str = "serial") -> dict:
    """8 sub-issue × 6 body step 的交付 loop（新模型）。"""
    return {"steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "concurrency": concurrency,
            "cycles": list(CYCLE_IDS),
            "body": _body(),
        },
    }]}


class _RecordingOrch:
    """记录 pump 事件；不推进真实图状态（scheduler 接缝）。"""

    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None) -> None:
        self.pumped.append((run_id, event))

    def resume_review(self, *args, **kwargs):
        return False


async def _seed(client, app) -> _RecordingOrch:
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ROLES:
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    orch = _RecordingOrch()
    app.state.orchestrator = orch
    return orch


async def _task(client, tid: str, assignees: list[str] | None = None) -> None:
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=assignees or list(ROLES)),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    from anvil.services import task_workspace
    target = task_workspace.path_for(tid) / "reports" / "e2e.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"evidence for {tid}", encoding="utf-8")


def _advance(app) -> None:
    """跑一轮调度推进（真实 Scheduler._advance_workflows + 假 orchestrator）。"""
    conn = open_conn(app.state.db_path)
    try:
        Scheduler(app.state.db_path, app.state.orchestrator)._advance_workflows(conn)
        conn.commit()
    finally:
        conn.close()


async def _submit(client, wid: str, step_id: str, role: str):
    return await client.post(
        f"{API}/workflows/{wid}/steps/{step_id}/submit",
        headers=auth_headers(role),
        json={"summary": f"{step_id} 完成",
              "evidence": [{"kind": "file", "ref": "reports/e2e.md"}]})


async def _running(client, wid: str) -> set[str]:
    body = await _slices(client, wid)
    return {s["step_id"] for s in body["slices"] if s["status"] == "running"}


def _step_ids() -> list[str]:
    return [f"deliver.{cycle}.{body}" for cycle in CYCLE_IDS
            for body in BODY_STEP_IDS]


def _expected_order() -> list[tuple[str, str]]:
    return [(f"deliver.{cycle}.{body}", STEP_ROLES[body])
            for cycle in CYCLE_IDS for body in BODY_STEP_IDS]


async def _session_token_for_run(app, run_id: str, role: str, tid: str) -> str:
    """为该 slice run 发放运行级会话 token（决策请求需要 run 上下文）。"""
    token = f"tok-{run_id}"
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES (?,?,?,?,?)", (token, role, run_id, tid, now_iso()))
        conn.commit()
    finally:
        conn.close()
    return token


async def _decisions(client, tid: str, **params) -> list[dict]:
    r = await client.get(f"{API}/tasks/{tid}/decisions",
                         headers=human_headers(), params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 1. 48 slice 展开 + per-slice 上下文
# ---------------------------------------------------------------------------


async def test_acceptance_delivery_loop_expands_to_48_slices(client, app):
    await _seed(client, app)
    await _task(client, "T-E2E-EXPAND")
    wf = _create_workflow(app, "T-E2E-EXPAND", delivery_definition())

    body = await _slices(client, wf["id"])
    assert len(body["slices"]) == 48
    assert [c["cycle_key"] for c in body["cycles"]] == CYCLE_IDS
    assert len(body["loops"]) == 1
    loop = body["loops"][0]
    assert loop["loop_item_id"] == "deliver"
    assert loop["cycles"] == CYCLE_IDS
    assert loop["body"] == BODY_STEP_IDS
    assert loop["slice_count"] == 48
    assert loop["done_count"] == 0

    # 48 个 slice 按计划顺序展开，坐标/角色与计划一致。
    assert [s["step_id"] for s in body["slices"]] == _step_ids()
    by_id = {s["step_id"]: s for s in body["slices"]}
    for cycle in CYCLE_IDS:
        for body_step in BODY_STEP_IDS:
            step_id = f"deliver.{cycle}.{body_step}"
            item = by_id[step_id]
            assert item["slice_kind"] == "loop_body"
            assert item["loop_item_id"] == "deliver"
            assert item["loop_item_id"] == "deliver"
            assert item["cycle_key"] == cycle
            assert item["logical_step_id"] == body_step
            assert item["role_slug"] == STEP_ROLES[body_step]
            assert item["status"] == "pending"

    # 每个 slice 有独立 context key。
    keys = [s["context_key"] for s in body["slices"]]
    assert len(keys) == len(set(keys)) == 48
    for item in body["slices"]:
        assert item["context_key"] == f"T-E2E-EXPAND::slice::{item['step_id']}"

    # 每个 cycle 有 6 个 slice，各自独立计数。
    assert all(c["slice_count"] == 6 and c["done_count"] == 0
               for c in body["cycles"])


# ---------------------------------------------------------------------------
# 2. 48 slice 全部运行并聚合完成
# ---------------------------------------------------------------------------


async def test_acceptance_all_48_slices_run_to_done(client, app):
    await _seed(client, app)
    await _task(client, "T-E2E-RUN")
    wf = _create_workflow(app, "T-E2E-RUN", delivery_definition())

    for step_id, role in _expected_order():
        _advance(app)
        running = await _running(client, wf["id"])
        assert running == {step_id}, f"expected only {step_id}, got {running}"
        submitted = await _submit(client, wf["id"], step_id, role)
        assert submitted.status_code == 200, submitted.text

    body = await _slices(client, wf["id"])
    assert all(s["status"] == "approved" for s in body["slices"])
    assert body["loops"][0]["status"] == "approved"
    assert body["loops"][0]["done_count"] == 48
    assert [c["status"] for c in body["cycles"]] == ["approved"] * 8
    assert all(c["done_count"] == 6 for c in body["cycles"])

    conn = open_conn(app.state.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert status["status"] == "done"

    # 48 个 slice 各自生成了独立 run（没有复用同一上下文/run）。
    run_ids = [s["run_id"] for s in body["slices"]]
    assert len([r for r in run_ids if r]) == 48
    assert len(set(run_ids)) == 48


# ---------------------------------------------------------------------------
# 3. S3 决策只阻塞 S3 路径，其它 cycle 继续
# ---------------------------------------------------------------------------


async def test_acceptance_decision_on_s3_blocks_only_s3_path(client, app):
    await _seed(client, app)
    await _task(client, "T-E2E-DEC")
    wf = _create_workflow(app, "T-E2E-DEC", delivery_definition("parallel"))

    # 并行 cycle 流水推进，直到 S3.implement(developer) 与 S1/S2 的后续 slice
    # 同时处于运行中。
    _advance(app)
    assert await _running(client, wf["id"]) == {"deliver.S1.implement"}
    assert (await _submit(client, wf["id"], "deliver.S1.implement",
                          "developer")).status_code == 200

    _advance(app)
    assert await _running(client, wf["id"]) == {
        "deliver.S1.unit_test", "deliver.S2.implement"}
    assert (await _submit(client, wf["id"], "deliver.S1.unit_test",
                          "tester")).status_code == 200
    assert (await _submit(client, wf["id"], "deliver.S2.implement",
                          "developer")).status_code == 200

    _advance(app)
    assert await _running(client, wf["id"]) == {
        "deliver.S1.verify", "deliver.S2.unit_test", "deliver.S3.implement"}
    s3 = {s["step_id"]: s for s in (await _slices(client, wf["id"]))["slices"]}[
        "deliver.S3.implement"]
    token = await _session_token_for_run(
        app, s3["run_id"], "developer", "T-E2E-DEC")

    # 角色在 S3.implement 的 run 里发起 slice 级人工决策。
    message = ("请确认 S3 方向\n\n```anvil-questions\n"
               + json.dumps(VALID_BLOCK, ensure_ascii=False) + "\n```")
    created = await client.post(
        f"{API}/tasks/T-E2E-DEC/mention",
        headers={"X-Anvil-Session": token},
        json={"target": "human", "message": message, "decision": True})
    assert created.status_code == 200, created.text
    pending = await _decisions(client, "T-E2E-DEC", state="pending")
    assert len(pending) == 1
    decision = pending[0]
    assert decision["slice_id"] == "deliver.S3.implement"
    assert decision["cycle_key"] == "S3"
    # #240: decision coordinates come from the canonical workflow_slices row.
    conn = open_conn(app.state.db_path)
    try:
        canonical = conn.execute(
            "SELECT loop_item_id FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=?",
            (wf["id"], "deliver.S3.implement")).fetchone()
    finally:
        conn.close()
    assert decision["loop_item_id"] == canonical["loop_item_id"]

    # 读模型把 pending 决策挂到精确 slice 与 cycle 上。
    body = await _slices(client, wf["id"])
    s3 = {s["step_id"]: s for s in body["slices"]}["deliver.S3.implement"]
    assert s3["pending_decision_id"] == decision["id"]
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["S3"]["pending_decision_count"] == 1
    assert all(cycles[c]["pending_decision_count"] == 0
               for c in CYCLE_IDS if c != "S3")

    # S3 路径被阻塞：submit 返回 409。
    blocked = await _submit(client, wf["id"], "deliver.S3.implement", "developer")
    assert blocked.status_code == 409, blocked.text
    assert decision["id"] in blocked.text

    # 其它 cycle 继续：S1/S2 的并行 slice 仍可提交。
    assert (await _submit(client, wf["id"], "deliver.S1.verify",
                          "qa")).status_code == 200
    assert (await _submit(client, wf["id"], "deliver.S2.unit_test",
                          "tester")).status_code == 200

    # 依赖 S3.implement 的后继保持等待；S1 路径继续推进到下一片。
    _advance(app)
    body = await _slices(client, wf["id"])
    by_id = {s["step_id"]: s for s in body["slices"]}
    assert by_id["deliver.S1.docs"]["status"] == "running"
    assert by_id["deliver.S2.verify"]["status"] == "running"
    assert by_id["deliver.S3.unit_test"]["status"] == "pending"
    assert by_id["deliver.S3.implement"]["status"] == "running"

    # human 精确答复后 S3 解阻塞并继续。
    answered = await client.post(
        f"{API}/tasks/T-E2E-DEC/mention", headers=human_headers(),
        json={"target": "developer", "message": "按推荐方案 A 继续",
              "reply_to": decision["id"], "answer": {"q1": "A"}})
    assert answered.status_code == 200, answered.text
    answered_items = await _decisions(client, "T-E2E-DEC", state="answered")
    assert [d["id"] for d in answered_items] == [decision["id"]]

    unblocked = await _submit(client, wf["id"], "deliver.S3.implement", "developer")
    assert unblocked.status_code == 200, unblocked.text
    _advance(app)
    body = await _slices(client, wf["id"])
    by_id = {s["step_id"]: s for s in body["slices"]}
    assert by_id["deliver.S3.unit_test"]["status"] == "running"


# ---------------------------------------------------------------------------
# 4. 重启中途自动恢复 + 恢复上限
# ---------------------------------------------------------------------------


async def test_acceptance_restart_mid_run_auto_resumes(
        client, app, requires_supported_platform):
    await _seed(client, app)
    await _task(client, "T-E2E-RESTART")
    wf = _create_workflow(app, "T-E2E-RESTART", delivery_definition())

    # 推进到第 4 个 slice 运行中（S1 的前三片已完成）。
    for step_id, role in _expected_order()[:3]:
        _advance(app)
        assert step_id in await _running(client, wf["id"])
        assert (await _submit(client, wf["id"], step_id, role)).status_code == 200
    _advance(app)
    current = {s["step_id"]: s
               for s in (await _slices(client, wf["id"]))["slices"]}[
        "deliver.S1.docs"]
    assert current["status"] == "running"
    run_id = current["run_id"]

    # 模拟后端重启：活跃 run 转 suspended/system_restart，再启动新一轮调度。
    # 假 orchestrator 不会把 created 推进为 running，这里补上「已被编排器拉起」。
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE runs SET status='running', started_at=? WHERE id=?",
                     (now_iso(), run_id))
        conn.commit()
        assert runs_service.suspend_active(conn) == 1
    finally:
        conn.close()

    orch = app.state.orchestrator
    orch.pumped.clear()
    Scheduler(app.state.db_path, orch).tick_once()

    assert (run_id, "resume") in orch.pumped
    run = (await client.get(f"{API}/runs/{run_id}", headers=auth_headers())).json()
    assert run["recovery_count"] == 1
    assert run["suspend_kind"] == "system_restart"
    assert run["failure_class"] is None
    assert run["ended_at"] is None

    # 工作流绑定不变（同一 slice 同一 run），且可以继续提交/推进。
    body = await _slices(client, wf["id"])
    by_id = {s["step_id"]: s for s in body["slices"]}
    assert by_id["deliver.S1.docs"]["run_id"] == run_id
    assert (await _submit(client, wf["id"], "deliver.S1.docs",
                          "writer")).status_code == 200
    _advance(app)
    assert (await _running(client, wf["id"])) == {"deliver.S1.review"}


async def test_acceptance_restart_recovery_cap_enforced(
        client, app, requires_supported_platform):
    await _seed(client, app)
    await _task(client, "T-E2E-CAP")
    wf = _create_workflow(app, "T-E2E-CAP", delivery_definition())

    _advance(app)
    current = {s["step_id"]: s
               for s in (await _slices(client, wf["id"]))["slices"]}[
        "deliver.S1.implement"]
    run_id = current["run_id"]

    conn = open_conn(app.state.db_path)
    try:
        # 假 orchestrator 不会把 created 推进为 running；先模拟已被拉起再停机。
        conn.execute("UPDATE runs SET status='running', started_at=? WHERE id=?",
                     (now_iso(), run_id))
        conn.commit()
        runs_service.suspend_active(conn)
        # 已连续自动恢复 3 次（上限）且上次尝试很久以前：下一次必须转 environment。
        conn.execute(
            "UPDATE runs SET recovery_count=3, started_at=? WHERE id=?",
            ("2020-01-01T00:00:00+00:00", run_id))
        conn.commit()
    finally:
        conn.close()

    orch = app.state.orchestrator
    orch.pumped.clear()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()

    assert (run_id, "resume") not in orch.pumped
    run = (await client.get(f"{API}/runs/{run_id}", headers=auth_headers())).json()
    assert run["status"] == "suspended"
    assert run["suspend_kind"] == "environment"
    assert run["recovery_exhausted"] == 1
    assert run["recovery_count"] == 3
    assert run["failure_class"] is None
    assert run["ended_at"] is None

    conn = open_conn(app.state.db_path)
    try:
        comment = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id='T-E2E-CAP' "
            "AND role_slug='system' AND kind='comment' "
            "ORDER BY created_at DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert comment is not None
    assert "system_restart_max_attempts" in comment["payload_json"]

    # 第二个 tick 不得再次恢复（无无限重启循环）。
    before = list(orch.pumped)
    Scheduler(app.state.db_path, orch).tick_once()
    assert orch.pumped == before


# ---------------------------------------------------------------------------
# 5. 旧 workflow 仍可读、仍可运行
# ---------------------------------------------------------------------------

LEGACY_TREE = {
    "steps": [
        {"id": "P1", "title": "项目盘点与切片", "role": "pm",
         "kind": "plan_slices", "instructions": "盘点并切片"},
        {"id": "F1", "title": "最终报告", "role": "pm", "depends_on": ["P1"],
         "instructions": "汇总"},
    ],
    "loop": {
        "from": "P1",
        "execute": {"role": "developer", "subagent_hint": False},
        "verify": {"role": "pm", "subagent_hint": False},
        "fix": {"role": "developer", "subagent_hint": False},
        "verify2": {"role": "pm", "subagent_hint": False},
        "decide": {"role": "lead", "max_rework": 2, "subagent_hint": False},
    },
}


async def test_acceptance_legacy_workflow_stays_readable_and_runnable(client, app):
    await _seed(client, app)
    await _task(client, "T-E2E-LEGACY", assignees=["pm", "developer"])
    draft = await client.post(
        f"{API}/board/drafts", headers=auth_headers("pm"), json={
            "goal": "旧运行时切片", "source_task": "T-E2E-LEGACY",
            "kind": "workflow", "tree": LEGACY_TREE})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wid = (await client.get(f"{API}/tasks/T-E2E-LEGACY/workflow",
                            headers=auth_headers())).json()["id"]

    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE workflow_steps SET status='running' "
                     "WHERE workflow_id=? AND step_id='P1'", (wid,))
        conn.commit()
    finally:
        conn.close()

    plan = {"rationale": "按模块", "slices": [
        {"id": "auth", "title": "认证模块"},
        {"id": "pay", "title": "支付模块"},
    ]}
    planned = await client.post(
        f"{API}/workflows/{wid}/steps/P1/plan", headers=auth_headers("pm"),
        json=plan)
    assert planned.status_code == 200, planned.text

    # 旧 workflow 仍被读模型正确展示：每行一个 plain slice，旧 slice_key 分组为
    # cycle，不冒充 step 级 loop；每行仍按 slice 拥有独立上下文。
    body = await _slices(client, wid)
    by_id = {s["step_id"]: s for s in body["slices"]}
    assert by_id["P1.auth.execute"]["slice_kind"] == "plain"
    assert by_id["P1.auth.execute"]["cycle_key"] == "auth"
    assert by_id["P1.pay.execute"]["cycle_key"] == "pay"
    assert by_id["P1.auth.execute"]["loop_item_id"] is None
    assert all(s["slice_kind"] == "plain" for s in body["slices"])
    assert body["loops"] == []
    for item in body["slices"]:
        assert item["context_key"] == f"T-E2E-LEGACY::slice::{item['step_id']}"

    # 旧 workflow 仍可运行：旧 loop 模板没有 scope 阶段，首个运行期切片是 execute；
    # 调度器仍能为它派发 run。
    _advance(app)
    body = await _slices(client, wid)
    dispatched = {s["step_id"]: s for s in body["slices"]}["P1.auth.execute"]
    assert dispatched["status"] == "running"
    assert dispatched["run_id"]
