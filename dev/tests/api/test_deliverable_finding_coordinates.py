"""L2 API: 交付件 / finding 的稳定身份与 workflow/slice/cycle/loop/run 坐标 (#232).

Seam: 真实 FastAPI client + 临时 SQLite。只看公开 API 返回的条目形状：

- 交付件有稳定的 ``deliverable_id``（= ``id``），自动条目由执行身份计算；
- ``finding_id`` 是 finding 的稳定身份，finding 产物只按它归集；
- flat 交付件带 workflow/slice/run 坐标、cycle/loop 为空；
- loop 交付件从 ``workflow_slices`` 投影 cycle/loop 坐标；
- finding 带 ``slice_id``/``cycle_id``/``loop_item_id``。
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)
from tests.api.conftest import agent_headers, create_workflow

pytestmark = pytest.mark.usefixtures("client")


async def _seed_task(client, tid: str, *, role: str = "developer") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(role), headers=auth_headers())
    if role != "qa":
        await client.post(f"{API}/roles", json=role_payload("qa"), headers=auth_headers())
    resp = await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=[role]), headers=auth_headers())
    assert resp.status_code == 201, resp.text


def _set_evidence(app, wid: str, sid: str, evidence: list[dict]) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET evidence_json=? "
            "WHERE workflow_id=? AND step_id=?",
            (json.dumps(evidence), wid, sid))
        conn.commit()
    finally:
        conn.close()


def _set_slice_spec(app, wid: str, sid: str, deliverables: list[str]) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET slice_spec_json=? "
            "WHERE workflow_id=? AND step_id=?",
            (json.dumps({"acceptance": [], "deliverables": deliverables,
                         "stubs": []}), wid, sid))
        conn.commit()
    finally:
        conn.close()


def _enable_board(app, tid: str, role: str) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET issue_board_enabled=1 WHERE id=?", (tid,))
        conn.execute(
            "INSERT OR IGNORE INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (tid, role, "human", now_iso()))
        conn.commit()
    finally:
        conn.close()
    return agent_headers(app, role, f"{role}-coords-token")


async def _deliverables(client, tid: str) -> dict:
    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.asyncio
async def test_flat_deliverable_has_stable_id_and_coordinates(client, app):
    tid = "T-COORD-FLAT"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-FLAT", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
    })
    _set_evidence(app, wf["id"], "S1", [
        {"kind": "file", "ref": "work/out.txt", "label": "输出文件"},
    ])

    first = await _deliverables(client, tid)
    second = await _deliverables(client, tid)
    item = first["items"][0]
    assert item["id"] == second["items"][0]["id"]
    assert item["deliverable_id"] == item["id"]
    assert item["workflow_id"] == wf["id"]
    assert item["slice_id"] == "S1"
    assert item["step_id"] == "S1"
    assert item["cycle_id"] is None
    assert item["loop_item_id"] is None


@pytest.mark.asyncio
async def test_core_deliverable_declares_category_and_coordinates(client, app):
    tid = "T-COORD-CORE"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-CORE", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
    })
    _set_slice_spec(app, wf["id"], "S1", ["src/auth/service.py"])

    body = await _deliverables(client, tid)
    item = body["items"][0]
    assert item["category"] == "core"
    assert item["kind"] == "file"
    assert item["deliverable_id"] == item["id"]
    assert item["workflow_id"] == wf["id"]
    assert item["slice_id"] == "S1"
    assert item["cycle_id"] is None


@pytest.mark.asyncio
async def test_loop_deliverable_projects_cycle_and_loop_coordinates(client, app):
    tid = "T-COORD-LOOP"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-LOOP", {
        "steps": [{
            "id": "deliver", "title": "交付循环",
            "loop": {"cycles": ["c1", "c2"],
                     "body": [{"id": "implement", "role": "developer"}]},
        }],
    })
    body_step = "deliver.c1.implement"
    _set_evidence(app, wf["id"], body_step, [
        {"kind": "file", "ref": "work/c1.txt", "label": "C1 输出"},
    ])

    body = await _deliverables(client, tid)
    item = body["items"][0]
    assert item["workflow_id"] == wf["id"]
    assert item["slice_id"] == body_step
    assert item["step_id"] == body_step
    assert item["cycle_id"]
    assert item["loop_item_id"]
    assert item["cycle_id"] != item["loop_item_id"]


@pytest.mark.asyncio
async def test_explicit_deliverable_writes_and_returns_coordinates(client, app):
    tid = "T-COORD-EXPLICIT"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-EXPLICIT", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
    })
    created = await client.post(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
            "kind": "file", "ref": "docs/design.md", "title": "设计文档",
            "step_id": "S1"})
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["deliverable_id"] == item["id"]
    assert item["workflow_id"] == wf["id"]
    assert item["slice_id"] == "S1"
    assert item["cycle_id"] is None
    assert item["loop_item_id"] is None

    listed = await _deliverables(client, tid)
    stored = next(i for i in listed["items"] if i["id"] == item["id"])
    assert stored["deliverable_id"] == item["id"]
    assert stored["slice_id"] == "S1"
    assert stored["workflow_id"] == wf["id"]


@pytest.mark.asyncio
async def test_finding_has_stable_finding_id_and_coordinates(client, app):
    tid = "T-COORD-FINDING"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-FINDING", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
    })
    reviewer = _enable_board(app, tid, "qa")

    created = await client.post(f"{API}/tasks/{tid}/findings", headers=reviewer, json={
        "title": "坐标测试 finding",
        "workflow_id": wf["id"],
        "step_id": "S1",
    })
    assert created.status_code == 201, created.text
    finding = created.json()
    assert finding["finding_id"] == finding["id"]
    assert finding["workflow_id"] == wf["id"]
    assert finding["slice_id"] == "S1"
    assert finding["step_id"] == "S1"
    assert finding["cycle_id"] is None
    assert finding["loop_item_id"] is None

    fetched = await client.get(
        f"{API}/tasks/{tid}/findings/{finding['id']}", headers=auth_headers())
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["finding_id"] == finding["id"]
    assert fetched.json()["slice_id"] == "S1"


@pytest.mark.asyncio
async def test_finding_artifact_deliverable_exposes_coordinates(client, app):
    tid = "T-COORD-ARTIFACT"
    await _seed_task(client, tid)
    wf = create_workflow(app, "T-COORD-ARTIFACT", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
    })
    reviewer = _enable_board(app, tid, "qa")
    created = await client.post(f"{API}/tasks/{tid}/findings", headers=reviewer, json={
        "title": "产物坐标", "workflow_id": wf["id"], "step_id": "S1"})
    assert created.status_code == 201, created.text
    fid = created.json()["id"]

    linked = await client.post(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
            "kind": "file", "ref": "poc/repro.py", "title": "复现程序",
            "step_id": "S1", "finding_id": fid})
    assert linked.status_code == 201, linked.text
    deliverable = linked.json()
    assert deliverable["finding_id"] == fid
    assert deliverable["slice_id"] == "S1"

    artifacts = await client.get(
        f"{API}/tasks/{tid}/findings/{fid}/artifacts", headers=auth_headers())
    assert artifacts.status_code == 200, artifacts.text
    items = artifacts.json()["deliverables"]
    assert [i["id"] for i in items] == [deliverable["id"]]
    assert items[0]["deliverable_id"] == deliverable["id"]
    assert items[0]["finding_id"] == fid
    assert items[0]["slice_id"] == "S1"
