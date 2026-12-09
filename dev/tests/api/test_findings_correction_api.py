"""H2 HTTP seam: correction verbs, actor rules and evidence refs.

Only HTTP-visible behavior is asserted here; the actor x state matrix lives in
``tests/test_findings_correction.py`` against the service seam.
"""
from __future__ import annotations

import pytest

from anvil import config
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import agent_headers as _agent_headers

pytestmark = pytest.mark.usefixtures("client")


def finding_payload(**over) -> dict:
    payload = {
        "title": "命令行参数注入导致任意命令执行",
        "risk_type": "injection",
        "severity": "critical",
        "module": "backend/api",
        "function_name": "run_command",
        "file_path": "backend/anvil/api/tasks.py",
        "line_numbers": "120-126",
        "preconditions": "攻击者能控制 task title 并触发 run_command",
        "reasoning_chain": "title 未过滤进入 shell=True；随后拼接执行。",
        "risk_description": "可执行任意本机命令，拿到当前用户权限。",
        "attack_path": "消息入口：task title -> source: title -> sink: subprocess(shell=True)",
        "trigger_point": "创建任务时传入 title",
        "poc_status": "provided",
        "poc": "curl -s ...",
        "fix_priority": "P0",
        "fix_suggestion": "使用参数数组并禁止 shell=True；对 title 做白名单校验。",
        "confidence": 88,
    }
    payload.update(over)
    return payload


async def _seed(client, app, tid="T-H2", *, assignees=("dev", "auditor", "reviewer2")):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in assignees:
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
    r = await client.post(f"{API}/tasks", json={
        **task_payload(id_=tid),
        "assignees": list(assignees),
        "issue_board_enabled": True,
    }, headers=human_headers())
    assert r.status_code == 201, r.text
    added = await client.post(
        f"{API}/tasks/{tid}/reviewers",
        json={"roles": ["auditor", "reviewer2"]}, headers=human_headers())
    assert added.status_code == 200, added.text
    patched = await client.patch(
        f"{API}/tasks/{tid}", json={"status": "in_progress"}, headers=human_headers())
    assert patched.status_code == 200, patched.text
    return (_agent_headers(app, "auditor", f"auditor-{tid}"),
            _agent_headers(app, "reviewer2", f"reviewer2-{tid}"),
            _agent_headers(app, "dev", f"dev-{tid}"))


async def _submitted(client, tid, author_headers, **over):
    created = await client.post(
        f"{API}/tasks/{tid}/findings", json=finding_payload(**over),
        headers=author_headers)
    assert created.status_code == 201, created.text
    fid = created.json()["id"]
    submitted = await client.post(
        f"{API}/tasks/{tid}/findings/{fid}/submit", headers=author_headers)
    assert submitted.status_code == 200, submitted.text
    return fid


async def test_author_withdraw_excludes_finding_from_board_totals(client, app):
    author, other, dev = await _seed(client, app, "T-H2-WD")
    fid = await _submitted(client, "T-H2-WD", author)

    denied = await client.post(
        f"{API}/tasks/T-H2-WD/findings/{fid}/withdraw", json={}, headers=other)
    assert denied.status_code == 403, denied.text

    human = await client.post(
        f"{API}/tasks/T-H2-WD/findings/{fid}/withdraw", json={}, headers=human_headers())
    assert human.status_code == 403, human.text

    withdrawn = await client.post(
        f"{API}/tasks/T-H2-WD/findings/{fid}/withdraw",
        json={"note": "误报，撤回"}, headers=author)
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "withdrawn"
    assert withdrawn.json()["evidence"] == []

    summary = (await client.get(
        f"{API}/tasks/T-H2-WD/findings/summary", headers=human_headers())).json()
    assert summary["counts"]["withdrawn"] == 1
    assert summary["total"] == 0
    assert summary["severity_counts"]["critical"] == 0


