"""任务会话时间线测试：audit（任务动作）与 activities（评论/运行事件）合并排序。"""
from __future__ import annotations

import json

import pytest

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, auth_headers, role_payload, runtime_payload, task_payload, human_headers  # noqa: E402

pytestmark = [pytest.mark.usefixtures("client")]


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload())
    await client.post(f"{API}/roles", json=role_payload())
    await client.post(f"{API}/roles", json=role_payload(slug="reviewer"))
    await client.post(f"{API}/roles", json=role_payload(slug="developer"))
    await client.post(f"{API}/tasks", json=task_payload(id_="T-TL"), headers=auth_headers())


async def test_timeline_merges_actions_and_comments(client):
    await _seed(client)
    # claim（audit）→ comment（activity）→ submit（audit）→ review（audit）
    await client.post(f"{API}/tasks/T-TL/claim", json={}, headers=auth_headers("qa-role"))
    await client.post(f"{API}/tasks/T-TL/comment", json={"body": "我来处理"}, headers=auth_headers("qa-role"))
    await client.post(f"{API}/tasks/T-TL/submit", json={"summary": "完成"}, headers=auth_headers("qa-role"))
    await client.post(f"{API}/tasks/T-TL/review", json={"approve": True}, headers=human_headers())

    r = await client.get(f"{API}/tasks/T-TL/timeline", headers=auth_headers())
    assert r.status_code == 200
    tl = r.json()["items"]
    kinds = [e["kind"] for e in tl]
    assert kinds == ["claim", "comment", "submit", "review"]  # 按时间排序
    # comment 带 body、review 带 approve
    comment = next(e for e in tl if e["kind"] == "comment")
    assert comment["payload"]["body"] == "我来处理"
    review = next(e for e in tl if e["kind"] == "review")
    assert review["payload"]["approve"] is True
    # 时间线条目带 role / key
    assert all("key" in e and "role" in e for e in tl)


async def test_timeline_404_for_missing_task(client):
    r = await client.get(f"{API}/tasks/NOPE/timeline", headers=auth_headers())
    assert r.status_code == 404


async def test_mention_endpoint_targets_role(client):
    """自然人对角色 @提及：POST /tasks/{id}/mention 注入注意事项/上下文。"""
    await _seed(client)
    r = await client.post(
        f"{API}/tasks/T-TL/mention",
        json={"target": "developer", "message": "注意 limit/offset 边界"},
        headers=auth_headers("human"),
    )
    assert r.status_code == 200
    tl = (await client.get(f"{API}/tasks/T-TL/timeline", headers=auth_headers())).json()["items"]
    mention = next(e for e in tl if e["kind"] == "mention")
    assert mention["payload"]["target"] == "developer"
    assert mention["payload"]["message"] == "注意 limit/offset 边界"
    assert mention["role"] == "human"


async def test_mention_wakes_target_role(client):
    """@ 即拉入：@ 任务参与角色会唤醒该角色（创建 run）。"""
    await _seed(client)
    await client.post(f"{API}/tasks", json={"id": "T-WAKE", "title": "t", "assignees": ["developer"]}, headers=auth_headers())
    r = await client.post(
        f"{API}/tasks/T-WAKE/mention",
        json={"target": "developer", "message": "请开始"},
        headers=auth_headers("human"),
    )
    assert r.status_code == 200
    runs = (await client.get(f"{API}/runs", headers=human_headers())).json()
    assert any(run["task_id"] == "T-WAKE" and run["role_slug"] == "developer" for run in runs)


async def test_agent_placeholder_comments_are_rejected(client):
    await _seed(client)
    for body in ("占位", "占位。", "placeholder", " test "):
        bad = await client.post(
            f"{API}/tasks/T-TL/comment",
            json={"body": body},
            headers=auth_headers("qa-role"))
        assert bad.status_code == 422, (body, bad.text)
        assert "placeholder" in bad.text
    # Humans may still write short remarks, and agents may post real progress.
    human = await client.post(
        f"{API}/tasks/T-TL/comment",
        json={"body": "占位"},
        headers=human_headers())
    assert human.status_code == 200, human.text
    real = await client.post(
        f"{API}/tasks/T-TL/comment",
        json={"body": "已完成范围确认"},
        headers=auth_headers("qa-role"))
    assert real.status_code == 200, real.text


async def test_comment_criteria_is_hidden_and_visible_block_rejected(client):
    await _seed(client)
    ok = await client.post(
        f"{API}/tasks/T-TL/comment",
        json={"body": "准则已记录",
              "criteria": {"entry": ["开始"], "acceptance": ["完成"]}},
        headers=auth_headers("qa-role"))
    assert ok.status_code == 200, ok.text
    tl = (await client.get(
        f"{API}/tasks/T-TL/timeline", headers=auth_headers())).json()["items"]
    comment = next(e for e in tl if e["kind"] == "comment")
    assert comment["payload"]["body"] == "准则已记录"
    assert "anvil-slice-criteria" not in str(comment["payload"])

    bad = await client.post(
        f"{API}/tasks/T-TL/comment",
        json={"body": "```anvil-slice-criteria\n{}\n```"},
        headers=auth_headers("qa-role"))
    assert bad.status_code == 422
    assert "--criteria-file" in bad.text


