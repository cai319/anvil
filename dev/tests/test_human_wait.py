"""Shared "is the latest workflow waiting on a human?" predicate (#286).

The predicate is the single source of truth used by reconcile, the inbox and
the task read model. These tests lock every signal (S1-S7) and the important
negative cases (N1-N7) from the HITL spec's predicate table.

Signals:
  S1 pending_human decision packet on a running workflow
  S2 gate=1 step in ``submitted``
  S3 decision step in ``submitted`` with a pending packet
  S4 suspended run with ``suspend_kind='waiting_human'``
  S5 pending slice-level ``decision_requests`` row
  S6 legacy role->human mention with no human activity after it
  S7 issue board completed with at least one ``submitted`` finding
  S8 acceptance step (``accepts_task``) with a pending human packet
  S9 failed step escalated after exhausting reworks (``rework_escalated``)
"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import human_wait
from anvil.services import tasks as tasks_service

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
NOW = datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------

def _task(conn, tid="T1", *, status="in_progress", archived_at=None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,'[]','[]',?,?)",
        (tid, "t", status, archived_at, OLD, OLD))
    conn.commit()


def _workflow(conn, wid="W1", tid="T1", *, status="running",
              definition=None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, OLD, OLD))
    conn.commit()


def _step(conn, wid="W1", step_id="S1", *, status="running", gate=0,
          kind="task", role="dev") -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, step_id, "step", role, status, gate, kind,
         OLD if status == "submitted" else None, OLD))
    conn.commit()


def _packet(conn, *, pid="P1", wid="W1", task_id="T1", step_id="S1",
            status="pending_human", kind="decision") -> None:
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES (?,?,?,1,?,?,?,'human','q?',?)",
        (pid, task_id, wid, step_id, kind, status, OLD))
    conn.commit()


def _run(conn, *, rid="R1", wid="W1", task_id="T1", role="dev",
         status="suspended", suspend_kind=None, step_id="S1",
         cycle_key=None, started_at=OLD) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "cycle_key, status, suspend_kind, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (rid, role, task_id, wid, step_id, cycle_key, status, suspend_kind,
         started_at))
    conn.commit()


def _slice_decision(conn, *, did="D1", wid="W1", task_id="T1", state="pending",
                    slice_id="S1") -> None:
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES (?,?,?,1,?,'[]',?,?)",
        (did, task_id, wid, slice_id, state, OLD))
    conn.commit()


def _board(conn, task_id="T1", *, status="completed") -> None:
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, "
        "updated_at, completed_at) VALUES (?,?,?,?,?)",
        (task_id, status, OLD, OLD, OLD if status == "completed" else None))
    conn.commit()


def _finding(conn, fid="F1", task_id="T1", *, status="submitted",
             severity="high", risk_type="injection") -> None:
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,'reviewer',?,?,?,?,?)",
        (fid, task_id, status, severity, risk_type, OLD, OLD))
    conn.commit()


def _human_mention(conn, task_id="T1", role="dev", *, step_id="S1",
                   wid="W1") -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES ('R-legacy',? ,? ,? ,?,'running',?)",
        (role, task_id, wid, step_id, OLD))
    conn.commit()
    tasks_service.mention(conn, task_id, role, "human", "请确认",
                          step_id=step_id, run_id="R-legacy",
                          need_reply=True, park=True)


def _human_activity(conn, task_id="T1", *, step_id="S1", ts=None,
                    kind="comment") -> None:
    # The mention is written with the real clock inside the test, so a fixed
    # module-level ``NOW`` could sort before it.  Default to a later instant.
    if ts is None:
        ts = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, step_id) VALUES (?, 'human', ?, '{}', ?, ?)",
        (task_id, kind, ts, step_id))
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "human-wait.db"))
    try:
        yield c
    finally:
        c.close()


def _task_model(conn, tid="T1") -> dict:
    return tasks_service.get(conn, tid)


# ---------------------------------------------------------------------------
# S1-S7: every signal produces the documented reason.
# ---------------------------------------------------------------------------

def _seed_s1(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)


def _seed_s2(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="submitted", gate=1, kind="task")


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


def _seed_s7(conn):
    # S7 is final-review scoped: the board waits on the human at in_review.
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")


ACCEPTS_TASK_DEF = {
    "steps": [{"id": "S1", "title": "最终验收", "accepts_task": True,
               "kind": "decision"}],
}


def _seed_s8(conn):
    _task(conn)
    _workflow(conn, definition=ACCEPTS_TASK_DEF)
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


def _seed_s9(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W1' AND step_id='S1'")
    conn.commit()


SIGNAL_CASES = [
    pytest.param(_seed_s1, "decision", id="S1-pending-decision-packet"),
    pytest.param(_seed_s2, "gate", id="S2-gate-submitted"),
    pytest.param(_seed_s3, "decision", id="S3-decision-submitted-pending-packet"),
    pytest.param(_seed_s4, "mention", id="S4-suspended-waiting-human"),
    pytest.param(_seed_s5, "slice_decision", id="S5-pending-slice-decision"),
    pytest.param(_seed_s6, "mention", id="S6-legacy-human-mention"),
    pytest.param(_seed_s7, "findings", id="S7-completed-board-submitted-finding"),
    pytest.param(_seed_s8, "acceptance", id="S8-acceptance-pending-packet"),
    pytest.param(_seed_s9, "decision", id="S9-rework-escalated-step"),
]


@pytest.mark.parametrize("seed,reason", SIGNAL_CASES)
def test_latest_workflow_awaiting_human_signal(conn, seed, reason):
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is True
    assert result.reason == reason


def test_rework_escalated_step_waits_for_human_decision(conn):
    _seed_s9(conn)
    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is True
    assert result.reason == "decision"
    assert result.signal == "rework_escalation"


@pytest.mark.parametrize("seed,reason", SIGNAL_CASES)
def test_task_read_model_exposes_awaiting_human(conn, seed, reason):
    """The read model calls the shared predicate and exposes its result."""
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    task = tasks_service.get(conn, "T1")
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == reason


def test_acceptance_signal_is_gated_by_feature_flag(conn):
    """#293: flag off keeps the ordinary decision reason and hides the label."""
    config.ACCEPTANCE_STEP_ENABLED = False
    _seed_s8(conn)
    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is True
    assert result.reason == "decision"
    assert human_wait.pending_acceptance_packets(conn) == []


