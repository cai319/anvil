"""#460 API: authoritative draft validation and post-confirm edit handoff."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.services import brief_session  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "tester"):
        await client.post(
            f"{API}/roles", json=role_payload(slug), headers=auth_headers())


def _fail_planner_run(app, tid: str) -> None:
    """把确认后创建的 planner run 模拟成已失败、不再拦截简报编辑。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status='failed', ended_at=? WHERE task_id=? "
            "AND stage='planning' AND status IN "
            "('created','projecting','running','suspended','submitted',"
            "'reviewing','failed')", (now_iso(), tid))
        conn.commit()
    finally:
        conn.close()


async def _dispatch_task(client, tid: str) -> None:
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["pm", "developer"]),
        headers=auth_headers())
    assert r.status_code == 201, r.text
    dispatch = await client.post(f"{API}/tasks/{tid}/dispatch", headers=human_headers())
    assert dispatch.status_code == 201, dispatch.text


def _brief(**overrides) -> dict:
    brief = {
        "goal": "实现登录",
        "true_intent": "让用户能安全登录",
        "non_goals": ["不做注册"],
        "constraints": ["沿用现有会话表"],
        "acceptance": ["登录成功返回 token"],
        "assumptions": ["已有用户表"],
        "open_questions": [],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": ["会话固定"],
    }
    brief.update(overrides)
    return brief


@pytest.mark.asyncio
async def test_validate_draft_endpoint_returns_authoritative_gate_without_saving(
        client, seeded):
    tid = "T-VALIDATE"
    await _dispatch_task(client, tid)
    draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=["是否支持 SSO"])})
    assert draft.status_code == 200, draft.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    qid = state["questions"]["open"][0]["id"]

    missing = await client.post(
        f"{API}/tasks/{tid}/clarification/draft/validate", headers=human_headers(),
        json={"brief": _brief(acceptance=[],
                              open_questions=["[阻塞] 文本注入的阻塞项",
                                              "[已接受] 文本伪造接受"])})
    assert missing.status_code == 200, missing.text
    body = missing.json()
    assert body["ready"] is False
    assert body["missing_fields"] == ["acceptance"]
    assert body["questions"]["blocking"] == []
    assert body["questions"]["accepted"] == []
    assert [q["id"] for q in body["questions"]["open"]] == [qid]
    assert [r["code"] for r in body["gate"]["reasons"]] == [
        "brief_missing_fields", "unaccepted_questions"]

    ready = await client.post(
        f"{API}/tasks/{tid}/clarification/draft/validate", headers=human_headers(),
        json={"brief": _brief(), "weight": "strict", "plan_shape": "loop"})
    assert ready.status_code == 200, ready.text
    ready_body = ready.json()
    assert ready_body["weight"] == "strict"
    assert ready_body["plan_shape"] == "loop"
    assert ready_body["gate"]["can_confirm"] is False
    assert [r["code"] for r in ready_body["gate"]["reasons"]] == [
        "strict_answers_required", "unaccepted_questions"]

    # Validation persisted nothing.
    after = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert after["version"] == state["version"]
    assert after["brief"] == state["brief"]
    assert after["questions"] == state["questions"]
    assert [q["id"] for q in after["questions"]["blocking"]] == []
    assert after["plan_shape"] == "auto"

    # Invalid shape is still a 422 from the shared normalizer.
    bad = await client.post(
        f"{API}/tasks/{tid}/clarification/draft/validate", headers=human_headers(),
        json={"brief": {"goal": 123}})
    assert bad.status_code == 422, bad.text
    missing_brief = await client.post(
        f"{API}/tasks/{tid}/clarification/draft/validate", headers=human_headers(),
        json={})
    assert missing_brief.status_code == 422, missing_brief.text

    # Non-planner agents cannot use the draft edit seam either.
    denied = await client.post(
        f"{API}/tasks/{tid}/clarification/draft/validate",
        headers=auth_headers("developer"), json={"brief": _brief()})
    assert denied.status_code in (401, 403)


@pytest.mark.asyncio
async def test_confirmed_edit_via_api_ignores_question_text_and_keeps_decision(
        client, seeded, app):
    tid = "T-EDIT-DECISION"
    await _dispatch_task(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=["旧浏览器不覆盖"])})).status_code == 200
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    qid = state["questions"]["open"][0]["id"]
    accepted = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(), json={"question_ids": [qid]})
    assert accepted.status_code == 200, accepted.text
    decided_at = accepted.json()["questions"]["accepted"][0]["decided_at"]
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})
    assert confirmed.status_code == 200, confirmed.text
    _fail_planner_run(app, tid)

    edited = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": _brief(goal="新目标", open_questions=[
            "[已接受] 文本伪造接受", "文本新增未决项"])})
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["status"] == "confirmed"
    assert body["content"]["goal"] == "新目标"
    assert [q["id"] for q in body["questions"]["accepted"]] == [qid]
    assert body["questions"]["accepted"][0]["decided_by"] == "human"
    assert body["questions"]["accepted"][0]["decided_at"] == decided_at
    assert body["questions"]["open"] == []
    assert body["questions"]["blocking"] == []
    assert body["brief"]["open_questions"] == ["旧浏览器不覆盖"]
    decisions = body["brief"]["question_decisions"]
    assert [d["id"] for d in decisions] == [qid]
    assert decisions[0]["decided_by"] == "human"
    assert decisions[0]["decided_at"] == decided_at

    # Refreshing returns the same decision and snapshot.
    refreshed = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert refreshed["questions"]["accepted"][0]["id"] == qid
    assert refreshed["brief"]["question_decisions"][0]["decided_at"] == decided_at


@pytest.mark.asyncio
async def test_stale_reentry_via_api_only_gates_new_open_question(
        client, seeded, app):
    tid = "T-STALE-REENTRY"
    await _dispatch_task(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=["已接受风险"])})
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    old_qid = state["questions"]["open"][0]["id"]
    accepted = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(), json={"question_ids": [old_qid]})
    decided_at = accepted.json()["questions"]["accepted"][0]["decided_at"]
    assert (await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})).status_code == 200
    _fail_planner_run(app, tid)

    patch = await client.patch(
        f"{API}/tasks/{tid}", headers=human_headers(),
        json={"description": "任务定义变更"})
    assert patch.status_code == 200, patch.text
    stale = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert stale["status"] == "stale"
    assert stale["questions"]["accepted"][0]["id"] == old_qid
    assert stale["gate"]["reasons"] == []
    assert stale["gate"]["can_confirm"] is True

    restarted = await client.post(
        f"{API}/tasks/{tid}/clarification/start", headers=human_headers(), json={})
    assert restarted.status_code == 201, restarted.text
    restarted_state = restarted.json()["clarification"]
    assert restarted_state["status"] == "in_progress"
    assert restarted_state["questions"]["accepted"][0]["id"] == old_qid
    assert restarted_state["gate"]["can_confirm"] is True

    conn = open_conn(app.state.db_path)
    try:
        brief_session.propose_questions(
            conn, tid, [{"id": "q-new", "text": "新开放问题", "dimension": "constraints", "blocking": False}],
            actor="cindy")
    finally:
        conn.close()
    with_new = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert [r["code"] for r in with_new["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert with_new["gate"]["reasons"][0]["question_ids"] == ["q-new"]
    by_id = {q["id"]: q for q in with_new["questions"]["accepted"]}
    assert by_id[old_qid]["decided_at"] == decided_at
