"""v1.8x #233: weight authorities, roster, verifier/reviewer, human gates.

Canonical names exposed additively beside v1.7x legacy names:
- requested weight (task authority) vs effective weight (workflow authority)
- ``roster`` from ``task_assignees`` (``assignee``/``assignees`` legacy)
- single ``verifier_role`` (alias of legacy ``reviewer``)
- ``board_reviewer_roles`` set (alias of legacy ``reviewer_roles``)
- humans are ``actor_type=human`` and never a ``role_slug``/reviewer
"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from anvil.services import weights
from tests.api.conftest import create_workflow
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


async def _seed(client, tid: str, assignees: list[str], *,
                issue_board: bool = False) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in assignees:
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    r = await client.post(
        f"{API}/tasks",
        json={**task_payload(id_=tid, assignees=assignees),
              "issue_board_enabled": issue_board},
        headers=human_headers())
    assert r.status_code == 201, r.text


async def _events(client, tid: str, kinds: str = "") -> list[dict]:
    params = {"kinds": kinds} if kinds else None
    r = await client.get(f"{API}/tasks/{tid}/events", params=params,
                         headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()["items"]


# ---- weight: requested (task) vs effective (workflow) ----------------------


async def test_weight_authorities_expose_requested_and_effective(client, app):
    await _seed(client, "T-WEIGHT", ["dev"])
    wf = create_workflow(app, "T-WEIGHT", {
        "weight": "light", "weight_rationale": "小范围可逆改动",
        "steps": [{"id": "S1", "title": "实现", "role": "dev"}],
    })

    body = (await client.get(
        f"{API}/tasks/T-WEIGHT/workflow-weight", headers=auth_headers())).json()
    # 请求值来自任务（尚无覆盖）；生效值来自 workflow，definition 只是输入。
    assert body["requested"] == {"weight": None, "source": None, "reason": None}
    assert body["effective"]["weight"] == "light"
    assert body["effective"]["source"] == "cindy"
    assert body["effective"]["workflow_id"] == wf["id"]
    assert body["running_workflow_id"] == wf["id"]
    assert body["running_weight"] == "light"

    # 人工覆盖只改任务请求值；运行中生效值不变（重启后生效）。
    override = await client.post(
        f"{API}/tasks/T-WEIGHT/workflow-weight",
        json={"weight": "strict", "reason": "高风险发布"},
        headers=human_headers())
    assert override.status_code == 200, override.text

    body = (await client.get(
        f"{API}/tasks/T-WEIGHT/workflow-weight", headers=auth_headers())).json()
    assert body["requested"] == {
        "weight": "strict", "source": "human", "reason": "高风险发布"}
    assert body["effective"]["weight"] == "light"
    assert body["effective"]["source"] == "cindy"


async def test_weight_override_requires_human(client, app):
    await _seed(client, "T-WEIGHT-RBAC", ["dev"])
    r = await client.post(
        f"{API}/tasks/T-WEIGHT-RBAC/workflow-weight",
        json={"weight": "light"}, headers=auth_headers("dev"))
    assert r.status_code == 403, r.text


# ---- workflow step verifier (single value) --------------------------------


async def test_workflow_step_exposes_single_verifier_role(client, app):
    await _seed(client, "T-VERIFY", ["dev", "auditor"])
    wf = create_workflow(app, "T-VERIFY", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "reviewer": "auditor"},
        {"id": "S2", "title": "审计", "role": "auditor"},
    ]})
    body = (await client.get(
        f"{API}/workflows/{wf['id']}", headers=auth_headers())).json()
    step = body["steps"][0]
    assert step["role_slug"] == "dev"
    assert step["verifier_role"] == "auditor"
    # legacy single-value alias stays for v1.7x readers.
    assert step["reviewer"] == "auditor"


# ---- gates: human-only approval -------------------------------------------


async def test_gate_review_rejects_agent_role(client, app):
    await _seed(client, "T-GATE-AUTH", ["dev"])
    wf = create_workflow(app, "T-GATE-AUTH", {"steps": [
        {"id": "S1", "title": "发布", "role": "dev", "gate": True},
    ]})
    denied = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/review",
        json={"approve": True}, headers=auth_headers("dev"))
    assert denied.status_code == 403, denied.text


# ---- human actor_type -----------------------------------------------------


async def test_human_approval_event_is_actor_type_human(client, app):
    await _seed(client, "T-HUMAN", ["dev", "auditor"])
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("dev"), json={
        "goal": "绑定审计角色", "source_task": "T-HUMAN", "kind": "role_suggestion",
        "tree": {"suggested_roles": [{
            "slug": "auditor", "display_name": "审计员",
            "description": "负责审计", "runtime": {"id": "claude-code"},
        }]},
    })
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve",
        json={"draft_ids": [draft.json()["id"]]}, headers=human_headers())
    assert approved.status_code == 200, approved.text

    comments = [e for e in await _events(client, "T-HUMAN", "message.comment")
                if e["actor"] == "human"]
    assert comments, "human approval should leave a comment activity"
    assert all(e["actor_type"] == "human" for e in comments)


# ---- role suggestion: human is not a role ---------------------------------


async def test_role_suggestion_rejects_reserved_human_slug(client, app):
    await _seed(client, "T-RS-HUMAN", ["dev"])
    r = await client.post(f"{API}/board/drafts", headers=auth_headers("dev"), json={
        "goal": "新增人", "source_task": "T-RS-HUMAN", "kind": "role_suggestion",
        "tree": {"suggested_roles": [{
            "slug": "human", "display_name": "自然人",
            "description": "不是角色", "runtime": {"id": "claude-code"},
        }]},
    })
    assert r.status_code == 409, r.text
    assert "human" in r.text


async def test_human_cannot_be_created_as_role(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    r = await client.post(
        f"{API}/roles", json=role_payload("human"), headers=human_headers())
    assert r.status_code == 422, r.text
    assert "human" in r.text


# ---- board reviewer roles: a set, never human -----------------------------


async def test_board_reviewer_roles_are_a_deduplicated_set(client, app):
    await _seed(client, "T-BOARD", ["dev", "auditor"], issue_board=True)
    added = await client.post(
        f"{API}/tasks/T-BOARD/reviewers",
        json={"roles": ["auditor", "auditor"]}, headers=human_headers())
    assert added.status_code == 200, added.text
    assert added.json()["reviewers"] == ["auditor"]
    assert added.json()["board_reviewer_roles"] == ["auditor"]

    task = (await client.get(f"{API}/tasks/T-BOARD", headers=auth_headers())).json()
    assert task["board_reviewer_roles"] == ["auditor"]
    assert task["reviewer_roles"] == ["auditor"]


async def test_board_reviewer_rejects_human(client, app):
    await _seed(client, "T-BOARD-HUMAN", ["dev"], issue_board=True)
    r = await client.post(
        f"{API}/tasks/T-BOARD-HUMAN/reviewers",
        json={"roles": ["human"]}, headers=human_headers())
    assert r.status_code == 409, r.text
    assert "human" in r.text


# ---- roster: canonical alias from task_assignees --------------------------


async def test_task_exposes_roster_and_legacy_assignees(client, app):
    await _seed(client, "T-ROSTER", ["dev", "auditor"])
    task = (await client.get(f"{API}/tasks/T-ROSTER", headers=auth_headers())).json()
    assert set(task["roster"]) == {"dev", "auditor"}
    assert task["assignees"] == task["roster"]
    assert task["assignee"] is None  # legacy field kept but unused


async def test_task_create_accepts_roster_alias(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "auditor"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
    r = await client.post(
        f"{API}/tasks",
        json={**task_payload(id_="T-ROSTER-IN"), "roster": ["dev", "auditor"]},
        headers=human_headers())
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body["roster"]) == {"dev", "auditor"}
    assert body["assignees"] == body["roster"]


# ---- sanity: the service helper mirrors the API authority model -----------


def test_weights_authorities_helper_requires_task(app):
    conn = open_conn(app.state.db_path)
    try:
        with pytest.raises(LookupError):
            weights.authorities(conn, "missing-task")
    finally:
        conn.close()
