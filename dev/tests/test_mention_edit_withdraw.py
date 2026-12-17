"""H8: authors edit or withdraw an ``@human`` mention while it is live.

The seam is the service operation ``tasks.edit_mention`` /
``tasks.withdraw_mention`` plus the observable state it owns: the mention
activity (id and payload), the lifecycle verdict, the related ``HumanTodo`` and
the audit trail.  Tests assert behavior through those interfaces, never the SQL
inside.
"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json

import pytest

from anvil.db import connect
from anvil.services import agent_inbox, mentions
from anvil.services import human_todos
from anvil.services import mention_lifecycle
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError
from anvil.util import now_iso

OLD = "2020-01-01T00:00:00+00:00"
VALID_BLOCK = (
    "请确认方向\n\n```anvil-questions\n"
    '{"questions":[{"text":"选哪个？","options":'
    '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"}]}'
    "\n```"
)
NEW_BLOCK = (
    "方向已更新\n\n```anvil-questions\n"
    '{"questions":[{"text":"确认新方向？","options":'
    '[{"key":"Y","text":"是"},{"key":"N","text":"否"}],"recommend":"Y"}]}'
    "\n```"
)


def _task(conn, tid: str = "T-1", status: str = "in_progress") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, "t", status, "[]", "[]", OLD, OLD))
    conn.commit()


@pytest.fixture
def conn():
    c = connect(":memory:")
    _task(c)
    try:
        yield c
    finally:
        c.close()


def _mention(conn, message: str = "请确认", *, role: str = "dev",
             need_reply: bool = True) -> int:
    tasks_service.mention(
        conn, "T-1", role, "human", message, need_reply=need_reply)
    return int(conn.execute(
        "SELECT id FROM activities WHERE kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()["id"])


def _payload(conn, mention_id: int) -> dict:
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE id=?", (mention_id,)).fetchone()
    assert row is not None
    return json.loads(row["payload_json"])


def _todo(conn, mention_id: int, *, action: str = "reply",
          kind: str = "l2_request") -> human_todos.HumanTodo:
    source = ("notice" if action == "acknowledge_notice"
              else "mention_reply")
    return human_todos.upsert(
        conn, "mention", str(mention_id), action, kind, source=source,
        blocking=kind == "l2_request",
        title=f"dev 请求回复：请确认",
        context={"activity_id": str(mention_id),
                 "sender": "dev", "message": "请确认", "reply_required": True},
        expected_action="回复该角色", task_id="T-1",
        provenance=f"human_todo_sync:{source}")


def _audit_actions(conn) -> list[str]:
    return [row["action"] for row in conn.execute(
        "SELECT action FROM audit ORDER BY id")]


def _human_comment(conn, ts: str = "2999-01-01T00:00:00+00:00") -> None:
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at) VALUES (?,?,?,?,?)",
        ("T-1", "human", "comment", json.dumps({"body": "知道了"}), ts))
    conn.commit()


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

def test_author_edits_a_live_mention_in_place(conn):
    mention_id = _mention(conn, "原始问题")
    todo = _todo(conn, mention_id)

    result = tasks_service.edit_mention(
        conn, mention_id, actor="dev", message="更新后的问题")

    # Same activity id; no new activity row.
    rows = conn.execute(
        "SELECT id FROM activities WHERE kind='mention'").fetchall()
    assert [int(r["id"]) for r in rows] == [mention_id]
    assert result["id"] == mention_id
    payload = _payload(conn, mention_id)
    assert payload["message"] == "更新后的问题"
    assert payload["reply_required"] is True
    assert payload["park_run"] is True

    refreshed = human_todos.get(conn, todo.id)
    assert "更新后的问题" in refreshed.title
    assert refreshed.context["message"] == "更新后的问题"
    assert "mention.edit" in _audit_actions(conn)


def test_non_author_cannot_edit(conn):
    mention_id = _mention(conn)

    with pytest.raises(PermissionError):
        tasks_service.edit_mention(conn, mention_id, actor="qa", message="x")

    assert _payload(conn, mention_id)["message"] == "请确认"


def test_human_response_closes_the_edit_window(conn):
    mention_id = _mention(conn)
    _human_comment(conn)

    with pytest.raises(ConflictError):
        tasks_service.edit_mention(conn, mention_id, actor="dev", message="x")

    assert _payload(conn, mention_id)["message"] == "请确认"


def test_terminal_task_closes_the_edit_window(conn):
    mention_id = _mention(conn)
    conn.execute("UPDATE tasks SET status='done' WHERE id='T-1'")
    conn.commit()

    with pytest.raises(ConflictError):
        tasks_service.edit_mention(conn, mention_id, actor="dev", message="x")


def test_withdrawn_mention_cannot_be_edited_again(conn):
    mention_id = _mention(conn)
    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    with pytest.raises(ConflictError):
        tasks_service.edit_mention(conn, mention_id, actor="dev", message="x")


def test_editing_a_question_block_keeps_it_renderable_without_a_new_todo(conn):
    mention_id = _mention(conn, VALID_BLOCK)
    todo = _todo(conn, mention_id)
    todo_count = conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"]

    tasks_service.edit_mention(conn, mention_id, actor="dev", message=NEW_BLOCK)

    entry = next(e for e in tasks_service.timeline(conn, "T-1")
                 if e["key"] == f"activity-{mention_id}")
    assert entry["payload"]["question_block"] == "renderable"
    assert entry["payload"]["message"] == NEW_BLOCK
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == todo_count
    assert human_todos.get(conn, todo.id).state is human_todos.HumanTodoState.OPEN


# ---------------------------------------------------------------------------
# Withdraw
# ---------------------------------------------------------------------------

def test_author_withdraws_a_live_mention(conn):
    mention_id = _mention(conn)
    todo = _todo(conn, mention_id)

    result = tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    payload = _payload(conn, mention_id)
    assert payload["withdrawn_at"]
    assert payload["withdrawn_by"] == "dev"
    assert result["payload"]["withdrawn_by"] == "dev"

    lifecycle = mention_lifecycle.resolve_mention_lifecycle(
        conn, mention_id, task_scoped=True)
    assert lifecycle.state is mention_lifecycle.MentionState.SUPPRESSED
    assert lifecycle.reason == mention_lifecycle.WITHDRAWN

    refreshed = human_todos.get(conn, todo.id)
    assert refreshed.state is human_todos.HumanTodoState.RESOLVED
    assert refreshed.resolved_by == "dev"
    assert "mention.withdraw" in _audit_actions(conn)


def test_non_author_cannot_withdraw(conn):
    mention_id = _mention(conn)

    with pytest.raises(PermissionError):
        tasks_service.withdraw_mention(conn, mention_id, actor="qa")

    assert "withdrawn_at" not in _payload(conn, mention_id)


def test_human_response_closes_the_withdraw_window(conn):
    mention_id = _mention(conn)
    _human_comment(conn)

    with pytest.raises(ConflictError):
        tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    assert "withdrawn_at" not in _payload(conn, mention_id)


def test_withdrawing_twice_is_a_conflict(conn):
    mention_id = _mention(conn)
    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    with pytest.raises(ConflictError):
        tasks_service.withdraw_mention(conn, mention_id, actor="dev")


def test_withdrawing_a_note_resolves_its_notice_todo(conn):
    mention_id = _mention(conn, "进度更新", need_reply=False)
    todo = _todo(conn, mention_id, action="acknowledge_notice",
                 kind="l4_notice")

    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    assert human_todos.get(conn, todo.id).state is (
        human_todos.HumanTodoState.RESOLVED)


# ---------------------------------------------------------------------------
# Inbox / materialized todos
# ---------------------------------------------------------------------------

def test_withdrawing_releases_the_sender_from_human_wait(conn):
    mention_id = _mention(conn)
    assert tasks_service.waiting_for_human(conn, "T-1", "dev") is True

    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    assert tasks_service.waiting_for_human(conn, "T-1", "dev") is False


def test_withdrawn_ask_disappears_from_the_inbox(conn):
    from anvil.services import inbox as inbox_service

    mention_id = _mention(conn)
    assert collect_inbox(conn)["count"] == 1

    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    assert collect_inbox(conn)["count"] == 0


def test_withdrawn_notice_disappears_from_the_inbox(conn):
    mention_id = _mention(conn, "进度更新", need_reply=False)
    todo = _todo(conn, mention_id, action="acknowledge_notice",
                 kind="l4_notice")
    assert collect_inbox(conn)["notice_count"] == 0
    assert collect_inbox(conn)["items"] == []

    tasks_service.withdraw_mention(conn, mention_id, actor="dev")

    assert collect_inbox(conn)["notice_count"] == 0
    assert human_todos.get(conn, todo.id).state is (
        human_todos.HumanTodoState.RESOLVED)


@pytest.mark.parametrize("need_reply", [True, False],
                         ids=["ask", "notice"])
def test_sync_does_not_resurrect_a_withdrawn_todo(conn, monkeypatch,
                                                  need_reply):

    mention_id = _mention(conn, "进度" if not need_reply else "请确认",
                          need_reply=need_reply)
    human_todos.sync(conn)
    assert human_todos.list_open(conn, task_id="T-1")

    tasks_service.withdraw_mention(conn, mention_id, actor="dev")
    human_todos.sync(conn)

    assert human_todos.list_open(conn, task_id="T-1") == []


# ---------------------------------------------------------------------------
# Message level: one activity + N deliveries (ticket 06)
# ---------------------------------------------------------------------------

def _multi(conn, recipients=("qa", "dev"), *, sender="pm",
           message="请会签") -> int:
    result = mentions.send(
        conn, task_id="T-1", sender=sender, body=message,
        mentions=list(recipients))
    return int(result["activity_id"])


def _delivery(conn, activity_id: int, role: str):
    return conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=? AND role_slug=?",
        (activity_id, role)).fetchone()


def _states(conn, activity_id: int) -> dict[str, str]:
    return {str(r["role_slug"]): str(r["state"]) for r in conn.execute(
        "SELECT role_slug, state FROM mention_deliveries WHERE activity_id=?",
        (activity_id,)).fetchall()}


def test_withdraw_is_message_level_and_suppresses_every_recipient(conn):
    activity_id = _multi(conn)

    tasks_service.withdraw_mention(conn, activity_id, actor="pm")

    payload = _payload(conn, activity_id)
    assert payload["withdrawn_at"]
    assert payload["withdrawn_by"] == "pm"
    assert _states(conn, activity_id) == {"qa": "suppressed", "dev": "suppressed"}
    # The message leaves every recipient's pull surfaces.
    assert mentions.pending(conn, "qa") == []
    assert mentions.pending(conn, "dev") == []
    assert agent_inbox.unread_count(conn, "qa", "T-1") == 0
    assert agent_inbox.unread_count(conn, "dev", "T-1") == 0


def test_withdraw_mixed_human_and_role_message(conn):
    from anvil.services import inbox as inbox_service

    result = mentions.send(
        conn, task_id="T-1", sender="pm", body="请确认",
        mentions=["human", "qa"], intent_flags={"need_reply": True})
    activity_id = int(result["activity_id"])
    assert collect_inbox(conn)["count"] == 1

    tasks_service.withdraw_mention(conn, activity_id, actor="pm")

    assert _states(conn, activity_id) == {
        "human": "suppressed", "qa": "suppressed"}
    assert collect_inbox(conn)["count"] == 0
    assert mentions.pending(conn, "qa") == []


def test_withdraw_suppresses_retry_exhausted_deliveries_too(conn):
    activity_id = _multi(conn)
    delivery = _delivery(conn, activity_id, "qa")
    mentions.mark(conn, delivery["id"], mentions.UNDELIVERABLE)

    tasks_service.withdraw_mention(conn, activity_id, actor="pm")

    assert _states(conn, activity_id) == {
        "qa": "suppressed", "dev": "suppressed"}


def test_withdraw_does_not_wake_suppressed_recipients(conn):
    activity_id = _multi(conn)
    tasks_service.withdraw_mention(conn, activity_id, actor="pm")

    report = mentions.process_due(conn, now=now_iso())

    assert report["attempted"] == 0
    assert _states(conn, activity_id) == {"qa": "suppressed", "dev": "suppressed"}


@pytest.mark.parametrize("received", [mentions.READ, mentions.ANSWERED])
def test_any_recipient_response_blocks_withdraw(conn, received):
    activity_id = _multi(conn)
    delivery = _delivery(conn, activity_id, "qa")
    mentions.mark(conn, delivery["id"], received, by="qa")

    with pytest.raises(ConflictError):
        tasks_service.withdraw_mention(conn, activity_id, actor="pm")

    assert "withdrawn_at" not in _payload(conn, activity_id)
    # Nothing else was suppressed: an unresponded recipient keeps its delivery.
    assert _states(conn, activity_id) == {"qa": received, "dev": "pending"}


def test_edit_updates_the_body_every_recipient_reads(conn):
    activity_id = _multi(conn)

    tasks_service.edit_mention(
        conn, activity_id, actor="pm", message="更新后的会签")

    assert _payload(conn, activity_id)["message"] == "更新后的会签"
    assert _payload(conn, activity_id)["recipients"] == ["qa", "dev"]
    for role in ("qa", "dev"):
        pending = mentions.pending(conn, role)
        assert [p["message"] for p in pending] == ["更新后的会签"]
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE kind='mention'"
    ).fetchone()["n"] == 1


@pytest.mark.parametrize("received", [mentions.READ, mentions.ANSWERED])
def test_any_recipient_response_blocks_edit(conn, received):
    activity_id = _multi(conn)
    delivery = _delivery(conn, activity_id, "dev")
    mentions.mark(conn, delivery["id"], received, by="dev")

    with pytest.raises(ConflictError):
        tasks_service.edit_mention(
            conn, activity_id, actor="pm", message="x")

    assert _payload(conn, activity_id)["message"] == "请会签"


@pytest.mark.parametrize("mutation", ["edit", "withdraw"])
def test_only_the_author_role_can_mutate_a_message(conn, mutation):
    activity_id = _multi(conn)

    def run(actor: str) -> None:
        if mutation == "edit":
            tasks_service.edit_mention(
                conn, activity_id, actor=actor, message="x")
        else:
            tasks_service.withdraw_mention(conn, activity_id, actor=actor)

    with pytest.raises(PermissionError):
        run("qa")           # another role, even a recipient
    with pytest.raises(PermissionError):
        run("human")        # humans cannot mutate an agent-authored message
    assert "withdrawn_at" not in _payload(conn, activity_id)
    assert _payload(conn, activity_id)["message"] == "请会签"


def test_legacy_single_target_role_message_keeps_its_old_restriction(conn):
    tasks_service.mention(conn, "T-1", "pm", "qa", "直接写时间线")
    activity_id = int(conn.execute(
        "SELECT id FROM activities WHERE kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()["id"])

    with pytest.raises(ConflictError):
        tasks_service.edit_mention(conn, activity_id, actor="pm", message="x")
    with pytest.raises(ConflictError):
        tasks_service.withdraw_mention(conn, activity_id, actor="pm")
    assert "withdrawn_at" not in _payload(conn, activity_id)
