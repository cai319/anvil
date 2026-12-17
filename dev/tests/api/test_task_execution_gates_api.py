"""v1.87.7 任务执行门控 API：claim / submit / planner 统一映射 409。"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from anvil.util import new_id, now_iso
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("developer", "qa-role"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _create(client, tid: str, **over) -> dict:
    r = await client.post(
        f"{API}/tasks", json={**task_payload(id_=tid), **over},
        headers=auth_headers())
    assert r.status_code == 201, r.text
    return r.json()


async def _claim(client, tid: str, role: str = "qa-role"):
    return await client.post(
        f"{API}/tasks/{tid}/claim", json={}, headers=auth_headers(role))


async def _submit(client, tid: str, *, role: str = "qa-role", **body):
    headers = human_headers() if role == "human" else auth_headers(role)
    return await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "done", **body},
        headers=headers)


def _db(app):
    return open_conn(app.state.db_path)


def _set_task(app, tid: str, **fields) -> None:
    conn = _db(app)
    try:
        assignments = ", ".join(f"{key}=?" for key in fields)
        conn.execute(
            f"UPDATE tasks SET {assignments} WHERE id=?",
            (*fields.values(), tid))
        conn.commit()
    finally:
        conn.close()


def _claim_statuses(app, tid: str) -> dict[str, str]:
    conn = _db(app)
    try:
        return {row["role_slug"]: row["status"] for row in conn.execute(
            "SELECT role_slug, status FROM task_role_claims WHERE task_id=?",
            (tid,))}
    finally:
        conn.close()


async def test_ordinary_direct_task_claim_and_submit_not_blocked(client, seeded):
    await _create(client, "T-DIRECT", assignees=["qa-role"])
    assert (await _claim(client, "T-DIRECT")).status_code == 200
    body = await _submit(client, "T-DIRECT")
    assert body.status_code == 200, body.text
    assert body.json()["status"] == "in_review"


@pytest.mark.parametrize("status", ["in_progress", "stale"])
async def test_active_clarification_blocks_claim_and_submit_api(
        client, app, seeded, status):
    await _create(client, "T-CLAR-GATE", assignees=["qa-role"])
    _set_task(app, "T-CLAR-GATE", status="in_progress", clarification_status=status)

    claimed = await _claim(client, "T-CLAR-GATE")
    assert claimed.status_code == 409, claimed.text
    assert "T-CLAR-GATE" in claimed.text
    assert status in claimed.text
    assert "confirm or skip the intent brief first" in claimed.text

    submitted = await _submit(client, "T-CLAR-GATE")
    assert submitted.status_code == 409, submitted.text
    assert "T-CLAR-GATE" in submitted.text
    assert status in submitted.text
    assert "confirm or skip the intent brief first" in submitted.text

    task = (await client.get(
        f"{API}/tasks/T-CLAR-GATE", headers=auth_headers())).json()
    assert task["status"] == "in_progress"
    assert _claim_statuses(app, "T-CLAR-GATE") == {"qa-role": "pending"}


async def test_active_clarification_blocks_single_task_claim_and_submit_api(
        client, app, seeded):
    await _create(client, "T-CLAR-SINGLE")
    _set_task(app, "T-CLAR-SINGLE", clarification_status="in_progress")
    blocked_claim = await _claim(client, "T-CLAR-SINGLE")
    assert blocked_claim.status_code == 409, blocked_claim.text
    assert (await client.get(
        f"{API}/tasks/T-CLAR-SINGLE", headers=auth_headers())).json()["status"] == "todo"

    _set_task(app, "T-CLAR-SINGLE", status="in_progress")
    blocked_submit = await _submit(client, "T-CLAR-SINGLE")
    assert blocked_submit.status_code == 409, blocked_submit.text
    assert (await client.get(
        f"{API}/tasks/T-CLAR-SINGLE", headers=auth_headers())).json()["status"] == "in_progress"

    await _create(client, "T-CLAR-SINGLE-OK")
    _set_task(app, "T-CLAR-SINGLE-OK", clarification_status="confirmed")
    assert (await _claim(client, "T-CLAR-SINGLE-OK")).status_code == 200
    submitted = await _submit(client, "T-CLAR-SINGLE-OK")
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "in_review"


async def test_plan_first_todo_claim_blocked_until_confirmed_or_skipped(
        client, app, seeded):
    await _create(client, "T-PF-GATE", assignees=["qa-role"], plan_first=True)

    blocked = await _claim(client, "T-PF-GATE")
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert "T-PF-GATE" in detail
    assert "plan_first" in detail
    assert "/plan" in detail and "/dispatch" in detail
    assert "confirm or skip" in detail
    assert (await client.get(
        f"{API}/tasks/T-PF-GATE", headers=auth_headers())).json()["status"] == "todo"
    assert _claim_statuses(app, "T-PF-GATE") == {"qa-role": "pending"}

    _set_task(app, "T-PF-GATE", clarification_status="skipped")
    claimed = await _claim(client, "T-PF-GATE")
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["status"] == "in_progress"
    submitted = await _submit(client, "T-PF-GATE")
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "in_review"


async def test_confirmed_plan_first_task_can_claim(client, app, seeded):
    await _create(client, "T-PF-CONFIRMED", assignees=["qa-role"], plan_first=True)
    _set_task(app, "T-PF-CONFIRMED", clarification_status="confirmed")

    claimed = await _claim(client, "T-PF-CONFIRMED")
    assert claimed.status_code == 200, claimed.text


async def test_legacy_plan_first_in_progress_task_claim_not_blocked(
        client, app, seeded):
    await _create(client, "T-PF-LEGACY", assignees=["qa-role"], plan_first=True)
    _set_task(app, "T-PF-LEGACY", status="in_progress")

    claimed = await _claim(client, "T-PF-LEGACY")
    assert claimed.status_code == 200, claimed.text


async def test_claim_blocked_by_active_planner_run_pending_draft_and_workflow(
        client, app, seeded):
    await _create(client, "T-PLAN-ACTIVE", assignees=["qa-role"],
                  planner="qa-role")
    conn = _db(app)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES (?,?,?,?,?)",
            (new_id(), "qa-role", "T-PLAN-ACTIVE", "running", now_iso()))
        conn.commit()
    finally:
        conn.close()
    planner_blocked = await _claim(client, "T-PLAN-ACTIVE")
    assert planner_blocked.status_code == 409, planner_blocked.text
    assert "planner" in planner_blocked.text

    await _create(client, "T-PENDING-DRAFT", assignees=["qa-role"])
    conn = _db(app)
    try:
        conn.execute(
            "INSERT INTO board_drafts (id,goal,tree_json,status,created_at,source_task,kind) "
            "VALUES (?,?,?,?,?,?,?)",
            (new_id(), "g", "{}", "pending", now_iso(),
             "T-PENDING-DRAFT", "workflow"))
        conn.commit()
    finally:
        conn.close()
    draft_blocked = await _claim(client, "T-PENDING-DRAFT")
    assert draft_blocked.status_code == 409, draft_blocked.text
    assert "pending planning draft" in draft_blocked.text

    await _create(client, "T-RUNNING-WF", assignees=["qa-role"])
    conn = _db(app)
    try:
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (new_id(), "T-RUNNING-WF", "{}", "running", now_iso(), now_iso()))
        conn.commit()
    finally:
        conn.close()
    wf_blocked = await _claim(client, "T-RUNNING-WF")
    assert wf_blocked.status_code == 409, wf_blocked.text
    assert "running workflow" in wf_blocked.text


async def test_team_human_force_finalize_blocked_during_active_clarification(
        client, app, seeded):
    await _create(client, "T-TEAM-FORCE",
                  assignees=["developer", "qa-role"], plan_first=True)
    _set_task(app, "T-TEAM-FORCE", clarification_status="skipped")
    assert (await _claim(client, "T-TEAM-FORCE", role="qa-role")).status_code == 200
    _set_task(app, "T-TEAM-FORCE", clarification_status="in_progress")

    blocked = await _submit(client, "T-TEAM-FORCE", role="human")
    assert blocked.status_code == 409, blocked.text
    assert "confirm or skip the intent brief first" in blocked.text

    task = (await client.get(
        f"{API}/tasks/T-TEAM-FORCE", headers=auth_headers())).json()
    assert task["status"] == "in_progress"
    assert _claim_statuses(app, "T-TEAM-FORCE") == {
        "developer": "pending", "qa-role": "working"}

    _set_task(app, "T-TEAM-FORCE", clarification_status="skipped")
    finalized = await _submit(client, "T-TEAM-FORCE", role="human")
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["status"] == "in_review"


@pytest.mark.parametrize("status", ["in_progress", "stale"])
async def test_plan_endpoint_maps_active_clarification_to_409(
        client, app, seeded, status):
    await _create(client, "T-PLAN-GATE", assignees=["qa-role"],
                  plan_first=True, planner="qa-role")
    _set_task(app, "T-PLAN-GATE", clarification_status=status)

    response = await client.post(
        f"{API}/tasks/T-PLAN-GATE/plan", headers=human_headers())
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "T-PLAN-GATE" in detail
    assert status in detail
    assert "confirm or skip the intent brief first" in detail


async def test_skip_endpoint_releases_plan_first_claim_gate(
        client, app, seeded):
    await _create(client, "T-SKIP-FLOW", assignees=["developer"],
                  plan_first=True)
    dispatched = await client.post(
        f"{API}/tasks/T-SKIP-FLOW/dispatch", headers=human_headers())
    assert dispatched.status_code == 201, dispatched.text
    assert dispatched.json()["mode"] == "clarifying"

    blocked = await _claim(client, "T-SKIP-FLOW", role="developer")
    assert blocked.status_code == 409, blocked.text

    skipped = await client.post(
        f"{API}/tasks/T-SKIP-FLOW/clarification/skip",
        headers=human_headers(), json={})
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["clarification"]["status"] == "skipped"

    # 跳过会启动 planner run；规划期仍按 planning_conflict 锁定。
    planner_blocked = await _claim(client, "T-SKIP-FLOW", role="developer")
    assert planner_blocked.status_code == 409, planner_blocked.text
    assert "planner" in planner_blocked.text

    conn = _db(app)
    try:
        conn.execute(
            "UPDATE runs SET status='failed' WHERE task_id=?",
            ("T-SKIP-FLOW",))
        conn.commit()
    finally:
        conn.close()
    released = await _claim(client, "T-SKIP-FLOW", role="developer")
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "in_progress"
