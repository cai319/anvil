"""Write-path contract for ``tasks.mention`` (v1.82/E3).

The service seam is the persisted mention activity: callers express intent with
``need_reply`` / ``notify`` / ``park`` / ``decision`` (plus producer ``context``
or ``event``), and exactly two flags are stored for every target.  Producer
context is classification input only and must never leak into the payload.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import inbox as inbox_service
from anvil.services import tasks as tasks_service
from anvil.services.mention_intent import MentionContext, parse_question_block

# Producer contexts that are deliberately notifications (not inbox todos) while
# still parking the sending run (v1.82/E4a).
NOTIFY_CONTEXTS = [
    MentionContext.DRAFT_READY,
    MentionContext.REVIEW_REQUESTED,
    MentionContext.FINAL_REVIEW,
    MentionContext.DISPATCH_COMPLETED,
    MentionContext.ROLE_CREATED,
]

# Keys a single mention may persist: target/message plus the flags written by
# ``build_payload``, optional persisted event, and the E3 payload-only context
# keys.  Producer ``context``/``intent`` must never appear.
PERSISTABLE_PAYLOAD_KEYS = {
    "target", "message", "event", "clarify", "decision_id", "reply_to",
    "reply_required", "park_run", "invalid_question",
}
NON_PERSISTED_INTENT_KEYS = {"context", "intent", "need_reply", "notify", "park"}


OLD = "2020-01-01T00:00:00+00:00"

VALID_BLOCK = (
    "请确认方向\n\n```anvil-questions\n"
    '{"questions":[{"text":"选哪个？","options":'
    '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"}]}'
    "\n```"
)


def _task(conn, tid: str = "T-W") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, "t", "in_progress", "[]", "[]", OLD, OLD))
    conn.commit()


def _last_payload(conn) -> dict:
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    return json.loads(row["payload_json"])


def _mention(conn, message: str, target: str = "human", **kwargs) -> dict:
    tasks_service.mention(conn, "T-W", "dev", target, message, **kwargs)
    return _last_payload(conn)


def test_default_human_mention_is_a_notification(conn):
    payload = _mention(conn, "进度：已完成第一步")

    assert payload["reply_required"] is False
    assert payload["park_run"] is False


def test_need_reply_asks_and_parks(conn):
    payload = _mention(conn, "请确认规则", need_reply=True)

    assert payload["reply_required"] is True
    assert payload["park_run"] is True


def test_park_alone_keeps_a_notification_parked(conn):
    payload = _mention(conn, "草案已就绪，等审批", park=True)

    assert payload["reply_required"] is False
    assert payload["park_run"] is True


def test_clarify_is_context_and_does_not_force_a_reply(conn):
    payload = _mention(conn, "补充说明：优先支持 SSO", clarify=True)

    assert payload["clarify"] is True
    assert payload["reply_required"] is False
    assert payload["park_run"] is False


def test_decision_id_makes_it_a_decision(conn):
    payload = _mention(conn, "请拍板", decision_id="D-1")

    assert payload["decision_id"] == "D-1"
    assert payload["reply_required"] is True
    assert payload["park_run"] is True


def test_decision_flag_makes_it_a_decision(conn):
    payload = _mention(conn, "请拍板", decision=True)

    assert payload["reply_required"] is True
    assert payload["park_run"] is True


def test_non_human_target_persists_park_without_reply(conn):
    payload = _mention(conn, "请处理这个步骤", target="tester")

    assert payload["target"] == "tester"
    assert payload["reply_required"] is False
    assert payload["park_run"] is True


def test_question_block_is_used_as_supplied(conn):
    block = parse_question_block(VALID_BLOCK, strict=False)
    payload = _mention(conn, VALID_BLOCK, question_block=block)

    assert payload["reply_required"] is True
    assert payload["park_run"] is True


def test_invalid_question_block_asks_with_a_diagnostic(conn):
    payload = _mention(conn, '请确认\n```anvil-questions\n{"questions": []}\n```')

    assert payload["reply_required"] is True
    assert payload["park_run"] is True
    assert payload["invalid_question"]


def test_event_is_persisted_when_supplied_and_context_never_is(conn):
    payload = _mention(conn, "预算用尽", event="run_cap_exceeded")
    assert payload["event"] == "run_cap_exceeded"
    assert payload["reply_required"] is True

    payload = _mention(conn, "草案已就绪", context=MentionContext.DRAFT_READY)
    assert "context" not in payload
    assert "event" not in payload
    assert payload["reply_required"] is False
    assert payload["park_run"] is True


def test_deprecated_reply_required_alias_still_asks(conn):
    payload = _mention(conn, "请确认", reply_required=True)

    assert payload["reply_required"] is True
    assert payload["park_run"] is True


def test_deprecated_park_run_alias_and_explicit_false(conn):
    payload = _mention(conn, "FYI", reply_required=False, park_run=False)

    assert payload["reply_required"] is False
    assert payload["park_run"] is False


def test_plain_mention_does_not_persist_an_event_key(conn):
    payload = _mention(conn, "进度：已完成第一步")

    assert "event" not in payload
    assert "context" not in payload


@pytest.mark.parametrize("context", NOTIFY_CONTEXTS,
                         ids=lambda ctx: ctx.value)
def test_notify_context_is_notification_and_keeps_run_parked(conn, context):
    """E4a notices land in the notification bucket but park the sender's run."""
    tasks_service.mention(
        conn, "T-W", "dev", "human", f"系统通知：{context.value}", context=context)

    payload = _last_payload(conn)
    assert payload["reply_required"] is False
    assert payload["park_run"] is True
    # Only the persisted subset is written; producer context stays in memory.
    assert set(payload) <= PERSISTABLE_PAYLOAD_KEYS
    assert not (NON_PERSISTED_INTENT_KEYS & set(payload))

    box = inbox_service.collect(conn)
    assert box["count"] == 0
    assert box["notice_count"] == 1
    notice = next(i for i in box["items"] if i["kind"] == "notification")
    assert notice["meta"]["reply_required"] is False

    # The sender remains awaiting a human: both bounded and timeline lookups
    # still see the parked mention.
    assert tasks_service.waiting_for_human(conn, "T-W", "dev") is True
    timeline = tasks_service.timeline(conn, "T-W")
    assert tasks_service.last_mention_index(timeline, "dev") is not None


def _conn(tmp_path):
    return connect(str(tmp_path / "mention-write-path.db"))


@pytest.fixture
def conn(tmp_path):
    c = _conn(tmp_path)
    try:
        _task(c)
        yield c
    finally:
        c.close()
