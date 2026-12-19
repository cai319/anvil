"""Table-driven tests for the pure ``mention_intent`` module (v1.82 E1).

These tests lock the single policy table shared by the write path, read path,
inbox and scheduler:

* question-block parsing (lenient mirrors the frontend ``normalizeQuestion``,
  strict mirrors ``--decision`` validation);
* classification of an outgoing mention from sender intent + context;
* read-time resolution of persisted / legacy payloads;
* payload building and the parking SQL predicate.
"""
from __future__ import annotations

import json

import pytest

from anvil.services.mention_intent import (
    MentionContext,
    MentionIntent,
    MentionIntentResult,
    QuestionBlock,
    QuestionBlockStatus,
    build_payload,
    classify,
    parse_question_block,
    parked_sql,
    payload_with_intent,
    resolve,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _message(payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return f"intro text\n```anvil-questions\n{body}\n```\noutro text"


def _question(**overrides):
    item = {
        "id": "q1",
        "text": "Which option?",
        "options": [
            {"key": "a", "text": "Option A"},
            {"key": "b", "text": "Option B"},
        ],
        "recommend": "a",
        "why": "because",
    }
    item.update(overrides)
    return item


VALID_PAYLOAD = {"questions": [_question()]}


# ---------------------------------------------------------------------------
# parse_question_block
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("message, expected_status", [
    ("no block here", QuestionBlockStatus.NONE),
    ("", QuestionBlockStatus.NONE),
    ('```anvil-questions\n{"questions": []}', QuestionBlockStatus.NONE),
])
def test_parse_none_when_no_block(message, expected_status):
    for strict in (False, True):
        block = parse_question_block(message, strict=strict)
        assert block.status is expected_status
        assert block.questions == []
        assert block.questions_present is False
        assert block.diagnostic is None


def test_strict_valid_block_is_renderable():
    block = parse_question_block(_message(VALID_PAYLOAD), strict=True)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert block.diagnostic is None
    assert len(block.questions) == 1
    q = block.questions[0]
    assert q["text"] == "Which option?"
    assert q["id"] == "q1"
    assert q["recommend"] == "a"
    assert q["why"] == "because"
    assert [o["key"] for o in q["options"]] == ["a", "b"]


def test_lenient_valid_block_is_renderable():
    block = parse_question_block(_message(VALID_PAYLOAD), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert block.questions[0]["text"] == "Which option?"


@pytest.mark.parametrize("payload", [
    "{not json",
    "[]",
    {"questions": "nope"},
    {"questions": []},
])
def test_parse_invalid_shape_is_invalid(payload):
    message = _message(payload)
    for strict in (False, True):
        block = parse_question_block(message, strict=strict)
        assert block.status is QuestionBlockStatus.INVALID
        assert block.questions == []
        assert block.diagnostic


def test_strict_empty_questions_is_invalid_but_not_present():
    block = parse_question_block(_message({"questions": []}), strict=True)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions_present is False


def test_strict_too_many_questions_is_invalid():
    payload = {"questions": [_question(id=f"q{i}") for i in range(4)]}
    block = parse_question_block(_message(payload), strict=True)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions_present is True


def test_strict_missing_recommend_is_invalid():
    q = _question()
    del q["recommend"]
    block = parse_question_block(_message({"questions": [q]}), strict=True)
    assert block.status is QuestionBlockStatus.INVALID
    assert "recommend" in (block.diagnostic or "")


def test_strict_recommend_not_a_key_is_invalid():
    block = parse_question_block(
        _message({"questions": [_question(recommend="zzz")]}), strict=True)
    assert block.status is QuestionBlockStatus.INVALID


def test_lenient_recommend_is_optional():
    q = _question()
    del q["recommend"]
    block = parse_question_block(_message({"questions": [q]}), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions[0]["recommend"] is None


def test_lenient_drops_malformed_questions_but_keeps_good_ones():
    payload = {"questions": [
        {"text": "", "options": []},
        "not an object",
        _question(id="good"),
    ]}
    block = parse_question_block(_message(payload), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert [q["id"] for q in block.questions] == ["good"]


def test_lenient_all_questions_malformed_is_invalid_but_present():
    payload = {"questions": [{"text": ""}, {"text": "x", "options": []}]}
    block = parse_question_block(_message(payload), strict=False)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions_present is True


def test_lenient_drops_question_with_too_few_options():
    few = _question(id="few", options=[{"key": "a", "text": "A"}])
    block = parse_question_block(
        _message({"questions": [few]}), strict=False)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions_present is True


def test_lenient_question_with_more_than_four_options_keeps_first_four():
    many = _question(id="many", options=[
        {"key": k, "text": k} for k in ("a", "b", "c", "d", "e")])
    block = parse_question_block(
        _message({"questions": [many]}), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert [o["key"] for o in block.questions[0]["options"]] == [
        "a", "b", "c", "d"]


def test_lenient_dedupes_option_keys():
    q = _question(options=[
        {"key": "a", "text": "First"},
        {"key": "a", "text": "Duplicate"},
        {"key": "b", "text": "B"},
    ])
    block = parse_question_block(_message({"questions": [q]}), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert [o["key"] for o in block.questions[0]["options"]] == ["a", "b"]


def test_lenient_more_than_three_valid_questions_keeps_first_three():
    payload = {"questions": [
        _question(id=f"q{i}", text=f"Question {i}") for i in range(4)]}
    block = parse_question_block(_message(payload), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert [q["id"] for q in block.questions] == ["q0", "q1", "q2"]


def test_lenient_limits_match_frontend_slice_behavior():
    """Lenient parsing keeps what the frontend renders: 3 questions, 4 options.

    The frontend normalizes every question, drops malformed ones, then applies
    ``questions.slice(0, 3)`` and ``options.slice(0, 4)``.  The server must not
    call such a block invalid while the UI still renders cards.
    """
    payload = {"questions": [
        _question(id=f"q{i}", text=f"Question {i}", options=[
            {"key": k, "text": k} for k in ("a", "b", "c", "d", "e")])
        for i in range(4)]}
    block = parse_question_block(_message(payload), strict=False)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions_present is True
    assert len(block.questions) == 3
    assert all(len(q["options"]) == 4 for q in block.questions)


# ---------------------------------------------------------------------------
# clarification lifecycle schema (#461)
# ---------------------------------------------------------------------------

def _lifecycle_question(**overrides):
    item = _question(dimension="constraints", blocking=False)
    item.update(overrides)
    return item


def test_lifecycle_block_keeps_dimension_and_blocking():
    payload = {"questions": [_lifecycle_question(
        id="q1", dimension="risks", blocking=True)]}
    block = parse_question_block(
        _message(payload), strict=False, lifecycle=True)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.diagnostic is None
    q = block.questions[0]
    assert q["dimension"] == "risks"
    assert q["blocking"] is True
    assert q["id"] == "q1"
    assert q["recommend"] == "a"


@pytest.mark.parametrize("overrides", [
    {"dimension": None},
    {"dimension": ""},
    {"dimension": "other"},
    {"dimension": "mystery"},
    {"blocking": None},
    {"blocking": "true"},
    {"blocking": 1},
])
def test_lifecycle_block_rejects_missing_or_invalid_metadata(overrides):
    q = _lifecycle_question(**overrides)
    if overrides.get("dimension") is None and "dimension" in overrides:
        del q["dimension"]
    if overrides.get("blocking") is None and "blocking" in overrides:
        del q["blocking"]
    block = parse_question_block(
        _message({"questions": [q]}), strict=False, lifecycle=True)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions == []
    assert block.questions_present is True
    assert "dimension" in (block.diagnostic or "") or \
        "blocking" in (block.diagnostic or "")


def test_lifecycle_block_rejects_whole_batch_if_one_question_is_invalid():
    first = _lifecycle_question(id="q1")
    second = _lifecycle_question(id="q2", dimension="other")
    block = parse_question_block(
        _message({"questions": [first, second]}), strict=False, lifecycle=True)
    assert block.status is QuestionBlockStatus.INVALID
    assert block.questions == []


def test_strict_decision_validation_stays_compatible_without_lifecycle_fields():
    # Shared decision-card blocks do not declare clarification lifecycle fields.
    block = parse_question_block(_message(VALID_PAYLOAD), strict=True)
    assert block.status is QuestionBlockStatus.RENDERABLE
    assert block.questions[0]["recommend"] == "a"


def test_classify_lifecycle_invalid_block_reports_diagnostic():
    q = _lifecycle_question()
    del q["dimension"]
    result = classify(
        target="human", message=_message({"questions": [q]}), lifecycle=True)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.question_block.status is QuestionBlockStatus.INVALID
    assert "dimension" in (result.invalid_question or "")


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------

def test_classify_non_human_target_is_notify_and_parked():
    result = classify(target="role:reviewer", message="heads up")
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True

    # Even explicit reply/decision flags do not turn a non-human target into
    # a human todo.
    result = classify(target="system", message="x", need_reply=True)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_classify_plain_human_mention_is_notification_not_parked():
    result = classify(target="human", message="progress update")
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False


def test_classify_need_reply_is_ask_and_parked():
    result = classify(target="human", message="please answer", need_reply=True)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True


def test_classify_notify_flag_stays_notification():
    result = classify(target="human", message="fyi", notify=True)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False


def test_classify_park_flag_parks_a_notification():
    result = classify(target="human", message="fyi", park=True)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_classify_notify_plus_park():
    result = classify(target="human", message="fyi", notify=True, park=True)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_classify_decision_is_decide_and_parked():
    result = classify(target="human", message="decide", decision=True,
                      decision_id="d1")
    assert result.intent is MentionIntent.DECIDE
    assert result.reply_required is True
    assert result.park_run is True


def test_classify_decision_id_alone_is_decide():
    result = classify(target="human", message="decide", decision_id="d1")
    assert result.intent is MentionIntent.DECIDE
    assert result.reply_required is True
    assert result.park_run is True


def test_classify_decision_with_renderable_block_is_decide():
    block = parse_question_block(_message(VALID_PAYLOAD), strict=True)
    result = classify(target="human", message="decide", decision=True,
                      decision_id="d1", question_block=block)
    assert result.intent is MentionIntent.DECIDE
    assert result.reply_required is True
    assert result.park_run is True
    assert result.invalid_question is None


def test_classify_renderable_block_is_ask():
    result = classify(target="human", message=_message(VALID_PAYLOAD))
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True
    assert result.question_block.status is QuestionBlockStatus.RENDERABLE
    assert result.invalid_question is None


def test_classify_invalid_block_is_ask_with_diagnostic():
    message = _message({"questions": []})
    result = classify(target="human", message=message)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True
    assert result.question_block.status is QuestionBlockStatus.INVALID
    assert result.invalid_question


def test_classify_invalid_block_overrides_notify():
    message = _message({"questions": []})
    result = classify(target="human", message=message, notify=True)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True
    assert result.invalid_question


@pytest.mark.parametrize("event", [
    "step_failed",
    "rework_exhausted",
    "run_cap_exceeded",
    "run.brief_changed",
    "clarification_stale",
    "role_suggestion_rejected",
])
def test_classify_actionable_event_is_ask(event):
    result = classify(target="human", message="update", event=event)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True


@pytest.mark.parametrize("sender", ["workflow", "system"])
def test_classify_pseudo_sender_is_always_notification(sender):
    result = classify(
        target="human", message=_message(VALID_PAYLOAD),
        event="run_cap_exceeded", need_reply=True, decision=True, sender=sender)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False


@pytest.mark.parametrize("sender", ["workflow", "system"])
@pytest.mark.parametrize("context", [
    MentionContext.DRAFT_READY,
    MentionContext.REVIEW_REQUESTED,
    MentionContext.FINAL_REVIEW,
    MentionContext.DISPATCH_COMPLETED,
    MentionContext.ROLE_CREATED,
])
def test_classify_pseudo_sender_keeps_notify_park_contexts(sender, context):
    result = classify(
        target="human", message=_message(VALID_PAYLOAD),
        context=context, sender=sender)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


@pytest.mark.parametrize("context", [
    MentionContext.DELEGATION_SUBMITTED,
    MentionContext.REWORK_UNASSIGNED,
    MentionContext.REPLAN_APPROVAL,
    MentionContext.CLARIFICATION_STALE,
])
def test_classify_ask_context_is_ask(context):
    result = classify(target="human", message="update", context=context)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True


@pytest.mark.parametrize("context", [
    MentionContext.DRAFT_READY,
    MentionContext.REVIEW_REQUESTED,
    MentionContext.FINAL_REVIEW,
    MentionContext.DISPATCH_COMPLETED,
    MentionContext.ROLE_CREATED,
])
def test_classify_notify_context_is_notification_and_parked(context):
    result = classify(target="human", message="notice", context=context)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_classify_actionable_event_beats_notify_context():
    result = classify(target="human", message="update",
                      context=MentionContext.DRAFT_READY,
                      event="run_cap_exceeded")
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True


def test_classify_need_reply_beats_notify_flag():
    result = classify(target="human", message="x", need_reply=True,
                      notify=True)
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True


def test_classify_clarify_word_does_not_force_reply():
    result = classify(target="human", message="clarify: still working")
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False


@pytest.mark.parametrize("kwargs", [
    {"need_reply": True},
    {"decision": True},
    {"event": "run_cap_exceeded"},
    {"context": MentionContext.REWORK_UNASSIGNED},
])
def test_classify_reply_always_implies_park(kwargs):
    result = classify(target="human", message="x", park=False, **kwargs)
    if result.reply_required:
        assert result.park_run is True


# ---------------------------------------------------------------------------
# resolve (read path / legacy compatibility)
# ---------------------------------------------------------------------------

def test_resolve_explicit_flags_win():
    result = resolve({"reply_required": True, "park_run": True})
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True

    result = resolve({"reply_required": False, "park_run": False})
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False

    result = resolve({"reply_required": False, "park_run": True})
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_resolve_explicit_reply_false_park_defaults_to_false():
    result = resolve({"reply_required": False})
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False


def test_resolve_explicit_park_false_is_honoured():
    result = resolve({"reply_required": True, "park_run": False})
    assert result.reply_required is True
    assert result.park_run is False


@pytest.mark.parametrize("payload", [
    None,
    {},
    {"message": "just an update"},
])
def test_resolve_legacy_plain_is_notification_but_parked(payload):
    result = resolve(payload, message="hello")
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


def test_resolve_legacy_decision_id_is_decide():
    result = resolve({"decision_id": "d1"})
    assert result.intent is MentionIntent.DECIDE
    assert result.reply_required is True
    assert result.park_run is True


def test_resolve_legacy_clarify_alone_is_notification():
    result = resolve({"clarify": True, "message": "question"})
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is True


@pytest.mark.parametrize("event", [
    "step_failed",
    "rework_exhausted",
    "run_cap_exceeded",
    "run.brief_changed",
    "clarification_stale",
    "role_suggestion_rejected",
])
def test_resolve_actionable_event_is_ask(event):
    result = resolve({"event": event})
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True


@pytest.mark.parametrize("sender", ["workflow", "system"])
def test_resolve_pseudo_sender_ignores_persisted_reply_required(sender):
    result = resolve(
        {"event": "run_cap_exceeded", "reply_required": True, "park_run": True},
        sender=sender)
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    # Parking is independent of reply semantics and matches parked_sql.
    assert result.park_run is True


def test_resolve_renderable_block_marker_is_ask():
    result = resolve({"message": _message(VALID_PAYLOAD)})
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.park_run is True
    assert result.question_block.status is QuestionBlockStatus.RENDERABLE


def test_resolve_invalid_block_marker_is_ask_with_diagnostic():
    result = resolve({"message": _message({"questions": []})})
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.question_block.status is QuestionBlockStatus.INVALID
    assert result.invalid_question


def test_resolve_persisted_invalid_question_marker_is_ask():
    result = resolve({"invalid_question": "bad block"})
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True
    assert result.invalid_question == "bad block"


def test_resolve_message_argument_overrides_payload_message():
    result = resolve({}, message=_message(VALID_PAYLOAD))
    assert result.intent is MentionIntent.ASK
    assert result.reply_required is True


def test_resolve_legacy_brief_confirm_needs_clarification_status():
    payload = {"message": "请查看简报卡并确认或跳过"}
    without = resolve(payload)
    assert without.intent is MentionIntent.NOTIFY
    assert without.reply_required is False
    assert without.park_run is True

    with_status = resolve(payload, clarification_status="in_progress")
    assert with_status.intent is MentionIntent.ASK
    assert with_status.reply_required is True
    assert with_status.park_run is True


def test_resolve_explicit_flag_beats_brief_confirm_heuristic():
    payload = {"reply_required": False, "message": "请查看简报卡并确认或跳过"}
    result = resolve(payload, clarification_status="in_progress")
    assert result.intent is MentionIntent.NOTIFY
    assert result.reply_required is False
    assert result.park_run is False


# ---------------------------------------------------------------------------
# build_payload / payload_with_intent
# ---------------------------------------------------------------------------

def test_build_payload_writes_only_flags_and_keeps_base():
    base = {"target": "human", "message": "please reply"}
    result = classify(target="human", message="please reply", need_reply=True)
    payload = build_payload(base, result)
    assert payload == {
        "target": "human",
        "message": "please reply",
        "reply_required": True,
        "park_run": True,
    }
    assert "intent" not in payload
    assert base == {"target": "human", "message": "please reply"}


def test_build_payload_adds_invalid_question_when_present():
    base = {"target": "human", "message": _message({"questions": []})}
    result = classify(target="human", message=base["message"])
    payload = build_payload(base, result)
    assert payload["reply_required"] is True
    assert payload["park_run"] is True
    assert payload["invalid_question"] == result.invalid_question


def test_build_payload_drops_stale_invalid_question():
    base = {"invalid_question": "stale"}
    result = classify(target="human", message="plain")
    payload = build_payload(base, result)
    assert "invalid_question" not in payload


def test_payload_with_intent_for_human_question_block():
    base = {"target": "human", "message": _message(VALID_PAYLOAD)}
    payload = payload_with_intent(
        base, target="human", message=base["message"])
    assert payload["reply_required"] is True
    assert payload["park_run"] is True
    assert "invalid_question" not in payload


def test_payload_with_intent_for_non_human_target():
    base = {"target": "role:qa", "message": "heads up"}
    payload = payload_with_intent(base, target="role:qa", message="heads up")
    assert payload["reply_required"] is False
    assert payload["park_run"] is True


def test_payload_with_intent_accepts_classify_kwargs():
    base = {"target": "human", "message": "draft ready"}
    payload = payload_with_intent(
        base, target="human", message="draft ready",
        context=MentionContext.DRAFT_READY)
    assert payload["reply_required"] is False
    assert payload["park_run"] is True


# ---------------------------------------------------------------------------
# parked_sql parity with resolve().park_run
# ---------------------------------------------------------------------------

PARKING_CASES = [
    None,
    {},
    {"message": "plain legacy"},
    {"clarify": True},
    {"decision_id": "d1"},
    {"event": "run_cap_exceeded"},
    {"event": "run.brief_changed"},
    {"reply_required": True},
    {"reply_required": False},
    {"park_run": True},
    {"park_run": False},
    {"reply_required": False, "park_run": True},
    {"reply_required": True, "park_run": False},
    {"reply_required": True, "park_run": True},
    {"message": _message(VALID_PAYLOAD)},
    {"message": _message({"questions": []})},
]


@pytest.mark.parametrize("payload", PARKING_CASES)
def test_parked_sql_matches_resolve(payload):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE mentions (id INTEGER, payload_json TEXT)")
    conn.execute("INSERT INTO mentions (id, payload_json) VALUES (1, ?)",
                 (None if payload is None else json.dumps(payload),))
    row = conn.execute(f"SELECT {parked_sql()} FROM mentions").fetchone()
    expected = resolve(payload).park_run
    assert bool(row[0]) is expected
    conn.close()


def test_parked_sql_accepts_a_column_expression():
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE mentions (payload_json TEXT)")
    conn.execute("INSERT INTO mentions VALUES (?)", (json.dumps(
        {"park_run": False, "reply_required": False}),))
    sql = f"SELECT {parked_sql('m.payload_json')} FROM mentions m"
    assert bool(conn.execute(sql).fetchone()[0]) is False
    conn.close()
