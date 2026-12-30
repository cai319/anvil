"""Inbox 聚合端点（信息架构重构）：四类人机决策点统一入口。"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil import config as app_config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.services import human_todos  # noqa: E402
from anvil.services import tasks as tasks_service  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError, now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, interrupt_audits, role_payload,
    runtime_payload, task_payload,
)


@pytest.fixture
async def seeded(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post("/api/v1/roles", json=role_payload("pm"), headers=auth_headers())


async def _inbox(client) -> dict:
    # Mirror the scheduler phase: tests seed business rows after app startup,
    # so materialize the HumanTodos before reading the adapter.
    conn = open_conn(client.app.state.db_path)
    try:
        human_todos.sync(conn)
        conn.commit()
    finally:
        conn.close()
    r = await client.get("/api/v1/inbox", headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()


async def test_inbox_empty(client, seeded):
    assert await _inbox(client) == {"count": 0, "notice_count": 0, "items": []}


async def test_inbox_excludes_l4_notices_but_keeps_human_todos(
        client, seeded, app):
    """v1.87.7: /inbox holds only decision items; L4 stays in human-todos."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-NOTICE-OUT"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-NOTICE-OUT/mention",
                      json={"target": "human", "message": "进度：已完成第一步"},
                      headers=auth_headers("pm"))
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 0
    assert body["notice_count"] == 0
    assert body["items"] == []

    conn = open_conn(app.state.db_path)
    try:
        rows = conn.execute(
            "SELECT kind, state FROM human_todos WHERE kind='l4_notice'"
        ).fetchall()
    finally:
        conn.close()
    assert [(r["kind"], r["state"]) for r in rows] == [("l4_notice", "open")]


async def test_inbox_review_item(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-REV"), headers=auth_headers())
    await client.patch("/api/v1/tasks/T-REV", json={"status": "in_review"}, headers=human_headers())
    body = await _inbox(client)
    assert body["count"] == 1
    item = body["items"][0]
    assert item["kind"] == "review" and item["task_id"] == "T-REV"
    # 评审通过后消失
    await client.post("/api/v1/tasks/T-REV/review", json={"approve": True}, headers=human_headers())
    assert (await _inbox(client))["count"] == 0


async def test_inbox_completed_board_with_non_gating_finding_surfaces_summary(
        client, seeded, app):
    """H6/5B: non-gating findings surface the final summary confirmation card
    without blocking final review; they never enter the main decision count."""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-NONGATE", issue_board_enabled=True), headers=auth_headers())
    await client.patch("/api/v1/tasks/T-NONGATE", json={"status": "in_review"},
                       headers=human_headers())
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO task_finding_boards (task_id, status, created_at, "
            "updated_at, completed_at) VALUES ('T-NONGATE','completed',?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET status='completed', "
            "completed_at=excluded.completed_at, updated_at=excluded.updated_at",
            (now, now, now))
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, status, "
            "severity, risk_type, created_at, updated_at) "
            "VALUES ('F-LOW','T-NONGATE','reviewer','submitted','low',"
            "'logic_flaw',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)
    items = body["items"]
    assert not any(item["id"] == "review:T-NONGATE" for item in items)
    board = next(
        item for item in items if item["kind"] == "finding_board")
    assert board["id"] == "finding:T-NONGATE"
    assert board["meta"]["finding_pending"] == 1
    assert board["meta"]["gating_pending"] == 0
    # Board confirmations stay in the separate board bucket, not count/badge.
    assert body["count"] == 0

    confirm = await client.post(
        f"{API}/tasks/T-NONGATE/findings/F-LOW/confirm", json={},
        headers=human_headers())
    assert confirm.status_code == 200, confirm.text
    body = await _inbox(client)
    assert not any(item["kind"] == "finding_board" for item in body["items"])
    assert any(item["id"] == "review:T-NONGATE" for item in body["items"])
    assert body["count"] == 1


async def test_inbox_finding_board_is_one_card_without_per_finding_duplicate(
        client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-GATE-F"), headers=auth_headers())
    await client.patch("/api/v1/tasks/T-GATE-F", json={"status": "in_review"},
                       headers=human_headers())
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO task_finding_boards (task_id, status, created_at, "
            "updated_at, completed_at) VALUES ('T-GATE-F','completed',?,?,?)",
            (now, now, now))
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, status, "
            "severity, risk_type, created_at, updated_at) "
            "VALUES ('F-HIGH','T-GATE-F','reviewer','submitted','high',"
            "'injection',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    items = (await _inbox(client))["items"]
    assert not any(item["id"] == "review:T-GATE-F" for item in items)
    # One board card is the confirmation gate; the gating finding is confirmed
    # inside the board, not as a separate inbox item.
    boards = [item for item in items
              if item["object_type"] == "finding_board"]
    assert [item["id"] for item in boards] == ["finding:T-GATE-F"]
    assert boards[0]["kind"] == "finding_board"
    assert boards[0]["task_id"] == "T-GATE-F"
    assert boards[0]["meta"]["finding_pending"] == 1
    assert not any(item["object_type"] == "finding" for item in items)
    # Board confirmation is not part of the main decision count/badge.
    assert (await _inbox(client))["count"] == 0


async def test_inbox_items_carry_task_title_and_actor(client, seeded):
    """收件箱要能直接回答“来自哪个任务 / 谁触发”。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-TITLE", title="带任务名的任务"), headers=auth_headers())
    await client.post(
        "/api/v1/tasks/T-TITLE/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))

    item = next(i for i in (await _inbox(client))["items"] if i["kind"] == "mention")
    assert item["task_title"] == "带任务名的任务"
    assert item["actor"] == "pm"
    assert item["actor_kind"] == "agent"
    assert item["meta"]["sender"] == "pm"
    assert item["meta"]["message"] == "请确认规则"


async def test_inbox_review_suppresses_agent_review_mention(client, seeded):
    """in_review 由唯一评审条目承载，agent 的评审说明不再单独占一条收件箱。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-REV-MEN", assignees=["pm"]), headers=auth_headers())
    await client.patch("/api/v1/tasks/T-REV-MEN", json={"status": "in_review"},
                       headers=human_headers())
    await client.post("/api/v1/tasks/T-REV-MEN/mention",
                      json={"target": "human",
                            "message": "已完成，请核对全量交付件并做最终评审"},
                      headers=auth_headers("pm"))

    body = await _inbox(client)
    assert [i["id"] for i in body["items"]] == ["review:T-REV-MEN"]
    assert all(i["kind"] != "mention" for i in body["items"])

    # 收件箱合并只影响条目；mention 仍应保留在任务时间线。
    timeline = await client.get("/api/v1/tasks/T-REV-MEN/timeline",
                                headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    assert any(
        e["kind"] == "mention"
        and (e.get("payload") or {}).get("target") == "human"
        for e in timeline.json()["items"]
    )


async def test_inbox_explicit_need_reply_visible_during_in_review(client, seeded):
    """显式 --need-reply 是决策请求，in_review 期间仍进入收件箱。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-REV-NEED", assignees=["pm"]), headers=auth_headers())
    await client.patch("/api/v1/tasks/T-REV-NEED", json={"status": "in_review"},
                       headers=human_headers())
    await client.post("/api/v1/tasks/T-REV-NEED/mention",
                      json={"target": "human", "message": "请决定是否接受该风险",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    items = (await _inbox(client))["items"]
    assert any(i["id"] == "review:T-REV-NEED" for i in items)
    mention = next(i for i in items if i["kind"] == "mention")
    assert mention["task_id"] == "T-REV-NEED"
    assert mention["meta"]["reply_required"] is True
    assert "请决定是否接受该风险" in mention["title"]


async def test_inbox_mention_lifecycle(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-MEN"), headers=auth_headers())
    await client.post("/api/v1/tasks/T-MEN/mention",
                      json={"target": "human", "message": "请确认规则",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    body = await _inbox(client)
    mens = [i for i in body["items"] if i["kind"] == "mention"]
    assert len(mens) == 1 and mens[0]["task_id"] == "T-MEN"
    # 同任务第二条 @human → 只保留最新一条
    await client.post("/api/v1/tasks/T-MEN/mention",
                      json={"target": "human", "message": "再问一次",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    mens = [i for i in (await _inbox(client))["items"] if i["kind"] == "mention"]
    assert len(mens) == 1 and "再问一次" in mens[0]["title"]
    # human 评论（任何评论）后 → 视为已处理，消失
    await client.post("/api/v1/tasks/T-MEN/comment", json={"body": "已确认：无禁手"},
                      headers=human_headers())
    body = await _inbox(client)
    assert all(i["kind"] != "mention" for i in body["items"])


async def test_inbox_keeps_latest_human_mention_per_sender(client, seeded):
    """不同角色各自 @human 时不能被同任务的另一条提醒覆盖。"""
    await client.post("/api/v1/roles", json=role_payload("qa"), headers=auth_headers())
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-MULTI-MEN", assignees=["pm", "qa"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-MULTI-MEN/mention",
                      json={"target": "human", "message": "PM 的问题",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks/T-MULTI-MEN/mention",
                      json={"target": "human", "message": "QA 的问题",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("qa"))
    mens = [i for i in (await _inbox(client))["items"] if i["kind"] == "mention"]
    assert len(mens) == 2
    titles = " ".join(i["title"] for i in mens)
    assert "PM 的问题" in titles and "QA 的问题" in titles

    # 人类任一次回复都晚于两条提醒 → 两条都消失。
    await client.post("/api/v1/tasks/T-MULTI-MEN/comment",
                      json={"body": "两个问题都已确认"}, headers=human_headers())
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_inbox_hides_drafts_for_missing_or_terminal_tasks(client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-DRAFT-DONE"), headers=auth_headers())
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-DRAFT-ACTIVE"), headers=auth_headers())
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='done' WHERE id='T-DRAFT-DONE'")
        for did, source in (
            ("D-ORPHAN", "T-ALREADY-DELETED"),
            ("D-DONE", "T-DRAFT-DONE"),
            ("D-ACTIVE", "T-DRAFT-ACTIVE"),
        ):
            conn.execute(
                "INSERT INTO board_drafts (id, goal, tree_json, status, "
                "created_at, source_task, kind) VALUES (?,?,?,'pending',?,?,'workflow')",
                (did, did, "{}", now, source))
        conn.commit()
    finally:
        conn.close()

    drafts = [i for i in (await _inbox(client))["items"] if i["kind"] == "draft"]
    assert [i["id"] for i in drafts] == ["draft:D-ACTIVE"]


@pytest.mark.asyncio
async def test_inbox_decision_request_cleared_by_human_decision(client, seeded, app):
    """PM 让 human 去点决策卡；human 实际做出该步骤决策后，提醒应消失。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-DEC-MEN", assignees=["pm"]), headers=auth_headers())
    await client.post(
        "/api/v1/tasks/T-DEC-MEN/mention",
        json={"target": "human",
              "message": "请完成放行前的最后一步", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W-DEC','T-DEC-MEN','{}','running',?,?)",
            (now, now))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, kind, submitted_at, updated_at) "
            "VALUES ('W-DEC','S7','放行','pm','pending','decision',?,?)",
            ("2026-01-01T00:00:00+00:00", now))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, updated_at) VALUES ('W-DEC','S8','其它决策','qa','pending',?)",
            (now,))
        # 别的角色步骤的决策不能替 PM 销账。
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at, workflow_id, step_id, visibility) "
            "VALUES ('T-DEC-MEN','human','decision','{}',?,'W-DEC','S8','task')",
            (now,))
        conn.commit()
    finally:
        conn.close()
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at, workflow_id, step_id, visibility) "
            "VALUES ('T-DEC-MEN','human','decision','{}',?,'W-DEC','S7','task')",
            (now,))
        conn.commit()
    finally:
        conn.close()
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


