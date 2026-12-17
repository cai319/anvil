"""Task readiness service: phase matrix and blocker order.

Service-layer tests only. ``evaluate_task_readiness`` is read-only: every test
calls it inside the fixture transaction and never commits on its behalf.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services.task_readiness import (
    ReadinessPhase,
    TaskReadiness,
    evaluate_task_readiness,
)
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "readiness.db"))
    yield c
    c.close()


def _task(conn, tid="T1", *, status="in_progress", board=False, reviewers=()):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "t", status, 1 if board else 0, now, now),
    )
    for role in reviewers:
        conn.execute(
            "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (tid, role, "human", now))
    conn.commit()


def _workflow(conn, wid, tid="T1", *, status="running", created_at=None,
              definition=None):
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status,
         created_at or now, now),
    )
    conn.commit()


def _step(conn, wid, sid, *, status="pending", role="dev"):
    now = now_iso()
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (wid, sid, sid, role, status, now),
    )
    conn.commit()


def _slice(conn, wid, sid, *, step_id=None, status="pending"):
    now = now_iso()
    conn.execute(
        "INSERT INTO workflow_slices (id,workflow_id,slice_id,step_id,"
        "logical_step_id,slice_kind,title,role_slug,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,'flat',?,'dev',?,?,?)",
        (f"{wid}:{sid}", wid, sid, step_id or sid, step_id or sid,
         sid, status, now, now),
    )
    conn.commit()


def _child(conn, cid, parent="T1", *, status="todo", type_="delegation",
           parent_workflow_id=None):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,parent_workflow_id,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (cid, "child", status, type_, parent, parent_workflow_id, now, now),
    )
    conn.commit()


def _board(conn, tid="T1", *, status="in_progress"):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
        "VALUES (?,?,?,?)",
        (tid, status, now, now),
    )
    conn.commit()


def _finding(conn, fid, tid="T1", *, status="submitted"):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_findings (id,task_id,author_role,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, now, now),
    )
    conn.commit()


def _codes(readiness: TaskReadiness) -> list[str]:
    return [blocker.code for blocker in readiness.blockers]


def test_missing_task_reports_task_missing_for_every_phase(conn):
    for phase in ReadinessPhase:
        readiness = evaluate_task_readiness(conn, "missing", phase)

        assert readiness.phase is phase
        assert readiness.ready is False
        assert _codes(readiness) == ["task_missing"]
        assert readiness.blockers[0].message == "task missing not found"
        assert readiness.blockers[0].evidence == {"task_id": "missing"}


@pytest.mark.parametrize("status", ["todo", "in_progress"])
def test_enter_review_ready_when_task_active_and_unobstructed(conn, status):
    _task(conn, status=status)

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True
    assert readiness.blockers == ()


@pytest.mark.parametrize("status", ["in_review", "done", "closed"])
def test_enter_review_blocks_when_task_not_in_progress(conn, status):
    _task(conn, status=status)

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["task_not_in_progress"]
    assert readiness.blockers[0].message == "task T1 is not in progress"
    assert readiness.blockers[0].evidence == {"task_id": "T1", "status": status}


def test_enter_review_ignores_board_when_disabled(conn):
    _task(conn, board=False)
    _board(conn, status="in_progress")
    _finding(conn, "F1", status="submitted")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


def test_enter_review_blocks_when_board_incomplete(conn):
    _task(conn, board=True, reviewers=("reviewer",))
    _board(conn, status="in_progress")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["issue_board_not_completed"]
    assert readiness.blockers[0].message == (
        "issue board is not completed; finish all findings and mark the board "
        "complete before approving the task")
    assert readiness.blockers[0].evidence["task_id"] == "T1"
    assert readiness.blockers[0].evidence["board_status"] == "in_progress"


@pytest.mark.parametrize("with_board_row", [True, False])
def test_empty_board_without_reviewers_auto_passes_both_phases(
        conn, with_board_row):
    """v1.87.7: empty board + no reviewer never deadlocks either phase."""
    _task(conn, status="in_progress", board=True)
    if with_board_row:
        _board(conn, status="in_progress")

    assert evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ENTER_REVIEW).ready is True
    assert evaluate_task_readiness(
        conn, "T1", ReadinessPhase.FINAL_REVIEW).ready is True


def test_empty_board_with_reviewer_blocks_until_reviewer_completes(conn):
    _task(conn, board=True, reviewers=("reviewer",))
    _board(conn, status="in_progress")

    assert _codes(evaluate_task_readiness(
        conn, "T1", ReadinessPhase.FINAL_REVIEW)) == [
            "issue_board_not_completed"]


def test_enter_review_allows_submitted_findings(conn):
    """Entering review is a human hand-off: submitted findings may await decision."""
    _task(conn, board=True)
    _board(conn, status="completed")
    _finding(conn, "F1", status="submitted")
    _workflow(conn, "W1", status="done")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


def test_final_review_requires_every_finding_decided(conn):
    _task(conn, board=True)
    _board(conn, status="completed")
    _finding(conn, "F1", status="submitted")
    _finding(conn, "F2", status="confirmed")
    _finding(conn, "F3", status="false_positive")
    _workflow(conn, "W1", status="done")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert _codes(readiness) == ["findings_not_decided"]
    assert readiness.blockers[0].message == (
        "issue board still has unconfirmed findings (submitted=1); confirm or "
        "mark them false-positive before approving the task")
    assert readiness.blockers[0].evidence["pending"]["submitted"] == 1
    assert readiness.blockers[0].evidence["pending_count"] == 1


def test_final_review_ready_when_board_and_findings_are_decided(conn):
    _task(conn, board=True)
    _board(conn, status="completed")
    _finding(conn, "F1", status="confirmed")
    _finding(conn, "F2", status="false_positive")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert readiness.ready is True


def test_final_review_blocks_when_board_incomplete(conn):
    _task(conn, board=True, reviewers=("reviewer",))
    _board(conn, status="in_progress")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert _codes(readiness) == ["issue_board_not_completed"]


def test_enter_review_pending_child_without_workflow_is_unscoped(conn):
    _task(conn)
    _child(conn, "C1", status="todo")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["pending_child"]
    assert readiness.blockers[0].message == (
        "task T1 still has open child task C1; finish or close it before final review")
    assert readiness.blockers[0].evidence == {
        "task_id": "T1", "child_task_id": "C1", "child_status": "todo",
        "workflow_id": None,
    }


def test_enter_review_pending_child_is_scoped_to_latest_workflow(conn):
    _task(conn)
    _workflow(conn, "W1", status="done", created_at="2026-01-02T00:00:00+00:00")
    _child(conn, "C1", parent_workflow_id="W1")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["pending_child"]
    assert readiness.blockers[0].evidence["workflow_id"] == "W1"


def test_enter_review_ignores_child_of_another_execution(conn):
    _task(conn)
    _workflow(conn, "W1", status="done", created_at="2026-01-02T00:00:00+00:00")
    _child(conn, "C1", parent_workflow_id="W2")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


@pytest.mark.parametrize("child_status", ["done", "closed"])
def test_enter_review_ignores_finished_children(conn, child_status):
    _task(conn)
    _child(conn, "C1", status=child_status)

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


def test_enter_review_ignores_dispatch_children(conn):
    _task(conn)
    _child(conn, "C1", status="todo", type_="dispatch")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


def test_enter_review_no_workflow_has_no_workflow_blocker(conn):
    _task(conn)

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert readiness.ready is True


def test_enter_review_blocks_when_latest_workflow_not_done(conn):
    _task(conn)
    _workflow(conn, "W1", status="terminated")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["workflow_not_done"]
    assert readiness.blockers[0].message == "workflow W1 is not done"
    assert readiness.blockers[0].evidence == {
        "task_id": "T1", "workflow_id": "W1", "status": "terminated",
    }


def test_enter_review_latest_workflow_is_the_deciding_one(conn):
    _task(conn)
    _workflow(conn, "W0", status="done", created_at="2026-01-01T00:00:00+00:00")
    _workflow(conn, "W1", status="terminated",
              created_at="2026-01-02T00:00:00+00:00")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["workflow_not_done"]
    assert readiness.blockers[0].evidence["workflow_id"] == "W1"


def test_final_review_blocks_on_running_workflow(conn):
    _task(conn)
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert _codes(readiness) == ["workflow_running"]
    assert readiness.blockers[0].message == (
        "task T1 still has a running workflow W1; "
        "terminate it before final review")
    assert readiness.blockers[0].evidence == {
        "task_id": "T1", "workflow_id": "W1", "status": "running",
    }


def test_final_review_excludes_the_given_workflow(conn):
    _task(conn)
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.FINAL_REVIEW, exclude_workflow_id="W1")

    assert readiness.ready is True


def test_final_review_exclusion_only_skips_the_named_workflow(conn):
    _task(conn)
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.FINAL_REVIEW, exclude_workflow_id="W-other")

    assert _codes(readiness) == ["workflow_running"]
    assert readiness.blockers[0].evidence["workflow_id"] == "W1"


def test_final_review_does_not_check_task_status(conn):
    _task(conn, status="done")
    _workflow(conn, "W1", status="done")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert readiness.ready is True


def test_acceptance_excludes_current_workflow_and_accepts_task_step(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, "W1", status="running",
              definition={"steps": [{"id": "S1", "accepts_task": True}]})
    _step(conn, "W1", "S1", status="pending")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE,
        workflow_id="W1", exclude_workflow_id="W1")

    assert readiness.ready is True


def test_acceptance_siblings_fall_back_when_slices_lag_steps(conn, monkeypatch):
    """A stale Slice mirror must not unblock acceptance: fall back to steps."""
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, "W1", status="running",
              definition={"steps": [{"id": "S3", "accepts_task": True}]})
    _step(conn, "W1", "S1", status="approved")
    _step(conn, "W1", "S2", status="approved")
    _step(conn, "W1", "S3", status="pending")
    _slice(conn, "W1", "S1", status="running")
    _slice(conn, "W1", "S2", status="approved")
    _slice(conn, "W1", "S3", status="pending")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE,
        workflow_id="W1", exclude_workflow_id="W1")

    assert _codes(readiness) == []


def test_acceptance_siblings_use_canonical_slices_without_step_rows(
        conn, monkeypatch):
    """Converted v5 rows keep readiness truthful after workflow_steps removal."""
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, "W1", status="running",
              definition={"steps": [{"id": "S3", "accepts_task": True}]})
    _slice(conn, "W1", "S1", status="running")
    _slice(conn, "W1", "S2", status="approved")
    _slice(conn, "W1", "S3", status="pending")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE,
        workflow_id="W1", exclude_workflow_id="W1")

    assert _codes(readiness) == ["sibling_steps_incomplete"]
    assert "S1 (running)" in readiness.blockers[0].message


def test_acceptance_reports_incomplete_sibling_steps(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, "W1", status="running",
              definition={"steps": [{"id": "S3", "accepts_task": True}]})
    _step(conn, "W1", "S1", status="pending")
    _step(conn, "W1", "S2", status="approved")
    _step(conn, "W1", "S3", status="pending")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE,
        workflow_id="W1", exclude_workflow_id="W1")

    assert _codes(readiness) == ["sibling_steps_incomplete"]
    assert readiness.blockers[0].message == (
        "workflow still has incomplete steps: S1 (pending)")
    assert readiness.blockers[0].evidence == {
        "workflow_id": "W1",
        "steps": [{"step_id": "S1", "status": "pending"}],
    }


def test_acceptance_treats_skipped_steps_as_done(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, "W1", status="running")
    _step(conn, "W1", "S1", status="skipped")
    _step(conn, "W1", "S2", status="approved")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE,
        workflow_id="W1", exclude_workflow_id="W1")

    assert readiness.ready is True


def test_acceptance_blocks_on_current_workflow_without_exclusion(conn):
    _task(conn)
    _workflow(conn, "W1", status="running")
    _step(conn, "W1", "S1", status="approved")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE, workflow_id="W1")

    assert _codes(readiness) == ["workflow_running"]
    assert readiness.blockers[0].evidence["workflow_id"] == "W1"


def test_enter_review_blocker_order(conn):
    _task(conn, status="in_review", board=True, reviewers=("reviewer",))
    _board(conn, status="in_progress")
    _child(conn, "C1")
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == [
        "task_not_in_progress", "pending_child",
        "issue_board_not_completed", "workflow_not_done",
    ]


def test_final_review_blocker_order(conn):
    _task(conn, board=True, reviewers=("reviewer",))
    _board(conn, status="in_progress")
    _child(conn, "C1")
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.FINAL_REVIEW)

    assert _codes(readiness) == [
        "workflow_running", "pending_child", "issue_board_not_completed",
    ]


def test_acceptance_blocker_order(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn, board=True)
    _board(conn, status="completed")
    _finding(conn, "F1", status="submitted")
    _child(conn, "C1")
    _workflow(conn, "W1", status="running")
    _step(conn, "W1", "S1", status="pending")

    readiness = evaluate_task_readiness(
        conn, "T1", ReadinessPhase.ACCEPTANCE, workflow_id="W1")

    assert _codes(readiness) == [
        "workflow_running", "pending_child",
        "findings_not_decided", "sibling_steps_incomplete",
    ]


def test_task_readiness_is_registered_as_a_lazy_service_module():
    import anvil.services as services

    assert "task_readiness" in services.__all__
    assert callable(services.task_readiness.evaluate_task_readiness)
