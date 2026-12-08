"""Task readiness service: phase matrix, blocker order, and old-predicate parity.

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


def _task(conn, tid="T1", *, status="in_progress", board=False):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "t", status, 1 if board else 0, now, now),
    )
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
    _task(conn, board=True)
    _board(conn, status="in_progress")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == ["issue_board_not_completed"]
    assert readiness.blockers[0].message == (
        "issue board is not completed; finish all findings and mark the board "
        "complete before approving the task")
    assert readiness.blockers[0].evidence["task_id"] == "T1"
    assert readiness.blockers[0].evidence["board_status"] == "in_progress"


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
    _task(conn, board=True)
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
    _task(conn, status="in_review", board=True)
    _board(conn, status="in_progress")
    _child(conn, "C1")
    _workflow(conn, "W1", status="running")

    readiness = evaluate_task_readiness(conn, "T1", ReadinessPhase.ENTER_REVIEW)

    assert _codes(readiness) == [
        "task_not_in_progress", "pending_child",
        "issue_board_not_completed", "workflow_not_done",
    ]


def test_final_review_blocker_order(conn):
    _task(conn, board=True)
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


# ---- parity with the predicates R1 keeps as oracles -------------------------

_OLD_CODE_ALIASES = {"issue_board": "issue_board_not_completed"}


def test_enter_review_first_code_matches_task_review_blocker(conn):
    """ENTER_REVIEW must reproduce ``task_review_blocker``'s first code."""
    from anvil.services import workflow_review

    def assert_parity(tid: str) -> None:
        old_code = workflow_review.task_review_blocker(conn, tid)
        readiness = evaluate_task_readiness(
            conn, tid, ReadinessPhase.ENTER_REVIEW)
        new_code = _codes(readiness)[0] if readiness.blockers else None
        expected = _OLD_CODE_ALIASES.get(old_code, old_code)
        assert new_code == expected, (tid, old_code, _codes(readiness))
        assert readiness.ready is (old_code is None), tid

    assert_parity("missing")
    _task(conn, "T-todo", status="todo")
    assert_parity("T-todo")
    _task(conn, "T-active", status="in_progress")
    assert_parity("T-active")
    _task(conn, "T-review", status="in_review")
    assert_parity("T-review")
    _task(conn, "T-child")
    _child(conn, "C-child", parent="T-child")
    assert_parity("T-child")
    _task(conn, "T-board-off")
    _board(conn, "T-board-off", status="in_progress")
    _finding(conn, "F-board-off", "T-board-off", status="submitted")
    assert_parity("T-board-off")
    _task(conn, "T-board-open", board=True)
    _board(conn, "T-board-open", status="in_progress")
    assert_parity("T-board-open")
    _task(conn, "T-board-done", board=True)
    _board(conn, "T-board-done", status="completed")
    _finding(conn, "F-board-done", "T-board-done", status="submitted")
    assert_parity("T-board-done")
    _task(conn, "T-wf-open")
    _workflow(conn, "W-open", "T-wf-open", status="terminated")
    assert_parity("T-wf-open")
    _task(conn, "T-wf-done")
    _workflow(conn, "W-done", "T-wf-done", status="done")
    assert_parity("T-wf-done")
    _task(conn, "T-sibling-exec")
    _workflow(conn, "W-latest", "T-sibling-exec", status="done")
    _child(conn, "C-other-exec", parent="T-sibling-exec",
           parent_workflow_id="W-old")
    assert_parity("T-sibling-exec")


def test_final_review_parity_with_task_finalization_blockers(conn):
    """FINAL_REVIEW preserves the old predicate's blockers and readiness."""
    from anvil.services import tasks as tasks_service

    def assert_parity(tid: str, **kwargs) -> list[str]:
        old = tasks_service.task_finalization_blockers(conn, tid, **kwargs)
        readiness = evaluate_task_readiness(
            conn, tid, ReadinessPhase.FINAL_REVIEW, **kwargs)
        assert readiness.ready is (not old), (tid, old, _codes(readiness))
        assert [blocker.message for blocker in readiness.blockers] == old, tid
        return old

    _task(conn, "T-ready")
    assert assert_parity("T-ready") == []
    _task(conn, "T-running")
    _workflow(conn, "W-running", "T-running", status="running")
    assert len(assert_parity("T-running")) == 1
    assert assert_parity("T-running", exclude_workflow_id="W-running") == []
    _task(conn, "T-child")
    _child(conn, "C-final", parent="T-child")
    assert len(assert_parity("T-child")) == 1
    _task(conn, "T-board-open", board=True)
    _board(conn, "T-board-open", status="in_progress")
    assert len(assert_parity("T-board-open")) == 1
    _task(conn, "T-findings", board=True)
    _board(conn, "T-findings", status="completed")
    _finding(conn, "F-final", "T-findings", status="submitted")
    assert len(assert_parity("T-findings")) == 1
    _task(conn, "T-decided", board=True)
    _board(conn, "T-decided", status="completed")
    _finding(conn, "F-decided", "T-decided", status="confirmed")
    assert assert_parity("T-decided") == []
    _task(conn, "T-status-done", status="done")
    _workflow(conn, "W-status-done", "T-status-done", status="done")
    assert assert_parity("T-status-done") == []
    missing = assert_parity("T-missing")
    assert missing == ["task T-missing not found"]


