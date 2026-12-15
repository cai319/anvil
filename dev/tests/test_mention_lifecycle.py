"""Mention lifecycle state table + parity with the pre-v1.82 predicates (L1).

The deep module :mod:`anvil.services.mention_lifecycle` owns one question: for a
given ``@human`` mention activity, is it still live, answered, superseded or
suppressed?  It exposes two deliberately different facts:

* ``responded`` -- narrow, inbox parity (direct human reply/decision/board);
* ``human_activity`` -- broad, scheduler parity (any later human action).

L1 does not switch any consumer.  These tests pin the state table and compare
the new module against the old predicates copied here as oracles:
``inbox._mention_handled``, ``timeline.has_human_event_after`` and
``timeline.has_mention_after``; the inline event clears in ``inbox._mentions``
are reproduced in ``_old_inline_reason``.

Seams under test
----------------
* ``resolve_mention_lifecycle`` -- the only public behavior of the module.
* The old predicates -- imported as read-only parity oracles (never modified).

Not covered here (consumer-owned, L2): inbox ``in_review`` routing and
acknowledgements, and the scheduler's decision-id path (ADR-0008).
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from anvil.db import connect
from anvil.services.tasks.timeline import has_mention_after
from anvil.services.tasks.timeline_sql import (
    _activity_after_sql,
    _mention_scope_sql,
)
from anvil.services.mention_lifecycle import (
    ARCHIVED,
    BOARD_DECISION,
    BRIEF_CONFIRMED,
    HUMAN_COMMENT,
    HUMAN_DECISION,
    HUMAN_REPLY,
    MENTION_BACK,
    REWORK_STEP_NOT_FAILED,
    ROLE_BOUND,
    STEP_RECOVERED,
    TERMINAL,
    WITHDRAWN,
    MentionLifecycle,
    MentionState,
    resolve_mention_lifecycle,
)

OLD = "2020-01-01T00:00:00+00:00"
NEW = "2020-01-02T00:00:00+00:00"
LATER = "2020-01-03T00:00:00+00:00"

LIVE = MentionState.LIVE
ANSWERED = MentionState.ANSWERED
SUPERSEDED = MentionState.SUPERSEDED
SUPPRESSED = MentionState.SUPPRESSED


# ---------------------------------------------------------------------------
# Fixtures and seed helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "mention-lifecycle.db"))
    try:
        yield c
    finally:
        c.close()


def _task(conn, tid="T1", *, status="in_progress", archived_at=None,
          confirmed_at=None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, "
        "clarification_confirmed_at, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,'[]','[]',?,?)",
        (tid, "t", status, archived_at, confirmed_at, OLD, OLD))
    conn.commit()


def _mention(conn, *, tid="T1", role="dev", target="human",
             message="请确认", ts=OLD, event=None, extra_payload=None,
             slice_key=None, step_id=None, workflow_id=None,
             kind="mention") -> int:
    payload = {
        "target": target,
        "message": message,
        "reply_required": target == "human",
        "park_run": target == "human",
    }
    if event is not None:
        payload["event"] = event
    if extra_payload:
        payload.update(extra_payload)
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, slice_key, cycle_key, step_id, workflow_id) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, role, kind, json.dumps(payload), ts, slice_key, slice_key,
         step_id, workflow_id))
    conn.commit()
    return int(cur.lastrowid)


def _human(conn, *, tid="T1", kind="comment", ts=NEW, payload=None,
           slice_key=None, step_id=None, workflow_id=None) -> int:
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, slice_key, cycle_key, step_id, workflow_id) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, "human", kind,
         json.dumps(payload if payload is not None else {"body": "ok"}),
         ts, slice_key, slice_key, step_id, workflow_id))
    conn.commit()
    return int(cur.lastrowid)


def _audit(conn, *, tid="T1", role="human", ts=NEW, action="comment") -> None:
    conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES (?,?,?,?,?)", (role, tid, action, "{}", ts))
    conn.commit()


def _workflow(conn, *, wid="W1", tid="T1") -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,'{}','running',?,?)",
        (wid, tid, OLD, OLD))
    conn.commit()


def _step(conn, *, wid="W1", step_id="S1", role="dev", status="running",
          gate=0, kind="task", submitted_at=None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, step_id, "step", role, status, gate, kind, submitted_at, OLD))
    conn.commit()


def _assignee(conn, *, tid="T1", role="dev", joined_at=NEW) -> None:
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES (?,?,?)", (tid, role, joined_at))
    conn.commit()


def _board(conn, *, did="B1", tid="T1", status="approved",
           decided_at=NEW) -> None:
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_by, "
        "source_task, created_at, decided_at) VALUES (?,?,'{}',?,'human',?,?,?)",
        (did, "goal", status, tid, OLD, decided_at))
    conn.commit()


# ---------------------------------------------------------------------------
# State table
# ---------------------------------------------------------------------------

def seed_live(conn):
    _task(conn)
    return _mention(conn)


def seed_terminal_done(conn):
    _task(conn, status="done")
    return _mention(conn)


def seed_terminal_closed(conn):
    _task(conn, status="closed")
    return _mention(conn)


def seed_archived(conn):
    _task(conn, archived_at=NEW)
    return _mention(conn)


def seed_brief_confirmed(conn):
    _task(conn, confirmed_at=NEW)
    return _mention(conn)


def seed_role_bound(conn):
    _task(conn)
    aid = _mention(conn, event="role_suggestion_rejected")
    _assignee(conn, joined_at=NEW)
    return aid


def seed_role_not_bound(conn):
    _task(conn)
    return _mention(conn, event="role_suggestion_rejected")


def seed_rework_step_not_failed(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="running")
    return _mention(conn, event="rework_exhausted",
                    extra_payload={"workflow_id": "W1", "step_id": "S1"})


def seed_rework_step_failed(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="failed")
    return _mention(conn, event="rework_exhausted",
                    extra_payload={"workflow_id": "W1", "step_id": "S1"})


def seed_step_recovered_structured(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="running")
    return _mention(conn, event="step_failed",
                    extra_payload={"workflow_id": "W1", "step_id": "S1"})


def seed_step_recovered_missing_step(conn):
    _task(conn)
    _workflow(conn)
    return _mention(conn, event="step_failed",
                    extra_payload={"workflow_id": "W1", "step_id": "MISSING"})


def seed_step_still_failed(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="failed")
    return _mention(conn, event="step_failed",
                    extra_payload={"workflow_id": "W1", "step_id": "S1"})


def seed_legacy_step_recovered(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="running")
    return _mention(conn, message="步骤 S1 执行失败，请处理")


def seed_legacy_step_still_failed(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="failed")
    return _mention(conn, message="步骤 S1 执行失败，请处理")


def seed_withdrawn(conn):
    _task(conn)
    return _mention(conn, extra_payload={
        "withdrawn_at": NEW, "withdrawn_by": "dev"})


def seed_withdrawn_after_human_comment(conn):
    _task(conn)
    aid = _mention(conn, extra_payload={
        "withdrawn_at": NEW, "withdrawn_by": "dev"})
    _human(conn, kind="comment", ts=NEW)
    return aid


def seed_human_comment(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW)
    return aid


def seed_human_reply_target(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="mention", ts=NEW, payload={"target": "dev"})
    return aid


def seed_human_reply_reply_to(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="mention", ts=NEW, payload={"reply_to": str(aid)})
    return aid


def seed_human_decision(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="decision", ts=NEW, workflow_id="W1", step_id="S1")
    return aid


def seed_human_decision_wrong_role(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, role="qa", status="submitted", kind="decision",
          submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="decision", ts=NEW, workflow_id="W1", step_id="S1")
    return aid


def seed_human_decision_normal_step(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", gate=0, kind="task", submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="review", ts=NEW, workflow_id="W1", step_id="S1")
    return aid


def seed_human_decision_submitted_later(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=LATER)
    aid = _mention(conn)
    _human(conn, kind="decision", ts=NEW, workflow_id="W1", step_id="S1")
    return aid


def seed_board_approved(conn):
    _task(conn)
    aid = _mention(conn)
    _board(conn, status="approved", decided_at=NEW)
    return aid


def seed_board_rejected(conn):
    _task(conn)
    aid = _mention(conn)
    _board(conn, status="rejected", decided_at=NEW)
    return aid


def seed_board_before(conn):
    _task(conn)
    aid = _mention(conn)
    _board(conn, status="approved", decided_at="2019-01-01T00:00:00+00:00")
    return aid


def seed_mention_back(conn):
    """Role chatter to the sender must NOT dismiss a blocking human request."""
    _task(conn)
    aid = _mention(conn, role="dev")  # reply_required=True (blocking)
    _mention(conn, role="qa", target="dev", ts=NEW)
    return aid


def seed_mention_back_nonblocking(conn):
    """Legacy scheduler heuristic still applies to a non-blocking mention."""
    _task(conn)
    aid = _mention(conn, role="dev", target="human",
                   extra_payload={"reply_required": False, "park_run": False})
    _mention(conn, role="qa", target="dev", ts=NEW,
             extra_payload={"reply_required": False, "park_run": False})
    return aid


def seed_sender_reasks_human(conn):
    """The sender's newer @human request owns the matter."""
    _task(conn)
    aid = _mention(conn, role="dev")
    _mention(conn, role="dev", target="human", message="再问一次", ts=NEW)
    return aid


