"""v1.8x #215: workflow contract, Meeple binding, human revision approval."""
from __future__ import annotations

import pytest

from tests.conftest import (
    auth_headers,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)
from tests.api.conftest import create_workflow

API = "/api/v1"


async def _seed(client, app, tid="T-CONTRACT"):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    wf = create_workflow(app, tid, {
        "steps": [
            {"id": "S1", "title": "implement", "role": "developer"},
            {"id": "S2", "title": "verify", "role": "tester", "depends_on": ["S1"]},
        ],
    })
    return wf


@pytest.mark.asyncio
async def test_contract_binding_and_human_approval(client, app):
    wf = await _seed(client, app)
    wid = wf["id"]

    contract = await client.get(
        f"{API}/workflows/{wid}/contract", headers=auth_headers())
    assert contract.status_code == 200, contract.text
    body = contract.json()
    assert body["has_cycles"] is False
    assert body["steps"][0]["role_slug"] == "developer"

    # An agent cannot write the binding or approve the revision.
    denied = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=auth_headers("developer"))
    assert denied.status_code == 403
    denied = await client.post(
        f"{API}/workflows/{wid}/approve", headers=auth_headers("developer"))
    assert denied.status_code == 403

    bound = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=human_headers())
    assert bound.status_code == 200, bound.text
    assert bound.json()["meeple_role_binding"] == {"meeple_dev": "developer"}

    approved = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["revision_status"] == "approved"
    assert approved.json()["approved_revision_id"]


@pytest.mark.asyncio
async def test_binding_rejects_non_roster_role(client, app):
    wf = await _seed(client, app, tid="T-CONTRACT-2")
    r = await client.post(
        f"{API}/workflows/{wf['id']}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "stranger"}},
        headers=human_headers())
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_binding_change_demotes_approval_and_reports_sources(client, app):
    """绑定变更会让审批锁失效，并把 binding source 暴露给契约视图。"""
    wf = await _seed(client, app, tid="T-CONTRACT-3")
    wid = wf["id"]

    initial = (await client.get(
        f"{API}/workflows/{wid}/contract", headers=auth_headers())).json()
    assert initial["revision_status"] == "approved"
    assert initial["approved_revision_id"] == initial["revision_id"]
    assert initial["binding_changed"] is False

    bound = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=human_headers())
    assert bound.status_code == 200, bound.text
    body = bound.json()
    assert body["revision_status"] == "draft"
    # 审批锁：demote 后不能继续指向一份 draft revision。
    assert body["approved_revision_id"] is None
    assert body["binding_changed"] is True
    assert body["revision_binding"] == {}
    assert body["binding_sources"] == {"meeple_dev": "workflow"}
    assert body["roster"] == ["developer", "tester"]
    assert body["role_suggestion_blockers"] == []
    assert body["steps"][0]["role_binding_source"] == "workflow"

    approved = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["revision_status"] == "approved"
    assert body["binding_changed"] is False
    assert body["approved_revision_id"] == body["revision_id"]
    assert body["approved_by"] == "human"


@pytest.mark.asyncio
async def test_reject_requires_draft_and_rebinds_to_unlock(client, app):
    """approved revision 不可变；驳回会清空审批指针，重新绑定后才能再批准。"""
    wf = await _seed(client, app, tid="T-CONTRACT-4")
    wid = wf["id"]

    rejected_approved = await client.post(
        f"{API}/workflows/{wid}/reject", headers=human_headers(),
        json={"reason": "不应改已批准"})
    assert rejected_approved.status_code == 409

    await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=human_headers())

    denied = await client.post(
        f"{API}/workflows/{wid}/reject", headers=auth_headers("developer"),
        json={"reason": "agent"})
    assert denied.status_code == 403

    rejected = await client.post(
        f"{API}/workflows/{wid}/reject", headers=human_headers(),
        json={"reason": "角色绑定不对"})
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["revision_status"] == "rejected"
    assert body["approved_revision_id"] is None
    assert body["rejection_reason"] == "角色绑定不对"

    locked = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert locked.status_code == 409

    rebound = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "tester"}},
        headers=human_headers())
    assert rebound.status_code == 200, rebound.text
    assert rebound.json()["revision_status"] == "draft"

    approved = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["revision_status"] == "approved"


@pytest.mark.asyncio
async def test_contract_exposes_role_suggestion_blockers_and_locks_approval(
        client, app):
    """Roster 与 Role Suggestion blockers 必须对契约视图可见，且阻止批准。"""
    wf = await _seed(client, app, tid="T-CONTRACT-5")
    wid = wf["id"]
    draft = await client.post(
        f"{API}/board/drafts", headers=auth_headers("developer"),
        json={
            "goal": "需要审计能力",
            "source_task": "T-CONTRACT-5",
            "kind": "role_suggestion",
            "tree": {
                "apply_mode": "authorize",
                "suggested_roles": [{"slug": "developer"}],
                "requested_assignees": ["developer"],
            },
        })
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]

    await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=human_headers())

    contract = (await client.get(
        f"{API}/workflows/{wid}/contract", headers=auth_headers())).json()
    assert contract["roster"] == ["developer", "tester"]
    blockers = contract["role_suggestion_blockers"]
    assert blockers and blockers[0]["draft_id"] == draft_id
    assert blockers[0]["reason"] == "pending_role_suggestion"

    blocked = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert detail["impact"]["role_suggestion_blockers"][0]["draft_id"] == draft_id
