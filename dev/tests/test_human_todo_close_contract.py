"""S6 close contract: business actions close their HumanTodo in the same txn.

The catalogue helper ``human_todo_sources.close`` is the one close seam: it
validates the source/shape, resolves the keyed todo idempotently and then runs
the descriptor's optional side effect. These tests drive real business actions
and assert the inbox card is resolved without waiting for the next sync tick.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from anvil.db import connect
from anvil.services import (
    actions,
    human_todo_sources,
    human_todos as ht,
    memory,
    proposals,
    runtime_proposals,
    sandbox,
    slice_decisions,
)
from anvil.services.human_todos import HumanTodoState
from anvil.util import now_iso
from tests.lesson_fixtures import LESSON_FIELDS


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


def _shape(source_id: str, action: str, object_type: str | None = None):
    definition = human_todo_sources.get(source_id)
    assert definition is not None
    for shape in definition.shapes:
        if shape.action == action and (
                object_type is None or shape.object_type == object_type):
            return shape
    raise AssertionError(f"{source_id} declares no {action}/{object_type} shape")


def _open_todo(conn, source_id: str, object_id: str, action: str, *,
               object_type: str | None = None, task_id: str | None = None):
    shape = _shape(source_id, action, object_type)
    todo = ht.upsert(
        conn, object_type=shape.object_type, object_id=object_id,
        action=shape.action, kind=shape.kind, source=source_id,
        task_id=task_id)
    conn.commit()
    return todo


def _state(conn, source_id: str, object_id: str, action: str,
           object_type: str | None = None) -> HumanTodoState:
    shape = _shape(source_id, action, object_type)
    todo = ht.get(conn, (shape.object_type, object_id, action))
    assert todo is not None
    return todo.state


# ---------------------------------------------------------------------------
# close() contract
# ---------------------------------------------------------------------------

def test_close_resolves_the_keyed_todo(conn):
    _open_todo(conn, "lesson", "L1", "approve")

    changed = human_todo_sources.close(
        conn, "lesson", object_id="L1", action="approve",
        by="human", note="lesson_approved")

    assert changed is True
    assert _state(conn, "lesson", "L1", "approve") is HumanTodoState.RESOLVED
    todo = ht.get(conn, ("lesson", "L1", "approve"))
    assert todo.resolved_by == "human"


def test_close_is_idempotent_for_already_resolved_todo(conn):
    _open_todo(conn, "lesson", "L1", "approve")
    assert human_todo_sources.close(
        conn, "lesson", object_id="L1", action="approve", by="human") is True

    again = human_todo_sources.close(
        conn, "lesson", object_id="L1", action="approve", by="other")

    assert again is False
    assert _state(conn, "lesson", "L1", "approve") is HumanTodoState.RESOLVED
    assert ht.get(conn, ("lesson", "L1", "approve")).resolved_by == "human"


def test_close_is_noop_when_todo_absent(conn):
    changed = human_todo_sources.close(
        conn, "lesson", object_id="missing", action="approve", by="human")

    assert changed is False
    assert ht.get(conn, ("lesson", "missing", "approve")) is None


def test_close_rejects_unknown_source(conn):
    with pytest.raises(ValueError, match="unknown human todo source"):
        human_todo_sources.close(
            conn, "not_a_source", object_id="x", action="approve", by="human")


def test_close_rejects_action_not_declared_by_source(conn):
    with pytest.raises(ValueError, match="does not declare action"):
        human_todo_sources.close(
            conn, "lesson", object_id="L1", action="reject", by="human")


def test_close_runs_descriptor_callback_after_resolution(conn):
    seen = []

    def callback(conn_, todo, *, by, note):
        seen.append((todo.state, by, note))

    definition = dataclasses.replace(
        human_todo_sources.get("lesson"), close=callback)
    _open_todo(conn, "lesson", "L1", "approve")

    changed = human_todo_sources.close(
        conn, definition, object_id="L1", action="approve",
        by="alice", note="ok")

    assert changed is True
    assert seen == [(HumanTodoState.RESOLVED, "alice", "ok")]


# ---------------------------------------------------------------------------
# Business actions close through the helper (no next-sync tick required)
# ---------------------------------------------------------------------------

def test_lesson_approval_closes_todo(conn, monkeypatch):
    monkeypatch.setattr(memory, "_rebuild_lesson_file_safe", lambda *a, **k: None)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr',?,'[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)",
        (json.dumps(LESSON_FIELDS), now_iso()))
    _open_todo(conn, "lesson", "L1", "approve")

    memory.approve_lesson(conn, "L1")

    assert _state(conn, "lesson", "L1", "approve") is HumanTodoState.RESOLVED


def test_lesson_rejection_closes_todo(conn, monkeypatch):
    monkeypatch.setattr(memory, "_rebuild_lesson_file_safe", lambda *a, **k: None)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr',?,'[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)",
        (json.dumps(LESSON_FIELDS), now_iso()))
    _open_todo(conn, "lesson", "L1", "approve")

    memory.reject_lesson(conn, "L1")

    assert _state(conn, "lesson", "L1", "approve") is HumanTodoState.RESOLVED


def test_proposal_approval_closes_todo(conn):
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','claim','{}','r','pending',?)", (now_iso(),))
    _open_todo(conn, "proposal", "P1", "approve")

    memory.approve_proposal(conn, "P1")

    assert _state(conn, "proposal", "P1", "approve") is HumanTodoState.RESOLVED


def test_action_rejection_closes_todo(conn):
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T1','task.cancel','{}','r','pending',?)",
        (now_iso(),))
    _open_todo(conn, "action", "C1", "approve")

    actions.decide(conn, "C1", False, by="human")

    assert _state(conn, "action", "C1", "approve") is HumanTodoState.RESOLVED


def test_poc_approval_closes_todo(conn):
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T1','dev','{}','h','waiting_approval',?,?)",
        (now_iso(), now_iso()))
    _open_todo(conn, "poc_job", "J1", "approve")

    sandbox.approve_job(conn, "J1", actor_role="human")

    assert _state(conn, "poc_job", "J1", "approve") is HumanTodoState.RESOLVED


def test_rsi_rejection_closes_todo(conn):
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at, kind, tier) "
        "VALUES ('RS1','dev','x','{}','r','draft',?,'strategy',"
        "'human_approval')", (now_iso(),))
    _open_todo(conn, "rsi_candidate", "RS1", "approve")

    proposals.transition_candidate(
        conn, "RS1", "rejected", decided_by="human")

    assert _state(conn, "rsi_candidate", "RS1", "approve") is \
        HumanTodoState.RESOLVED


def test_runtime_proposal_transition_closes_todo(conn, monkeypatch):
    monkeypatch.setattr(runtime_proposals, "_write_md", lambda *a, **k: None)
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (now_iso(), now_iso()))
    _open_todo(conn, "runtime_proposal", "RTP1", "transition")

    runtime_proposals.transition(conn, "RTP1", "rejected", actor="human")

    assert _state(conn, "runtime_proposal", "RTP1", "transition") is \
        HumanTodoState.RESOLVED


def test_slice_decision_answer_closes_todo_in_same_transaction(conn):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D1','T1','W1',1,'S1','[]','pending',?)", (now_iso(),))
    _open_todo(conn, "slice_decision", "D1", "answer",
               object_type="decision_request", task_id="T1")
    assert _state(conn, "slice_decision", "D1", "answer",
                  "decision_request") is HumanTodoState.OPEN

    slice_decisions.answer(conn, "D1", answered_by="human",
                           answer_data={"text": "A"})

    # No sync tick: the answer itself must have closed the inbox card.
    assert _state(conn, "slice_decision", "D1", "answer",
                  "decision_request") is HumanTodoState.RESOLVED
    assert conn.in_transaction is False
    assert slice_decisions.get(conn, "D1")["state"] == "answered"


# ---------------------------------------------------------------------------
# Acceptance guard: business services no longer call resolve_key directly
# ---------------------------------------------------------------------------

def test_business_services_close_only_through_the_catalogue():
    """S6/H3: business actions close via ``human_todo_sources.close``.

    Blocker and rework lifecycle helpers used to resolve by row id directly;
    both now go through the catalogue seam too, so a source's close side effect
    can never be skipped.
    """
    services = Path(ht.__file__).parent
    offenders = []
    for module in ("memory", "actions", "sandbox", "proposals", "rsi",
                   "runtime_proposals"):
        text = (services / f"{module}.py").read_text(encoding="utf-8")
        if "resolve_key" in text:
            offenders.append(module)
    for module in ("blocker_escalation", "rework_closure"):
        text = (services / f"{module}.py").read_text(encoding="utf-8")
        if ".resolve(" in text or "resolve_key" in text:
            offenders.append(module)
    assert offenders == []
