"""H3: HumanTodo model, state machine and shadow derivation.

Tests drive the module through its public interface (``upsert`` / ``resolve`` /
``ack`` / ``supersede`` / ``expire`` / ``list_open`` / ``reconcile_shadow``).
They assert observable lifecycle behaviour, audit rows and the shadow report --
never SQL internals beyond the additive schema contract.
"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config, db
from anvil.db import connect
from anvil.services import human_todo_sources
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


def _source_for(kind: str, object_type: str, action: str) -> str:
    """First catalogue source declaring the shape (tests are not source-specific)."""
    for definition in human_todo_sources.sources():
        if any(shape.key == (kind, object_type, action)
               for shape in definition.shapes):
            return definition.id
    return "task_review"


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
    data.setdefault("source", _source_for(
        data["kind"], data["object_type"], data["action"]))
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


def test_rework_escalation_vocabulary_is_declared(conn):
    """H9: escalation todos are valid for both decision-point shapes."""
    for object_type in ("workflow_step", "task"):
        todo = _upsert(
            conn, kind="l1_gate", object_type=object_type,
            object_id=f"{object_type}:esc", action="rework_escalation")
        assert todo.kind is HumanTodoKind.L1_GATE
    with pytest.raises(ValueError, match="vocabulary"):
        _upsert(conn, kind="l2_request", object_type="task",
                object_id="T-BAD", action="rework_escalation")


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


def test_upsert_refreshes_open_context_and_refs_in_place(conn):
    """Open rows are updatable; helper keys map onto real columns."""
    first = _upsert(conn, context={"source": "board_draft"}, evidence_refs=[])
    second = _upsert(conn, context={"draft_kind": "workflow",
                                    "source": "board_draft"},
                     evidence_refs=[{"ref": "x"}])

    assert second.id == first.id
    assert second.context == {"draft_kind": "workflow",
                              "source": "board_draft"}
    assert second.evidence_refs == ({"ref": "x"},)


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


def _shadow_finding(conn, fid, tid, *, status="submitted",
                    severity="high", risk_type="injection"):
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, severity, risk_type, OLD, OLD))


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


def test_shadow_matches_persisted_inbox_after_sync(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
    _shadow_task(conn, "T-GATE")
    _shadow_workflow(conn, "W-GATE", "T-GATE")
    _shadow_step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    _shadow_task(conn, "T-SLICE")
    _shadow_workflow(conn, "W-SLICE", "T-SLICE")
    _shadow_decision_request(conn, "D-SLICE", "T-SLICE", "W-SLICE", "STEP-S")
    conn.commit()
    ht.sync(conn)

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


def test_shadow_reports_unsynced_derived_samples(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
    # Derived but not yet materialized: the diagnostic reports it as missing.
    _shadow_task(conn, "T-BOARD")
    _shadow_board(conn, "T-BOARD")
    _shadow_finding(conn, "F-1", "T-BOARD")
    conn.commit()

    report = ht.reconcile_shadow(conn)

    assert report["differences"]["missing_in_inbox"]["count"] >= 1
    samples = report["differences"]["missing_in_inbox"]["samples"]
    assert any("finding::F-1::confirm" in sample for sample in samples)


# ---------------------------------------------------------------------------
# H4 sync: authoritative predicates -> materialized Todos
# ---------------------------------------------------------------------------


def _sync_enabled(monkeypatch) -> None:
    """No-op after the hard cutover: sync always materializes."""


def _todo_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"]


def test_sync_always_persists(conn):
    _shadow_task(conn, "T-GATE")
    _shadow_workflow(conn, "W-GATE", "T-GATE")
    _shadow_step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    conn.commit()

    report = ht.sync(conn)

    assert report["persisted"] is True
    assert report["derived"] >= 1
    assert _todo_count(conn) >= 1


def test_sync_keeps_producer_owned_rework_escalation_until_terminal(
        conn, monkeypatch):
    """H9: sync is not the predicate owner of an escalation decision todo."""
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-ESC")
    _shadow_workflow(conn, "W-ESC", "T-ESC")
    _shadow_step(conn, "W-ESC", "STEP-ESC", status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W-ESC' AND step_id='STEP-ESC'")
    conn.execute(
        "UPDATE tasks SET review_escalated_at=? WHERE id='T-ESC'", (OLD,))
    conn.commit()
    step_todo = _upsert(
        conn, kind="l1_gate", object_type="workflow_step",
        object_id="W-ESC:STEP-ESC", action="rework_escalation",
        task_id="T-ESC", context={"source": "rework_escalation"})
    task_todo = _upsert(
        conn, kind="l1_gate", object_type="task", object_id="T-ESC",
        action="rework_escalation", task_id="T-ESC",
        context={"source": "rework_escalation"})

    ht.sync(conn)

    assert ht.get(conn, step_todo.id).state is HumanTodoState.OPEN
    assert ht.get(conn, task_todo.id).state is HumanTodoState.OPEN

    conn.execute("UPDATE tasks SET status='closed' WHERE id='T-ESC'")
    conn.commit()
    report = ht.sync(conn)

    assert report["expired"] >= 2
    assert ht.get(conn, step_todo.id).state is HumanTodoState.EXPIRED
    assert ht.get(conn, task_todo.id).state is HumanTodoState.EXPIRED


def test_sync_resolves_rework_escalation_when_state_clears(conn, monkeypatch):
    """H9: a continued/approved decision point clears its escalation todo."""
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-ESC2")
    _shadow_workflow(conn, "W-ESC2", "T-ESC2")
    _shadow_step(conn, "W-ESC2", "STEP-ESC2", status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W-ESC2' AND step_id='STEP-ESC2'")
    conn.commit()
    todo = _upsert(
        conn, kind="l1_gate", object_type="workflow_step",
        object_id="W-ESC2:STEP-ESC2", action="rework_escalation",
        task_id="T-ESC2", context={"source": "rework_escalation"})

    ht.sync(conn)
    assert ht.get(conn, todo.id).state is HumanTodoState.OPEN

    conn.execute(
        "UPDATE workflow_steps SET status='pending', failure_reason=NULL "
        "WHERE workflow_id='W-ESC2' AND step_id='STEP-ESC2'")
    conn.commit()
    report = ht.sync(conn)

    assert report["resolved"] >= 1
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED


def test_sync_materializes_derived_todos_and_is_idempotent(conn, monkeypatch):
    _seed_all_shadow_sources(conn, monkeypatch)
    _sync_enabled(monkeypatch)

    first = ht.sync(conn)

    assert first["persisted"] is True
    assert first["created"] == first["derived"] > 0
    assert _todo_count(conn) == first["derived"]

    second = ht.sync(conn)

    assert second["created"] == 0
    assert second["updated"] == 0
    assert second["reopened"] == 0
    assert second["resolved"] == 0
    assert second["expired"] == 0
    assert second["superseded"] == 0
    assert _todo_count(conn) == first["derived"]


def test_sync_derives_finding_todo_only_for_gating_findings(
        conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GATING")
    _shadow_finding(conn, "F-HIGH", "T-GATING", severity="high")
    _shadow_finding(conn, "F-LOW", "T-GATING", severity="low")
    _shadow_finding(conn, "F-INFO", "T-GATING", severity="info")
    conn.commit()

    ht.sync(conn)

    assert ht.get(conn, ("finding", "F-HIGH", "confirm")) is not None
    assert ht.get(conn, ("finding", "F-LOW", "confirm")) is None
    assert ht.get(conn, ("finding", "F-INFO", "confirm")) is None
    assert _todo_count(conn) == 1


def test_sync_derives_medium_finding_todo_when_core_linked(
        conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-CORE")
    _shadow_finding(conn, "F-MED", "T-CORE", severity="medium",
                    risk_type="logic_flaw")
    conn.execute(
        "INSERT INTO task_deliverables "
        "(id,task_id,kind,title,ref,digest,finding_id,created_at,updated_at) "
        "VALUES ('D-CORE','T-CORE','file','core','reports/x.txt',?,"
        "'F-MED',?,?)", ("0" * 64, OLD, OLD))
    conn.commit()

    ht.sync(conn)

    assert ht.get(conn, ("finding", "F-MED", "confirm")) is not None


def test_sync_updates_the_same_todo_when_predicate_fields_change(
        conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-UPD")
    _shadow_workflow(conn, "W-UPD", "T-UPD")
    _shadow_step(conn, "W-UPD", "STEP-U", status="submitted", gate=1)
    conn.commit()

    ht.sync(conn)
    todo = ht.get(conn, ("workflow_step", "W-UPD:STEP-U", "review"))
    assert todo.state is HumanTodoState.OPEN

    conn.execute(
        "UPDATE workflow_steps SET title='new title' "
        "WHERE workflow_id='W-UPD' AND step_id='STEP-U'")
    conn.commit()
    report = ht.sync(conn)

    updated = ht.get(conn, todo.id)
    assert report["updated"] == 1
    assert "new title" in updated.title
    assert _todo_count(conn) == 1


def test_sync_resolves_todo_when_business_action_completes(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GATE")
    _shadow_workflow(conn, "W-GATE", "T-GATE")
    _shadow_step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    conn.commit()

    ht.sync(conn)
    todo = ht.get(conn, ("workflow_step", "W-GATE:STEP-G", "review"))
    assert todo.state is HumanTodoState.OPEN

    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id='W-GATE' AND step_id='STEP-G'")
    conn.commit()

    report = ht.sync(conn)

    assert report["resolved"] >= 1
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED


@pytest.mark.parametrize("status,archived_at", [
    ("done", None), ("closed", None), ("in_progress", NOW)])
def test_sync_expires_todos_when_task_is_terminal(
        conn, monkeypatch, status, archived_at):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-F")
    _shadow_finding(conn, "F-1", "T-F")
    conn.commit()

    ht.sync(conn)
    todo = ht.get(conn, ("finding", "F-1", "confirm"))
    assert todo.state is HumanTodoState.OPEN

    conn.execute(
        "UPDATE tasks SET status=?, archived_at=? WHERE id='T-F'",
        (status, archived_at))
    conn.commit()

    report = ht.sync(conn)

    assert report["expired"] >= 1
    assert ht.get(conn, todo.id).state is HumanTodoState.EXPIRED


def test_sync_expires_workflow_step_todos_when_workflow_is_terminal(
        conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-WF")
    _shadow_workflow(conn, "W-WF", "T-WF")
    _shadow_step(conn, "W-WF", "STEP-W", status="submitted", gate=1)
    conn.commit()

    ht.sync(conn)
    todo = ht.get(conn, ("workflow_step", "W-WF:STEP-W", "review"))
    assert todo.state is HumanTodoState.OPEN

    conn.execute("UPDATE workflows SET status='terminated' WHERE id='W-WF'")
    conn.commit()

    report = ht.sync(conn)

    assert report["expired"] >= 1
    assert ht.get(conn, todo.id).state is HumanTodoState.EXPIRED


def test_sync_supersedes_old_board_draft_todo(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-DRAFT")
    _shadow_draft(conn, "D-OLD", source_task="T-DRAFT")
    conn.commit()

    ht.sync(conn)
    old = ht.get(conn, ("board_draft", "D-OLD", "approve"))
    assert old.state is HumanTodoState.OPEN

    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "source_task, created_at) VALUES (?,?,?,?,?,?,?)",
        ("D-NEW", None, "goal new", "{}", "pending", "T-DRAFT", NOW))
    conn.commit()

    report = ht.sync(conn)

    old = ht.get(conn, old.id)
    new = ht.get(conn, ("board_draft", "D-NEW", "approve"))
    assert report["superseded"] >= 1
    assert old.state is HumanTodoState.SUPERSEDED
    assert old.superseded_by == "board_draft::D-NEW::approve"
    assert new.state is HumanTodoState.OPEN


def test_sync_supersedes_old_decision_request_todo(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-DEC")
    _shadow_workflow(conn, "W-DEC", "T-DEC")
    _shadow_decision_request(conn, "D-OLD", "T-DEC", "W-DEC", "SLICE-1")
    conn.commit()

    ht.sync(conn)
    old = ht.get(conn, ("decision_request", "D-OLD", "answer"))
    assert old.state is HumanTodoState.OPEN

    conn.execute(
        "UPDATE decision_requests SET state='superseded', superseded_by='D-NEW' "
        "WHERE id='D-OLD'")
    _shadow_decision_request(conn, "D-NEW", "T-DEC", "W-DEC", "SLICE-1")
    conn.commit()

    report = ht.sync(conn)

    old = ht.get(conn, old.id)
    new = ht.get(conn, ("decision_request", "D-NEW", "answer"))
    assert report["superseded"] >= 1
    assert old.state is HumanTodoState.SUPERSEDED
    assert old.superseded_by == "decision_request::D-NEW::answer"
    assert new.state is HumanTodoState.OPEN


def test_sync_resolves_l2_mention_when_human_replies(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-REPLY")
    _shadow_mention(conn, "T-REPLY", "dev", "please decide", reply_required=True)
    conn.commit()

    ht.sync(conn)
    activity_id = conn.execute("SELECT id FROM activities").fetchone()["id"]
    todo = ht.get(conn, ("mention", str(activity_id), "reply"))
    assert todo.state is HumanTodoState.OPEN
    assert todo.kind is HumanTodoKind.L2_REQUEST

    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at) VALUES ('T-REPLY','human','comment','{}',?)", (NOW,))
    conn.commit()

    report = ht.sync(conn)

    assert report["resolved"] >= 1
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED


def test_repeated_mentions_leave_only_one_open_l2_todo(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-REPEAT")
    _shadow_mention(conn, "T-REPEAT", "dev", "first ask", reply_required=True)
    conn.commit()
    ht.sync(conn)

    _shadow_mention(conn, "T-REPEAT", "dev", "second ask", reply_required=True)
    conn.commit()
    report = ht.sync(conn)

    open_l2 = ht.list_open(conn, kinds=["l2_request"])
    assert len(open_l2) == 1
    assert "second ask" in open_l2[0].title
    assert report["created"] == 1


# ---------------------------------------------------------------------------
# H7: self-heal routes risky platform states to l3_ops (governance only)
# ---------------------------------------------------------------------------

def test_reconcile_l3_ops_are_visible_in_governance_not_business_inbox(conn):
    from anvil.services import inbox, reconcile

    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES ('T1','t','in_progress','[]','[]',?,?)",
        (NOW, NOW))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
        "suspend_kind) VALUES ('R-wait','worker','T1','suspended',?, 'waiting_human')",
        (NOW,))
    conn.commit()

    result = reconcile.self_heal(conn)

    assert result["ops"]["waiting_human"] == 1
    ops = ht.list_open(conn, kinds=["l3_ops"])
    assert [(t.object_type, t.object_id, t.action) for t in ops] == [
        ("run", "R-wait", "repair")]
    # Governance-only: not part of the L1/L2 business list, not an L4 notice.
    assert ht.list_open(conn, kinds=["l1_gate", "l2_request", "l4_notice"]) == []
    inbox_items = collect_inbox(conn)["items"]
    assert not any(item.get("kind") == "l3_ops" for item in inbox_items)
    assert not any("R-wait" in str(item.get("id")) for item in inbox_items)
    actions = _audit_actions(conn)
    assert "human_todo.created" in actions


# ---------------------------------------------------------------------------
# Inbox migration: governance approvals, delegation merge and L3 exclusions
# ---------------------------------------------------------------------------

def test_sync_derives_human_governance_approvals(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)", (OLD,))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','style','{}','r','pending',?)", (OLD,))
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T-GOV','task.cancel','{}','r','pending',?)",
        (OLD,))
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T-GOV','dev','{}','h','waiting_approval',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (OLD, OLD))
    for pid, status, tier in (
            ("RS1", "draft", "human_approval"),
            ("RS2", "evaluating", "human_approval"),
            ("RS3", "draft", "autonomous")):
        conn.execute(
            "INSERT INTO proposals (id, role_slug, field, proposed_json, "
            "rationale, status, created_at, kind, tier) "
            "VALUES (?,?,?, '{}','r',?,?,'strategy',?)",
            (pid, "dev", "x", status, OLD, tier))
    conn.commit()

    ht.sync(conn)

    todos = {(t.object_type, t.object_id): t
             for t in ht.list_open(conn)}
    assert set(todos) == {
        ("lesson", "L1"), ("proposal", "P1"), ("action_card", "C1"),
        ("sandbox_job", "J1"), ("runtime_proposal", "RTP1"),
        ("rsi_candidate", "RS1"),
    }
    assert todos[("lesson", "L1")].blocking is True
    assert todos[("proposal", "P1")].blocking is True
    assert todos[("action_card", "C1")].blocking is True
    assert todos[("sandbox_job", "J1")].blocking is True
    assert todos[("runtime_proposal", "RTP1")].blocking is False
    assert todos[("rsi_candidate", "RS1")].blocking is False
    # Strategy rows are not duplicated as field proposals, and automated
    # stages/autonomous candidates never become human todos.
    assert ("proposal", "RS1") not in todos
    assert ("rsi_candidate", "RS2") not in todos
    assert ("rsi_candidate", "RS3") not in todos


def test_sync_resolves_governance_todo_after_business_action(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)", (OLD,))
    conn.commit()
    ht.sync(conn)
    assert any(t.object_type == "lesson" for t in ht.list_open(conn))

    conn.execute("UPDATE lessons SET status='approved' WHERE id='L1'")
    conn.commit()
    ht.sync(conn)

    assert not any(t.object_type == "lesson" for t in ht.list_open(conn))


def test_sync_merges_delegation_review_with_parent_context(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-PARENT")
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, "
        "parent_step_id, assignee, created_at, updated_at) "
        "VALUES ('D1','修复登录页','in_review','delegation','T-PARENT',"
        "'S3','dev',?,?)", (OLD, OLD))
    conn.commit()

    ht.sync(conn)

    todos = ht.list_open(conn)
    assert len(todos) == 1
    todo = todos[0]
    assert (todo.object_type, todo.object_id, todo.action) == (
        "task", "D1", "review")
    assert todo.source == "delegation"
    assert "source" not in todo.context
    assert todo.context["parent_step_id"] == "S3"
    assert todo.title.startswith("委派待验收")


def test_sync_skips_agent_published_delegation_review(conn, monkeypatch):
    """Agent-published delegation results go to the publisher, not the human."""
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-PARENT")
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES "
        "('pm','PM','/tmp/pm','{}',?,?,1)", (OLD, OLD))
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, "
        "parent_step_id, assignee, created_by, created_at, updated_at) "
        "VALUES ('D-AGENT','修复登录页','in_review','delegation','T-PARENT',"
        "'S3','dev','agent:pm',?,?)", (OLD, OLD))
    conn.commit()

    ht.sync(conn)

    assert ht.list_open(conn) == []


def test_sync_excludes_agent_and_ops_sources(conn, monkeypatch):
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-PARENT")
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, "
        "parent_step_id, assignee, created_at, updated_at) "
        "VALUES ('D1','修复','in_progress','delegation','T-PARENT',"
        "'S3','dev',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO delegation_requests (id, task_id, workflow_id, "
        "parent_step_id, assignee, requested_by, status, created_at, "
        "updated_at) VALUES ('RQ1','T-PARENT',NULL,'S3','dev','pm',"
        "'pending',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO task_starvation (task_id, reason, first_seen_at, "
        "last_seen_at, alerted_at) VALUES ('D1','concurrency',?,?,?)",
        (OLD, OLD, OLD))
    conn.commit()

    ht.sync(conn)

    assert ht.list_open(conn) == []


def test_shadow_parity_covers_governance_and_classifies_l3(conn, monkeypatch):
    monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
    _shadow_task(conn, "T-PARENT")
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, "
        "parent_step_id, assignee, created_at, updated_at) "
        "VALUES ('D1','修复登录页','in_review','delegation','T-PARENT',"
        "'S3','dev',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)", (OLD,))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','style','{}','r','pending',?)", (OLD,))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at, kind, tier) "
        "VALUES ('RS1','dev','x','{}','r','draft',?,'strategy',"
        "'human_approval')", (OLD,))
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T-PARENT','task.cancel','{}','r','pending',?)",
        (OLD,))
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T-PARENT','dev','{}','h','waiting_approval',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO delegation_requests (id, task_id, workflow_id, "
        "parent_step_id, assignee, requested_by, status, created_at, "
        "updated_at) VALUES ('RQ1','T-PARENT',NULL,'S3','dev','dev',"
        "'pending',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO task_starvation (task_id, reason, first_seen_at, "
        "last_seen_at, alerted_at) VALUES ('D1','concurrency',?,?,?)",
        (OLD, OLD, OLD))
    conn.commit()
    ht.sync(conn)

    report = ht.reconcile_shadow(conn)

    assert report["differences"]["missing_in_todos"]["count"] == 0
    assert report["differences"]["missing_in_inbox"]["count"] == 0
    assert report["derived_count"] == 7
    assert report["inbox_count"] == 7
    # L3 sources never enter the human inbox after the cutover, so the adapter
    # has nothing to classify as excluded; they live in the governance view.
    assert report["counts"]["l3_excluded"] == 0
    assert report["counts"]["unmapped"] == 0


# ---------------------------------------------------------------------------
# P1: business actions resolve the inbox card in the same transaction
# ---------------------------------------------------------------------------

def test_lesson_approval_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import memory
    from tests.lesson_fixtures import LESSON_FIELDS

    monkeypatch.setattr(
        memory, "_rebuild_lesson_file_safe", lambda *a, **k: None)
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr',?,'[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)",
        (json.dumps(LESSON_FIELDS), OLD))
    conn.commit()
    ht.sync(conn)
    assert ht.get(conn, ("lesson", "L1", "approve")).state is \
        HumanTodoState.OPEN

    memory.approve_lesson(conn, "L1")

    assert ht.get(conn, ("lesson", "L1", "approve")).state is \
        HumanTodoState.RESOLVED


def test_proposal_approval_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import memory

    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','claim','{}','r','pending',?)", (OLD,))
    conn.commit()
    ht.sync(conn)

    memory.approve_proposal(conn, "P1")

    assert ht.get(conn, ("proposal", "P1", "approve")).state is \
        HumanTodoState.RESOLVED


def test_action_decision_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import actions

    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T-GOV','task.cancel','{}','r','pending',?)",
        (OLD,))
    conn.commit()
    ht.sync(conn)

    actions.decide(conn, "C1", False, by="human")

    assert ht.get(conn, ("action_card", "C1", "approve")).state is \
        HumanTodoState.RESOLVED


def test_poc_decision_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import sandbox

    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T-GOV','dev','{}','h','waiting_approval',?,?)",
        (OLD, OLD))
    conn.commit()
    ht.sync(conn)

    sandbox.approve_job(conn, "J1", actor_role="human")

    assert ht.get(conn, ("sandbox_job", "J1", "approve")).state is \
        HumanTodoState.RESOLVED


def test_runtime_transition_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import runtime_proposals

    monkeypatch.setattr(runtime_proposals, "_write_md", lambda *a, **k: None)
    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (OLD, OLD))
    conn.commit()
    ht.sync(conn)

    runtime_proposals.transition(conn, "RTP1", "rejected", actor="human")

    assert ht.get(
        conn, ("runtime_proposal", "RTP1", "transition")).state is \
        HumanTodoState.RESOLVED


def test_rsi_reject_resolves_todo_immediately(conn, monkeypatch):
    from anvil.services import proposals

    _sync_enabled(monkeypatch)
    _shadow_task(conn, "T-GOV")
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at, kind, tier) "
        "VALUES ('RS1','dev','x','{}','r','draft',?,'strategy',"
        "'human_approval')", (OLD,))
    conn.commit()
    ht.sync(conn)

    proposals.transition_candidate(
        conn, "RS1", "rejected", decided_by="human")

    assert ht.get(conn, ("rsi_candidate", "RS1", "approve")).state is \
        HumanTodoState.RESOLVED