# ---------------------------------------------------------------------------
# Mention lifecycle read model (L3)
# ---------------------------------------------------------------------------

_VALID_BLOCK = {
    "questions": [
        {
            "id": "q1",
            "text": "是否继续？",
            "options": [
                {"key": "A", "text": "继续"},
                {"key": "B", "text": "停止"},
            ],
            "recommend": "A",
        }
    ]
}


def _decision_message() -> str:
    return ("请确认方向\n\n```anvil-questions\n"
            + json.dumps(_VALID_BLOCK, ensure_ascii=False) + "\n```")


async def _setup_slice_run(client, app, tid: str = "T-DECISION",
                           role: str = "qa-role") -> dict:
    """Create a task + workflow slice run + session so a role can send --decision."""
    r = await client.post(
        f"{API}/tasks", json=task_payload(id_=tid, assignee=role),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(
            conn, tid, {"steps": [{"id": "S1", "title": "实现", "role": role}]})
        run_id = f"R-{tid}"
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, slice_key, started_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, role, tid, "running", wf["id"], "S1", None, now_iso()))
        token = f"tok-{tid}"
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES (?,?,?,?,?)", (token, role, run_id, tid, now_iso()))
        conn.commit()
    finally:
        conn.close()
    return {"task_id": tid, "token": token}


async def test_timeline_mention_payload_exposes_lifecycle_state(client):
    """Timeline human mentions carry the resolved lifecycle state (L3).

    The read model resolves each mention in task scope: an unanswered mention is
    ``live``; a mention followed by a direct human reply is ``answered``.  The
    payload stays additive -- the existing intent flags are untouched.
    """
    await _seed(client)
    await client.post(f"{API}/roles", json=role_payload(slug="pm"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks", json=task_payload(id_="T-LC"),
                      headers=auth_headers())
    await client.post(
        "/api/v1/tasks/T-LC/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    # 自然人评论回复：该条 mention 变为 answered。
    await client.post(
        "/api/v1/tasks/T-LC/comment",
        json={"body": "确认：可以继续"},
        headers=human_headers())
    # 回复之后的新提醒仍无人回应，保持 live。
    await client.post(
        "/api/v1/tasks/T-LC/mention",
        json={"target": "human", "message": "这条还没人回", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))

    resp = await client.get("/api/v1/tasks/T-LC/timeline",
                            headers=human_headers())
    assert resp.status_code == 200, resp.text
    mentions = {
        e["payload"]["message"]: e["payload"]
        for e in resp.json()["items"]
        if e["kind"] == "mention"
        and (e.get("payload") or {}).get("target") == "human"
    }
    answered = mentions["请确认规则"]
    assert answered["mention_state"] == "answered"
    assert answered["mention_reason"] == "human_comment"
    # 既有 enrichment 不被替换。
    assert answered["reply_required"] is True
    assert answered["intent"] == "ask"

    live = mentions["这条还没人回"]
    assert live["mention_state"] == "live"
    assert live["mention_reason"] is None


async def test_timeline_decision_mention_has_no_lifecycle_state(client, app):
    """``--decision`` mentions stay owned by ADR-0008, not the lifecycle (boundary).

    Their timeline payload keeps the intent/question enrichment but must not
    carry ``mention_state``/``mention_reason``; a plain human mention still does.
    """
    await _seed(client)
    setup = await _setup_slice_run(client, app)
    decision = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention",
        json={"target": "human", "message": _decision_message(),
              "decision": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert decision.status_code == 200, decision.text
    plain = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention",
        json={"target": "human", "message": "普通提醒", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers())
    assert plain.status_code == 200, plain.text

    resp = await client.get(f"{API}/tasks/{setup['task_id']}/timeline",
                            headers=human_headers())
    assert resp.status_code == 200, resp.text
    mentions = {
        e["payload"]["message"]: e["payload"]
        for e in resp.json()["items"]
        if e["kind"] == "mention"
        and (e.get("payload") or {}).get("target") == "human"
    }
    decision_payload = mentions[_decision_message()]
    assert decision_payload["decision_id"]
    assert "mention_state" not in decision_payload
    assert "mention_reason" not in decision_payload
    # Existing intent/question enrichment is untouched.
    assert decision_payload["intent"] == "decide"

    plain_payload = mentions["普通提醒"]
    assert plain_payload["mention_state"] == "live"
    assert plain_payload["mention_reason"] is None
