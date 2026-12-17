"""findings task-review probe: board/finding readiness blockers.

These tests belong to ``findings`` (the lower-level owner of board/finding
rules); ``task_readiness`` only orchestrates the probe's dict results.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import findings as findings_service
from anvil.util import ConflictError, now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "findings-readiness.db"))
    yield c
    c.close()


def _task(conn, tid, *, board=False, reviewers=()):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "t", "in_progress", 1 if board else 0, now, now),
    )
    for role in reviewers:
        conn.execute(
            "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (tid, role, "human", now))
    conn.commit()


def _board(conn, tid, *, status):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
        "VALUES (?,?,?,?)",
        (tid, status, now, now),
    )
    conn.commit()


def _finding(conn, fid, tid, *, status, severity="high", risk_type="injection"):
    now = now_iso()
    conn.execute(
        "INSERT INTO task_findings "
        "(id,task_id,author_role,status,severity,risk_type,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, severity, risk_type, now, now),
    )
    conn.commit()


def _link_core(conn, did, tid, fid):
    """Explicit deliverables are core by ADR-0012."""
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables "
        "(id,task_id,kind,title,ref,digest,finding_id,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (did, tid, "file", "core", f"reports/{did}.txt", "0" * 64, fid, now, now),
    )
    conn.commit()


def test_board_probe_reports_incomplete_board_and_undecided_findings(conn):
    _task(conn, "T-probe-open", board=True, reviewers=("reviewer",))
    _board(conn, "T-probe-open", status="in_progress")
    open_blockers = findings_service.task_review_blockers(
        conn, "T-probe-open", require_decided=True)
    assert [b["code"] for b in open_blockers] == [
        "issue_board_not_completed"]
    assert open_blockers[0]["message"] == (
        "issue board is not completed; finish all findings and mark the board "
        "complete before approving the task")
    assert open_blockers[0]["evidence"]["has_reviewers"] is True
    assert open_blockers[0]["evidence"]["human_can_complete"] is False

    _task(conn, "T-probe-pending", board=True, reviewers=("reviewer",))
    _board(conn, "T-probe-pending", status="completed")
    _finding(conn, "F-probe", "T-probe-pending", status="submitted")
    pending = findings_service.task_review_blockers(
        conn, "T-probe-pending", require_decided=True)
    assert [b["code"] for b in pending] == ["findings_not_decided"]
    assert pending[0]["message"] == (
        "issue board still has unconfirmed findings (submitted=1); confirm or "
        "mark them false-positive before approving the task")

    _task(conn, "T-probe-done", board=True, reviewers=("reviewer",))
    _board(conn, "T-probe-done", status="completed")
    _finding(conn, "F-probe-done", "T-probe-done", status="false_positive")
    assert findings_service.task_review_blockers(
        conn, "T-probe-done", require_decided=True) == []


def test_empty_board_without_reviewers_auto_passes(conn):
    """v1.87.7: 0 active findings + no bound reviewer never deadlocks."""
    for tid, board in (("T-empty-progress", True),
                       ("T-empty-missing", False)):
        _task(conn, tid, board=board)
        if board:
            _board(conn, tid, status="in_progress")
        assert findings_service.task_review_blockers(
            conn, tid, require_decided=False) == []
        assert findings_service.task_review_blockers(
            conn, tid, require_decided=True) == []

    # Only withdrawn findings count as empty too.
    _task(conn, "T-withdrawn-only", board=True)
    _board(conn, "T-withdrawn-only", status="in_progress")
    _finding(conn, "F-wd", "T-withdrawn-only", status="withdrawn")
    assert findings_service.task_review_blockers(
        conn, "T-withdrawn-only", require_decided=True) == []


def test_empty_board_with_bound_reviewer_still_blocks(conn):
    _task(conn, "T-empty-rev", board=True, reviewers=("reviewer",))
    _board(conn, "T-empty-rev", status="in_progress")
    blockers = findings_service.task_review_blockers(
        conn, "T-empty-rev", require_decided=True)
    assert [b["code"] for b in blockers] == ["issue_board_not_completed"]
    assert blockers[0]["evidence"]["has_reviewers"] is True


def test_no_reviewer_nonempty_board_is_human_completable(conn):
    _task(conn, "T-human", board=True)
    _board(conn, "T-human", status="in_progress")
    _finding(conn, "F-done", "T-human", status="confirmed", severity="high")
    blockers = findings_service.task_review_blockers(
        conn, "T-human", require_decided=True)
    assert [b["code"] for b in blockers] == ["issue_board_not_completed"]
    evidence = blockers[0]["evidence"]
    assert evidence["has_reviewers"] is False
    assert evidence["human_can_complete"] is True
    assert "human" in blockers[0]["message"]

    conn.execute(
        "UPDATE task_finding_boards SET status='completed', completed_at=?, "
        "summary='done' WHERE task_id='T-human'", (now_iso(),))
    conn.commit()
    assert findings_service.task_review_blockers(
        conn, "T-human", require_decided=True) == []


def test_missing_board_row_for_enabled_task_is_safe(conn):
    """Enabled task without a board row must never deadlock."""
    _task(conn, "T-missing-row", board=True)
    _finding(conn, "F-done", "T-missing-row", status="confirmed")
    blockers = findings_service.task_review_blockers(
        conn, "T-missing-row", require_decided=True)
    assert [b["code"] for b in blockers] == ["issue_board_not_completed"]
    assert blockers[0]["evidence"]["board_status"] is None
    assert blockers[0]["evidence"]["human_can_complete"] is True
    summary = findings_service.board_summary(conn, "T-missing-row")
    assert summary["board"]["status"] == "in_progress"
    assert summary["human_can_complete"] is True


def test_no_reviewer_board_with_pending_findings_is_not_human_completable(conn):
    _task(conn, "T-human-pending", board=True)
    _board(conn, "T-human-pending", status="in_progress")
    _finding(conn, "F-open", "T-human-pending", status="submitted")
    blockers = findings_service.task_review_blockers(
        conn, "T-human-pending", require_decided=True)
    assert blockers[0]["evidence"]["human_can_complete"] is False


def test_board_summary_exposes_final_summary_fields(conn):
    _task(conn, "T-summary", board=True)
    _board(conn, "T-summary", status="in_progress")
    conn.execute(
        "UPDATE task_finding_boards SET summary='最终安全汇总' WHERE task_id='T-summary'")
    _finding(conn, "F-high", "T-summary", status="submitted", severity="high")
    _finding(conn, "F-low", "T-summary", status="submitted", severity="low")
    _finding(conn, "F-ok", "T-summary", status="confirmed", severity="medium")
    conn.commit()

    summary = findings_service.board_summary(conn, "T-summary")
    assert summary["total"] == 3
    assert summary["all_total"] == 3
    assert summary["pending"] == 2
    assert summary["gating_pending"] == 1
    assert summary["pending_gating"] == 1
    assert summary["gating_pending_by_status"] == {"submitted": 1}
    assert summary["gating_pending_ids"] == ["F-high"]
    assert summary["empty"] is False
    assert summary["has_reviewers"] is False
    assert summary["auto_passed"] is False
    assert summary["human_can_complete"] is False
    assert summary["final_summary"] == "最终安全汇总"
    assert summary["review_ready"] is False

    # Decide the submitted findings: low does not gate, high does.
    conn.execute(
        "UPDATE task_findings SET status='confirmed' WHERE id='F-high'")
    conn.execute(
        "UPDATE task_findings SET status='confirmed' WHERE id='F-low'")
    conn.commit()
    decided = findings_service.board_summary(conn, "T-summary")
    assert decided["gating_pending"] == 0
    assert decided["human_can_complete"] is True
    # Board still in_progress, so final review is not ready yet.
    assert decided["review_ready"] is False

    conn.execute(
        "UPDATE task_finding_boards SET status='completed', completed_at=?, "
        "completed_by='human' WHERE task_id='T-summary'", (now_iso(),))
    conn.commit()
    completed = findings_service.board_summary(conn, "T-summary")
    assert completed["review_ready"] is True
    assert completed["human_can_complete"] is False
    assert completed["all_decided"] is True

    # Empty board, no reviewers: auto-passed and ready without explicit review.
    _task(conn, "T-summary-empty", board=True)
    _board(conn, "T-summary-empty", status="in_progress")
    empty = findings_service.board_summary(conn, "T-summary-empty")
    assert empty["empty"] is True
    assert empty["auto_passed"] is True
    assert empty["review_ready"] is True
    assert empty["gating_pending"] == 0
    assert empty["has_reviewers"] is False

    # A board with a bound reviewer does not auto-pass.
    _task(conn, "T-summary-rev", board=True, reviewers=("reviewer",))
    _board(conn, "T-summary-rev", status="in_progress")
    rev = findings_service.board_summary(conn, "T-summary-rev")
    assert rev["empty"] is True
    assert rev["auto_passed"] is False
    assert rev["has_reviewers"] is True
    assert rev["review_ready"] is False


def test_low_only_submitted_finding_does_not_block_final_review(conn):
    _task(conn, "T-low", board=True)
    _board(conn, "T-low", status="completed")
    _finding(conn, "F-low", "T-low", status="submitted", severity="low")
    assert findings_service.task_review_blockers(
        conn, "T-low", require_decided=True) == []
    summary = findings_service.board_summary(conn, "T-low")
    assert summary["review_ready"] is True
    assert summary["gating_pending"] == 0
    assert summary["pending"] == 1
    assert summary["all_decided"] is False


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


# ---------------------------------------------------------------------------
# H6: disposition gating formula
# ---------------------------------------------------------------------------

GATING_MATRIX = [
    # severity, core_linked, risk_type, expected
    ("critical", False, "", True),
    ("critical", False, "other", True),
    ("high", False, "", True),
    ("high", True, "logic_flaw", True),
    ("medium", True, "other", True),
    ("medium", False, "injection", True),
    ("medium", False, "authn_authz", True),
    ("medium", False, "logic_flaw", False),
    ("medium", False, "", False),
    ("low", True, "injection", False),
    ("info", True, "injection", False),
    # Unknown/missing severity is a safe default: gate until classified.
    ("", False, "other", True),
]


@pytest.mark.parametrize("severity,core_linked,risk_type,expected", GATING_MATRIX)
def test_gates_task_formula(severity, core_linked, risk_type, expected):
    finding = {
        "id": "F", "severity": severity, "risk_type": risk_type,
        "core_linked": core_linked,
    }
    task = {"id": "T", "issue_board_enabled": 1}
    assert findings_service.gates_task(finding, task) is expected


def test_gating_pending_excludes_non_gating_and_withdrawn(conn):
    _task(conn, "T-gate")
    _finding(conn, "F-critical", "T-gate", status="submitted",
             severity="critical")
    _finding(conn, "F-high", "T-gate", status="submitted", severity="high")
    _finding(conn, "F-medium-core", "T-gate", status="submitted",
             severity="medium", risk_type="logic_flaw")
    _link_core(conn, "D-medium", "T-gate", "F-medium-core")
    _finding(conn, "F-medium-risk", "T-gate", status="submitted",
             severity="medium", risk_type="injection")
    _finding(conn, "F-medium-plain", "T-gate", status="submitted",
             severity="medium", risk_type="logic_flaw")
    _finding(conn, "F-low", "T-gate", status="submitted", severity="low")
    _finding(conn, "F-info", "T-gate", status="submitted", severity="info")
    _finding(conn, "F-withdrawn", "T-gate", status="withdrawn",
             severity="critical")
    _finding(conn, "F-confirmed", "T-gate", status="confirmed",
             severity="critical")

    gating = findings_service.gating_pending(conn, "T-gate")

    assert {f["id"] for f in gating} == {
        "F-critical", "F-high", "F-medium-core", "F-medium-risk"}
    assert all(f["gating"] for f in gating)
    assert findings_service.gating_pending(
        conn, "T-gate", statuses=("submitted",)) == gating


def test_final_review_blocks_only_on_gating_findings(conn):
    _task(conn, "T-final", board=True)
    _board(conn, "T-final", status="completed")
    _finding(conn, "F-low", "T-final", status="submitted", severity="low")

    # Non-gating findings are batch/board-covered later: final review proceeds.
    assert findings_service.task_review_blockers(
        conn, "T-final", require_decided=True) == []

    _finding(conn, "F-high", "T-final", status="submitted", severity="high")
    blockers = findings_service.task_review_blockers(
        conn, "T-final", require_decided=True)
    assert [b["code"] for b in blockers] == ["findings_not_decided"]
    assert blockers[0]["evidence"]["pending"] == {"submitted": 1}


# ---------------------------------------------------------------------------
# H6: batch preview/confirm
# ---------------------------------------------------------------------------

def _batch_task(conn, tid="T-batch"):
    _task(conn, tid, board=True)
    _finding(conn, "F-low", tid, status="submitted", severity="low")
    _finding(conn, "F-info", tid, status="submitted", severity="info")
    _finding(conn, "F-high", tid, status="submitted", severity="high")
    _finding(conn, "F-withdrawn", tid, status="withdrawn", severity="low")


def _preview(conn, tid, **kwargs):
    return findings_service.batch_preview(conn, tid, **kwargs)


def _audit_actions(conn, tid):
    return [r["action"] for r in conn.execute(
        "SELECT action FROM audit WHERE task_id=? ORDER BY id", (tid,)).fetchall()]


def test_batch_preview_lists_eligible_and_skips_gating(conn):
    _batch_task(conn)

    preview = findings_service.batch_preview(conn, "T-batch", severity="low")

    assert preview["mode"] == "preview"
    assert preview["count"] == 1
    assert preview["finding_ids"] == ["F-low"]
    assert "F-high" in preview["gating_skipped"]
    assert {item["finding_id"] for item in preview["sample"]} == {"F-low"}
    assert preview["batch_id"] is None


def test_batch_confirm_filter_confirms_only_non_gating(conn):
    _batch_task(conn)

    preview = _preview(conn, "T-batch", severity="low")
    result = findings_service.batch_confirm(
        conn, "T-batch", "human", severity="low", note="批量确认低风险",
        preview_id=preview["preview_id"])

    assert result["mode"] == "confirm"
    assert result["confirmed"] == 1
    assert result["finding_ids"] == ["F-low"]
    assert result["batch_id"]
    statuses = {r["id"]: r["status"] for r in conn.execute(
        "SELECT id, status FROM task_findings WHERE task_id='T-batch'")}
    assert statuses["F-low"] == "confirmed"
    assert statuses["F-high"] == "submitted"
    assert statuses["F-withdrawn"] == "withdrawn"
    audits = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-batch' "
        "AND action='finding.batch_confirm'").fetchall()
    assert len(audits) == 1
    assert result["batch_id"] in audits[0]["payload_json"]


def test_batch_confirm_is_idempotent_and_single_audit(conn):
    _batch_task(conn)

    first_preview = _preview(conn, "T-batch", severity="low")
    first = findings_service.batch_confirm(
        conn, "T-batch", "human", severity="low",
        preview_id=first_preview["preview_id"])
    second_preview = _preview(conn, "T-batch", severity="low")
    second = findings_service.batch_confirm(
        conn, "T-batch", "human", severity="low",
        preview_id=second_preview["preview_id"])

    assert first["confirmed"] == 1
    assert second["confirmed"] == 0
    assert second["batch_id"] is None
    assert _audit_actions(conn, "T-batch").count("finding.batch_confirm") == 1


def test_batch_confirm_explicit_gating_finding_is_rejected(conn):
    _batch_task(conn)

    preview = _preview(conn, "T-batch", finding_ids=["F-high"])
    with pytest.raises(ConflictError):
        findings_service.batch_confirm(
            conn, "T-batch", "human", finding_ids=["F-high"],
            preview_id=preview["preview_id"])
    # Nothing changed and no audit was written.
    high = conn.execute(
        "SELECT status FROM task_findings WHERE id='F-high'").fetchone()
    assert high["status"] == "submitted"
    assert "finding.batch_confirm" not in _audit_actions(conn, "T-batch")


def test_batch_confirm_board_scope_covers_low_risk(conn):
    _batch_task(conn)

    preview = findings_service.batch_preview(conn, "T-batch", board=True)
    assert preview["scope"] == "board"
    assert set(preview["finding_ids"]) == {"F-low", "F-info"}
    assert preview["gating_skipped"] == ["F-high"]

    result = findings_service.batch_confirm(
        conn, "T-batch", "human", board=True,
        preview_id=preview["preview_id"])
    assert result["confirmed"] == 2
    assert set(result["finding_ids"]) == {"F-low", "F-info"}


def test_batch_preview_excludes_withdrawn_explicit_ids(conn):
    _batch_task(conn)

    preview = findings_service.batch_preview(
        conn, "T-batch", finding_ids=["F-withdrawn", "F-low"])

    assert preview["finding_ids"] == ["F-low"]
    reasons = {item["finding_id"]: item["reason"] for item in preview["skipped"]}
    assert reasons["F-withdrawn"] == "withdrawn"

def test_archived_and_terminal_boards_never_report_human_can_complete(conn):
    """BoardFacts is the single owner: archived/done boards never surface as
    human-completable from /findings/summary or readiness evidence."""
    from anvil.services import board_facts

    for tid, status, archived in (
            ("T-archived", "in_review", now_iso()),
            ("T-done", "done", None),
            ("T-closed", "closed", None)):
        _task(conn, tid, board=True)
        conn.execute(
            "UPDATE tasks SET status=?, archived_at=? WHERE id=?",
            (status, archived, tid))
        _board(conn, tid, status="in_progress")
        _finding(conn, f"F-{tid}", tid, status="confirmed")
        conn.commit()

        fact = board_facts.derive_facts(conn, task_ids=[tid])[0]
        assert fact.human_can_complete is False
        summary = findings_service.board_summary(conn, tid)
        assert summary["human_can_complete"] is False
        assert summary["can_complete"] is False
        blockers = findings_service.task_review_blockers(
            conn, tid, require_decided=True)
        assert blockers[0]["evidence"]["human_can_complete"] is False


def test_legacy_can_complete_aligns_with_human_can_complete(conn):
    """Deprecated legacy can_complete no longer disagrees with the owner."""
    _task(conn, "T-legacy-flag", board=True, reviewers=("reviewer",))
    _board(conn, "T-legacy-flag", status="in_progress")
    _finding(conn, "F-legacy", "T-legacy-flag", status="submitted")
    summary = findings_service.board_summary(conn, "T-legacy-flag")
    assert summary["human_can_complete"] is False
    assert summary["can_complete"] is False