def seed_mention_back_wrong_target(conn):
    _task(conn)
    aid = _mention(conn, role="dev")
    _mention(conn, role="qa", target="qa", ts=NEW)
    return aid


def seed_answered_over_superseded(conn):
    _task(conn)
    aid = _mention(conn, role="dev")
    _human(conn, kind="comment", ts=NEW)
    _mention(conn, role="qa", target="dev", ts=LATER)
    return aid


def seed_archived_over_answered(conn):
    _task(conn, archived_at=NEW)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=LATER)
    return aid


def seed_reply_over_comment(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW)
    _human(conn, kind="mention", ts=LATER, payload={"target": "dev"})
    return aid


def seed_decision_over_comment(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW)
    _human(conn, kind="decision", ts=LATER, workflow_id="W1", step_id="S1")
    return aid


def seed_board_over_comment(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW)
    _board(conn, status="approved", decided_at=LATER)
    return aid


def seed_decision_over_board(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=OLD)
    aid = _mention(conn)
    _board(conn, status="approved", decided_at=NEW)
    _human(conn, kind="decision", ts=LATER, workflow_id="W1", step_id="S1")
    return aid


def seed_human_audit_only(conn):
    _task(conn)
    aid = _mention(conn)
    _audit(conn, ts=NEW)
    return aid