def test_pending_acceptance_packets_expose_accepts_task_when_enabled(conn):
    config.ACCEPTANCE_STEP_ENABLED = True
    _seed_s8(conn)
    packets = human_wait.pending_acceptance_packets(conn)
    assert len(packets) == 1
    assert packets[0]["accepts_task"] is True


def test_pending_decision_packets_hide_accepts_task_when_flag_off(conn):
    config.ACCEPTANCE_STEP_ENABLED = False
    _seed_s8(conn)
    packets = human_wait.pending_decision_packets(conn)
    assert len(packets) == 1
    assert packets[0]["accepts_task"] is False


@pytest.mark.parametrize("seed,reason", SIGNAL_CASES)
def test_task_list_uses_batched_predicate(conn, seed, reason):
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    tasks = tasks_service.list_all(conn)
    by_id = {t["id"]: t for t in tasks}
    assert by_id["T1"]["awaiting_human"] is True
    assert by_id["T1"]["awaiting_human_reason"] == reason


# ---------------------------------------------------------------------------
# Negative cases: no signal -> no derived wait.
# ---------------------------------------------------------------------------

def _seed_n1(conn):
    """Running workflow with ordinary pending/running work."""
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="running")
    _step(conn, step_id="S2", status="pending")


def _seed_n2(conn):
    """Board still in progress / changes requested -> role rework, not human."""
    _task(conn)
    _workflow(conn, status="done")
    _board(conn, status="in_progress")
    _finding(conn, status="submitted")


def _seed_n3(conn):
    """Open child/delegation task is not a human wait."""
    _task(conn); _workflow(conn)
    conn.execute(
        "INSERT INTO tasks (id, title, status, parent_id, type, scope_paths_json, "
        "acceptance_json, created_at, updated_at) "
        "VALUES ('T-CHILD','c','in_progress','T1','delegation','[]','[]',?,?)",
        (OLD, OLD))
    conn.commit()