@pytest.mark.asyncio
async def test_inbox_mention_cleared_by_cycle_scoped_human_comment(
        client, seeded, app):
    """Inbox is task-level: a human comment carrying a cycle_key still clears."""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-CYCLE-COMMENT"), headers=auth_headers())
    await client.post(
        "/api/v1/tasks/T-CYCLE-COMMENT/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert any(i["kind"] == "mention"
               for i in (await _inbox(client))["items"])

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at, cycle_key) "
            "VALUES ('T-CYCLE-COMMENT','human','comment','{\"body\":\"ok\"}',?,?)",
            (now_iso(), "C1"))
        conn.commit()
    finally:
        conn.close()

    assert all(i["kind"] != "mention"
               for i in (await _inbox(client))["items"])


@pytest.mark.asyncio
async def test_inbox_mention_cleared_by_cycle_scoped_human_decision(
        client, seeded, app):
    """A human decision on the sender's step counts even inside a cycle."""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-CYCLE-DEC", assignees=["pm"]), headers=auth_headers())
    await client.post(
        "/api/v1/tasks/T-CYCLE-DEC/mention",
        json={"target": "human", "message": "请做放行决策", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES "
            "('W-CYCLE-DEC','T-CYCLE-DEC','{}','running',?,?)",
            (now_iso(), now_iso()))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, kind, submitted_at, updated_at) "
            "VALUES ('W-CYCLE-DEC','S1','放行','pm','submitted','decision',?,?)",
            ("2026-01-01T00:00:00+00:00", now_iso()))
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at, workflow_id, step_id, cycle_key) "
            "VALUES ('T-CYCLE-DEC','human','decision','{}',?,'W-CYCLE-DEC','S1','C1')",
            (now_iso(),))
        conn.commit()
    finally:
        conn.close()

    assert all(i["kind"] != "mention"
               for i in (await _inbox(client))["items"])