STATE_CASES = [
    # id, seed, state, reason, responded, human_activity
    ("live", seed_live, LIVE, None, False, False),
    ("terminal-done", seed_terminal_done, SUPPRESSED, TERMINAL, False, False),
    ("terminal-closed", seed_terminal_closed, SUPPRESSED, TERMINAL, False, False),
    ("archived", seed_archived, SUPPRESSED, ARCHIVED, False, False),
    ("withdrawn", seed_withdrawn, SUPPRESSED, WITHDRAWN, False, False),
    ("withdrawn-over-answered", seed_withdrawn_after_human_comment,
     SUPPRESSED, WITHDRAWN, True, True),
    ("brief-confirmed", seed_brief_confirmed, SUPPRESSED, BRIEF_CONFIRMED,
     False, False),
    ("role-bound", seed_role_bound, SUPPRESSED, ROLE_BOUND, False, False),
    ("role-not-bound", seed_role_not_bound, LIVE, None, False, False),
    ("rework-step-not-failed", seed_rework_step_not_failed, SUPPRESSED,
     REWORK_STEP_NOT_FAILED, False, False),
    ("rework-step-failed", seed_rework_step_failed, LIVE, None, False, False),
    ("step-recovered-structured", seed_step_recovered_structured, SUPPRESSED,
     STEP_RECOVERED, False, False),
    ("step-recovered-missing-step", seed_step_recovered_missing_step,
     SUPPRESSED, STEP_RECOVERED, False, False),
    ("step-still-failed", seed_step_still_failed, LIVE, None, False, False),
    ("legacy-step-recovered", seed_legacy_step_recovered, SUPPRESSED,
     STEP_RECOVERED, False, False),
    ("legacy-step-still-failed", seed_legacy_step_still_failed, LIVE, None,
     False, False),
    ("human-comment", seed_human_comment, ANSWERED, HUMAN_COMMENT, True, True),
    ("human-reply-target", seed_human_reply_target, ANSWERED, HUMAN_REPLY,
     True, True),
    ("human-reply-reply-to", seed_human_reply_reply_to, ANSWERED, HUMAN_REPLY,
     True, True),
    ("human-decision", seed_human_decision, ANSWERED, HUMAN_DECISION, True,
     True),
    ("human-decision-wrong-role", seed_human_decision_wrong_role, LIVE, None,
     False, True),
    ("human-decision-normal-step", seed_human_decision_normal_step, LIVE, None,
     False, True),
    ("human-decision-submitted-later", seed_human_decision_submitted_later,
     LIVE, None, False, True),
    ("board-approved", seed_board_approved, ANSWERED, BOARD_DECISION, True,
     False),
    ("board-rejected", seed_board_rejected, ANSWERED, BOARD_DECISION, True,
     False),
    ("board-before", seed_board_before, LIVE, None, False, False),
    ("mention-back", seed_mention_back, LIVE, None, False, False),
    ("mention-back-nonblocking", seed_mention_back_nonblocking, SUPERSEDED,
     MENTION_BACK, False, False),
    ("sender-reasks-human", seed_sender_reasks_human, SUPERSEDED, MENTION_BACK,
     False, False),
    ("mention-back-wrong-target", seed_mention_back_wrong_target, LIVE, None,
     False, False),
    ("answered-over-superseded", seed_answered_over_superseded, ANSWERED,
     HUMAN_COMMENT, True, True),
    ("archived-over-answered", seed_archived_over_answered, SUPPRESSED,
     ARCHIVED, True, True),
    ("reply-over-comment", seed_reply_over_comment, ANSWERED, HUMAN_REPLY,
     True, True),
    ("decision-over-comment", seed_decision_over_comment, ANSWERED,
     HUMAN_DECISION, True, True),
    ("board-over-comment", seed_board_over_comment, ANSWERED, BOARD_DECISION,
     True, True),
    ("decision-over-board", seed_decision_over_board, ANSWERED,
     HUMAN_DECISION, True, True),
    ("human-audit-only", seed_human_audit_only, LIVE, None, False, True),
]