def _seed_n4(conn):
    """review_rejected_at set, rework in progress -> no derived wait."""
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="running")
    conn.execute("UPDATE tasks SET review_rejected_at=? WHERE id='T1'", (OLD,))
    conn.commit()


def _seed_n5(conn):
    """Terminated workflow with an orphaned pending packet is not actionable."""
    _task(conn)
    _workflow(conn, status="terminated")
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


def _seed_n6(conn):
    """in_review is already task-level review, not derived human wait."""
    _task(conn, status="in_review"); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)


def _seed_n7(conn):
    """Done task with leftover waiting row."""
    _task(conn, status="done"); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")


NEGATIVE_CASES = [
    pytest.param(_seed_n1, id="N1-automatic-work-remains"),
    pytest.param(_seed_n2, id="N2-board-in-progress"),
    pytest.param(_seed_n3, id="N3-open-child-task"),
    pytest.param(_seed_n4, id="N4-review-rejected-rework"),
    pytest.param(_seed_n5, id="N5-terminated-orphan-packet"),
    pytest.param(_seed_n6, id="N6-task-in-review"),
    pytest.param(_seed_n7, id="N7-task-done"),
]


@pytest.mark.parametrize("seed", NEGATIVE_CASES)
def test_no_derived_wait_for_negative_cases(conn, seed):
    seed(conn)
    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is False
    assert result.reason is None
    task = tasks_service.get(conn, "T1")
    assert task["awaiting_human"] is False
    assert task["awaiting_human_reason"] is None


def test_only_latest_workflow_is_considered(conn):
    """An older running workflow's pending packet must not leak."""
    _task(conn)
    _workflow(conn, wid="W-old", status="running")
    _step(conn, wid="W-old", step_id="S-old", status="running", kind="decision")
    _packet(conn, pid="P-old", wid="W-old", step_id="S-old")
    _workflow(conn, wid="W-new", status="done")

    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is False


def test_archived_task_is_not_waiting(conn):
    _task(conn, archived_at=OLD); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).awaiting is False


def test_findings_wait_does_not_require_running_workflow(conn):
    """S7 is final-review scoped and applies after the workflow finished."""
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).reason == "findings"


def test_findings_wait_is_not_derived_before_final_review(conn):
    """Collection/in_progress is not actionable; S7 only fires at in_review."""
    _task(conn, status="in_progress")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).awaiting is False
    assert human_wait.completed_boards_with_submitted_findings(
        conn, task_ids=["T1"]) == []


def test_board_without_pending_findings_is_not_waiting(conn):
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="confirmed")
    _finding(conn, fid="F2", status="false_positive")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).awaiting is False


def test_session_wait_surfaces_summary_for_non_gating_submitted_findings(conn):
    """Low/info still need final-summary confirmation but never gate review."""
    from anvil.services import findings as findings_service

    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn, status="completed")
    _finding(conn, status="submitted", severity="low")
    _finding(conn, fid="F2", status="submitted", severity="info")

    assert [b["task_id"] for b in
            human_wait.completed_boards_with_submitted_findings(
                conn, task_ids=["T1"])] == ["T1"]
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).reason == "findings"
    assert findings_service.task_review_blockers(
        conn, "T1", require_decided=True) == []


def test_session_wait_still_gates_on_high_and_medium_core(conn):
    from anvil.services import findings as findings_service

    _task(conn, status="in_review")
    conn.execute("UPDATE tasks SET issue_board_enabled=1 WHERE id='T1'")
    conn.commit()
    _workflow(conn, status="done")
    _board(conn, status="completed")
    _finding(conn, status="submitted", severity="medium",
             risk_type="logic_flaw")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).reason == "findings"
    assert findings_service.task_review_blockers(
        conn, "T1", require_decided=True) == []

    # Linking a core deliverable makes the medium finding gating.
    conn.execute(
        "INSERT INTO task_deliverables "
        "(id,task_id,kind,title,ref,digest,finding_id,created_at,updated_at) "
        "VALUES ('D1','T1','file','core','reports/x.txt',?,'F1',?,?)",
        ("0" * 64, OLD, OLD))
    conn.commit()
    blockers = findings_service.task_review_blockers(
        conn, "T1", require_decided=True)
    assert [b["code"] for b in blockers] == ["findings_not_decided"]


