"""Wait Catalog (#477): single derivation for wait facts and swept HumanTodos.

These tests drive the public Wait Catalog seams and the consumer read models
(inbox, task read model, readiness/closeout) to ensure every wait source is
derived once and reported consistently.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import human_todo_sources, human_todos
from anvil.services import tasks as tasks_service
from anvil.services import wait_catalog

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
NOW = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


@pytest.fixture
def conn():
    c = connect(":memory:")
    try:
        yield c
    finally:
        c.close()


def _task(conn, tid="T1", *, status="in_progress", clarification="none"):
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, "
        "scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,'[]','[]',?,?)",
        (tid, f"task {tid}", status, clarification, OLD, OLD))
    conn.commit()


def _draft(conn, did="D1", *, source_task="T1", status="pending",
           kind="workflow", created_at=OLD):
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "source_task, kind, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, None, f"goal {did}", "{}", status, source_task, kind,
         created_at))
    conn.commit()


def test_wait_catalog_derives_clarification_fact_and_todo(conn):
    _task(conn, "T-CLAR", clarification="in_progress")

    entries = wait_catalog.task_wait_entries(conn, "T-CLAR")
    by_source = {entry.source: entry for entry in entries}
    assert "clarification" in by_source
    entry = by_source["clarification"]
    assert entry.signal == "clarification"
    assert entry.since == OLD
    fact = wait_catalog.task_wait_fact(conn, "T-CLAR")
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "clarification"
    assert fact.waiting_since == OLD

    drafts = wait_catalog.drafts(conn, "clarification")
    assert [(d.object_id, d.shape.key) for d in drafts] == [
        ("T-CLAR", ("l1_gate", "clarification", "confirm_brief"))]

    human_todos.sync(conn)
    todo = human_todos.get(conn, ("clarification", "T-CLAR", "confirm_brief"))
    assert todo is not None and todo.state.value == "open"
    assert tasks_service.get(conn, "T-CLAR")["awaiting_human"] is True
    assert tasks_service.get(conn, "T-CLAR")["awaiting_human_reason"] == (
        "clarification")


def test_wait_catalog_derives_plan_draft_fact_and_todo(conn):
    _task(conn, "T-DRAFT", status="in_progress")
    _draft(conn, "D-DRAFT", source_task="T-DRAFT")

    entry = wait_catalog.entries_for_source(
        conn, "board_draft", task_ids=["T-DRAFT"])[0]
    assert entry.signal == "plan_draft"
    assert entry.since == OLD
    fact = wait_catalog.task_wait_fact(conn, "T-DRAFT")
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "plan_draft"
    assert fact.waiting_since == OLD

    drafts = wait_catalog.drafts(conn, "board_draft")
    assert [(d.object_id, d.shape.key) for d in drafts] == [
        ("D-DRAFT", ("l1_gate", "board_draft", "approve"))]

    human_todos.sync(conn)
    todo = human_todos.get(conn, ("board_draft", "D-DRAFT", "approve"))
    assert todo is not None and todo.state.value == "open"
    task = tasks_service.get(conn, "T-DRAFT")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "draft"


def test_plan_draft_is_swept_by_human_todo_sources(conn):
    _task(conn, "T-DRAFT")
    _draft(conn, "D-DRAFT", source_task="T-DRAFT")

    yielded = {
        definition.id: list(definition.derive(conn))
        for definition in human_todo_sources.sources()
        if definition.id == "board_draft"
    }
    assert [draft.object_id for draft in yielded["board_draft"]] == ["D-DRAFT"]


# ---------------------------------------------------------------------------
# Lifecycle: object terminal/decision closes or supersedes its HumanTodo
# ---------------------------------------------------------------------------

def test_clarification_skip_closes_todo_immediately(conn):
    from anvil.services import brief_session

    _task(conn, "T-CLAR", clarification="in_progress")
    human_todos.sync(conn)
    todo = human_todos.get(conn, ("clarification", "T-CLAR", "confirm_brief"))
    assert todo is not None and todo.state.value == "open"

    brief_session.skip(conn, "T-CLAR", actor="human", reason="later")

    closed = human_todos.get(conn, todo.id)
    assert closed.state.value == "resolved"
    assert wait_catalog.task_wait_fact(conn, "T-CLAR").waiting_for_human is False


def test_board_draft_approve_closes_todo_immediately(conn):
    from anvil.services import board

    _task(conn, "T-DRAFT")
    _draft(conn, "D-DRAFT", source_task="T-DRAFT", kind="tasks")
    human_todos.sync(conn)
    todo = human_todos.get(conn, ("board_draft", "D-DRAFT", "approve"))
    assert todo is not None and todo.state.value == "open"

    board.approve(conn, ["D-DRAFT"], by="human")

    closed = human_todos.get(conn, todo.id)
    assert closed.state.value == "resolved"
    assert wait_catalog.task_wait_fact(conn, "T-DRAFT").waiting_for_human is False


def test_task_review_approval_closes_todo_immediately(conn):
    _task(conn, "T-REV", status="in_review")
    human_todos.sync(conn)
    conn.commit()
    todo = human_todos.get(conn, ("task", "T-REV", "review"))
    assert todo is not None and todo.state.value == "open"

    tasks_service.review(conn, "T-REV", True)

    closed = human_todos.get(conn, todo.id)
    assert closed.state.value == "resolved"
    assert wait_catalog.task_wait_fact(conn, "T-REV").waiting_for_human is False


def test_finding_confirmation_closes_board_card_when_wait_clears(conn):
    from anvil.services import findings

    _task(conn, "T-BOARD", status="in_review")
    conn.execute(
        "UPDATE tasks SET issue_board_enabled=1 WHERE id='T-BOARD'")
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at, completed_at) VALUES ('T-BOARD','completed',"
        "'s',?,?,?)", (OLD, OLD, OLD))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, severity, "
        "risk_type, created_at, updated_at) VALUES "
        "('F1','T-BOARD','reviewer','submitted','high','injection',?,?)",
        (OLD, OLD))
    conn.commit()
    human_todos.sync(conn)
    todo = human_todos.get(
        conn, ("finding_board", "T-BOARD", "confirm_board"))
    assert todo is not None and todo.state.value == "open"

    findings.confirm_finding(conn, "T-BOARD", "F1", "human")

    closed = human_todos.get(conn, todo.id)
    assert closed.state.value == "resolved"
    assert "finding_board" not in {
        e.source for e in wait_catalog.task_wait_entries(conn, "T-BOARD")}


def test_gate_review_decision_closes_todo_immediately(conn):
    from anvil.services import workflow_review

    _task(conn, "T-GATE")
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-GATE','T-GATE','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) "
        "VALUES ('W-GATE','S1','step','dev','submitted',1,'task',?,?)",
        (OLD, OLD))
    conn.commit()
    human_todos.sync(conn)
    todo = human_todos.get(conn, ("workflow_step", "W-GATE:S1", "review"))
    assert todo is not None and todo.state.value == "open"

    workflow_review.review_step(conn, "W-GATE", "S1", True)

    closed = human_todos.get(conn, todo.id)
    assert closed.state.value == "resolved"


def test_slice_decision_supersede_and_cancel_lifecycle(conn):
    from anvil.services import slice_decisions

    _task(conn, "T-DEC")
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-DEC','T-DEC','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D1','T-DEC','W-DEC',1,'S1','[]','pending',?)", (OLD,))
    conn.commit()
    human_todos.sync(conn)
    old = human_todos.get(conn, ("decision_request", "D1", "answer"))
    assert old is not None and old.state.value == "open"

    created = slice_decisions.create(
        conn, task_id="T-DEC", workflow_id="W-DEC", execution_no=1,
        slice_id="S1", cycle_key=None, loop_item_id=None, run_id=None,
        questions=[{"id": "q1", "text": "A?", "options": [
            {"key": "A", "text": "a"}, {"key": "B", "text": "b"}],
            "recommend": "A"}], actor="dev")
    superseded = human_todos.get(conn, old.id)
    assert superseded.state.value == "superseded"
    assert superseded.superseded_by == (
        f"decision_request::{created['id']}::answer")

    human_todos.sync(conn)
    current = human_todos.get(
        conn, ("decision_request", created["id"], "answer"))
    assert current is not None and current.state.value == "open"

    slice_decisions.cancel_for_slice(conn, "W-DEC", "S1", reason="rework")
    assert human_todos.get(conn, current.id).state.value == "resolved"


# ---------------------------------------------------------------------------
# Cross-consumer parity
# ---------------------------------------------------------------------------

def test_pending_decision_wait_blocks_readiness_and_explain(conn):
    from anvil.services import readiness
    from anvil.services import workflow as wf_service

    _task(conn, "T-WAIT")
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-WAIT','T-WAIT','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, updated_at) "
        "VALUES ('W-WAIT','S1','step','dev','pending',0,'task',?)", (OLD,))
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D1','T-WAIT','W-WAIT',1,'S1','[]','pending',?)", (OLD,))
    conn.commit()

    facts = wait_catalog.entries_for_source(
        conn, "slice_decision", workflow_ids=["W-WAIT"])
    assert [e.step_id for e in facts if e.signal] == ["S1"]
    assert wait_catalog.awaiting_human_step_ids(conn, "W-WAIT") == {"S1"}

    verdicts = readiness.workflow_readiness(conn, "W-WAIT")
    assert isinstance(verdicts["S1"], readiness.Blocked)
    assert verdicts["S1"].reason == readiness.AWAITING_HUMAN
    current = wf_service.get_workflow(conn, "W-WAIT")
    diag = wf_service.explain_dispatch(conn, current)
    pending = {item["step_id"]: item for item in diag["pending"]}
    assert pending["S1"]["blocked_reason"] == "awaiting_human"


def test_final_review_wait_agrees_across_catalog_inbox_and_closeout(conn):
    from anvil.services import task_closeout, task_readiness
    from tests.inbox_support import collect_inbox

    _task(conn, "T-REV", status="in_review")

    entries = wait_catalog.task_wait_entries(conn, "T-REV")
    assert [e.source for e in entries if e.source == "task_review"] == [
        "task_review"]
    assert wait_catalog.task_wait_fact(conn, "T-REV").waiting_reason == (
        "task_review")

    items = collect_inbox(conn)["items"]
    assert [i["kind"] for i in items] == ["review"]
    assert items[0]["task_id"] == "T-REV"

    readiness = task_readiness.evaluate_task_readiness(
        conn, "T-REV", task_readiness.ReadinessPhase.FINAL_REVIEW)
    assert readiness.ready is True
    outcome = task_closeout.decide_closeout(conn, "T-REV")
    assert outcome.action is task_closeout.CloseoutAction.READY_FOR_HUMAN


def test_board_wait_agrees_across_catalog_inbox_readiness_and_closeout(conn):
    from anvil.services import task_closeout, task_readiness
    from tests.inbox_support import collect_inbox

    _task(conn, "T-B", status="in_review")
    conn.execute(
        "UPDATE tasks SET issue_board_enabled=1 WHERE id='T-B'")
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at, completed_at) VALUES ('T-B','completed',"
        "'s',?,?,?)", (OLD, OLD, OLD))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, severity, "
        "risk_type, created_at, updated_at) VALUES "
        "('F1','T-B','reviewer','submitted','high','injection',?,?)",
        (OLD, OLD))
    conn.commit()

    assert wait_catalog.task_wait_fact(conn, "T-B").waiting_reason == "findings"
    items = collect_inbox(conn)["items"]
    assert [(i["kind"], i["task_id"]) for i in items] == [
        ("finding_board", "T-B")]
    task = tasks_service.get(conn, "T-B")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "findings"

    readiness = task_readiness.evaluate_task_readiness(
        conn, "T-B", task_readiness.ReadinessPhase.FINAL_REVIEW)
    assert [b.code for b in readiness.blockers] == ["findings_not_decided"]
    outcome = task_closeout.decide_closeout(conn, "T-B")
    assert outcome.action is task_closeout.CloseoutAction.AWAIT_HUMAN


def test_mention_reply_wait_agrees_and_closes_on_human_reply(conn):
    _task(conn, "T-MEN")
    tasks_service.mention(
        conn, "T-MEN", "dev", "human", "请确认口径", need_reply=True)
    conn.commit()
    entry = wait_catalog.entries_for_source(
        conn, "mention_reply", task_ids=["T-MEN"])[0]
    assert entry.signal == "legacy_mention"
    assert entry.reason == "mention"
    fact = wait_catalog.task_wait_fact(conn, "T-MEN")
    assert fact.waiting_reason == "legacy_mention"
    assert fact.waiting_since == entry.since

    human_todos.sync(conn)
    conn.commit()
    todo = human_todos.get(conn, ("mention", entry.object_id, "reply"))
    assert todo is not None and todo.state.value == "open"
    task = tasks_service.get(conn, "T-MEN")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "mention"

    tasks_service.comment(conn, "T-MEN", "human", "按方案 A")
    assert human_todos.get(conn, todo.id).state.value == "resolved"
    assert wait_catalog.task_wait_fact(conn, "T-MEN").waiting_for_human is False


def test_legacy_pseudo_sender_mention_is_notification_not_reply(conn):
    """Historical workflow/system reply_required=true rows read as notices."""
    _task(conn, "T-SYS")
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        ("T-SYS", "workflow", "mention",
         json.dumps({
             "target": "human",
             "message": "预算用尽",
             "event": "run_cap_exceeded",
             "reply_required": True,
             "park_run": True,
         }), OLD))
    activity_id = int(cur.lastrowid)
    conn.commit()

    assert wait_catalog.entries_for_source(
        conn, "mention_reply", task_ids=["T-SYS"]) == []
    notices = wait_catalog.entries_for_source(
        conn, "notice", task_ids=["T-SYS"])
    assert len(notices) == 1
    assert notices[0].object_id == str(activity_id)
    human_todos.sync(conn)
    conn.commit()
    assert human_todos.get(
        conn, ("mention", str(activity_id), "reply")) is None
    todo = human_todos.get(
        conn, ("mention", str(activity_id), "acknowledge_notice"))
    assert todo is not None and todo.kind.value == "l4_notice"


def test_slice_decision_wait_agrees_across_catalog_inbox_and_task_model(conn):
    from tests.inbox_support import collect_inbox

    _task(conn, "T-SD")
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-SD','T-SD','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D1','T-SD','W-SD',1,'S1','[]','pending',?)", (OLD,))
    conn.commit()

    fact = wait_catalog.task_wait_fact(conn, "T-SD")
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "slice_decision"
    assert fact.waiting_since == OLD
    task = tasks_service.get(conn, "T-SD")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "slice_decision"
    items = collect_inbox(conn)["items"]
    assert [(i["kind"], i["task_id"]) for i in items] == [
        ("slice_decision", "T-SD")]


def test_rework_escalation_is_a_catalog_wait_and_draft(conn):
    _task(conn, "T-ESC")
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-ESC','T-ESC','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, failure_reason, ended_at, updated_at) "
        "VALUES ('W-ESC','S1','实现','dev','failed','rework_escalated',?,?)",
        (OLD, OLD))
    conn.commit()

    entries = wait_catalog.entries_for_source(
        conn, "rework_escalation", task_ids=["T-ESC"])
    assert [(e.object_id, e.signal) for e in entries] == [
        ("W-ESC:S1", "rework_escalation")]
    drafts = wait_catalog.drafts(conn, "rework_escalation")
    assert [(d.object_id, d.shape.key) for d in drafts] == [
        ("W-ESC:S1", ("l1_gate", "workflow_step", "rework_escalation"))]
    assert wait_catalog.task_wait_fact(conn, "T-ESC").waiting_reason == (
        "rework_escalation")


def test_task_cancel_auto_closes_remaining_wait_todos(conn):
    _task(conn, "T-CANCEL", status="in_review")
    human_todos.sync(conn)
    conn.commit()
    todo = human_todos.get(conn, ("task", "T-CANCEL", "review"))
    assert todo is not None and todo.state.value == "open"

    tasks_service.cancel(conn, "T-CANCEL")

    assert human_todos.get(conn, todo.id).state.value == "expired"


# ---------------------------------------------------------------------------
# Legacy workflow wait signals: catalog facts agree with human_wait + inbox
# ---------------------------------------------------------------------------

def _legacy_task(conn, tid="T1", *, status="in_progress"):
    _task(conn, tid, status=status)


def _legacy_workflow(conn, wid="W1", tid="T1", *, status="running",
                     definition=None):
    import json
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, OLD, OLD))
    conn.commit()


def _legacy_step(conn, wid="W1", sid="S1", *, status="running", gate=0,
                 kind="task", role="dev"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, sid, "step", role, status, gate, kind,
         OLD if status == "submitted" else None, OLD))
    conn.commit()


def _legacy_packet(conn, *, pid="P1", wid="W1", tid="T1", sid="S1"):
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES (?,?,?,1,?,?,'pending_human','human','q?',?)",
        (pid, tid, wid, sid, "decision", OLD))
    conn.commit()


def _legacy_run(conn, *, rid="R1", wid="W1", tid="T1", role="dev",
                status="suspended", suspend_kind="waiting_human", sid="S1"):
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, suspend_kind, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (rid, role, tid, wid, sid, status, suspend_kind, OLD))
    conn.commit()


def _legacy_slice_decision(conn, *, did="D1", wid="W1", tid="T1", sid="S1"):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES (?,?,?,1,?,'[]','pending',?)", (did, tid, wid, sid, OLD))
    conn.commit()


def _seed_legacy_gate(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_step(conn, status="submitted", gate=1)


def _seed_legacy_decision(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_step(conn, status="running", kind="decision")
    _legacy_packet(conn)


def _seed_legacy_slice_decision(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_slice_decision(conn)


def _seed_legacy_mention(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_run(conn, status="running", suspend_kind=None)
    tasks_service.mention(
        conn, "T1", "dev", "human", "请确认", step_id="S1",
        run_id="R1", need_reply=True, park=True)
    conn.commit()


def _seed_legacy_findings(conn):
    _legacy_task(conn, status="in_review")
    _legacy_workflow(conn, status="done")
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, "
        "updated_at, completed_at) VALUES ('T1','completed',?,?,?)",
        (OLD, OLD, OLD))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES ('F1','T1','reviewer','submitted','high','injection',?,?)",
        (OLD, OLD))
    conn.commit()


def _seed_legacy_suspended(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_run(conn)


def _seed_legacy_rework(conn):
    _legacy_task(conn); _legacy_workflow(conn)
    _legacy_step(conn, status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W1' AND step_id='S1'")
    conn.commit()


@pytest.mark.parametrize("seed,signal", [
    pytest.param(_seed_legacy_gate, "gate", id="gate"),
    pytest.param(_seed_legacy_decision, "decision_packet", id="decision"),
    pytest.param(_seed_legacy_slice_decision, "slice_decision",
                 id="slice-decision"),
    pytest.param(_seed_legacy_mention, "legacy_mention", id="mention"),
    pytest.param(_seed_legacy_findings, "findings", id="findings"),
    pytest.param(_seed_legacy_suspended, "suspended", id="suspended"),
    pytest.param(_seed_legacy_rework, "rework_escalation", id="rework"),
])
def test_catalog_task_fact_matches_legacy_predicate(conn, seed, signal):
    from anvil.services import human_wait

    seed(conn)

    fact = wait_catalog.task_wait_fact(conn, "T1")
    legacy = human_wait.task_awaiting_human(
        conn, tasks_service.get(conn, "T1"))
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == legacy.signal == signal


def test_clarification_wait_agrees_across_inbox_readiness_and_closeout(conn):
    from anvil.services import task_closeout, task_readiness
    from tests.inbox_support import collect_inbox

    _task(conn, "T-CLAR", status="in_progress", clarification="in_progress")

    items = collect_inbox(conn)["items"]
    assert [(i["kind"], i["task_id"]) for i in items] == [
        ("clarification", "T-CLAR")]
    task = tasks_service.get(conn, "T-CLAR")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "clarification"

    readiness = task_readiness.evaluate_task_readiness(
        conn, "T-CLAR", task_readiness.ReadinessPhase.ENTER_REVIEW)
    assert [b.code for b in readiness.blockers] == ["awaiting_human"]
    outcome = task_closeout.decide_closeout(conn, "T-CLAR")
    assert outcome.action is task_closeout.CloseoutAction.AWAIT_HUMAN
    assert outcome.owner == "human"


def test_plan_draft_wait_agrees_across_inbox_readiness_and_closeout(conn):
    from anvil.services import task_closeout, task_readiness
    from tests.inbox_support import collect_inbox

    _task(conn, "T-DRAFT", status="in_progress")
    _draft(conn, "D-DRAFT", source_task="T-DRAFT", kind="workflow")

    items = collect_inbox(conn)["items"]
    assert [(i["kind"], i["task_id"]) for i in items] == [
        ("draft", "T-DRAFT")]
    task = tasks_service.get(conn, "T-DRAFT")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "draft"

    readiness = task_readiness.evaluate_task_readiness(
        conn, "T-DRAFT", task_readiness.ReadinessPhase.ENTER_REVIEW)
    assert [b.code for b in readiness.blockers] == ["awaiting_human"]
    outcome = task_closeout.decide_closeout(conn, "T-DRAFT")
    assert outcome.action is task_closeout.CloseoutAction.AWAIT_HUMAN
    assert outcome.owner == "human"


def test_catalog_ignores_older_workflow_waits(conn):
    _legacy_task(conn, "T1")
    _legacy_workflow(conn, wid="W-old", status="running")
    _legacy_step(conn, wid="W-old", sid="S-old", status="running",
                 kind="decision")
    _legacy_packet(conn, pid="P-old", wid="W-old", sid="S-old")
    _legacy_workflow(conn, wid="W-new", status="done")
    # A later workflow row must sort after the older running one.
    conn.execute(
        "UPDATE workflows SET created_at=? WHERE id='W-new'",
        (NOW,))
    conn.commit()

    assert wait_catalog.task_wait_fact(conn, "T1").waiting_for_human is False
    assert [e for e in wait_catalog.task_wait_entries(conn, "T1")
            if e.source == "decision"] == []


def test_task_list_and_todo_tasks_fold_clarification_and_draft_waits(conn):
    _task(conn, "T-CLAR", status="todo", clarification="in_progress")
    _task(conn, "T-DRAFT", status="todo")
    _draft(conn, "D-DRAFT", source_task="T-DRAFT", kind="workflow")

    rows = {t["id"]: t for t in tasks_service.list_all(conn)}
    assert rows["T-CLAR"]["awaiting_human"] is True
    assert rows["T-CLAR"]["awaiting_human_reason"] == "clarification"
    assert rows["T-DRAFT"]["awaiting_human"] is True
    assert rows["T-DRAFT"]["awaiting_human_reason"] == "draft"