@pytest.mark.asyncio
async def test_inbox_mention_reply_cutoff_is_per_sender(client, seeded):
    """回复只清掉其之前的角色提醒，不会误清之后的新提醒。"""
    await client.post("/api/v1/roles", json=role_payload("qa"), headers=auth_headers())
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-CUTOFF", assignees=["pm", "qa"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-CUTOFF/mention",
                      json={"target": "human", "message": "先问 PM",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks/T-CUTOFF/comment",
                      json={"body": "回复 PM"}, headers=human_headers())
    await client.post("/api/v1/tasks/T-CUTOFF/mention",
                      json={"target": "human", "message": "QA 后问",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("qa"))
    mens = [i for i in (await _inbox(client))["items"] if i["kind"] == "mention"]
    assert len(mens) == 1 and "QA 后问" in mens[0]["title"]


async def _ask_human_for_confirmation(client, *, assigned):
    task = task_payload(id="T-REPLY", **({"assignee": "pm"} if assigned else {}))
    created = await client.post(f"{API}/tasks", json=task, headers=auth_headers())
    assert created.status_code == 201, created.text
    asked = await client.post(
        f"{API}/tasks/T-REPLY/mention",
        json={"target": "human", "message": "请确认是否继续",
              "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert asked.status_code == 200, asked.text
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])


async def test_inbox_mention_clears_when_human_replies_to_sender(client, seeded):
    await _ask_human_for_confirmation(client, assigned=True)
    reply = await client.post(
        f"{API}/tasks/T-REPLY/mention",
        json={"target": "pm", "message": "已确认，继续"}, headers=human_headers())
    assert reply.status_code == 200, reply.text
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


@pytest.mark.parametrize("explicit", [False, True])
async def test_rejected_human_reply_preserves_request_in_inbox(
        client, seeded, app, explicit):
    # A role can ask a question without being authorized for a task reply run.
    # The legacy path used to return 403 after saving a reply that hid the ask.
    await _ask_human_for_confirmation(client, assigned=False)
    conn = open_conn(app.state.db_path)
    try:
        request = conn.execute(
            "SELECT id FROM mention_deliveries WHERE task_id='T-REPLY' "
            "AND role_slug='human' AND reply_required=1").fetchone()
        body = {"target": "pm", "message": "已确认，继续"}
        if explicit:
            body["request_id"] = request["id"]
        reply = await client.post(
            f"{API}/tasks/T-REPLY/mention", json=body, headers=human_headers())
        assert reply.status_code == 403, reply.text
        assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])
        assert conn.execute(
            "SELECT state FROM mention_deliveries WHERE id=?",
            (request["id"],)).fetchone()["state"] == "pending"
        assert not conn.execute(
            "SELECT 1 FROM activities WHERE task_id='T-REPLY' AND kind='mention' "
            "AND role_slug='human'").fetchone()
        assert not conn.execute(
            "SELECT 1 FROM mention_deliveries WHERE task_id='T-REPLY' "
            "AND role_slug='pm'").fetchone()
    finally:
        conn.close()


async def test_human_mention_to_other_role_does_not_clear_pending(client, seeded):
    """回复另一个角色不能替发送者的问题销账。"""
    await client.post("/api/v1/roles", json=role_payload("qa"), headers=auth_headers())
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-OTHER-ROLE", assignees=["pm", "qa"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-OTHER-ROLE/mention",
                      json={"target": "human", "message": "PM 在等确认",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks/T-OTHER-ROLE/mention",
                      json={"target": "qa", "message": "另一件事"},
                      headers=human_headers())
    mens = [i for i in (await _inbox(client))["items"] if i["kind"] == "mention"]
    assert len(mens) == 1 and "PM 在等确认" in mens[0]["title"]
    # 回复 PM 本人才清掉。
    await client.post("/api/v1/tasks/T-OTHER-ROLE/mention",
                      json={"target": "pm", "message": "已确认"},
                      headers=human_headers())
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