# ---------------------------------------------------------------------------
# Workflow-level predicate + signal selection (reconcile keeps its subset).
# ---------------------------------------------------------------------------

def test_workflow_predicate_sees_all_workflow_signals(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)
    result = human_wait.workflow_awaiting_human(conn, "W1", "T1")
    assert result.awaiting is True
    assert result.reason == "decision"
    assert result.workflow_id == "W1"


def test_reconcile_signal_subset_sees_pending_packets(conn):
    """#288: reconcile must also honour pending decision packets."""
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)
    result = human_wait.workflow_awaiting_human(
        conn, "W1", "T1", signals=human_wait.RECONCILE_SIGNALS)
    assert result.awaiting is True
    assert result.reason == "decision"


@pytest.mark.parametrize("seed,reason", [
    pytest.param(_seed_s2, "gate", id="gate"),
    pytest.param(_seed_s4, "mention", id="suspended"),
    pytest.param(_seed_s5, "slice_decision", id="slice"),
    pytest.param(_seed_s6, "mention", id="legacy"),
])
def test_reconcile_signal_subset_still_sees_legacy_waits(conn, seed, reason):
    seed(conn)
    result = human_wait.workflow_awaiting_human(
        conn, "W1", "T1", signals=human_wait.RECONCILE_SIGNALS)
    assert result.awaiting is True
    assert result.reason == reason


def test_workflow_predicate_does_not_exempt_finished_task(conn):
    _task(conn, status="done"); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")
    assert human_wait.workflow_awaiting_human(
        conn, "W1", "T1").awaiting is False


@pytest.mark.parametrize("seed,reason", SIGNAL_CASES)
def test_scalar_and_batch_folds_agree_for_every_signal(conn, seed, reason):
    """Both entry points must fold the same catalogue for every signal."""
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    tasks = tasks_service.list_all(conn)
    by_id = {t["id"]: t for t in tasks}
    single = human_wait.task_awaiting_human(conn, by_id["T1"])
    batch = human_wait.task_awaiting_human_batch(conn, tasks)["T1"]
    assert (batch.awaiting, batch.reason, batch.signal) == (
        single.awaiting, single.reason, single.signal)


def test_batch_matches_single_task_result(conn):
    _task(conn, tid="T-decision"); _workflow(conn, wid="W-dec", tid="T-decision")
    _step(conn, wid="W-dec", status="running", kind="decision")
    _packet(conn, wid="W-dec", task_id="T-decision")

    _task(conn, tid="T-findings", status="in_review")
    _workflow(conn, wid="W-fin", tid="T-findings", status="done")
    _board(conn, "T-findings")
    _finding(conn, fid="F-fin", task_id="T-findings", status="submitted")

    _task(conn, tid="T-idle"); _workflow(conn, wid="W-idle", tid="T-idle")

    tasks = tasks_service.list_all(conn)
    batch = human_wait.task_awaiting_human_batch(conn, tasks)
    by_id = {t["id"]: t for t in tasks}
    for tid in ("T-decision", "T-findings", "T-idle"):
        single = human_wait.task_awaiting_human(conn, by_id[tid])
        assert batch[tid].awaiting == single.awaiting
        assert batch[tid].reason == single.reason


def _count_batch_queries(conn, tasks) -> int:
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        human_wait.task_awaiting_human_batch(conn, tasks)
    finally:
        conn.set_trace_callback(None)
    return len(statements)


def test_batch_query_count_does_not_grow_with_idle_tasks(conn):
    """The batched fold must stay grouped, not issue one query per idle task."""
    _task(conn, tid="T-0"); _workflow(conn, wid="W-0", tid="T-0")
    baseline = _count_batch_queries(conn, tasks_service.list_all(conn))

    for i in range(1, 6):
        _task(conn, tid=f"T-{i}")
        _workflow(conn, wid=f"W-{i}", tid=f"T-{i}")
    many = tasks_service.list_all(conn)

    assert _count_batch_queries(conn, many) == baseline