@pytest.mark.parametrize("name,seed,state,reason,responded,human_activity",
                         STATE_CASES, ids=[c[0] for c in STATE_CASES])
def test_state_table(conn, name, seed, state, reason, responded,
                     human_activity):
    aid = seed(conn)

    result = resolve_mention_lifecycle(conn, aid)

    assert isinstance(result, MentionLifecycle)
    assert result.state is state
    assert result.reason == reason
    assert result.responded is responded
    assert result.human_activity is human_activity


def test_human_activity_never_changes_state(conn):
    """A broad-only human action leaves the mention live but flags activity."""
    _task(conn)
    aid = _mention(conn)
    _audit(conn, ts=NEW)

    result = resolve_mention_lifecycle(conn, aid)

    assert result.state is LIVE
    assert result.reason is None
    assert result.human_activity is True
    assert result.responded is False


# ---------------------------------------------------------------------------
# Non-human target and missing row
# ---------------------------------------------------------------------------

def test_non_human_target_is_live_without_evidence(conn):
    _task(conn)
    aid = _mention(conn, target="dev")
    _human(conn, kind="comment", ts=NEW)

    result = resolve_mention_lifecycle(conn, aid)

    assert result == MentionLifecycle(LIVE, None, False, False)


def test_missing_mention_raises_lookup_error(conn):
    with pytest.raises(LookupError):
        resolve_mention_lifecycle(conn, 10_000_000)


# ---------------------------------------------------------------------------
# Evidence scope
# ---------------------------------------------------------------------------

def test_in_scope_human_activity_marks_answered(conn):
    _task(conn)
    aid = _mention(conn, slice_key="C1", step_id="S1")
    _human(conn, kind="comment", ts=NEW, slice_key="C1", step_id="S1")

    result = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1")

    assert result.state is ANSWERED
    assert result.responded is True
    assert result.human_activity is True


def test_out_of_scope_human_activity_is_ignored(conn):
    _task(conn)
    aid = _mention(conn, slice_key="C1", step_id="S1")
    _human(conn, kind="comment", ts=NEW, slice_key="C2", step_id="S2")

    result = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1")

    assert result.state is LIVE
    assert result.responded is False
    assert result.human_activity is False


def test_slice_only_scope_ignores_other_cycle(conn):
    _task(conn)
    aid = _mention(conn, slice_key="C1")
    _human(conn, kind="comment", ts=NEW, slice_key="C2")

    result = resolve_mention_lifecycle(conn, aid, slice_key="C1")

    assert result.state is LIVE
    assert result.human_activity is False


def test_after_uses_timeline_ordering_not_row_id(conn):
    """A larger activity id with an earlier ``created_at`` is not "after"."""
    _task(conn)
    aid = _mention(conn, ts=NEW)
    evidence_id = _human(conn, kind="comment", ts=OLD)
    assert evidence_id > aid  # larger id, but earlier on the timeline

    result = resolve_mention_lifecycle(conn, aid)

    assert result.state is LIVE
    assert result.responded is False
    assert result.human_activity is False


def test_later_timestamp_with_smaller_id_is_after(conn):
    """A smaller activity id with a later ``created_at`` is "after"."""
    _task(conn)
    evidence_id = _human(conn, kind="comment", ts=LATER)
    aid = _mention(conn, ts=NEW)
    assert evidence_id < aid  # smaller id, but later on the timeline

    result = resolve_mention_lifecycle(conn, aid)

    assert result.state is ANSWERED
    assert result.responded is True
    assert result.human_activity is True


# ---------------------------------------------------------------------------
# Task-level scope (inbox parity): ``task_scoped=True`` drops activity scope.
# ---------------------------------------------------------------------------

def seed_cycle_scoped_human_comment(conn):
    """A human comment carrying a cycle_key, mention itself is cycle-level."""
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW, slice_key="C1")
    return aid