async def test_inbox_mention_clears_on_done_task(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-DONE"), headers=auth_headers())
    await client.post("/api/v1/tasks/T-DONE/mention",
                      json={"target": "human", "message": "规划确认：任务已完成",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])
    await client.patch("/api/v1/tasks/T-DONE", json={"status": "in_review"},
                       headers=human_headers())
    reviewed = await client.post("/api/v1/tasks/T-DONE/review", json={"approve": True},
                                 headers=human_headers())
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "done"
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


async def test_inbox_workflow_sender_mention_is_notification_only(client, app, seeded):
    """workflow 是系统伪发送者，不是 Agent：历史 reply_required 也按通知处理，不进待办。"""
    await client.post("/api/v1/tasks", json=task_payload(id="T-SYS"), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
            "VALUES (?,?,?,?,?)",
            ("T-SYS", "workflow", "mention",
             json.dumps({"target": "human",
                         "reply_required": True, "interrupt_hints": {"irreversible": True}, "park_run": True,
                         "message": "工作流全部步骤完成，请做最终评审（通过/驳回）"}),
             now_iso()))
        conn.commit()
    finally:
        conn.close()
    body = await _inbox(client)
    assert body["count"] == 0 and body["items"] == []
    conn = open_conn(app.state.db_path)
    try:
        rows = conn.execute(
            "SELECT kind, action, state FROM human_todos "
            "WHERE task_id='T-SYS' AND object_type='mention'").fetchall()
    finally:
        conn.close()
    assert [(r["kind"], r["action"], r["state"]) for r in rows] == [
        ("l4_notice", "acknowledge_notice", "open")]


async def test_inbox_draft_lesson_proposal(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-D"), headers=auth_headers())
    await client.post("/api/v1/board/drafts", headers=auth_headers("pm"), json={
        "goal": "五子棋", "source_task": "T-D",
        "tree": {"leader": "pm", "children": [{"id": "S1", "title": "设计", "role": "pm"}]}})
    await client.post("/api/v1/lessons/pending", headers=auth_headers("pm"),
                      json={"title": "AI 需先算连五", "content": "AI 需先算连五",
                            "tags": ["gomoku"],
                            "fields": {
                                "use_when": "五子棋 AI 决策时",
                                "expected_effect": "避免漏算连五",
                                "evidence": "任务 T-D 的棋谱",
                                "observation": "AI 漏算连五",
                                "lesson": "先算连五",
                                "applicability": "五子棋任务",
                                "counterexamples": "暂无",
                            }})
    await client.post("/api/v1/proposals", headers=auth_headers("pm"),
                      json={"field": "tools", "proposed": {"preset": "x"},
                            "rationale": "省 token", "risk": "低"})
    body = await _inbox(client)
    assert sorted(i["kind"] for i in body["items"]) == ["draft", "lesson", "proposal"]
    # 批准草案与 lesson 后消失，proposal 保留
    did = next(i["id"] for i in body["items"] if i["kind"] == "draft").split(":", 1)[1]
    await client.post("/api/v1/board/drafts/approve", json={"draft_ids": [did]},
                      headers=human_headers())
    lid = next(i["id"] for i in body["items"] if i["kind"] == "lesson").split(":", 1)[1]
    await client.post(f"/api/v1/lessons/{lid}/approve", headers=human_headers())
    kinds = [i["kind"] for i in (await _inbox(client))["items"]]
    assert kinds == ["proposal"]
    pid = next(i["id"] for i in body["items"] if i["kind"] == "proposal").split(":", 1)[1]
    await client.post(f"/api/v1/proposals/{pid}/approve", headers=human_headers())
    assert (await _inbox(client))["count"] == 0


async def test_inbox_lesson_keeps_full_title_and_review_meta(client, seeded):
    """收件箱不能把经验标题截成 60 字；详情所需上下文放进 meta。"""
    title = "经验标题不能在中途被截断" + "·补充信息" * 8
    content = f"{title}\n\n完整正文：适用场景、触发逻辑与证据都应可查看。"
    created = await client.post(
        "/api/v1/lessons/pending",
        headers=auth_headers("pm"),
        json={
            "title": title,
            "tldr": "先看适用场景，再核对触发逻辑与证据。",
            "content": content,
            "fields": {
                "use_when": "同类审计任务", "trigger_point": "读取校验结果时",
                "expected_effect": "减少误判", "evidence": "任务 T-1 的复现记录",
                "observation": "环境差异导致误判", "lesson": "先核对环境",
                "applicability": "同类审计任务", "counterexamples": "暂无",
            },
            "tags": ["knowledge"], "repo": "shared", "source_task": "T-1",
        })
    assert created.status_code == 201, created.text
    lid = created.json()["id"]

    body = await _inbox(client)
    item = next(i for i in body["items"] if i["kind"] == "lesson")
    assert item["title"] == title
    assert item["meta"]["lesson_id"] == lid
    assert item["meta"]["tldr"] == "先看适用场景，再核对触发逻辑与证据。"
    assert item["meta"]["tags"] == ["knowledge"]
    assert item["meta"]["repo"] == "shared"
    assert item["meta"]["source_role"] == "pm"
    assert item["meta"]["source_task"] == "T-1"
    assert item["meta"]["lesson"]["title"] == title
    assert item["meta"]["lesson"]["fields"]["trigger_point"] == "读取校验结果时"
    assert item["meta"]["lesson"]["ready"] is True
    assert item["meta"]["lesson"]["submission_errors"] == []

    detail = await client.get(f"/api/v1/lessons/{lid}", headers=auth_headers("pm"))
    assert detail.status_code == 200
    assert detail.json()["fields"]["trigger_point"] == "读取校验结果时"


async def test_inbox_lesson_resolves_source_task_title(client, seeded):
    """lesson 没有 task_id，也要通过 meta.source_task 解析出来源任务名。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-LESSON", title="经验来源任务"), headers=auth_headers())
    created = await client.post(
        "/api/v1/lessons/pending",
        headers=auth_headers("pm"),
        json={
            "title": "来源任务经验",
            "tldr": "先核对任务上下文。",
            "content": "来源任务经验\n\n先核对任务上下文。",
            "fields": {
                "use_when": "同类任务", "trigger_point": "读取上下文时",
                "expected_effect": "减少误判", "evidence": "任务复现记录",
                "observation": "上下文缺失", "lesson": "先核对上下文",
                "applicability": "同类任务", "counterexamples": "暂无",
            },
            "tags": ["knowledge"], "repo": "shared", "source_task": "T-LESSON",
        })
    assert created.status_code == 201, created.text

    item = next(i for i in (await _inbox(client))["items"] if i["kind"] == "lesson")
    assert item["task_id"] is None
    assert item["task_title"] == "经验来源任务"
    assert item["meta"]["source_task_title"] == "经验来源任务"
    assert item["actor"] == "pm"
    assert item["actor_kind"] == "agent"


async def test_inbox_hides_agent_published_delegation_review(client, app, seeded):
    """发布者是 agent 的委派结果只回发布者，不占人类收件箱。"""
    from anvil.db import open_conn

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-DPARENT','父任务','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
            "assignee,created_by,created_at,updated_at) "
            "VALUES ('C-DEL','构造 PoC','in_review','delegation','T-DPARENT','S1',"
            "'developer','agent:pm',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)
    assert not [i for i in body["items"] if i["kind"] == "delegation"]

    accepted = await client.post(
        "/api/v1/tasks/C-DEL/delegation/accept", headers=human_headers())
    assert accepted.status_code == 200, accepted.text
    assert not [i for i in (await _inbox(client))["items"]
                if i["kind"] == "delegation"]


async def test_inbox_shows_human_published_legacy_delegation(client, app, seeded):
    """遗留/人类发布的委派仍需要 human；验收后消失。"""
    from anvil.db import open_conn

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-DPARENT2','父任务','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
            "assignee,created_by,created_at,updated_at) "
            "VALUES ('C-DEL2','构造 PoC','in_review','delegation','T-DPARENT2','S1',"
            "'developer','human',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)
    item = next(i for i in body["items"] if i["kind"] == "delegation")
    assert item["task_id"] == "C-DEL2"
    assert "父步骤" in item["detail"]

    accepted = await client.post(
        "/api/v1/tasks/C-DEL2/delegation/accept", headers=human_headers())
    assert accepted.status_code == 200, accepted.text
    assert not [i for i in (await _inbox(client))["items"]
                if i["kind"] == "delegation"]


async def test_agent_comment_does_not_clear_human_mention(client, seeded):
    """agent 自己的进度 comment 不能替人类清掉待办提醒。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-AGENT", assignees=["pm"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-AGENT/mention",
                      json={"target": "human", "message": "请确认是否继续",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks/T-AGENT/comment",
                      json={"body": "我先继续做别的步骤"},
                      headers=auth_headers("pm"))
    mens = [i for i in (await _inbox(client))["items"] if i["kind"] == "mention"]
    assert len(mens) == 1 and mens[0]["task_id"] == "T-AGENT"

    await client.post("/api/v1/tasks/T-AGENT/comment",
                      json={"body": "确认，继续"}, headers=human_headers())
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


async def test_clarification_confirmation_suppresses_older_mention(client, seeded, app):
    """confirm/skip 更新 clarification_confirmed_at 后，旧提醒应消失，新提醒保留。"""
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-CLAR-INBOX", assignees=["pm"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-CLAR-INBOX/mention",
                      json={"target": "human", "message": "请在任务简报卡确认或跳过",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET clarification_status='confirmed', "
            "clarification_confirmed_at=? WHERE id=?",
            (now_iso(), "T-CLAR-INBOX"))
        conn.commit()
    finally:
        conn.close()
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])

    await client.post("/api/v1/tasks/T-CLAR-INBOX/mention",
                      json={"target": "human", "message": "确认后再问一个新的问题",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    assert any(i["kind"] == "mention" for i in (await _inbox(client))["items"])


async def test_inbox_plain_mention_is_not_notification_and_legacy_ack_works(
        client, seeded, app):
    """v1.87.7: plain @human notices stay out of /inbox; legacy ack still resolves."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-NOTICE"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-NOTICE/mention",
                      json={"target": "human", "message": "进度：已完成第一步"},
                      headers=auth_headers("pm"))

    body = await _inbox(client)
    assert body["count"] == 0
    assert body["notice_count"] == 0
    assert body["items"] == []

    todos = (await client.get("/api/v1/human-todos?kind=l4_notice",
                              headers=human_headers())).json()
    assert todos["count"] == 1
    todo_id = todos["items"][0]["id"]

    acked = await client.post("/api/v1/inbox/ack", json={"todo_id": todo_id},
                              headers=human_headers())
    assert acked.status_code == 200, acked.text
    body = await _inbox(client)
    assert body["notice_count"] == 0
    assert body["items"] == []

    conn = open_conn(app.state.db_path)
    try:
        state = conn.execute(
            "SELECT state FROM human_todos WHERE id=?", (todo_id,)).fetchone()["state"]
    finally:
        conn.close()
    assert state == "resolved"

    # 时间线仍保留该消息。
    timeline = await client.get("/api/v1/tasks/T-NOTICE/timeline",
                                headers=human_headers())
    assert any(e["kind"] == "mention" for e in timeline.json()["items"])


def _insert_legacy_mention(conn, task_id: str, payload: dict,
                           *, role: str = "pm") -> None:
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        (task_id, role, "mention", json.dumps(payload), now_iso()))
    conn.commit()


async def test_inbox_legacy_plain_mention_is_notification_and_timeline_resolved(
        client, app, seeded):
    """Legacy rows without flags read as notifications; timeline carries flags."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-LEGACY"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        _insert_legacy_mention(
            conn, "T-LEGACY", {"target": "human", "message": "进度：已完成第一步"})
    finally:
        conn.close()

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []
    conn = open_conn(app.state.db_path)
    try:
        todo = conn.execute(
            "SELECT state FROM human_todos WHERE kind='l4_notice' "
            "AND task_id='T-LEGACY'").fetchone()
    finally:
        conn.close()
    assert todo is not None and todo["state"] == "open"

    timeline = await client.get("/api/v1/tasks/T-LEGACY/timeline",
                                headers=human_headers())
    row = next(e for e in timeline.json()["items"] if e["kind"] == "mention")
    assert row["payload"]["reply_required"] is False
    assert row["payload"]["park_run"] is True
    assert row["payload"]["intent"] == "notify"


async def test_inbox_legacy_actionable_event_is_mention(client, app, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-EVT"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        _insert_legacy_mention(
            conn, "T-EVT",
            {"target": "human", "message": "预算用尽", "event": "run_cap_exceeded"})
    finally:
        conn.close()

    body = await _inbox(client)
    assert body["count"] == 1 and body["notice_count"] == 0
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True


async def test_inbox_invalid_question_block_is_mention_with_diagnostic(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-BADQ"),
                      headers=auth_headers())
    invalid = "请确认\n\n```anvil-questions\n{\"questions\": []}\n```"
    await client.post("/api/v1/tasks/T-BADQ/mention",
                      json={"target": "human", "message": invalid},
                      headers=auth_headers("pm"))

    body = await _inbox(client)
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True
    assert item["meta"]["invalid_question"]

    timeline = await client.get("/api/v1/tasks/T-BADQ/timeline",
                                headers=human_headers())
    row = next(e for e in timeline.json()["items"] if e["kind"] == "mention")
    assert row["payload"]["reply_required"] is True
    assert row["payload"]["park_run"] is True
    assert row["payload"]["question_block"] == "invalid"
    assert row["payload"]["invalid_question"]


async def test_inbox_mention_meta_exposes_activity_id_for_deep_link(
        client, app, seeded):
    """v1.83: mention items expose meta.activity_id so the UI can deep-link."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-ACTID"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-ACTID/mention",
                      json={"target": "human", "message": "请确认规则",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))

    body = await _inbox(client)
    item = next(i for i in body["items"] if i["kind"] == "mention")
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT id FROM activities WHERE task_id='T-ACTID' "
            "AND kind='mention'").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert item["meta"]["activity_id"] == str(row["id"])
    assert item["id"] == f"mention:T-ACTID:{row['id']}"


async def test_inbox_need_reply_creates_actionable_mention(client, seeded):
    await client.post("/api/v1/tasks", json=task_payload(id="T-ASK"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-ASK/mention",
                      json={"target": "human", "message": "请确认规则",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    body = await _inbox(client)
    assert body["count"] == 1
    assert body["notice_count"] == 0
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True
    # 待回复条目不接受“已阅”，必须真正回复/决策。
    acked = await client.post("/api/v1/inbox/ack", json={"item_id": item["id"]},
                              headers=human_headers())
    assert acked.status_code == 400


async def test_inbox_park_only_notice_stays_parked(client, seeded):
    """``--park`` 单独使用是通知：不进待办，但发送方 run 保持停住。"""
    await client.post("/api/v1/tasks", json=task_payload(id="T-PARK"),
                      headers=auth_headers())
    r = await client.post(
        "/api/v1/tasks/T-PARK/mention",
        json={"target": "human", "message": "草案已就绪，等审批", "park": True},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []


async def test_inbox_reply_required_body_alias_creates_mention(client, seeded):
    """``reply_required`` 仍是 ``need_reply`` 的请求体别名。"""
    await client.post("/api/v1/tasks", json=task_payload(id="T-ALIAS"),
                      headers=auth_headers())
    r = await client.post(
        "/api/v1/tasks/T-ALIAS/mention",
        json={"target": "human", "message": "请确认规则", "reply_required": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    body = await _inbox(client)
    assert body["count"] == 1
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True


async def test_non_human_mention_does_not_create_human_inbox_items(client, seeded):
    """A role/system target is persisted by the service but never enters the
    human inbox; the persisted flags themselves are service-owned."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-ROLE-MEN"),
                      headers=auth_headers())
    r = await client.post(
        "/api/v1/tasks/T-ROLE-MEN/mention",
        json={"target": "ghost", "message": "请处理"},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0


async def test_inbox_notification_does_not_replace_pending_reply(client, seeded):
    """同一角色先提问、后发通知：提问仍是待办，L4 通知不进收件箱。"""
    await client.post("/api/v1/tasks", json=task_payload(id="T-ASK-NOTICE"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-ASK-NOTICE/mention",
                      json={"target": "human", "message": "请确认规则",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks/T-ASK-NOTICE/mention",
                      json={"target": "human", "message": "补充进度：已定位问题"},
                      headers=auth_headers("pm"))
    body = await _inbox(client)
    assert body["count"] == 1 and body["notice_count"] == 0
    assert any(i["kind"] == "mention" for i in body["items"])
    assert not any(i["kind"] == "notification" for i in body["items"])


async def test_closed_task_mention_hidden(client, seeded, app):
    await client.post("/api/v1/tasks", json=task_payload(
        id="T-CLOSED-MEN", assignees=["pm"]), headers=auth_headers())
    await client.post("/api/v1/tasks/T-CLOSED-MEN/mention",
                      json={"target": "human", "message": "请处理",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='closed' WHERE id='T-CLOSED-MEN'")
        conn.commit()
    finally:
        conn.close()
    assert all(i["kind"] != "mention" for i in (await _inbox(client))["items"])


# ---- interrupt necessity on human mentions (P3a) -------------------------


def _interrupt_audits(app) -> list[dict]:
    conn = open_conn(app.state.db_path)
    try:
        return interrupt_audits(conn)
    finally:
        conn.close()


async def _human_mention(client, tid: str, role: str = "pm", **body):
    return await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "human", "message": "请确认规则", **body},
        headers=auth_headers(role))


async def _new_task(client, tid: str) -> None:
    r = await client.post(f"{API}/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


async def test_mention_policy_is_always_on_and_downgrades_non_gating_reply(
        client, seeded, app):
    await _new_task(client, "T-P3A-OFF")

    r = await _human_mention(client, "T-P3A-OFF", need_reply=True)
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["producer"] == "api.tasks.decisions.mention_task"
    assert audits[0]["kind"] == "mention"
    assert audits[0]["requested_strength"] == "ask"
    assert audits[0]["disposition"] == "notify"


async def test_mention_policy_downgrades_reply_to_notification(
        client, seeded, app, monkeypatch):
    await _new_task(client, "T-P3A-DOWN")

    r = await _human_mention(client, "T-P3A-DOWN", need_reply=True)
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []


async def test_mention_policy_gating_hint_keeps_reply_required(
        client, seeded, app, monkeypatch):
    await _new_task(client, "T-P3A-IRREV")

    r = await _human_mention(
        client, "T-P3A-IRREV", need_reply=True,
        interrupt_hints={"irreversible": True})
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 1 and body["notice_count"] == 0


async def test_mention_policy_park_only_stays_a_parked_notification(
        client, seeded, app, monkeypatch):
    await _new_task(client, "T-P3A-PARK")

    r = await client.post(
        f"{API}/tasks/T-P3A-PARK/mention",
        json={"target": "human", "message": "草案已就绪，等审批", "park": True},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []


async def test_mention_policy_ignores_unknown_hint_shapes(
        client, seeded, app, monkeypatch):
    await _new_task(client, "T-P3A-HINTS")

    r = await _human_mention(
        client, "T-P3A-HINTS", need_reply=True,
        interrupt_hints="irreversible")
    assert r.status_code == 200, r.text
    r = await _human_mention(
        client, "T-P3A-HINTS", need_reply=True,
        interrupt_hints={"bogus": True, "irreversible": False})
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    # Notifications stay out of /inbox entirely.
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []


def _setup_slice_run(app, tid: str, *, role: str = "pm",
                     step_id: str = "S1") -> dict:
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(
            conn, tid, {"steps": [{"id": step_id, "title": "实现",
                                   "role": role}]})
        run_id = f"R-{tid}"
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, slice_key, started_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, role, tid, "running", wf["id"], step_id, None, now_iso()))
        token = f"tok-{tid}"
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES (?,?,?,?,?)",
            (token, role, run_id, tid, now_iso()))
        conn.commit()
        return {"token": token, "run_id": run_id, "step_id": step_id,
                "workflow_id": wf["id"]}
    finally:
        conn.close()


def _exhaust_recovery(app, setup: dict) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET recovery_count=? WHERE id=?",
            (app_config.RUN_AUTO_RECOVER_MAX_ATTEMPTS, setup["run_id"]))
        conn.execute(
            "UPDATE workflow_steps SET recovery_count=? "
            "WHERE workflow_id=? AND step_id=?",
            (app_config.AUTO_RECOVER_MAX_ATTEMPTS, setup["workflow_id"],
             setup["step_id"]))
        conn.commit()
    finally:
        conn.close()


async def test_mention_policy_retry_available_uses_local_recovery(
        client, seeded, app, monkeypatch):
    """A reply-required mention in a run context defers to local retry."""
    await _new_task(client, "T-P3A-RETRY")
    setup = _setup_slice_run(app, "T-P3A-RETRY")

    with pytest.raises(ConflictError) as exc:
        await client.post(
            f"{API}/tasks/T-P3A-RETRY/mention",
            json={"target": "human", "message": "请确认规则", "need_reply": True},
            headers={"X-Anvil-Session": setup["token"]})

    assert "mention_local_recovery: retry" in str(exc.value)
    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["disposition"] == "local_recovery"


async def test_mention_policy_retry_exhausted_downgrades_without_blocking_todo(
        client, seeded, app, monkeypatch):
    """#479: execution-time non-gating help never creates a blocking todo."""
    await _new_task(client, "T-P3A-EXHAUST")
    setup = _setup_slice_run(app, "T-P3A-EXHAUST")
    _exhaust_recovery(app, setup)

    r = await client.post(
        f"{API}/tasks/T-P3A-EXHAUST/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert r.status_code == 200, r.text

    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    assert body["items"] == []
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["disposition"] == "notify"
    assert audits[0]["reason"] == "recovery_exhausted"
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? "
            "AND kind='mention' ORDER BY id DESC LIMIT 1",
            ("T-P3A-EXHAUST",)).fetchone()
    finally:
        conn.close()
    assert json.loads(row["payload_json"])["reply_required"] is False


async def test_mention_policy_peer_negotiation_uses_responsible_role(
        client, seeded, app, monkeypatch):
    """#479: non-gating help goes to the responsible peer, not the human."""
    await client.post(f"{API}/roles", json=role_payload("qa"),
                      headers=auth_headers())
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id="T-P3A-PEER", assignees=["pm"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES ('T-P3A-PEER','qa','human',?)", (now_iso(),))
        conn.commit()
    finally:
        conn.close()
    setup = _setup_slice_run(app, "T-P3A-PEER")
    _exhaust_recovery(app, setup)

    with pytest.raises(ConflictError) as exc:
        await client.post(
            f"{API}/tasks/T-P3A-PEER/mention",
            json={"target": "human", "message": "请确认规则",
                  "need_reply": True},
            headers={"X-Anvil-Session": setup["token"]})

    assert "mention_peer_negotiation: negotiate qa" in str(exc.value)
    body = await _inbox(client)
    assert body["count"] == 0 and body["notice_count"] == 0
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["disposition"] == "peer_negotiation"
    assert audits[0]["reason"] == "peer_negotiation_available"
    assert audits[0]["peer_role"] == "qa"
    assert audits[0]["recovery_action"] == "negotiate"
    assert audits[0]["evidence"]["peer_role"] == "qa"
    conn = open_conn(app.state.db_path)
    try:
        mentions = conn.execute(
            "SELECT COUNT(*) FROM activities WHERE task_id='T-P3A-PEER' "
            "AND kind='mention'").fetchone()[0]
    finally:
        conn.close()
    assert mentions == 0


async def test_mention_policy_downgrades_structured_question_in_run(
        client, seeded, app, monkeypatch):
    """A non-gating structured question in a run is downgraded too."""
    await _new_task(client, "T-P3A-BLOCK")
    setup = _setup_slice_run(app, "T-P3A-BLOCK")
    _exhaust_recovery(app, setup)
    question = (
        "请选一个\n\n```anvil-questions\n"
        '{"questions":[{"id":"q1","text":"选哪个？","options":'
        '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
        '"recommend":"A","why":"默认"}]}\n```')
    r = await client.post(
        f"{API}/tasks/T-P3A-BLOCK/mention",
        json={"target": "human", "message": question, "need_reply": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert r.status_code == 200, r.text

    body = await _inbox(client)
    assert body["count"] == 0 and body["items"] == []
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? "
            "AND kind='mention' ORDER BY id DESC LIMIT 1",
            ("T-P3A-BLOCK",)).fetchone()
    finally:
        conn.close()
    assert json.loads(row["payload_json"])["reply_required"] is False


def _setup_pre_execution_run(app, tid: str, *, stage: str,
                             origin: str | None = None,
                             clarification_status: str = "in_progress") -> dict:
    """Bind a real session to a clarify/planning run (pre-execution L1)."""
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET clarification_status=? WHERE id=?",
            (clarification_status, tid))
        run_id = f"R-PRE-{tid}"
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, stage, origin, "
            "started_at) VALUES (?,?,?,?,?,?,?)",
            (run_id, "pm", tid, "running", stage, origin, now_iso()))
        token = f"tok-pre-{tid}"
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES (?,?,?,?,?)",
            (token, "pm", run_id, tid, now_iso()))
        conn.commit()
        return {"token": token, "run_id": run_id}
    finally:
        conn.close()