# ---------------------------------------------------------------------------
# The catalogue is the single fold: ids, precedence, scope and reconcile are
# declared once and consumed by both entry points.
# ---------------------------------------------------------------------------

def test_signal_table_is_internally_consistent():
    ids = [s.id for s in human_wait.SIGNALS]
    assert len(ids) == len(set(ids))
    assert [s.precedence for s in human_wait.SIGNALS] == list(range(len(ids)))
    assert human_wait.ALL_SIGNALS == frozenset(ids)
    assert human_wait.RECONCILE_SIGNALS == frozenset(
        s.id for s in human_wait.SIGNALS if s.reconcile)
    # Findings is the only task-scoped signal; every workflow signal is
    # eligible for reconcile, so a new one cannot be silently omitted.
    assert human_wait.RECONCILE_SIGNALS == frozenset(
        s.id for s in human_wait.SIGNALS if s.scope == "workflow")


def test_evaluate_returns_nothing_for_an_empty_id_list(conn):
    assert human_wait.evaluate_workflow_signals(conn, []) == {}
    assert human_wait.evaluate_task_signals(conn, []) == {}


def test_acceptance_outranks_a_generic_decision_packet(conn):
    config.ACCEPTANCE_STEP_ENABLED = True
    _task(conn)
    _workflow(conn, definition=ACCEPTS_TASK_DEF)
    _step(conn, step_id="S1", status="running", kind="decision")
    _step(conn, step_id="S2", status="running", kind="decision")
    _packet(conn, pid="P-accept", step_id="S1")
    _packet(conn, pid="P-plain", step_id="S2")

    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).signal == "acceptance"
    batch = human_wait.task_awaiting_human_batch(
        conn, tasks_service.list_all(conn))
    assert batch["T1"].signal == "acceptance"


def test_gate_outranks_a_pending_slice_decision(conn):
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="submitted", gate=1)
    _slice_decision(conn)

    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).signal == "gate"
    batch = human_wait.task_awaiting_human_batch(
        conn, tasks_service.list_all(conn))
    assert batch["T1"].signal == "gate"


def test_running_workflow_signal_outranks_task_findings(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)
    _board(conn)
    _finding(conn, status="submitted")

    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).signal == "decision_packet"
    batch = human_wait.task_awaiting_human_batch(
        conn, tasks_service.list_all(conn))
    assert batch["T1"].signal == "decision_packet"


def test_s6_signal_clears_on_in_scope_human_activity(conn):
    """S6 delegates to the lifecycle: an in-scope human comment answers it."""
    _seed_s6(conn)
    result = human_wait.task_awaiting_human(conn, _task_model(conn))
    assert result.awaiting is True and result.reason == "mention"

    _human_activity(conn, step_id="S1")

    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).awaiting is False


def test_s6_signal_ignores_out_of_scope_human_activity(conn):
    """A human action in a sibling slice must not release this slice's wait."""
    _seed_s6(conn)
    _human_activity(conn, step_id="S2")

    result = human_wait.task_awaiting_human(conn, _task_model(conn))

    assert result.awaiting is True
    assert result.reason == "mention"


def test_acceptance_step_without_pending_packet_is_not_waiting(conn):
    """S8 only fires when the acceptance step actually waits on a human."""
    _task(conn)
    _workflow(conn, definition=ACCEPTS_TASK_DEF)
    _step(conn, status="running", kind="decision")
    assert human_wait.task_awaiting_human(
        conn, _task_model(conn)).awaiting is False


# ---------------------------------------------------------------------------
# Existing callers stay on the shared predicate.
# ---------------------------------------------------------------------------

def test_reconcile_still_exempts_suspended_waiting_human(conn):
    from anvil.services import reconcile

    _task(conn); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")
    assert reconcile._workflow_waiting_human(conn, "W1", "T1") is True