async def test_reviewer_contest_then_author_resubmits(client, app):
    author, other, dev = await _seed(client, app, "T-H2-CONTEST")
    fid = await _submitted(client, "T-H2-CONTEST", author)
    await client.post(
        f"{API}/tasks/T-H2-CONTEST/findings/complete",
        json={"summary": "待确认"}, headers=author)
    await client.patch(
        f"{API}/tasks/T-H2-CONTEST", json={"status": "in_review"},
        headers=human_headers())

    self_contest = await client.post(
        f"{API}/tasks/T-H2-CONTEST/findings/{fid}/contest",
        json={"note": "我自己"}, headers=author)
    assert self_contest.status_code == 409, self_contest.text

    contested = await client.post(
        f"{API}/tasks/T-H2-CONTEST/findings/{fid}/contest",
        json={"note": "source 不可达，请复核"}, headers=other)
    assert contested.status_code == 200, contested.text
    body = contested.json()
    assert body["status"] == "changes_requested"
    assert body["decided_by"] == "reviewer2"
    summary = (await client.get(
        f"{API}/tasks/T-H2-CONTEST/findings/summary", headers=human_headers())).json()
    assert summary["board"]["status"] == "in_progress"

    denied = await client.post(
        f"{API}/tasks/T-H2-CONTEST/findings/{fid}/resubmit", headers=other)
    assert denied.status_code == 403, denied.text
    resubmitted = await client.post(
        f"{API}/tasks/T-H2-CONTEST/findings/{fid}/resubmit", headers=author)
    assert resubmitted.status_code == 200, resubmitted.text
    assert resubmitted.json()["status"] == "submitted"


async def test_only_author_edits_submitted_before_human_disposition(client, app):
    author, other, dev = await _seed(client, app, "T-H2-EDIT")
    fid = await _submitted(client, "T-H2-EDIT", author)

    denied = await client.patch(
        f"{API}/tasks/T-H2-EDIT/findings/{fid}", json={"module": "hijack"},
        headers=other)
    assert denied.status_code == 403, denied.text

    edited = await client.patch(
        f"{API}/tasks/T-H2-EDIT/findings/{fid}", json={"module": "updated"},
        headers=author)
    assert edited.status_code == 200, edited.text
    assert edited.json()["status"] == "submitted"
    assert edited.json()["version"] == 3  # create=1, submit=2, edit=3

    confirmed = await client.post(
        f"{API}/tasks/T-H2-EDIT/findings/{fid}/confirm", json={},
        headers=human_headers())
    assert confirmed.status_code == 200, confirmed.text
    locked = await client.patch(
        f"{API}/tasks/T-H2-EDIT/findings/{fid}", json={"module": "again"},
        headers=author)
    assert locked.status_code == 409, locked.text


async def test_human_only_decision_endpoints_reject_roles(client, app):
    author, other, dev = await _seed(client, app, "T-H2-HUMAN")
    fid = await _submitted(client, "T-H2-HUMAN", author)

    for suffix, payload in (
        ("confirm", {}),
        ("false-positive", {"note": "误报"}),
        ("request-changes", {"note": "请补证"}),
    ):
        denied = await client.post(
            f"{API}/tasks/T-H2-HUMAN/findings/{fid}/{suffix}",
            json=payload, headers=other)
        assert denied.status_code == 403, (suffix, denied.text)


async def test_finding_evidence_is_resolved_and_attached(client, app):
    rel = "reports/h2-api-evidence.txt"
    from anvil.services import task_workspace

    path = task_workspace.path_for("T-H2-EV") / "work" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("proof", encoding="utf-8")
    author, other, dev = await _seed(client, app, "T-H2-EV")

    created = await client.post(
        f"{API}/tasks/T-H2-EV/findings",
        json=finding_payload(evidence=[{"kind": "file", "ref": rel}]),
        headers=author)
    assert created.status_code == 201, created.text
    fid = created.json()["id"]
    assert created.json()["evidence"][0]["ref"] == rel

    artifacts = await client.get(
        f"{API}/tasks/T-H2-EV/findings/{fid}/artifacts", headers=author)
    assert artifacts.status_code == 200, artifacts.text
    assert artifacts.json()["evidence"][0]["ref"] == rel

    bad = await client.post(
        f"{API}/tasks/T-H2-EV/findings",
        json=finding_payload(evidence=[{"kind": "file", "ref": "reports/missing.txt"}]),
        headers=author)
    assert bad.status_code == 422, bad.text
    assert bad.json()["detail"]["code"] == "evidence_not_found"