def seed_cycle_scoped_human_decision(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="decision", ts=NEW, workflow_id="W1", step_id="S1",
           slice_key="C1")
    return aid


def seed_cycle_scoped_mention_back(conn):
    _task(conn)
    aid = _mention(conn, role="dev")
    # The sender re-asks the human in a cycle; a blocking role-chatter mention
    # would deliberately no longer supersede.
    _mention(conn, role="dev", target="human", message="再问一次", ts=NEW,
             slice_key="C1")
    return aid


CYCLE_SCOPED_CASES = [
    ("human-comment", seed_cycle_scoped_human_comment, ANSWERED, HUMAN_COMMENT),
    ("human-decision", seed_cycle_scoped_human_decision, ANSWERED,
     HUMAN_DECISION),
    ("mention-back", seed_cycle_scoped_mention_back, SUPERSEDED, MENTION_BACK),
]


@pytest.mark.parametrize("name,seed,state,reason", CYCLE_SCOPED_CASES,
                         ids=[c[0] for c in CYCLE_SCOPED_CASES])
def test_cycle_scoped_evidence_ignored_without_task_scope(
        conn, name, seed, state, reason):
    """Cycle-level evidence (``cycle_key`` set) is invisible with both args None."""
    aid = seed(conn)

    result = resolve_mention_lifecycle(conn, aid)

    assert result.state is LIVE
    assert result.reason is None


@pytest.mark.parametrize("name,seed,state,reason", CYCLE_SCOPED_CASES,
                         ids=[c[0] for c in CYCLE_SCOPED_CASES])
def test_cycle_scoped_evidence_counts_with_task_scope(
        conn, name, seed, state, reason):
    """Inbox is task-level: a cycle_key on the evidence must not hide it."""
    aid = seed(conn)

    result = resolve_mention_lifecycle(conn, aid, task_scoped=True)

    assert result.state is state
    assert result.reason == reason


def test_task_scope_ignores_explicit_slice_and_step_filters(conn):
    """``task_scoped=True`` disables every activity scope clause."""
    _task(conn)
    aid = _mention(conn, slice_key="C1", step_id="S1")
    _human(conn, kind="comment", ts=NEW, slice_key="C2", step_id="S2")

    scoped = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1")
    task_level = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1", task_scoped=True)

    assert scoped.state is LIVE
    assert task_level.state is ANSWERED
    assert task_level.responded is True
    assert task_level.human_activity is True


def test_task_scope_mention_back_ignores_slice_filter(conn):
    _task(conn)
    aid = _mention(conn, role="dev", slice_key="C1", step_id="S1")
    _mention(conn, role="dev", target="human", message="再问一次", ts=NEW,
             slice_key="C2", step_id="S2")

    result = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1", task_scoped=True)

    assert result.state is SUPERSEDED
    assert result.reason == MENTION_BACK


def test_in_scope_mention_back_supersedes(conn):
    _task(conn)
    aid = _mention(conn, role="dev", slice_key="C1", step_id="S1")
    _mention(conn, role="dev", target="human", message="再问一次", ts=NEW,
             slice_key="C1", step_id="S1")

    result = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1")

    assert result.state is SUPERSEDED
    assert result.reason == MENTION_BACK


def test_out_of_scope_mention_back_is_ignored(conn):
    _task(conn)
    aid = _mention(conn, role="dev", slice_key="C1", step_id="S1")
    _mention(conn, role="dev", target="human", message="再问一次", ts=NEW,
             slice_key="C2", step_id="S2")

    result = resolve_mention_lifecycle(
        conn, aid, slice_key="C1", step_id="S1")

    assert result.state is LIVE


# ---------------------------------------------------------------------------
# Parity oracles: old predicates are copied/imported, never modified.
# ---------------------------------------------------------------------------

def _mention_row(conn, aid: int) -> dict:
    row = conn.execute(
        "SELECT id AS aid, task_id, role_slug, payload_json, created_at "
        "FROM activities WHERE id=?", (aid,)).fetchone()
    assert row is not None
    return {key: row[key] for key in
            ("aid", "task_id", "role_slug", "payload_json", "created_at")}


