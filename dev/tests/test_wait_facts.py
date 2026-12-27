"""WaitFacts (#424 / #433): one wait read model for steps, runs and workflows.

``human_wait`` owns the per-step/per-run wait facts.  These tests pin the
public facts (``waiting_for_human`` / ``waiting_reason`` / ``waiting_since``)
across every signal, the stable-anchor guarantee, and clearing rules.  API and
frontend consistency live in the companion API tests.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import human_wait
from anvil.services import slice_decisions
from anvil.services import tasks as tasks_service

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
NOW = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "wait-facts.db"))
    try:
        yield c
    finally:
        c.close()


def _task(conn, tid="T1", *, status="in_progress", archived_at=None):
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,'[]','[]',?,?)",
        (tid, "t", status, archived_at, OLD, OLD))
    conn.commit()


def _workflow(conn, wid="W1", tid="T1", *, status="running", definition=None):
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, OLD, OLD))
    conn.commit()


def _step(conn, wid="W1", step_id="S1", *, status="running", gate=0,
          kind="task", role="dev"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, step_id, "step", role, status, gate, kind,
         OLD if status == "submitted" else None, OLD))
    conn.commit()


def _packet(conn, *, pid="P1", wid="W1", task_id="T1", step_id="S1",
            status="pending_human", kind="decision"):
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES (?,?,?,1,?,?,?,'human','q?',?)",
        (pid, task_id, wid, step_id, kind, status, OLD))
    conn.commit()


def _run(conn, *, rid="R1", wid="W1", task_id="T1", role="dev",
         status="running", suspend_kind=None, step_id="S1",
         cycle_key=None, started_at=OLD):
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "cycle_key, status, suspend_kind, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (rid, role, task_id, wid, step_id, cycle_key, status, suspend_kind,
         started_at))
    conn.commit()


def _slice_decision(conn, *, did="D1", wid="W1", task_id="T1",
                    state="pending", slice_id="S1"):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES (?,?,?,1,?,'[]',?,?)",
        (did, task_id, wid, slice_id, state, OLD))
    conn.commit()


def _board(conn, task_id="T1", *, status="completed"):
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, "
        "updated_at, completed_at) VALUES (?,?,?,?,?)",
        (task_id, status, OLD, OLD, NOW if status == "completed" else None))
    conn.commit()


def _finding(conn, fid="F1", task_id="T1", *, status="submitted",
             severity="high", risk_type="injection"):
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,'reviewer',?,?,?,?,?)",
        (fid, task_id, status, severity, risk_type, OLD, OLD))
    conn.commit()


def _human_mention(conn, task_id="T1", role="dev", *, step_id="S1", wid="W1"):
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES ('R-legacy',?,?,?,?,'running',?)",
        (role, task_id, wid, step_id, OLD))
    conn.commit()
    tasks_service.mention(
        conn, task_id, role, "human", "请确认", step_id=step_id,
        run_id="R-legacy", need_reply=True, park=True)
    return dict(conn.execute(
        "SELECT id, created_at FROM activities WHERE kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone())


# ---------------------------------------------------------------------------
# Per-step facts: every step-scoped signal maps to its stable signal id.
# ---------------------------------------------------------------------------

def _seed_s1(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)


def _seed_s2(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="submitted", gate=1)


def _seed_s3(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


def _seed_s4(conn):
    _task(conn); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")


def _seed_s5(conn):
    _task(conn); _workflow(conn)
    _slice_decision(conn)


def _seed_s6(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)


def _seed_s9(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W1' AND step_id='S1'")
    conn.commit()


STEP_SIGNAL_CASES = [
    pytest.param(_seed_s1, "decision_packet", OLD,
                 id="S1-decision-packet"),
    pytest.param(_seed_s2, "gate", OLD, id="S2-gate-submitted"),
    pytest.param(_seed_s3, "decision_packet", OLD,
                 id="S3-submitted-decision-packet"),
    pytest.param(_seed_s4, "suspended", None, id="S4-suspended-waiting-human"),
    pytest.param(_seed_s5, "slice_decision", OLD, id="S5-slice-decision"),
    pytest.param(_seed_s9, "rework_escalation", OLD, id="S9-rework-escalation"),
]


@pytest.mark.parametrize("seed,signal,since", STEP_SIGNAL_CASES)
def test_step_wait_facts_expose_signal_and_stable_anchor(
        conn, seed, signal, since):
    seed(conn)

    facts = human_wait.step_wait_facts(conn, "W1")

    assert "S1" in facts
    fact = facts["S1"]
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == signal
    assert fact.waiting_since == since
    # Public read-model fields use the exact three documented keys.
    assert fact.as_fields() == {
        "waiting_for_human": True,
        "waiting_reason": signal,
        "waiting_since": since,
    }


def test_legacy_mention_step_fact_uses_mention_anchor(conn):
    _task(conn); _workflow(conn)
    mention = _human_mention(conn)

    fact = human_wait.step_wait_facts(conn, "W1")["S1"]

    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "legacy_mention"
    assert fact.waiting_since == mention["created_at"]


def test_step_fact_anchor_survives_run_started_at_rotation(conn):
    _task(conn); _workflow(conn)
    mention = _human_mention(conn)
    before = human_wait.step_wait_facts(conn, "W1")["S1"]

    rotated = (datetime.now(timezone.utc)
               + timedelta(seconds=30)).isoformat()
    conn.execute("UPDATE runs SET started_at=? WHERE id='R-legacy'",
                 (rotated,))
    conn.commit()
    after = human_wait.step_wait_facts(conn, "W1")["S1"]

    assert before.waiting_since == after.waiting_since == mention["created_at"]
    assert after.waiting_since != rotated


def test_human_activity_clears_legacy_mention_step_fact(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)
    assert human_wait.step_wait_facts(conn, "W1")["S1"].waiting_for_human

    ts = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, step_id) VALUES ('T1','human','comment','{}',?,'S1')",
        (ts,))
    conn.commit()

    fact = human_wait.step_wait_facts(conn, "W1")["S1"]
    assert fact.waiting_for_human is False
    assert fact.waiting_reason is None
    assert fact.waiting_since is None


def test_non_blocking_notify_does_not_create_wait(conn):
    _task(conn); _workflow(conn)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES ('R-legacy','dev','T1','W1','S1','running',?)",
        (OLD,))
    conn.commit()
    tasks_service.mention(
        conn, "T1", "dev", "human", "进度通知", step_id="S1",
        run_id="R-legacy", notify=True)

    assert human_wait.step_wait_facts(conn, "W1")["S1"].waiting_for_human is False
    assert human_wait.workflow_wait_fact(conn, "W1").waiting_for_human is False


def test_slice_decision_fact_clears_after_human_answer(conn):
    _task(conn); _workflow(conn)
    _slice_decision(conn, did="D1")
    assert human_wait.step_wait_facts(conn, "W1")["S1"].waiting_reason == (
        "slice_decision")

    slice_decisions.answer(conn, "D1", answered_by="human", answer_data={})

    fact = human_wait.step_wait_facts(conn, "W1")["S1"]
    assert fact.waiting_for_human is False
    assert fact.waiting_reason is None
    assert fact.waiting_since is None


def test_suspended_wait_keeps_underlying_decision_anchor(conn):
    _task(conn); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")
    _slice_decision(conn)

    fact = human_wait.step_wait_facts(conn, "W1")["S1"]

    # Precedence keeps the workflow signal (suspended) while the anchor stays
    # the stable underlying decision timestamp, never run.started_at.
    assert fact.waiting_reason == "suspended"
    assert fact.waiting_since == OLD


def test_step_facts_are_empty_for_inactive_task(conn):
    _task(conn, status="done")
    _workflow(conn)
    _step(conn, status="submitted", gate=1)

    facts = human_wait.step_wait_facts(conn, "W1")
    assert set(facts) == {"S1"}
    assert facts["S1"].waiting_for_human is False
    assert human_wait.step_wait_facts(conn, "missing") == {}


# ---------------------------------------------------------------------------
# Workflow fact covers task-level board findings (BoardFacts).
# ---------------------------------------------------------------------------

def test_workflow_wait_fact_covers_board_findings_with_completed_at(conn):
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn, status="completed")
    _finding(conn, status="submitted")

    fact = human_wait.workflow_wait_fact(conn, "W1")

    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "findings"
    assert fact.waiting_since == NOW


def test_workflow_wait_fact_prefers_running_workflow_signal(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)
    _board(conn, status="completed")
    _finding(conn, status="submitted")

    fact = human_wait.workflow_wait_fact(conn, "W1")

    assert fact.waiting_reason == "decision_packet"
    assert fact.waiting_since == OLD


WORKFLOW_SIGNAL_CASES = [
    pytest.param(_seed_s1, "decision_packet", OLD, id="S1"),
    pytest.param(_seed_s2, "gate", OLD, id="S2"),
    pytest.param(_seed_s3, "decision_packet", OLD, id="S3"),
    pytest.param(_seed_s4, "suspended", None, id="S4"),
    pytest.param(_seed_s5, "slice_decision", OLD, id="S5"),
    pytest.param(_seed_s6, "legacy_mention", "mention", id="S6"),
    pytest.param(_seed_s9, "rework_escalation", OLD, id="S9"),
]


@pytest.mark.parametrize("seed,signal,since", WORKFLOW_SIGNAL_CASES)
def test_workflow_wait_fact_agrees_with_predicate_for_every_signal(
        conn, seed, signal, since):
    seed(conn)
    if since == "mention":
        since = conn.execute(
            "SELECT created_at FROM activities WHERE kind='mention' "
            "ORDER BY id DESC LIMIT 1").fetchone()[0]

    predicate = human_wait.workflow_awaiting_human(conn, "W1", "T1")
    fact = human_wait.workflow_wait_fact(conn, "W1")

    assert predicate.awaiting is True
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == predicate.signal == signal
    assert fact.waiting_since == since


# ---------------------------------------------------------------------------
# Per-run fact shared by mention_wake / scheduler.
# ---------------------------------------------------------------------------

def test_run_wait_fact_reports_slice_decision_and_legacy_mention(conn):
    _task(conn); _workflow(conn)
    _run(conn, rid="R1", step_id="S1", status="suspended")
    run = dict(conn.execute("SELECT * FROM runs WHERE id='R1'").fetchone())
    assert human_wait.run_wait_fact(conn, run).waiting_for_human is False

    _slice_decision(conn, did="D1", slice_id="S1")
    fact = human_wait.run_wait_fact(conn, run)
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "slice_decision"
    assert fact.waiting_since == OLD


def test_run_wait_fact_legacy_mention_anchor_and_clearing(conn):
    _task(conn); _workflow(conn)
    mention = _human_mention(conn)
    run = dict(conn.execute("SELECT * FROM runs WHERE id='R-legacy'").fetchone())

    fact = human_wait.run_wait_fact(conn, run)
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "legacy_mention"
    assert fact.waiting_since == mention["created_at"]

    ts = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, step_id) VALUES ('T1','human','comment','{}',?,'S1')",
        (ts,))
    conn.commit()
    assert human_wait.run_wait_fact(conn, run).waiting_for_human is False


# ---------------------------------------------------------------------------
# mention_wake delegates to the unified helper; public signal APIs stay.
# ---------------------------------------------------------------------------

def test_mention_wake_has_no_duplicate_wait_wrapper():
    from anvil.services import mention_wake

    assert not hasattr(mention_wake, "_run_waiting_for_human")
    # Public human_wait signal contract is intentionally preserved.
    assert callable(human_wait.evaluate_workflow_signals)
    assert callable(human_wait.task_awaiting_human)
    assert callable(human_wait.attach_awaiting_human)
    assert callable(human_wait.workflow_awaiting_human)


def test_mention_wake_defers_non_human_mention_via_unified_fact(conn):
    from anvil.services import mention_wake

    _task(conn)
    _workflow(conn)
    _step(conn, status="running")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at, suspend_kind) VALUES "
        "('R-wait','dev','T1','W1','S1','suspended',?, 'waiting_human')",
        (OLD,))
    conn.commit()
    tasks_service.mention(
        conn, "T1", "dev", "human", "请确认", step_id="S1",
        run_id="R-wait", need_reply=True, park=True)

    active = dict(conn.execute("SELECT * FROM runs WHERE id='R-wait'").fetchone())
    fact = human_wait.run_wait_fact(conn, active)
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == "legacy_mention"
    assert fact.waiting_since == conn.execute(
        "SELECT created_at FROM activities WHERE kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()[0]
    # The wrapper is gone; the module still exposes the full wake seam.
    assert callable(mention_wake.wake_mentioned_role)


def test_scheduler_classification_agrees_with_unified_run_fact(conn):
    from anvil.services import runs as runs_service

    _task(conn); _workflow(conn)
    _run(conn, rid="R1", step_id="S1", status="suspended",
         suspend_kind="waiting_human")
    _slice_decision(conn, did="D1", slice_id="S1")
    run = dict(conn.execute("SELECT * FROM runs WHERE id='R1'").fetchone())

    assert human_wait.run_wait_fact(conn, run).waiting_reason == "slice_decision"
    assert runs_service.suspend_kind_for(conn, run) == "waiting_human"
    assert runs_service.suspended_auto_recoverable(conn, run) is False

    slice_decisions.answer(conn, "D1", answered_by="human", answer_data={})
    assert human_wait.run_wait_fact(conn, run).waiting_for_human is False
    assert runs_service.suspend_kind_for(conn, run) == runs_service.SUSPEND_IDLE
    assert runs_service.suspended_auto_recoverable(conn, run) is True


def _count_wait_queries(conn, wid):
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        human_wait.step_wait_facts(conn, wid)
    finally:
        conn.set_trace_callback(None)
    return len(statements)


def test_step_wait_facts_query_count_does_not_grow_with_idle_steps(conn):
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="running")
    baseline = _count_wait_queries(conn, "W1")
    for index in range(2, 8):
        _step(conn, step_id=f"S{index}", status="pending")
    assert _count_wait_queries(conn, "W1") == baseline


# ---------------------------------------------------------------------------
# ADR-0015: evidence probes live in the signal catalogue (no duplicate SQL).
# ---------------------------------------------------------------------------

def _seed_s7(conn):
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn, status="completed")
    _finding(conn, status="submitted")


@pytest.mark.parametrize("seed,signal", [
    pytest.param(_seed_s1, "decision_packet", id="S1"),
    pytest.param(_seed_s2, "gate", id="S2"),
    pytest.param(_seed_s3, "decision_packet", id="S3"),
    pytest.param(_seed_s4, "suspended", id="S4"),
    pytest.param(_seed_s5, "slice_decision", id="S5"),
    pytest.param(_seed_s6, "legacy_mention", id="S6"),
    pytest.param(_seed_s7, "findings", id="S7"),
    pytest.param(_seed_s9, "rework_escalation", id="S9"),
])
def test_signal_evidence_matches_detector_and_wait_facts(conn, seed, signal):
    seed(conn)
    sig = next(item for item in human_wait.SIGNALS if item.id == signal)
    assert sig.evidence is not None
    ids = ["T1"] if sig.scope == "task" else ["W1"]

    evidence = sig.evidence(conn, ids)
    evidence_ids = {hit.item_id for hit in evidence}
    detected = sig.detect(conn, ids)
    assert evidence_ids == detected
    assert ids[0] in detected

    collected, step_ids = human_wait._collect_wait_evidence(
        conn, "W1", "T1")
    collected_signals = {item.signal for item in collected}
    assert signal in collected_signals
    if sig.scope == "workflow":
        assert step_ids
        winner = min(
            collected_signals,
            key=lambda sid: next(
                item.precedence for item in human_wait.SIGNALS
                if item.id == sid),
        )
        matched = human_wait.evaluate_workflow_signals(conn, ["W1"])
        assert matched["W1"].id == winner
    else:
        fact = human_wait.workflow_wait_fact(conn, "W1")
        assert fact.waiting_reason == signal
        assert fact.waiting_since == evidence[0].since


# ---------------------------------------------------------------------------
# Service-layer parity (moved from API tests per #440 review).
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("case,expected_signal,expected_kind", [
    ("gate", "gate", "gate"),
    ("decision_packet", "decision_packet", "decision"),
    ("findings", "findings", "finding_board"),
])
def test_inbox_and_workflow_wait_agree_for_wait_signals(
        conn, case, expected_signal, expected_kind):
    from tests.inbox_support import collect_inbox

    if case == "gate":
        _task(conn); _workflow(conn)
        _step(conn, status="submitted", gate=1)
    elif case == "decision_packet":
        _task(conn); _workflow(conn)
        _step(conn, status="submitted", kind="decision")
        _packet(conn)
    else:  # findings
        _task(conn, status="in_review")
        _workflow(conn, status="done")
        _board(conn, status="completed")
        _finding(conn, status="submitted")

    fact = human_wait.workflow_wait_fact(conn, "W1")
    assert fact.waiting_for_human is True
    assert fact.waiting_reason == expected_signal
    items = collect_inbox(conn)["items"]
    assert any(i["kind"] == expected_kind for i in items)


def test_inbox_workflow_and_step_facts_agree_for_gate(conn):
    from tests.inbox_support import collect_inbox

    _task(conn); _workflow(conn)
    _step(conn, status="submitted", gate=1)

    items = collect_inbox(conn)["items"]
    assert [i["kind"] for i in items if i["kind"] == "gate"] == ["gate"]
    assert human_wait.workflow_wait_fact(conn, "W1").waiting_reason == "gate"
    facts = human_wait.step_wait_facts(conn, "W1")
    assert facts["S1"].waiting_reason == "gate"
    assert facts["S1"].waiting_since == OLD


def test_pending_human_mention_stays_until_that_role_is_answered(conn):
    """Historical frontend timeline behavior now lives in WaitFacts/mentions."""
    _task(conn); _workflow(conn)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES "
        "('R-dev','developer','T1','W1','S1','running',?), "
        "('R-pm','picky-pm','T1','W1','S2','running',?)", (OLD, OLD))
    conn.commit()
    tasks_service.mention(
        conn, "T1", "developer", "human", "A/B/C?", step_id="S1",
        run_id="R-dev", need_reply=True, park=True)
    tasks_service.mention(
        conn, "T1", "picky-pm", "human", "restart?", step_id="S2",
        run_id="R-pm", need_reply=True, park=True)
    conn.commit()

    facts = human_wait.step_wait_facts(conn, "W1")
    assert facts["S1"].waiting_reason == "legacy_mention"
    assert facts["S2"].waiting_reason == "legacy_mention"

    # A human answer to picky-pm clears only picky-pm's wait.
    tasks_service.mention(
        conn, "T1", "human", "picky-pm", "done", step_id="S2")
    # A role-to-role mention does not clear a pending @human.
    tasks_service.mention(
        conn, "T1", "picky-pm", "developer", "review done", step_id="S1")
    conn.commit()
    facts = human_wait.step_wait_facts(conn, "W1")
    assert facts["S1"].waiting_for_human is True
    assert facts["S1"].waiting_reason == "legacy_mention"
    assert facts["S2"].waiting_for_human is False

    # A human comment clears the remaining wait.
    tasks_service.comment(conn, "T1", "human", "all done")
    conn.commit()
    facts = human_wait.step_wait_facts(conn, "W1")
    assert facts["S1"].waiting_for_human is False


@pytest.mark.parametrize("view", ["get_workflow", "get_summary"])
def test_workflow_and_step_waits_share_one_collection_and_clear_together(conn, view):
    from anvil.services import workflow

    _task(conn)
    _workflow(conn)
    _step(conn)
    _step(conn, step_id="S2", role="qa")
    _slice_decision(conn, did="D1")
    read = getattr(workflow, view)
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        result = read(conn, "W1")
    finally:
        conn.set_trace_callback(None)
    first, sibling = result["steps"]
    assert result["waiting_reason"] == first["waiting_reason"] == "slice_decision"
    assert result["waiting_since"] == first["waiting_since"] == OLD
    assert not sibling["waiting_for_human"]
    assert sum("FROM task_reviewers" in query for query in sql) <= 1

    slice_decisions.answer(conn, "D1", answered_by="human", answer_data={})
    fresh = read(conn, "W1")
    assert not fresh["waiting_for_human"]
    assert all(not step["waiting_for_human"] for step in fresh["steps"])


def test_workflow_fact_reads_gate_once_and_keeps_lower_priority_steps(conn):
    _seed_s2(conn)
    _slice_decision(conn, slice_id="S2")
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        fact, steps = human_wait.workflow_wait_facts(conn, "W1")
    finally:
        conn.set_trace_callback(None)
    assert fact == steps["S1"] == human_wait.WaitFact(True, "gate", OLD)
    assert steps["S2"] == human_wait.WaitFact(True, "slice_decision", OLD)
    assert sum("s.gate=1" in query for query in sql) == 1


def test_task_findings_never_outvote_workflow_rework(conn):
    _seed_s9(conn)
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    _board(conn, status="completed")
    _finding(conn, status="submitted")
    assert human_wait.evaluate_task_signals(conn, ["T1"])["T1"].id == "findings"
    fact, steps = human_wait.workflow_wait_facts(conn, "W1")
    assert fact == steps["S1"] == human_wait.WaitFact(True, "rework_escalation", OLD)


def test_rework_scope_reuses_sql_parameters(conn):
    import sqlite3

    _seed_s9(conn)
    old = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 12)
    try:
        entries = human_wait.entries_for_source(
            conn, "rework_escalation", task_ids=[f"T{i}" for i in range(6)],
            workflow_ids=[f"W{i}" for i in range(6)])
        assert [entry.object_id for entry in entries] == ["W1:S1"]
    finally:
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, old)