def test_reconcile_exempts_pending_packets(conn):
    """#288: a workflow waiting on a pending_human packet is not stale."""
    from anvil.services import reconcile

    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)
    assert reconcile._workflow_waiting_human(conn, "W1", "T1") is True


def _finding_cards(conn):
    return [i for i in collect_inbox(conn)["items"]
            if i["kind"] in ("finding", "finding_board")]


def test_inbox_board_is_one_card_only_when_task_in_review(conn):
    """Completed board + pending submitted finding = exactly one board card.

    An ``in_progress`` task has no human action yet (#289); once it enters
    ``in_review`` the single ``finding_board`` card is the confirmation gate.
    Individual findings are confirmed inside the board, so no per-finding
    ``finding_item`` card may duplicate it.
    """
    _task(conn, status="in_progress")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")

    assert _finding_cards(conn) == []

    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    items = _finding_cards(conn)
    assert [i["id"] for i in items] == ["finding:T1"]
    assert items[0]["kind"] == "finding_board"
    assert items[0]["object_type"] == "finding_board"
    assert items[0]["task_id"] == "T1"
    assert items[0]["meta"]["finding_pending"] == 1
    # Exactly one card: the board replaces the per-finding duplicate.
    assert not any(i["object_type"] == "finding" for i in items)


def test_inbox_board_card_hidden_for_archived_or_done_task(conn):
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")

    conn.execute("UPDATE tasks SET archived_at=? WHERE id='T1'", (OLD,))
    conn.commit()
    assert _finding_cards(conn) == []

    conn.execute(
        "UPDATE tasks SET archived_at=NULL, status='done' WHERE id='T1'")
    conn.commit()
    assert _finding_cards(conn) == []


def test_inbox_legacy_task_without_board_summarizes_only_at_final_review(conn):
    """v1.87.7: no per-finding cards; one summary card at final review."""
    _task(conn, status="in_progress")
    _finding(conn, status="submitted")

    assert _finding_cards(conn) == []

    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    items = _finding_cards(conn)
    assert [i["id"] for i in items] == ["finding:T1"]
    assert items[0]["kind"] == "finding_board"
    assert items[0]["object_type"] == "finding_board"
    assert items[0]["meta"]["finding_pending"] == 1
    assert items[0]["meta"]["legacy"] is True


def test_inbox_finding_item_hidden_for_reopened_or_changes_requested(conn):
    """Reopened boards / changes_requested findings are role rework, not a wait."""
    _task(conn, status="in_progress")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, fid="F-sub", status="submitted")
    _finding(conn, fid="F-rework", status="changes_requested")

    # A completed board with a finding still in changes_requested is role
    # rework, not a human confirmation wait.
    assert _finding_cards(conn) == []

    # Reopened board (completed_at cleared) with only a submitted finding is
    # likewise out of the waiting list.
    conn.execute("UPDATE task_findings SET status='submitted' WHERE id='F-rework'")
    conn.execute(
        "UPDATE task_finding_boards SET status='in_progress', completed_at=NULL "
        "WHERE task_id='T1'")
    conn.commit()
    assert _finding_cards(conn) == []


def test_completed_board_wait_ignores_archived_and_terminal_tasks(conn):
    """The shared S7 query protects every caller from stale terminal rows."""
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")
    assert [b["task_id"] for b in
            human_wait.completed_boards_with_submitted_findings(
                conn, task_ids=["T1"])] == ["T1"]

    conn.execute("UPDATE tasks SET archived_at=? WHERE id='T1'", (OLD,))
    conn.commit()
    assert human_wait.completed_boards_with_submitted_findings(
        conn, task_ids=["T1"]) == []

    conn.execute(
        "UPDATE tasks SET archived_at=NULL, status='done' WHERE id='T1'")
    conn.commit()
    assert human_wait.completed_boards_with_submitted_findings(
        conn, task_ids=["T1"]) == []


def test_inbox_gate_and_decision_items_still_surface(conn):
    from anvil.services import inbox

    _task(conn); _workflow(conn)
    _step(conn, step_id="G1", status="submitted", gate=1, kind="task")
    _step(conn, step_id="D1", status="submitted", kind="decision")
    _packet(conn, pid="PD1", step_id="D1")

    items = collect_inbox(conn)["items"]
    kinds = {i["id"]: i["kind"] for i in items}
    assert kinds.get("gate:W1:G1") == "gate"
    assert kinds.get("decision:W1:D1") == "decision"