def _old_mention_handled(conn, r: dict) -> bool:
    """Verbatim copy of the pre-L2 ``inbox._mention_handled`` oracle.

    The production helper is gone now that the inbox delegates to the
    lifecycle; the copy keeps the narrow-response parity assertions honest.
    """
    handled = conn.execute(
        "SELECT 1 FROM activities WHERE task_id=? AND id>? "
        "AND role_slug='human' AND (kind='comment' "
        "OR json_extract(payload_json, '$.target')=? "
        "OR json_extract(payload_json, '$.reply_to')=?) LIMIT 1",
        (r["task_id"], r["aid"], r["role_slug"], r["aid"]),
    ).fetchone()
    if handled:
        return True
    decision_handled = conn.execute(
        """SELECT 1 FROM activities d
           JOIN workflow_steps ws ON ws.workflow_id=d.workflow_id
                AND ws.step_id=d.step_id
           WHERE d.task_id=? AND d.id>? AND d.role_slug='human'
             AND d.kind IN ('decision','review')
             AND ws.role_slug=?
             AND (ws.kind='decision' OR ws.gate=1)
             AND (ws.submitted_at IS NULL OR ws.submitted_at <= ?)
           LIMIT 1""",
        (r["task_id"], r["aid"], r["role_slug"] or "", r["created_at"]),
    ).fetchone()
    if decision_handled:
        return True
    approved = conn.execute(
        "SELECT 1 FROM board_drafts WHERE source_task=? "
        "AND status IN ('approved','rejected') "
        "AND decided_at IS NOT NULL AND decided_at > ? LIMIT 1",
        (r["task_id"], r["created_at"]),
    ).fetchone()
    return approved is not None


def _entry(conn, aid: int) -> dict:
    row = conn.execute(
        "SELECT id, created_at FROM activities WHERE id=?", (aid,)).fetchone()
    return {"ts": row["created_at"], "key": f"activity-{row['id']}"}


def seed_parity_none(conn):
    _task(conn)
    return _mention(conn)


def seed_parity_comment(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="comment", ts=NEW)
    return aid


def seed_parity_target(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="mention", ts=NEW, payload={"target": "dev"})
    return aid


def seed_parity_reply_to_int(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="mention", ts=NEW, payload={"reply_to": aid})
    return aid


def seed_parity_decision(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="submitted", kind="decision", submitted_at=OLD)
    aid = _mention(conn)
    _human(conn, kind="decision", ts=NEW, workflow_id="W1", step_id="S1")
    return aid


def seed_parity_board(conn):
    _task(conn)
    aid = _mention(conn)
    _board(conn, status="approved", decided_at=NEW)
    return aid


RESPONDED_PARITY_CASES = [
    seed_parity_none,
    seed_parity_comment,
    seed_parity_target,
    seed_parity_reply_to_int,
    seed_parity_decision,
    seed_parity_board,
]


@pytest.mark.parametrize("seed", RESPONDED_PARITY_CASES,
                         ids=[s.__name__ for s in RESPONDED_PARITY_CASES])
def test_responded_parity_with_inbox(conn, seed):
    aid = seed(conn)
    new = resolve_mention_lifecycle(conn, aid, task_scoped=True)
    old = _old_mention_handled(conn, _mention_row(conn, aid))

    assert new.responded is old


def seed_scheduler_activity_after(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="review", ts=NEW)
    return aid


def seed_scheduler_activity_before(conn):
    _task(conn)
    aid = _mention(conn)
    _human(conn, kind="review", ts="2019-01-01T00:00:00+00:00")
    return aid


def seed_scheduler_audit_after(conn):
    _task(conn)
    aid = _mention(conn)
    _audit(conn, ts=NEW)
    return aid


def seed_scheduler_audit_before(conn):
    _task(conn)
    aid = _mention(conn)
    _audit(conn, ts="2019-01-01T00:00:00+00:00")
    return aid


def seed_scheduler_none(conn):
    _task(conn)
    return _mention(conn)


HUMAN_ACTIVITY_PARITY_CASES = [
    seed_scheduler_activity_after,
    seed_scheduler_activity_before,
    seed_scheduler_audit_after,
    seed_scheduler_audit_before,
    seed_scheduler_none,
]


def _old_human_event_after(conn, task_id: str, entry: dict, *,
                           slice_key: str | None = None,
                           step_id: str | None = None) -> bool:
    """Verbatim copy of the pre-L2 ``timeline.has_human_event_after`` oracle."""
    ts = entry["ts"]
    key = entry["key"]
    clauses = ["task_id=?", "role_slug='human'", _activity_after_sql()]
    params: list = [task_id, ts, ts, key]
    scope, scope_params = _mention_scope_sql(slice_key, step_id)
    clauses.extend(scope)
    params.extend(scope_params)
    if conn.execute(
            "SELECT 1 FROM activities WHERE " + " AND ".join(clauses) +
            " LIMIT 1", tuple(params)).fetchone():
        return True
    if conn.execute(
            "SELECT 1 FROM audit WHERE task_id=? AND role_slug='human' "
            "AND created_at >= ? LIMIT 1", (task_id, ts)).fetchone():
        return True
    return False


