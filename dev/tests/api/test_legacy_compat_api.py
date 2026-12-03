"""旧 workflow 的读模型兼容（issue #30，HTTP API 接缝）。

旧 ``plan_slices + loop`` workflow 仍由运行期计划展开；升级后的 slice/cycle 读
API 必须把它展示为「每行一个 plain slice、旧 slice_key 分组为 cycle」，且不把
legacy 行误当成 step 级 loop。
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

DYNAMIC_TREE = {
    "steps": [
        {"id": "P1", "title": "项目盘点与切片", "role": "pm",
         "kind": "plan_slices", "instructions": "盘点并切片"},
        {"id": "F1", "title": "最终报告", "role": "pm", "depends_on": ["P1"],
         "instructions": "汇总"},
    ],
    # 旧 workflow 级 loop 模板（不是 step 级 loop）。
    "loop": {
        "from": "P1",
        "execute": {"role": "developer", "subagent_hint": False},
        "verify": {"role": "pm", "subagent_hint": False},
        "fix": {"role": "developer", "subagent_hint": False},
        "verify2": {"role": "pm", "subagent_hint": False},
        "decide": {"role": "lead", "max_rework": 2, "subagent_hint": False},
    },
}


@pytest.fixture
async def seeded(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer", "lead"):
        await client.post("/api/v1/roles", json=role_payload(slug),
                          headers=auth_headers())


async def test_legacy_plan_slices_workflow_stays_plain_slices_and_cycles(
        client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-LEG", assignees=["pm", "developer"]), headers=auth_headers())
    draft = await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "旧运行时切片", "source_task": "T-LEG", "kind": "workflow",
        "tree": DYNAMIC_TREE})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        "/api/v1/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wid = (await client.get("/api/v1/tasks/T-LEG/workflow",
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
    r = await client.post(f"/api/v1/workflows/{wid}/steps/P1/plan",
                          headers=auth_headers("pm"), json=plan)
    assert r.status_code == 200, r.text

    body = (await client.get(f"/api/v1/workflows/{wid}/slices",
                             headers=auth_headers())).json()

    # 旧 plan 展开行仍是一行一个 plain slice；slice_key 分组为 cycle。
    by_id = {s["step_id"]: s for s in body["slices"]}
    assert by_id["P1"]["slice_kind"] == "plain"
    assert by_id["P1.auth.execute"]["cycle_key"] == "auth"
    assert by_id["P1.pay.execute"]["cycle_key"] == "pay"
    assert all(s["slice_kind"] == "plain" for s in body["slices"])
    assert all(s["loop_item_id"] is None for s in body["slices"])
    # 旧 workflow 级 loop 模板不冒充 step 级 loop。
    assert body["loops"] == []
    # 每行独立上下文（per-slice），key 用 step_id。
    for item in body["slices"]:
        assert item["context_key"] == f"T-LEG::slice::{item['step_id']}"
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["auth"]["slice_count"] >= 1
    assert cycles["pay"]["slice_count"] >= 1
    assert cycles["P1"]["slice_count"] == 1