def test_inbox_acceptance_decision_makes_completion_consequence_clear(conn):
    """#292: the acceptance packet copy says passing closes the task."""
    from anvil.services import inbox

    config.ACCEPTANCE_STEP_ENABLED = True
    _seed_s8(conn)
    items = [i for i in collect_inbox(conn)["items"] if i["kind"] == "decision"]
    assert len(items) == 1
    item = items[0]
    assert "最终验收" in item["title"]
    assert "通过即结项" in item["title"]
    assert "通过即结项" in item["detail"]
    assert item["meta"]["accepts_task"] is True


# ---------------------------------------------------------------------------
# Stable HITL wait anchor: mutable run.started_at / resume must not move it.
# ---------------------------------------------------------------------------

def _advance_run_started_at(conn, run_id="R-legacy", *, seconds=30):
    from anvil.util import now_iso
    from datetime import datetime, timezone, timedelta

    stamp = (datetime.now(timezone.utc)
             + timedelta(seconds=seconds)).isoformat()
    conn.execute("UPDATE runs SET started_at=? WHERE id=?", (stamp, run_id))
    conn.commit()
    return stamp


def test_waiting_survives_run_started_at_rotation_after_unanswered_mention(conn):
    """Resume/spawn rotates started_at; the unanswered @human wait must stay."""
    _task(conn); _workflow(conn)
    _human_mention(conn)

    stamp = _advance_run_started_at(conn)

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1", since=stamp) is True


def test_waiting_survives_legacy_unflagged_mention_after_since_advances(conn):
    """Pre-upgrade rows without anchor flags still surface an existing wait."""
    _task(conn); _workflow(conn)
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, step_id) VALUES ('T1','dev','mention',?,?, 'S1')",
        (json.dumps({"target": "human", "message": "历史等待确认"}), OLD))
    conn.commit()

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1", since=NOW) is True


def test_answered_older_mention_stays_settled_after_resume(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)
    _human_activity(conn, step_id="S1", ts=(
        datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())
    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is False

    stamp = _advance_run_started_at(conn)
    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1", since=stamp) is False


def test_human_reply_then_new_human_mention_starts_a_new_wait(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)
    tasks_service.comment(conn, "T1", "human", "同意")
    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is False

    tasks_service.mention(
        conn, "T1", "dev", "human", "还有一处需要确认", step_id="S1",
        run_id="R-legacy", need_reply=True, park=True)
    stamp = _advance_run_started_at(conn)

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1", since=stamp) is True


def test_non_human_mention_by_waiting_role_does_not_clear_human_wait(conn):
    """A role-to-role mention is newer but is not the @human wait anchor."""
    _task(conn); _workflow(conn)
    _human_mention(conn)

    tasks_service.mention(
        conn, "T1", "dev", "tester", "请复核这一步", step_id="S1",
        run_id="R-legacy")

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is True


def test_nonparking_notice_between_blocking_ask_and_reply_keeps_wait(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)

    tasks_service.mention(
        conn, "T1", "dev", "human", "进度通知：仍在等待", step_id="S1",
        run_id="R-legacy", notify=True)

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is True

    _human_activity(conn, step_id="S1", ts=(
        datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())
    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is False


def test_withdrawn_latest_mention_falls_back_to_older_open_wait(conn):
    """The anchor is the newest *unresolved* parked @human mention."""
    _task(conn); _workflow(conn)
    _human_mention(conn)

    tasks_service.mention(
        conn, "T1", "dev", "human", "补充通知", step_id="S1",
        run_id="R-legacy", park=True)
    latest_id = int(conn.execute(
        "SELECT id FROM activities WHERE kind='mention' ORDER BY id DESC "
        "LIMIT 1").fetchone()["id"])
    tasks_service.withdraw_mention(conn, latest_id, actor="dev")

    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", step_id="S1") is True