@pytest.mark.parametrize("seed", HUMAN_ACTIVITY_PARITY_CASES,
                         ids=[s.__name__ for s in HUMAN_ACTIVITY_PARITY_CASES])
def test_human_activity_parity_with_scheduler(conn, seed):
    aid = seed(conn)
    new = resolve_mention_lifecycle(conn, aid)
    old = _old_human_event_after(conn, "T1", _entry(conn, aid))

    assert new.human_activity is old


def seed_scheduler_mention_back(conn):
    # Parity with the legacy busy-role predicate applies to non-blocking
    # mentions only; a blocking request keeps waiting for the human.
    _task(conn)
    aid = _mention(conn, role="dev", target="human",
                   extra_payload={"reply_required": False, "park_run": False})
    _mention(conn, role="qa", target="dev", ts=NEW,
             extra_payload={"reply_required": False, "park_run": False})
    return aid


def seed_scheduler_no_mention_back(conn):
    _task(conn)
    aid = _mention(conn, role="dev", target="human",
                   extra_payload={"reply_required": False, "park_run": False})
    _mention(conn, role="qa", target="qa", ts=NEW,
             extra_payload={"reply_required": False, "park_run": False})
    return aid


MENTION_BACK_PARITY_CASES = [
    seed_scheduler_mention_back,
    seed_scheduler_no_mention_back,
]


@pytest.mark.parametrize("seed", MENTION_BACK_PARITY_CASES,
                         ids=[s.__name__ for s in MENTION_BACK_PARITY_CASES])
def test_superseded_parity_with_scheduler(conn, seed):
    aid = seed(conn)
    new = resolve_mention_lifecycle(conn, aid)
    old = has_mention_after(conn, "T1", _entry(conn, aid), target="dev")

    assert (new.state is SUPERSEDED) is old


def _old_inline_reason(conn, aid: int) -> str | None:
    """Verbatim copy of the event clears inside ``inbox._mentions``.

    Excluded on purpose: the ``in_review`` routing and the workflow
    "全部步骤完成" clear stay in the inbox (L2 scope), not the lifecycle.
    """
    row = conn.execute(
        "SELECT a.id AS aid, a.task_id, a.role_slug, a.payload_json, "
        "a.created_at, t.status AS task_status, t.archived_at, "
        "t.clarification_status, t.clarification_confirmed_at "
        "FROM activities a JOIN tasks t ON t.id=a.task_id WHERE a.id=?",
        (aid,)).fetchone()
    p = json.loads(row["payload_json"])
    msg = str(p.get("message", ""))
    if row["task_status"] in ("done", "closed"):
        return "terminal"
    if row["archived_at"]:
        return "archived"
    confirmed_at = row["clarification_confirmed_at"]
    if confirmed_at and str(confirmed_at) > str(row["created_at"]):
        return "brief_confirmed"
    if p.get("event") == "role_suggestion_rejected":
        bound = conn.execute(
            "SELECT 1 FROM task_assignees WHERE task_id=? AND joined_at > ? "
            "LIMIT 1", (row["task_id"], row["created_at"])).fetchone()
        if bound:
            return "role_bound"
    if p.get("event") == "rework_exhausted":
        st = conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
            "step_id=?", (p.get("workflow_id"), p.get("step_id"))).fetchone()
        if st and st["status"] != "failed":
            return "rework_step_not_failed"
    if p.get("event") == "step_failed" or "执行失败" in msg:
        if p.get("event") == "step_failed":
            step = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
                "step_id=?",
                (p.get("workflow_id"), p.get("step_id"))).fetchone()
            resolved = step is None or step["status"] != "failed"
        else:
            failed = conn.execute(
                "SELECT 1 FROM workflow_steps s JOIN workflows w "
                "ON w.id=s.workflow_id WHERE w.task_id=? AND "
                "s.status='failed' LIMIT 1", (row["task_id"],)).fetchone()
            resolved = failed is None
        if resolved:
            return "step_recovered"
    return None


EVENT_CLEAR_CASES = [
    seed_terminal_done,
    seed_terminal_closed,
    seed_archived,
    seed_brief_confirmed,
    seed_role_bound,
    seed_role_not_bound,
    seed_rework_step_not_failed,
    seed_rework_step_failed,
    seed_step_recovered_structured,
    seed_step_recovered_missing_step,
    seed_step_still_failed,
    seed_legacy_step_recovered,
    seed_legacy_step_still_failed,
    seed_live,
]


@pytest.mark.parametrize("seed", EVENT_CLEAR_CASES,
                         ids=[s.__name__ for s in EVENT_CLEAR_CASES])
