"""H3: HumanTodo model, state machine and shadow derivation.

Tests drive the module through its public interface (``upsert`` / ``resolve`` /
``ack`` / ``supersede`` / ``expire`` / ``list_open`` / ``reconcile_shadow``).
They assert observable lifecycle behaviour, audit rows and the shadow report --
never SQL internals beyond the additive schema contract.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config, db
from anvil.db import connect
from anvil.services import human_todos as ht
from anvil.services.human_todos import HumanTodoKind, HumanTodoState

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
SOON = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


def _upsert(conn, **overrides) -> ht.HumanTodo:
    data = {
        "object_type": "task",
        "object_id": "T1",
        "action": "review",
        "kind": "l1_gate",
        "blocking": True,
        "title": "Review task",
        "context": {},
        "expected_action": "approve or reject",
        "evidence_refs": [],
        "provenance": "tests",
    }
    data.update(overrides)
    return ht.upsert(conn, **data)


def _audit_actions(conn) -> list[str]:
    return [row["action"] for row in conn.execute(
        "SELECT action FROM audit ORDER BY id")]


def _event_types(conn) -> list[str]:
    return [row["event_type"] for row in conn.execute(
        "SELECT event_type FROM events ORDER BY id")]


# ---------------------------------------------------------------------------
# Controlled vocabulary
# ---------------------------------------------------------------------------

def test_vocabulary_accepts_every_spec_combination(conn):
    for kind, object_type, action in sorted(ht.VOCABULARY):
        todo = _upsert(
            conn, kind=kind, object_type=object_type,
            object_id=f"{object_type}:{action}", action=action)
        assert todo.kind is HumanTodoKind(kind)


@pytest.mark.parametrize("kind,object_type,action", [
    ("l1_gate", "task", "approve"),             # action not in the table
    ("l2_request", "task", "review"),           # kind does not match the table
    ("l4_notice", "workflow_step", "review"),   # formal gate cannot be a notice
    ("l3_ops", "mention", "reply"),             # ops kind on a human ask
])
def test_vocabulary_rejects_unknown_or_mismatched_combination(
        conn, kind, object_type, action):
    with pytest.raises(ValueError, match="vocabulary"):
        _upsert(conn, kind=kind, object_type=object_type, action=action)


# ---------------------------------------------------------------------------
# Upsert idempotency / reopen semantics
# ---------------------------------------------------------------------------

def test_upsert_is_idempotent_by_key_and_updates_open_fields(conn):
    first = _upsert(conn, title="first")
    second = _upsert(conn, title="second", expected_action="do it")

    assert second.id == first.id
    assert second.title == "second"
    assert second.expected_action == "do it"
    assert second.state is HumanTodoState.OPEN
    assert conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == 1


def test_upsert_never_reopens_a_resolved_todo_without_the_flag(conn):
    todo = _upsert(conn, title="original")
    ht.resolve(conn, todo.id, by="human", note="done")

    same = _upsert(conn, title="should not overwrite")

    assert same.id == todo.id
    assert same.state is HumanTodoState.RESOLVED
    assert same.title == "original"
    assert same.resolved_by == "human"


def test_upsert_with_reopen_reuses_the_same_id_and_clears_resolution(conn):
    todo = _upsert(conn)
    ht.resolve(conn, todo.id, by="human")

    reopened = _upsert(conn, reopen=True, title="again")

    assert reopened.id == todo.id
    assert reopened.state is HumanTodoState.OPEN
    assert reopened.resolved_at is None
    assert reopened.resolved_by is None
    assert reopened.title == "again"


def test_upsert_cannot_reopen_expired_or_superseded(conn):
    expired = _upsert(conn, object_id="T-EXP")
    ht.expire(conn, expired.id, by="system")

    superseded = _upsert(conn, object_id="T-SUP")
    ht.supersede(conn, superseded.id, by_key=("task", "T-NEW", "review"))

    with pytest.raises(ValueError, match="terminal"):
        _upsert(conn, object_id="T-EXP", reopen=True)
    with pytest.raises(ValueError, match="terminal"):
        _upsert(conn, object_id="T-SUP", reopen=True)


# ---------------------------------------------------------------------------
# Explicit transitions
# ---------------------------------------------------------------------------

def test_resolve_accepts_id_and_key(conn):
    by_id = _upsert(conn, object_id="T-ID")
    by_key = _upsert(conn, object_id="T-KEY")

    resolved_by_id = ht.resolve(conn, by_id.id, by="human", note="ok")
    resolved_by_key = ht.resolve(
        conn, ("task", "T-KEY", "review"), by="human", note="ok")

    assert resolved_by_id.state is HumanTodoState.RESOLVED
    assert resolved_by_id.resolved_by == "human"
    assert resolved_by_key.id == by_key.id
    assert resolved_by_key.state is HumanTodoState.RESOLVED
    assert "human_todo.resolved" in _audit_actions(conn)


def test_ack_is_only_allowed_for_l4_notices(conn):
    gate = _upsert(conn, object_id="T-GATE")
    notice = _upsert(
        conn, object_type="mention", object_id="a1",
        action="acknowledge_notice", kind="l4_notice", blocking=False)

    with pytest.raises(ValueError, match="l4_notice"):
        ht.ack(conn, gate.id, by="human")

    acked = ht.ack(conn, notice.id, by="human")
    assert acked.state is HumanTodoState.RESOLVED
    assert acked.resolved_by == "human"


def test_supersede_records_successor_key(conn):
    old = _upsert(conn, object_id="T-OLD")

    replaced = ht.supersede(conn, old.id, by_key=("task", "T-NEW", "review"))

    assert replaced.state is HumanTodoState.SUPERSEDED
    assert replaced.superseded_by == "task::T-NEW::review"
    assert "human_todo.superseded" in _audit_actions(conn)


def test_expire_single_and_object_graph(conn):
    single = _upsert(conn, object_id="T-SINGLE")
    assert ht.expire(conn, single.id, by="system") == 1
    assert ht.get(conn, single.id).state is HumanTodoState.EXPIRED

    for action in ("confirm", "mark_false_positive", "request_changes"):
        _upsert(conn, object_type="finding", object_id="F1", action=action)

    assert ht.expire(conn, object_type="finding", object_id="F1", by="system") == 3
    assert ht.list_open(conn, kinds=["l1_gate"]) == []
    assert "human_todo.expired" in _audit_actions(conn)


def test_expired_todos_are_not_listed_open(conn):
    open_todo = _upsert(conn, object_id="T-OPEN")
    expired = _upsert(conn, object_id="T-EXP")
    ht.expire(conn, expired.id, by="system")

    open_ids = {todo.id for todo in ht.list_open(conn)}
    assert open_ids == {open_todo.id}


# ---------------------------------------------------------------------------
# List filters
# ---------------------------------------------------------------------------

def test_list_open_filters_by_kind_task_and_overdue(conn):
    overdue = _upsert(conn, object_id="T1", task_id="T1", due_at=OLD)
    future = _upsert(conn, object_id="T2", task_id="T2", due_at=SOON)
    notice = _upsert(
        conn, object_type="mention", object_id="a1",
        action="acknowledge_notice", kind="l4_notice", blocking=False,
        task_id="T3")

    overdue_ids = {todo.id for todo in ht.list_open(conn, overdue=True)}
    assert overdue_ids == {overdue.id}

    assert {t.id for t in ht.list_open(conn, task_id="T2")} == {future.id}
    assert {t.id for t in ht.list_open(conn, kinds=["l4_notice"])} == {notice.id}
    assert {t.id for t in ht.list_open(conn, kinds=["l1_gate"])} == {
        overdue.id, future.id}


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

def test_state_changes_write_audit_and_event_rows(conn):
    todo = _upsert(conn)
    _upsert(conn, title="changed")
    ht.resolve(conn, todo.id, by="human")
    successor = _upsert(conn, object_id="T-NEW")
    ht.supersede(conn, successor.id, by_key=("task", "T-NEXT", "review"))
    doomed = _upsert(conn, object_id="T-DOOM")
    ht.expire(conn, doomed.id, by="system")

    actions = _audit_actions(conn)
    assert "human_todo.created" in actions
    assert "human_todo.updated" in actions
    assert "human_todo.resolved" in actions
    assert "human_todo.superseded" in actions
    assert "human_todo.expired" in actions

    event_types = _event_types(conn)
    assert "audit.human_todo.created" in event_types
    assert "audit.human_todo.resolved" in event_types


# ---------------------------------------------------------------------------
# Additive migration
# ---------------------------------------------------------------------------

def test_migration_is_idempotent_and_does_not_bump_schema_version(tmp_path):
    path = tmp_path / "human-todos.db"
    connect(str(path)).close()
    connect(str(path)).close()  # reopening an existing db must be safe

    conn = connect(str(path))
    try:
        assert db.SCHEMA_VERSION == 5
        assert db.schema_version(conn) == 5
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='human_todos'"
        ).fetchone()
        assert table is not None
        indexes = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND tbl_name='human_todos'")}
        assert "idx_human_todos_state_kind_due" in indexes
        assert "idx_human_todos_object" in indexes
        assert "uq_human_todos_key" in indexes
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Seed helpers for shadow derivation
# ---------------------------------------------------------------------------

def _shadow_task(conn, tid, *, status="in_progress", clarification="none",
                 archived=None):
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, archived_at, "
        "scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,'[]','[]',?,?)",
        (tid, f"task {tid}", status, clarification, archived, OLD, OLD))


def _shadow_workflow(conn, wid, tid, *, status="running", definition=None):
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, OLD, OLD))


def _shadow_step(conn, wid, sid, *, status="submitted", gate=0, kind="task"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, sid, f"step {sid}", "dev", status, gate, kind,
         OLD if status == "submitted" else None, OLD))


def _shadow_packet(conn, pid, wid, tid, sid, *, kind="decision",
                   status="pending_human"):
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, revision, status, authority, question, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, tid, wid, 1, sid, kind, 1, status, "human", "approve?", OLD))


def _shadow_decision_request(conn, did, tid, wid, sid):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, tid, wid, 1, sid, "[]", "pending", OLD))


def _shadow_finding(conn, fid, tid, *, status="submitted"):
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, OLD, OLD))


def _shadow_board(conn, tid, *, status="completed"):
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES (?,?,?,?,?)",
        (tid, status, "summary", OLD, OLD))


def _shadow_draft(conn, did, *, source_task=None, status="pending"):
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "source_task, created_at) VALUES (?,?,?,?,?,?,?)",
        (did, None, f"goal {did}", "{}", status, source_task, OLD))


def _shadow_mention(conn, tid, role, message, *, reply_required):
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        (tid, role, "mention",
         json.dumps({"target": "human", "message": message,
                     "reply_required": reply_required}), OLD))


def _seed_all_shadow_sources(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)

    # S5 slice decision
    _shadow_task(conn, "T-SLICE")
    _shadow_workflow(conn, "W-SLICE", "T-SLICE")
    _shadow_decision_request(conn, "D-SLICE", "T-SLICE", "W-SLICE", "STEP-S")

    # S1 generic decision packet
    _shadow_task(conn, "T-DEC")
    _shadow_workflow(conn, "W-DEC", "T-DEC")
    _shadow_step(conn, "W-DEC", "STEP-D", status="running", kind="decision")
    _shadow_packet(conn, "P-DEC", "W-DEC", "T-DEC", "STEP-D")

    # S8 acceptance packet
    _shadow_task(conn, "T-ACC")
    _shadow_workflow(conn, "W-ACC", "T-ACC", definition={
        "steps": [{"id": "STEP-A", "accepts_task": True}]})
    _shadow_step(conn, "W-ACC", "STEP-A", status="running", kind="decision")
    _shadow_packet(conn, "P-ACC", "W-ACC", "T-ACC", "STEP-A")

    # S2 submitted gate
    _shadow_task(conn, "T-GATE")
    _shadow_workflow(conn, "W-GATE", "T-GATE")
    _shadow_step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)

    # submitted finding + completed board
    _shadow_task(conn, "T-BOARD")
    _shadow_board(conn, "T-BOARD")
    _shadow_finding(conn, "F-1", "T-BOARD")

    # pending board draft
    _shadow_draft(conn, "DRAFT-1")

    # final task review
    _shadow_task(conn, "T-REVIEW", status="in_review")

    # clarification in progress
    _shadow_task(conn, "T-CLAR", clarification="in_progress")

    # live reply-required mention and a notice
    _shadow_task(conn, "T-REPLY")
    _shadow_mention(conn, "T-REPLY", "dev", "please decide", reply_required=True)
    _shadow_task(conn, "T-NOTICE")
    _shadow_mention(conn, "T-NOTICE", "dev", "just informing", reply_required=False)

    conn.commit()


# ---------------------------------------------------------------------------
# Shadow derivation
# ---------------------------------------------------------------------------

def test_shadow_is_disabled_and_empty_by_default(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", False)
    _shadow_task(conn, "T1")
    _shadow_workflow(conn, "W1", "T1")
    _shadow_step(conn, "W1", "S1", status="submitted", gate=1)
    conn.commit()

    report = ht.reconcile_shadow(conn)

    assert report["enabled"] is False
    assert report["shadow"] is True
    assert report["persisted"] is False
    assert report["derived_count"] == 0
    assert report["differences"]["missing_in_todos"]["count"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == 0


def test_shadow_derives_every_source_without_persisting(conn, monkeypatch):
    _seed_all_shadow_sources(conn, monkeypatch)
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)

    report = ht.reconcile_shadow(conn)

    assert report["enabled"] is True
    assert report["persisted"] is False
    sources = report["counts"]["derived_by_source"]
    for source in ("slice_decision", "decision", "acceptance", "gate",
                   "finding", "finding_board", "board_draft", "task_review",
                   "clarification", "mention_reply", "notice"):
        assert sources.get(source, 0) >= 1, f"missing shadow source {source}"
    assert report["counts"]["derived_by_kind"]["l1_gate"] >= 1
    assert report["counts"]["derived_by_kind"]["l2_request"] >= 1
    assert report["counts"]["derived_by_kind"]["l4_notice"] >= 1
    # Shadow mode never materializes todos.
    assert conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == 0


def test_shadow_compares_against_inbox_collectors(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
    _shadow_task(conn, "T-GATE")
    _shadow_workflow(conn, "W-GATE", "T-GATE")
    _shadow_step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    _shadow_task(conn, "T-SLICE")
    _shadow_workflow(conn, "W-SLICE", "T-SLICE")
    _shadow_decision_request(conn, "D-SLICE", "T-SLICE", "W-SLICE", "STEP-S")
    conn.commit()

    report = ht.reconcile_shadow(conn)

    # Both sources exist on both sides: no drift for this minimal seed.
    assert report["derived_count"] == 2
    assert report["inbox_count"] == 2
    assert report["match_count"] == 2
    assert report["differences"]["missing_in_todos"]["count"] == 0
    assert report["differences"]["missing_in_inbox"]["count"] == 0
    # Shape is stable and serializable.
    assert set(report) >= {
        "enabled", "shadow", "persisted", "derived_count", "inbox_count",
        "match_count", "counts", "differences"}
    assert isinstance(report["differences"]["missing_in_todos"]["samples"], list)


def test_shadow_reports_drift_samples(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
    # A submitted finding derives a per-finding todo; the legacy inbox only has
    # a board-level item, so the drift is reported as missing_in_inbox.
    _shadow_task(conn, "T-BOARD")
    _shadow_board(conn, "T-BOARD")
    _shadow_finding(conn, "F-1", "T-BOARD")
    conn.commit()

    report = ht.reconcile_shadow(conn)

    assert report["differences"]["missing_in_inbox"]["count"] >= 1
    samples = report["differences"]["missing_in_inbox"]["samples"]
    assert any("finding::F-1::confirm" in sample for sample in samples)