async def test_mention_policy_clarify_run_is_l1_and_not_downgraded(
        client, seeded, app):
    """#479: clarification questions are pre-execution L1, not L2 help."""
    await _new_task(client, "T-PRE-CLAR")
    setup = _setup_pre_execution_run(
        app, "T-PRE-CLAR", stage="clarify", origin="clarify")

    r = await client.post(
        f"{API}/tasks/T-PRE-CLAR/mention",
        json={"target": "human", "message": "请确认范围", "need_reply": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert r.status_code == 200, r.text
    body = await _inbox(client)
    mention = next(i for i in body["items"] if i["kind"] == "mention")
    assert mention["meta"]["reply_required"] is True
    assert _interrupt_audits(app) == []


async def test_mention_policy_planning_run_is_l1_and_not_downgraded(
        client, seeded, app):
    """#479: planning/draft approval is a pre-execution L1 gate."""
    await _new_task(client, "T-PRE-PLAN")
    setup = _setup_pre_execution_run(
        app, "T-PRE-PLAN", stage="planning",
        clarification_status="confirmed")

    r = await client.post(
        f"{API}/tasks/T-PRE-PLAN/mention",
        json={"target": "human", "message": "简报存在阻塞性问题",
              "need_reply": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert r.status_code == 200, r.text
    body = await _inbox(client)
    assert body["count"] == 1
    assert _interrupt_audits(app) == []


async def test_mention_policy_ask_upgrades_default_notification(
        client, seeded, app, monkeypatch):
    """ASK on a gating fact turns a default notification into a reply."""
    await _new_task(client, "T-P3A-UPGRADE")

    r = await _human_mention(
        client, "T-P3A-UPGRADE",
        interrupt_hints={"irreversible": True})
    assert r.status_code == 200, r.text
    _sync_todos(app)

    body = await _inbox(client)
    assert body["count"] == 1 and body["notice_count"] == 0
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True


async def test_mention_policy_leaves_decision_to_formal_l1_gate(
        client, seeded, app, monkeypatch):
    """H12: the mention flag never downgrades a formal ``--decision`` gate."""
    await _new_task(client, "T-P3A-DEC")
    setup = _setup_slice_run(app, "T-P3A-DEC")

    r = await client.post(
        f"{API}/tasks/T-P3A-DEC/mention",
        json={"target": "human", "message": "请拍板", "decision": True},
        headers={"X-Anvil-Session": setup["token"]})
    assert r.status_code == 200, r.text

    decisions = await client.get(f"{API}/tasks/T-P3A-DEC/decisions",
                                 headers=human_headers())
    assert decisions.status_code == 200, decisions.text
    assert len(decisions.json()) == 1
    # The formal gate records a shadow slice_decision audit; enforcement is gone.
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["kind"] == "slice_decision"
    assert audits[0]["requested_strength"] == "decide"


async def test_mention_policy_audit_rolls_back_with_failed_mention(
        client, seeded, app, monkeypatch):
    """The audit is written in the mention's transaction, not committed early."""
    await _new_task(client, "T-P3A-TX")

    def boom(*args, **kwargs):
        raise RuntimeError("mention write failed")

    monkeypatch.setattr(tasks_service, "mention", boom)
    with pytest.raises(RuntimeError):
        await _human_mention(client, "T-P3A-TX", need_reply=True)

    assert _interrupt_audits(app) == []


# ---------------------------------------------------------------------------
# H4: inbox as a HumanTodo adapter
# ---------------------------------------------------------------------------

from anvil.services import human_todos as human_todos_service  # noqa: E402


def _sync_todos(app) -> None:
    """Run the scheduler's human_todo_sync phase (GET /inbox never writes)."""
    conn = open_conn(app.state.db_path)
    try:
        human_todos_service.sync(conn)
        conn.commit()
    finally:
        conn.close()


def _enable_todo_adapter(monkeypatch, *, inbox=True, write=True) -> None:
    """No-op: HumanTodo is the only inbox after the hard cutover."""


async def _todo_item(client, *, kind: str) -> dict:
    body = await _inbox(client)
    return next(i for i in body["items"] if i["kind"] == kind)


async def test_todo_inbox_adapter_maps_fields_and_separates_notices(
        client, seeded, app, monkeypatch):
    _enable_todo_adapter(monkeypatch)
    await client.post("/api/v1/tasks", json=task_payload(id="T-AD-REV"),
                      headers=auth_headers())
    await client.patch("/api/v1/tasks/T-AD-REV", json={"status": "in_review"},
                       headers=human_headers())
    await client.post("/api/v1/tasks", json=task_payload(id="T-AD-L2"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-AD-L2/mention",
                      json={"target": "human", "message": "需要拍板",
                            "need_reply": True, "interrupt_hints": {"irreversible": True}},
                      headers=auth_headers("pm"))
    await client.post("/api/v1/tasks", json=task_payload(id="T-AD-NOTICE"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-AD-NOTICE/mention",
                      json={"target": "human", "message": "进度同步"},
                      headers=auth_headers("pm"))
    _sync_todos(app)

    body = await _inbox(client)

    assert body["count"] == 2
    assert body["notice_count"] == 0
    review = next(i for i in body["items"] if i["kind"] == "review")
    mention = next(i for i in body["items"] if i["kind"] == "mention")
    assert not any(i["kind"] == "notification" for i in body["items"])

    assert review["todo_kind"] == "l1_gate"
    assert review["object_type"] == "task"
    assert review["object_id"] == "T-AD-REV"
    assert review["action"] == "review"
    assert review["blocking"] is True
    # H11: L1/L2 todos carry an SLA due date; L4 notices do not.
    assert review["due_at"] is not None
    assert review["expected_action"]
    assert review["evidence_refs"] == []
    assert review["todo_id"]
    # Old fields survive the adapter.
    for field in ("id", "kind", "title", "detail", "task_id", "created_at",
                  "actor_kind"):
        assert field in review

    assert mention["todo_kind"] == "l2_request"
    assert mention["object_type"] == "mention"
    assert mention["action"] == "reply"
    assert mention["blocking"] is True

    # The L4 notice still lives in human_todos for /human-todos/governance.
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT kind, state FROM human_todos WHERE kind='l4_notice'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["state"] == "open"


async def test_todo_inbox_adapter_shows_rework_escalation_as_l1(
        client, seeded, app, monkeypatch):
    """H9: the escalation decision appears as a blocking gate item."""
    _enable_todo_adapter(monkeypatch)
    await client.post("/api/v1/tasks", json=task_payload(id="T-ESC"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET review_escalated_at=? WHERE id='T-ESC'",
            (now_iso(),))
        human_todos_service.upsert(
            conn, "task", "T-ESC", "rework_escalation", "l1_gate",
            source="rework_escalation", blocking=True,
            title="返工升级：T-ESC", task_id="T-ESC",
            context={"recommended_action": "continue_rework"},
            expected_action="选择继续返工、调整范围或终止")
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)

    item = next(i for i in body["items"] if i["action"] == "rework_escalation")
    assert item["kind"] == "gate"
    assert item["todo_kind"] == "l1_gate"
    assert item["object_type"] == "task"
    assert item["blocking"] is True
    assert item["task_id"] == "T-ESC"
    assert body["count"] >= 1


async def test_todo_inbox_adapter_excludes_sla_overdue_notice(
        client, seeded, app):
    """v1.87.7: SLA L4 notices stay in /human-todos, never in /inbox."""
    await client.post("/api/v1/tasks", json=task_payload(id="T-SLA"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        human_todos_service.upsert(
            conn, "task", "T-SLA", "acknowledge_notice", "l4_notice",
            source="sla_overdue", blocking=False,
            title="SLA 提醒：1 项人工待办已超时",
            context={"date": "2026-12-10", "todo_ids": ["todo-1"]},
            expected_action="已阅该提醒",
            provenance="hitl_metrics:sla",
            task_id="T-SLA")
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)
    assert body["notice_count"] == 0
    assert not any(i["todo_kind"] == "l4_notice" for i in body["items"])

    todos = (await client.get("/api/v1/human-todos?kind=l4_notice",
                              headers=human_headers())).json()
    assert todos["count"] == 1
    assert todos["items"][0]["kind"] == "l4_notice"
    assert todos["items"][0]["action"] == "acknowledge_notice"


async def test_todo_inbox_adapter_excludes_l3_ops(client, seeded, app,
                                                  monkeypatch):
    _enable_todo_adapter(monkeypatch)
    conn = open_conn(app.state.db_path)
    try:
        human_todos_service.upsert(
            conn, "run", "RUN-OPS", "repair", "l3_ops",
            source="reconcile_self_heal", title="修复孤儿 run")
        conn.commit()
    finally:
        conn.close()

    body = await _inbox(client)

    assert body["count"] == 0
    assert all(i.get("todo_kind") != "l3_ops" for i in body["items"])
    assert all("RUN-OPS" != i.get("object_id") for i in body["items"])


async def test_todo_inbox_adapter_ack_resolves_only_l4(
        client, seeded, app, monkeypatch):
    _enable_todo_adapter(monkeypatch)
    await client.post("/api/v1/tasks", json=task_payload(id="T-AD-ACK"),
                      headers=auth_headers())
    await client.patch("/api/v1/tasks/T-AD-ACK", json={"status": "in_review"},
                       headers=human_headers())
    await client.post("/api/v1/tasks", json=task_payload(id="T-AD-ACK-N"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks/T-AD-ACK-N/mention",
                      json={"target": "human", "message": "仅通知"},
                      headers=auth_headers("pm"))
    _sync_todos(app)

    body = await _inbox(client)
    review = next(i for i in body["items"] if i["kind"] == "review")
    assert not any(i["kind"] == "notification" for i in body["items"])
    notices = (await client.get("/api/v1/human-todos?kind=l4_notice",
                                headers=human_headers())).json()["items"]
    assert len(notices) == 1
    notice = notices[0]

    rejected = await client.post("/api/v1/inbox/ack",
                                 json={"item_id": review["todo_id"]},
                                 headers=human_headers())
    assert rejected.status_code == 400
    assert "l4_notice" in rejected.json()["detail"]

    acked = await client.post("/api/v1/inbox/ack",
                              json={"todo_id": notice["id"]},
                              headers=human_headers())
    assert acked.status_code == 200, acked.text

    body = await _inbox(client)
    assert body["notice_count"] == 0
    assert body["count"] == 1

    conn = open_conn(app.state.db_path)
    try:
        state = conn.execute(
            "SELECT state FROM human_todos WHERE object_type='mention' "
            "AND action='acknowledge_notice'").fetchone()["state"]
        assert state == "resolved"
    finally:
        conn.close()


async def test_todo_inbox_adapter_renders_governance_approvals(
        client, seeded, app, monkeypatch):
    _enable_todo_adapter(monkeypatch)
    await client.post("/api/v1/tasks", json=task_payload(id="T-GOV"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, "
            "tags_json, source_task, source_role, repo, status, lifecycle, "
            "hit_count, created_at, approved_at) "
            "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'pm',"
            "'shared','pending','active',0,?,NULL)", (now,))
        conn.execute(
            "INSERT INTO proposals (id, role_slug, field, proposed_json, "
            "rationale, status, created_at) "
            "VALUES ('P1','pm','style','{}','r','pending',?)", (now,))
        conn.execute(
            "INSERT INTO action_cards (id, role_slug, task_id, kind, "
            "payload_json, reason, status, created_at) "
            "VALUES ('C1','pm','T-GOV','task.cancel','{}','r','pending',?)",
            (now,))
        conn.execute(
            "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, "
            "spec_json, spec_hash, status, created_at, updated_at) "
            "VALUES ('J1','poc','T-GOV','pm','{}','h','waiting_approval',?,?)",
            (now, now))
        conn.execute(
            "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
            "component_key, title, status, summary, proposed_change_md, "
            "created_at, updated_at) "
            "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',"
            "?,?)", (now, now))
        conn.execute(
            "INSERT INTO proposals (id, role_slug, field, proposed_json, "
            "rationale, status, created_at, kind, tier, eval_id) "
            "VALUES ('RS1','pm','x','{}','r','pending',?,'strategy',"
            "'human_approval','E-RS1')", (now,))
        conn.execute(
            "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
            "suite_digest, verdict, status, held_in_json, held_out_json, "
            "cost_json, diagnosis_json, created_at, finished_at) "
            "VALUES ('E-RS1','pm','RS1','s','d','promote','done',"
            "'{\"delta\": 0.12}','{\"delta\": 0.08}','{}',"
            "'{\"reason\": \"held-in/held-out paired gain\"}',?,?)",
            (now, now))
        conn.execute(
            "INSERT INTO proposals (id, role_slug, field, proposed_json, "
            "rationale, status, created_at, kind, tier) "
            "VALUES ('RS2','pm','x','{}','r','evaluating',?,'strategy',"
            "'human_approval')", (now,))
        conn.commit()
    finally:
        conn.close()
    _sync_todos(app)

    body = await _inbox(client)
    items = {item["id"]: item for item in body["items"]}

    assert items["lesson:L1"]["kind"] == "lesson"
    assert items["lesson:L1"]["meta"]["lesson"]["id"] == "L1"
    assert items["lesson:L1"]["blocking"] is True
    assert items["proposal:P1"]["kind"] == "proposal"
    assert items["proposal:P1"]["meta"]["field"] == "style"
    assert items["action:C1"]["kind"] == "action"
    assert items["action:C1"]["meta"]["reason"] == "r"
    assert items["poc_job:J1"]["kind"] == "poc_job"
    assert items["poc_job:J1"]["meta"]["job_id"] == "J1"
    assert items["rsi_candidate:RS1"]["kind"] == "rsi_candidate"
    assert items["rsi_candidate:RS1"]["blocking"] is False
    assert items["runtime_proposal:RTP1"]["kind"] == "runtime_proposal"
    assert items["runtime_proposal:RTP1"]["meta"]["component_key"] == "skill:x"
    assert "proposal:RS1" not in items       # strategy is not a field proposal
    assert "rsi_candidate:RS2" not in items  # automated evaluation stage
    assert body["count"] == 4                 # lesson/proposal/action/poc
    assert body["notice_count"] == 0


async def test_todo_inbox_adapter_merges_delegation_and_excludes_l3(
        client, seeded, app, monkeypatch):
    _enable_todo_adapter(monkeypatch)
    await client.post("/api/v1/tasks", json=task_payload(id="T-PARENT"),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id, title, status, type, parent_id, "
            "parent_step_id, assignee, created_at, updated_at) "
            "VALUES ('D1','修复登录页','in_review','delegation','T-PARENT',"
            "'S3','pm',?,?)", (now, now))
        conn.execute(
            "INSERT INTO delegation_requests (id, task_id, workflow_id, "
            "parent_step_id, assignee, requested_by, status, created_at, "
            "updated_at) VALUES ('RQ1','T-PARENT',NULL,'S3','pm','pm',"
            "'pending',?,?)", (now, now))
        conn.execute(
            "INSERT INTO task_starvation (task_id, reason, first_seen_at, "
            "last_seen_at, alerted_at) VALUES ('D1','concurrency',?,?,?)",
            (now, now, now))
        conn.commit()
    finally:
        conn.close()
    _sync_todos(app)

    body = await _inbox(client)
    delegation = [item for item in body["items"]
                  if item["kind"] == "delegation"]

    assert len(delegation) == 1
    item = delegation[0]
    assert item["id"] == "delegation:D1"
    assert item["title"].startswith("委派待验收")
    assert item["meta"]["parent_step_id"] == "S3"
    assert not any(i["kind"] == "review" for i in body["items"])
    assert not any("delegation_request" in i["id"] for i in body["items"])
    assert not any(i["kind"] == "governance_block" for i in body["items"])
    assert body["count"] == 1
