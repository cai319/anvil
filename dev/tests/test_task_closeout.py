"""Task closeout: one decision -> done / review / wait / recovery."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from anvil.db import connect
from anvil.services import task_closeout
from anvil.services.task_closeout import CloseoutAction
from anvil.util import jdumps, now_iso

NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


def _task(conn, tid: str = "T1", *, status: str = "in_progress",
          board: int = 0) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, issue_board_enabled, "
        "scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,'[]','[]',?,?)",
        (tid, "closeout", status, board, NOW, NOW))


def _workflow(conn, tid: str = "T1", wid: str = "W1",
              status: str = "done", definition: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, jdumps(definition or {}), status, NOW, NOW))


def _step(conn, wid: str = "W1", sid: str = "S3", *,
          role: str = "dev", status: str = "approved",
          deliverables: list[dict] | None = None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, deliverables_json, updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (wid, sid, "实现", role, status,
         jdumps(deliverables or []), NOW))


def _declare_source(conn) -> None:
    _step(conn, deliverables=[
        {"category": "source", "ref": "src/app.py", "required": True}])


def test_decide_done_when_no_final_review_needed(conn):
    _task(conn)
    _workflow(conn)

    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)

    assert outcome.action is CloseoutAction.DONE
    assert outcome.ready


def test_decide_enter_review_when_ready(conn):
    _task(conn)
    _workflow(conn)

    outcome = task_closeout.decide_closeout(conn, "T1")

    assert outcome.action is CloseoutAction.ENTER_REVIEW
    assert outcome.ready


def test_decide_ready_for_human_when_already_in_review(conn):
    _task(conn, status="in_review")
    _workflow(conn)

    outcome = task_closeout.decide_closeout(conn, "T1")

    assert outcome.action is CloseoutAction.READY_FOR_HUMAN
    assert outcome.owner == "human"


def test_pending_child_waits_without_dispatching(conn):
    _task(conn)
    _workflow(conn)
    conn.execute(
        "INSERT INTO tasks (id, title, status, parent_id, created_at, "
        "updated_at) VALUES ('C1','child','todo','T1',?,?)", (NOW, NOW))

    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)

    assert outcome.action is CloseoutAction.WAIT
    assert outcome.recovery is None


def test_missing_deliverable_routes_to_declaring_role(conn):
    _task(conn)
    _workflow(conn)
    _declare_source(conn)

    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)

    assert outcome.action is CloseoutAction.RECOVER_AGENT
    assert outcome.recovery is not None
    assert outcome.recovery.roles == ("dev",)
    assert outcome.recovery.step_ids == ("S3",)
    assert outcome.recovery.refs == ("src/app.py",)
    assert "role:dev" in outcome.owner


def test_missing_deliverable_dispatches_wake_and_does_not_move(conn):
    _task(conn)
    _workflow(conn)
    _declare_source(conn)
    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)

    moved = task_closeout.apply_closeout(conn, outcome)

    assert moved is False
    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == (
            "in_progress")
    wake = conn.execute(
        "SELECT role_slug, reason, step_id FROM wake_requests "
        "WHERE task_id='T1'").fetchone()
    assert wake["role_slug"] == "dev"
    assert wake["reason"] == "closeout.recover_deliverables"
    assert wake["step_id"] == "S3"


def test_recovery_attempts_escalate_to_platform(conn):
    _task(conn)
    _workflow(conn)
    _declare_source(conn)

    for _ in range(task_closeout.MAX_RECOVERY_ATTEMPTS):
        outcome = task_closeout.decide_closeout(
            conn, "T1", direct_done=True)
        assert outcome.action is CloseoutAction.RECOVER_AGENT
        task_closeout.apply_closeout(conn, outcome)

    exhausted = task_closeout.decide_closeout(conn, "T1", direct_done=True)
    assert exhausted.action is CloseoutAction.RECOVER_PLATFORM
    task_closeout.apply_closeout(conn, exhausted)

    row = conn.execute(
        "SELECT kind, blocking FROM human_todos "
        "WHERE object_type='task' AND object_id='T1' AND action='repair'"
    ).fetchone()
    assert row is not None
    assert row["kind"] == "l3_ops"
    assert row["blocking"] == 0


def test_findings_not_decided_is_a_human_gate(conn):
    _task(conn, board=1)
    _workflow(conn)
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES ('T1','completed','s',?,?)",
        (NOW, NOW))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES ('F1','T1','reviewer','submitted','high','injection',?,?)",
        (NOW, NOW))
    conn.commit()
    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)

    assert outcome.action is CloseoutAction.AWAIT_HUMAN
    assert outcome.owner == "human"
    codes = [b.code for b in outcome.blockers]
    assert "findings_not_decided" in codes
    # A human gate is never auto-passed or auto-materialized.
    assert outcome.recovery is None or "issue_board_not_completed" in (
        outcome.recovery.codes)
    assert task_closeout.apply_closeout(conn, outcome) is False
    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == (
            "in_progress")


def test_finalize_dispatches_deliverable_recovery(conn, monkeypatch):
    from anvil import config
    from anvil.services import workflow as wf_service

    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    _task(conn)
    _workflow(conn, status="running", definition={"steps": [
        {"id": "S3", "title": "实现", "role": "dev", "accepts_task": True}]})
    _step(conn, deliverables=[
        {"category": "source", "ref": "src/app.py", "required": True}])
    conn.commit()

    wf_service._finalize_if_done(conn, "W1")

    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == (
            "in_progress")
    wake = conn.execute(
        "SELECT role_slug, reason FROM wake_requests WHERE task_id='T1'"
    ).fetchone()
    assert wake["role_slug"] == "dev"
    assert wake["reason"] == "closeout.recover_deliverables"


def test_review_approval_returns_all_blockers_and_dispatches_recovery(conn):
    from anvil.services import tasks as tasks_service
    from anvil.util import ConflictError

    _task(conn, status="in_review", board=1)
    _workflow(conn)
    _declare_source(conn)
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES ('T1','completed','s',?,?)",
        (NOW, NOW))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES ('F1','T1','reviewer','submitted','high','injection',?,?)",
        (NOW, NOW))
    conn.commit()

    with pytest.raises(ConflictError) as exc:
        tasks_service.review(conn, "T1", approve=True)

    text = str(exc.value)
    assert "findings_not_decided" in text
    assert "deliverables_missing" in text
    wake = conn.execute(
        "SELECT role_slug FROM wake_requests WHERE task_id='T1' "
        "AND reason='closeout.recover_deliverables'").fetchone()
    assert wake is not None and wake["role_slug"] == "dev"


def test_blocker_summary_lists_every_blocker(conn):
    _task(conn, board=1)
    _workflow(conn)
    _declare_source(conn)
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES ('T1','completed','s',?,?)",
        (NOW, NOW))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES ('F1','T1','reviewer','submitted','high','injection',?,?)",
        (NOW, NOW))
    conn.commit()

    outcome = task_closeout.decide_closeout(conn, "T1", direct_done=True)
    summary = task_closeout.blocker_summary(outcome)

    assert "findings_not_decided" in summary
    assert "deliverables_missing" in summary


# ---------------------------------------------------------------------------
# v1.87.7: empty auto-pass + no-reviewer human-resolvable closeout
# ---------------------------------------------------------------------------

def test_empty_board_without_reviewers_auto_passes_closeout(conn):
    _task(conn, tid="T-EMPTY", status="in_review", board=1)
    _workflow(conn, tid="T-EMPTY", wid="W-EMPTY")
    conn.commit()

    outcome = task_closeout.decide_closeout(conn, "T-EMPTY")

    assert outcome.action is CloseoutAction.READY_FOR_HUMAN
    assert outcome.ready


def test_empty_board_without_reviewers_auto_passes_direct_done(conn):
    _task(conn, tid="T-EMPTY-DONE", status="in_progress", board=1)
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, updated_at) "
        "VALUES ('T-EMPTY-DONE','in_progress',?,?)", (NOW, NOW))
    conn.commit()

    outcome = task_closeout.decide_closeout(
        conn, "T-EMPTY-DONE", direct_done=True)

    assert outcome.action is CloseoutAction.DONE
    assert outcome.ready


def test_empty_board_with_reviewer_still_blocks_closeout(conn):
    _task(conn, tid="T-EMPTY-REV", board=1)
    _workflow(conn, tid="T-EMPTY-REV", wid="W-EMPTY-REV")
    conn.execute(
        "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
        "VALUES ('T-EMPTY-REV','auditor','human',?)", (NOW,))
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, updated_at) "
        "VALUES ('T-EMPTY-REV','in_progress',?,?)", (NOW, NOW))
    conn.commit()

    outcome = task_closeout.decide_closeout(
        conn, "T-EMPTY-REV", direct_done=True)

    assert outcome.action is CloseoutAction.RECOVER_AGENT
    assert outcome.recovery is not None
    assert outcome.recovery.reviewer_roles == ("auditor",)


def test_no_reviewer_incomplete_board_is_human_resolvable_not_platform(conn):
    _task(conn, tid="T-HUMAN-BOARD", board=1)
    _workflow(conn, tid="T-HUMAN-BOARD", wid="W-HUMAN-BOARD")
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, updated_at) "
        "VALUES ('T-HUMAN-BOARD','in_progress',?,?)", (NOW, NOW))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES ('F1','T-HUMAN-BOARD','reviewer','confirmed','high',"
        "'injection',?,?)", (NOW, NOW))
    conn.commit()

    outcome = task_closeout.decide_closeout(
        conn, "T-HUMAN-BOARD", direct_done=True)

    assert outcome.action is CloseoutAction.AWAIT_HUMAN
    assert outcome.owner == "human"
    assert outcome.recovery is None
    assert [b.code for b in outcome.blockers] == [
        "issue_board_not_completed"]
    assert "human" in task_closeout.blocker_summary(outcome)
    assert task_closeout.apply_closeout(conn, outcome) is False
    ops = conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos "
        "WHERE task_id='T-HUMAN-BOARD' AND kind='l3_ops'").fetchone()["n"]
    assert ops == 0