def test_event_clear_parity_with_inbox_oracle(conn, seed):
    aid = seed(conn)
    new = resolve_mention_lifecycle(conn, aid)
    old = _old_inline_reason(conn, aid)

    if old is None:
        assert new.state is not SUPPRESSED
    else:
        assert new.state is SUPPRESSED
        assert new.reason == old


# ---------------------------------------------------------------------------
# Module registration and constants
# ---------------------------------------------------------------------------

def test_lifecycle_module_is_registered():
    import anvil.services as services

    assert "mention_lifecycle" in services._MODULES
    assert "mention_lifecycle" in services.__all__
    assert services.mention_lifecycle.resolve_mention_lifecycle is (
        resolve_mention_lifecycle)


def test_lifecycle_shares_scope_sql_with_timeline_helpers():
    """Both modules read the same fragments from ``timeline_sql``."""
    import anvil.services.mention_lifecycle as lifecycle
    import anvil.services.tasks.timeline_sql as timeline_sql

    assert lifecycle._mention_scope_sql is timeline_sql._mention_scope_sql
    assert lifecycle._activity_after_sql is timeline_sql._activity_after_sql


@pytest.mark.parametrize("module", [
    "anvil.services.tasks",
    "anvil.services.tasks.timeline",
    "anvil.services.mention_lifecycle",
])
def test_modules_import_without_cycle(module):
    """Fresh-process imports catch a cycle regardless of entry order."""
    proc = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_reason_constants_have_stable_values():
    assert HUMAN_REPLY == "human_reply"
    assert HUMAN_DECISION == "human_decision"
    assert BOARD_DECISION == "board_decision"
    assert HUMAN_COMMENT == "human_comment"
    assert MENTION_BACK == "mention_back"
    assert TERMINAL == "terminal"
    assert ARCHIVED == "archived"
    assert WITHDRAWN == "withdrawn"
    assert BRIEF_CONFIRMED == "brief_confirmed"
    assert ROLE_BOUND == "role_bound"
    assert STEP_RECOVERED == "step_recovered"
    assert REWORK_STEP_NOT_FAILED == "rework_step_not_failed"


# ---------------------------------------------------------------------------
# Batch resolution (#447): page-level read model must match the single oracle.
# ---------------------------------------------------------------------------

def test_batch_lifecycle_matches_single_for_every_state(conn):
    """Batch resolution must return exactly the single-mention result."""
    from anvil.services.mention_lifecycle import resolve_mention_lifecycles

    per_state = []
    for name, seed, _state, _reason, _responded, _activity in STATE_CASES:
        # Each seed owns a fresh task/database view; use isolated connections
        # would be costly here, so run each case on a clean copy in its own db.
        per_state.append((name, seed))

    import tempfile
    from pathlib import Path
    from anvil.db import connect

    for name, seed in per_state:
        with tempfile.TemporaryDirectory() as tmp:
            c = connect(str(Path(tmp) / f"{name}.db"))
            try:
                aid = seed(c)
                single = resolve_mention_lifecycle(c, aid)
                batch = resolve_mention_lifecycles(c, [aid], task_scoped=True)
                assert batch == {aid: single}, name
            finally:
                c.close()


@pytest.mark.parametrize("name,seed,state,reason",
                         CYCLE_SCOPED_CASES, ids=[c[0] for c in CYCLE_SCOPED_CASES])
def test_batch_lifecycle_matches_single_with_scope(conn, name, seed, state, reason):
    from anvil.services.mention_lifecycle import resolve_mention_lifecycles

    aid = seed(conn)
    single = resolve_mention_lifecycle(conn, aid, task_scoped=False)
    batch = resolve_mention_lifecycles(conn, [aid], task_scoped=False)
    assert batch == {aid: single}


def test_batch_lifecycle_isolates_tasks_and_multiple_mentions(conn):
    from anvil.services.mention_lifecycle import resolve_mention_lifecycles

    _task(conn, "T1")
    _task(conn, "T2")
    a1 = _mention(conn, tid="T1", ts=OLD)
    a2 = _mention(conn, tid="T1", ts=NEW)
    b1 = _mention(conn, tid="T2", ts=OLD)
    _human(conn, tid="T1", kind="comment", ts=LATER)

    single = {
        aid: resolve_mention_lifecycle(conn, aid)
        for aid in (a1, a2, b1)
    }
    batch = resolve_mention_lifecycles(conn, [a1, a2, b1], task_scoped=True)
    assert batch == single
    assert batch[a1].state is ANSWERED
    assert batch[a1].responded is True
    # Mention a2 is at NEW; the human comment at LATER settles it too.
    assert batch[a2].state is ANSWERED
    assert batch[b1].state is LIVE
    assert batch[b1].responded is False
