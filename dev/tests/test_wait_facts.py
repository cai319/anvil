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
ACCEPTS_TASK_DEF = {
    "steps": [{"id": "S1", "title": "最终验收", "accepts_task": True,
               "kind": "decision"}],
}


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


def _seed_s8(conn):
    _task(conn)
    _workflow(conn, definition=ACCEPTS_TASK_DEF)
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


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
    pytest.param(_seed_s8, "acceptance", OLD, id="S8-acceptance-packet"),
    pytest.param(_seed_s9, "rework_escalation", OLD, id="S9-rework-escalation"),
]


@pytest.mark.parametrize("seed,signal,since", STEP_SIGNAL_CASES)
def test_step_wait_facts_expose_signal_and_stable_anchor(
        conn, seed, signal, since):
    if signal == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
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
    _task(conn)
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
    pytest.param(_seed_s8, "acceptance", OLD, id="S8"),
    pytest.param(_seed_s9, "rework_escalation", OLD, id="S9"),
]


@pytest.mark.parametrize("seed,signal,since", WORKFLOW_SIGNAL_CASES)
def test_workflow_wait_fact_agrees_with_predicate_for_every_signal(
        conn, seed, signal, since):
    if signal == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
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