def test_acceptance_parity_with_acceptance_readiness(conn, monkeypatch):
    """ACCEPTANCE preserves ``_acceptance_readiness`` blockers/readiness."""
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow_common, workflow_review

    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)

    def assert_parity(tid: str, wid: str) -> dict:
        wf = workflow_common.get_workflow(conn, wid)
        old = workflow_review._acceptance_readiness(conn, wf, wid)
        readiness = evaluate_task_readiness(
            conn, tid, ReadinessPhase.ACCEPTANCE,
            workflow_id=wid, exclude_workflow_id=wid)
        assert readiness.ready is old["ready"], (tid, old, _codes(readiness))
        assert [blocker.message for blocker in readiness.blockers] == old["blockers"]
        return old

    _task(conn, "T-accept-ready")
    _workflow(conn, "W-accept-ready", "T-accept-ready", status="running")
    _step(conn, "W-accept-ready", "S1", status="approved")
    _step(conn, "W-accept-ready", "S2", status="skipped")
    assert assert_parity("T-accept-ready", "W-accept-ready")["ready"] is True

    _task(conn, "T-accept-sibling")
    _workflow(conn, "W-accept-sibling", "T-accept-sibling", status="running",
              definition={"steps": [{"id": "S3", "accepts_task": True}]})
    _step(conn, "W-accept-sibling", "S1", status="pending")
    _step(conn, "W-accept-sibling", "S3", status="pending")
    old = assert_parity("T-accept-sibling", "W-accept-sibling")
    assert old["blockers"][0] == (
        "workflow still has incomplete steps: S1 (pending)")

    _task(conn, "T-accept-child")
    _workflow(conn, "W-accept-child", "T-accept-child", status="running")
    _step(conn, "W-accept-child", "S1", status="approved")
    _child(conn, "C-accept", parent="T-accept-child",
           parent_workflow_id="W-accept-child")
    assert_parity("T-accept-child", "W-accept-child")

    _task(conn, "T-accept-board", board=True)
    _workflow(conn, "W-accept-board", "T-accept-board", status="running")
    _step(conn, "W-accept-board", "S1", status="approved")
    _board(conn, "T-accept-board", status="in_progress")
    assert_parity("T-accept-board", "W-accept-board")

    _task(conn, "T-accept-findings", board=True)
    _workflow(conn, "W-accept-findings", "T-accept-findings", status="running")
    _step(conn, "W-accept-findings", "S1", status="approved")
    _board(conn, "T-accept-findings", status="completed")
    _finding(conn, "F-accept", "T-accept-findings", status="submitted")
    assert_parity("T-accept-findings", "W-accept-findings")

    # Old predicate's blocker list still has the same first sentence for the
    # task-level checks; guard against accidentally swapping task_finalization.
    _task(conn, "T-accept-status")
    _workflow(conn, "W-accept-status", "T-accept-status", status="running")
    _step(conn, "W-accept-status", "S1", status="approved")
    _child(conn, "C-accept-status", parent="T-accept-status")
    old = assert_parity("T-accept-status", "W-accept-status")
    assert old["blockers"] == [
        "task T-accept-status still has open child task C-accept-status; "
        "finish or close it before final review"]
    unexcluded = tasks_service.task_finalization_blockers(
        conn, "T-accept-status")
    assert unexcluded[0] == (
        "task T-accept-status still has a running workflow W-accept-status; "
        "terminate it before final review")
    assert unexcluded[1:] == old["blockers"]


def test_board_probe_matches_assert_ready_for_task_review_oracle(conn):
    from anvil.services import findings as findings_service
    from anvil.util import ConflictError

    def oracle_message(tid: str) -> str | None:
        try:
            findings_service.assert_ready_for_task_review(conn, tid)
        except ConflictError as exc:
            return str(exc)
        return None

    _task(conn, "T-probe-open", board=True)
    _board(conn, "T-probe-open", status="in_progress")
    assert (findings_service.task_review_blockers(
        conn, "T-probe-open", require_decided=True)[0]["message"]
        == oracle_message("T-probe-open"))

    _task(conn, "T-probe-pending", board=True)
    _board(conn, "T-probe-pending", status="completed")
    _finding(conn, "F-probe", "T-probe-pending", status="submitted")
    assert (findings_service.task_review_blockers(
        conn, "T-probe-pending", require_decided=True)[0]["message"]
        == oracle_message("T-probe-pending"))

    _task(conn, "T-probe-done", board=True)
    _board(conn, "T-probe-done", status="completed")
    _finding(conn, "F-probe-done", "T-probe-done", status="false_positive")
    assert findings_service.task_review_blockers(
        conn, "T-probe-done", require_decided=True) == []
    assert oracle_message("T-probe-done") is None


def test_enter_review_board_probe_allows_what_the_oracle_rejects(conn):
    """Intentional phase difference: entering review may await human findings."""
    from anvil.services import findings as findings_service
    from anvil.util import ConflictError

    _task(conn, "T-handoff", board=True)
    _board(conn, "T-handoff", status="completed")
    _finding(conn, "F-handoff", "T-handoff", status="submitted")

    assert findings_service.task_review_blockers(
        conn, "T-handoff", require_decided=False) == []
    with pytest.raises(ConflictError):
        findings_service.assert_ready_for_task_review(conn, "T-handoff")


def test_board_probe_ignores_disabled_boards(conn):
    from anvil.services import findings as findings_service

    _task(conn, "T-disabled", board=False)
    _board(conn, "T-disabled", status="in_progress")

    assert findings_service.task_review_blockers(
        conn, "T-disabled", require_decided=True) == []
