"""findings task-review probe: board/finding readiness blockers.

These tests belong to ``findings`` (the lower-level owner of board/finding
rules); ``task_readiness`` only orchestrates the probe's dict results.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import findings as findings_service
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "findings-readiness.db"))
    yield c
    c.close()


def _task(conn, tid, *, board=False):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "t", "in_progress", 1 if board else 0, now, now),
    )
    conn.commit()


def _board(conn, tid, *, status):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
        "VALUES (?,?,?,?)",
        (tid, status, now, now),
    )
    conn.commit()


def _finding(conn, fid, tid, *, status):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_findings (id,task_id,author_role,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, now, now),
    )
    conn.commit()


def test_board_probe_reports_incomplete_board_and_undecided_findings(conn):
    _task(conn, "T-probe-open", board=True)
    _board(conn, "T-probe-open", status="in_progress")
    open_blockers = findings_service.task_review_blockers(
        conn, "T-probe-open", require_decided=True)
    assert [b["code"] for b in open_blockers] == [
        "issue_board_not_completed"]
    assert open_blockers[0]["message"] == (
        "issue board is not completed; finish all findings and mark the board "
        "complete before approving the task")

    _task(conn, "T-probe-pending", board=True)
    _board(conn, "T-probe-pending", status="completed")
    _finding(conn, "F-probe", "T-probe-pending", status="submitted")
    pending = findings_service.task_review_blockers(
        conn, "T-probe-pending", require_decided=True)
    assert [b["code"] for b in pending] == ["findings_not_decided"]
    assert pending[0]["message"] == (
        "issue board still has unconfirmed findings (submitted=1); confirm or "
        "mark them false-positive before approving the task")

    _task(conn, "T-probe-done", board=True)
    _board(conn, "T-probe-done", status="completed")
    _finding(conn, "F-probe-done", "T-probe-done", status="false_positive")
    assert findings_service.task_review_blockers(
        conn, "T-probe-done", require_decided=True) == []


def test_enter_review_board_probe_allows_submitted_findings(conn):
    """Intentional phase difference: entering review may await human findings."""
    _task(conn, "T-handoff", board=True)
    _board(conn, "T-handoff", status="completed")
    _finding(conn, "F-handoff", "T-handoff", status="submitted")

    assert findings_service.task_review_blockers(
        conn, "T-handoff", require_decided=False) == []
    assert [b["code"] for b in findings_service.task_review_blockers(
        conn, "T-handoff", require_decided=True)] == ["findings_not_decided"]


def test_board_probe_ignores_disabled_boards(conn):
    _task(conn, "T-disabled", board=False)
    _board(conn, "T-disabled", status="in_progress")

    assert findings_service.task_review_blockers(
        conn, "T-disabled", require_decided=True) == []
