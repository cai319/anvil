"""End-to-end clarify follow-up: blocking gate, rounds, and planning handoff."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn
from anvil.services import brief_session, context_assembler, tasks as tasks_service
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")


def _brief(open_questions=None):
    return {
        "goal": "完成握手路径安全审计",
        "true_intent": "支持发布负责人判断能否上线",
        "non_goals": ["不替发布团队补证"],
        "constraints": ["只读审计"],
        "acceptance": ["报告区分已有证据与无法判断事项"],
        "assumptions": ["测试环境可构建"],
        "open_questions": open_questions or [],
        "weight": "strict",
        "weight_rationale": "安全审计高风险",
        "plan_shape": "loop",
        "plan_shape_rationale": "按风险面分批",
        "risks": ["误报", "覆盖不足"],
    }


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid: str):
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["pm", "developer"]),
        headers=auth_headers())
    assert r.status_code == 201, r.text
    r = await client.post(f"{API}/tasks/{tid}/dispatch", headers=human_headers())
    assert r.status_code == 201, r.text
    assert r.json()["mode"] == "clarifying"


@pytest.mark.asyncio
async def test_blocking_draft_confirm_and_planner_history(client, app):
    await _seed(client)
    await _task(client, "T-FOLLOW")

    blocked = _brief(["[阻塞] 证据不足时任务算完成吗？",
                      "[已接受] 旧浏览器不覆盖"])
    draft = await client.put(
        f"{API}/tasks/T-FOLLOW/clarification/draft", headers=human_headers(),
        json={"brief": blocked})
    assert draft.status_code == 200, draft.text
    state = (await client.get(
        f"{API}/tasks/T-FOLLOW/clarification", headers=human_headers())).json()
    assert state["blocking_open_questions"] == ["证据不足时任务算完成吗？"]
    assert state["accepted_open_questions"] == []
    assert [q["text"] for q in state["questions"]["open"]] == [
        "旧浏览器不覆盖"]
    assert state["can_confirm"] is False

    rejected = await client.post(
        f"{API}/tasks/T-FOLLOW/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert rejected.status_code == 422, rejected.text
    assert "阻塞性开放问题" in rejected.text

    conn = open_conn(app.state.db_path)
    try:
        qid = state["questions"]["blocking"][0]["id"]
        brief_session.resolve_question(
            conn, "T-FOLLOW", qid, folded_into="acceptance", actor="human")
        # A legacy question cannot supply the three required structured answers.
        questions = [
            {"id": dim, "dimension": dim, "blocking": False, "text": text,
             "options": [{"key": "A", "text": "同意"}, {"key": "B", "text": "修改"}],
             "recommend": "A", "why": "核对任务范围"}
            for dim, text in [("constraints", "仅只读？"), ("risks", "接受覆盖风险？"),
                              ("acceptance", "区分无法判断项？")]]
        tasks_service.mention(
            conn, "T-FOLLOW", "cindy", "human",
            "```anvil-questions\n" + json.dumps({"questions": questions}) + "\n```",
            run_id="round-two")
        tasks_service.mention(
            conn, "T-FOLLOW", "human", "cindy", "逐项确认",
            answers=[{"question_id": q["id"], "option": "A"} for q in questions])
    finally:
        conn.close()
    resolved = _brief(["[已接受] 旧浏览器不覆盖"])
    assert (await client.put(
        f"{API}/tasks/T-FOLLOW/clarification/draft", headers=human_headers(),
        json={"brief": resolved})).status_code == 200
    confirmed = await client.post(
        f"{API}/tasks/T-FOLLOW/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text

    conn = open_conn(app.state.db_path)
    try:
        # Seed a two-round blocker conversation, including an already resolved
        # item. The planner packet must carry the full history.
        tasks_service.mention(
            conn, "T-FOLLOW", "cindy", "human",
            "B1 [阻塞] 证据不足时任务算完成吗？")
        tasks_service.mention(
            conn, "T-FOLLOW", "human", "cindy",
            "B1 选 A：报告写明无法判断即可")
        tasks_service.mention(
            conn, "T-FOLLOW", "cindy", "human",
            "B2 [阻塞] 补证责任属于谁？")
    finally:
        conn.close()

    # Human answer to the second planner escalation re-enters planning.
    reply = await client.post(
        f"{API}/tasks/T-FOLLOW/mention", headers=human_headers(),
        json={"target": "cindy",
              "message": "B2 补证责任由发布团队承担；继续规划"})
    assert reply.status_code == 200, reply.text

    conn = open_conn(app.state.db_path)
    try:
        run = conn.execute(
            "SELECT id, prompt FROM runs WHERE task_id='T-FOLLOW' "
            "AND prompt LIKE '[anvil:plan]%' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        assert run is not None
        packet = context_assembler.build_wake_packet(
            conn, run_id=run["id"], role="cindy", task_id="T-FOLLOW",
            stage="planning", prompt=run["prompt"])
        text = packet.render()
        assert "规划阻塞处理历史" in text
        assert "B1 [阻塞]" in text
        assert "B1 选 A" in text
        assert "B2 补证责任" in text
        assert "不得重复问已回答项" in text
    finally:
        conn.close()
