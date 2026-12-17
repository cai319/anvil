"""BoardFacts: one owner for "is this finding board waiting on a human?".

The matrix covers task status x board status x gating findings x
changes_requested x archived through the public BoardFacts interface and the
inbox entry-point seam (``collect_inbox``).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import board_facts
from tests.inbox_support import collect_inbox

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
NOW = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "board-facts.db"))
    yield c
    c.close()


def _task(conn, tid="T1", *, status="in_review", archived_at=None,
          title=None, issue_board_enabled=False) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, scope_paths_json, "
        "acceptance_json, issue_board_enabled, created_at, updated_at) "
        "VALUES (?,?,?,?,'[]','[]',?,?,?)",
        (tid, title or f"task {tid}", status, archived_at,
         1 if issue_board_enabled else 0, OLD, OLD))
    conn.commit()


def _board(conn, tid="T1", *, status="completed") -> None:
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at, completed_at) VALUES (?,?,?,?,?,?)",
        (tid, status, "待确认", OLD, OLD, NOW if status == "completed" else None))
    conn.commit()


def _finding(conn, fid="F1", tid="T1", *, status="submitted",
             severity="high", risk_type="injection") -> None:
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,'reviewer',?,?,?,?,?)",
        (fid, tid, status, severity, risk_type, OLD, OLD))
    conn.commit()


def test_completed_board_with_gating_submitted_finding_waits_on_human(conn):
    _task(conn, status="in_review", issue_board_enabled=True)
    _board(conn, status="completed")
    _finding(conn, status="submitted", severity="high")

    facts = board_facts.waiting_boards(conn)

    assert [f.task_id for f in facts] == ["T1"]
    fact = facts[0]
    assert fact.task_status == "in_review"
    assert fact.board_status == "completed"
    assert fact.gating_submitted == 1
    assert fact.changes_requested is False
    assert fact.archived is False
    assert fact.waiting_for_human is True
    assert fact.inbox_board_card is True
    assert fact.final_summary_card is True
    assert fact.suppresses_per_finding is True
    assert fact.as_board_dict() == {
        "task_id": "T1",
        "completed_at": NOW,
        "summary": "待确认",
        "title": "task T1",
        "task_status": "in_review",
        "pending": 1,
        "confirmed": 0,
        "false_positive": 0,
    }


# ---------------------------------------------------------------------------
# State matrix: task status x board status x gating findings x
# changes_requested x archived.
# ---------------------------------------------------------------------------

_ACTIVE = {"todo", "in_progress", "in_review"}


def _seed_state(conn, *, task_status, board_status, findings, archived):
    _task(conn, status=task_status,
          archived_at=OLD if archived else None,
          issue_board_enabled=board_status is not None)
    if board_status is not None:
        _board(conn, status=board_status)
    for index, spec in enumerate(findings):
        status, severity = spec
        _finding(conn, fid=f"F{index}", status=status, severity=severity)


def _expected_waiting(*, task_status, board_status, findings, archived):
    active = not archived and task_status not in ("done", "closed")
    pending = any(status in ("submitted", "draft") for status, _ in findings)
    rework = any(status == "changes_requested" for status, _ in findings)
    empty = not any(status != "withdrawn" for status, _ in findings)
    if not active or rework:
        return False
    # S7/board waiting facts are actionable only at final review (in_review).
    if task_status != "in_review":
        return False
    if board_status == "completed":
        # Any pending decision (including low/info submitted) surfaces the
        # final summary; confirmed/false_positive-only boards need no card.
        return pending
    if board_status is not None:
        # incomplete enabled board, no bound reviewer: non-empty needs human.
        return not empty
    # legacy boardless task: any pending/submitted finding (including low/info)
    return pending


MATRIX_CASES = [
    # (id, task_status, board_status, findings, archived)
    ("in_review-completed-gating", "in_review", "completed",
     [("submitted", "high")], False),
    ("in_review-completed-gating-archived", "in_review", "completed",
     [("submitted", "high")], True),
    ("in_review-completed-nongating", "in_review", "completed",
     [("submitted", "low")], False),
    ("in_review-completed-confirmed-only", "in_review", "completed",
     [("confirmed", "high")], False),
    ("in_review-completed-rework", "in_review", "completed",
     [("submitted", "high"), ("changes_requested", "high")], False),
    ("in_review-completed-changes-only", "in_review", "completed",
     [("changes_requested", "high")], False),
    ("in_review-completed-no-findings", "in_review", "completed",
     [], False),
    ("in_review-in_progress-board-gating", "in_review", "in_progress",
     [("submitted", "high")], False),
    ("in_review-no-board-gating", "in_review", None,
     [("submitted", "high")], False),
    ("in_review-no-board-gating-archived", "in_review", None,
     [("submitted", "high")], True),
    ("in_review-no-board-nongating", "in_review", None,
     [("submitted", "low")], False),
    ("in_progress-completed-gating", "in_progress", "completed",
     [("submitted", "high")], False),
    ("in_progress-completed-gating-archived", "in_progress", "completed",
     [("submitted", "high")], True),
    ("in_progress-completed-rework", "in_progress", "completed",
     [("submitted", "high"), ("changes_requested", "high")], False),
    ("in_progress-in_progress-board-gating", "in_progress", "in_progress",
     [("submitted", "high")], False),
    ("in_progress-no-board-gating", "in_progress", None,
     [("submitted", "high")], False),
    ("in_progress-no-board-gating-archived", "in_progress", None,
     [("submitted", "high")], True),
    ("in_progress-no-board-nongating", "in_progress", None,
     [("submitted", "info")], False),
    ("todo-completed-gating", "todo", "completed",
     [("submitted", "high")], False),
    ("todo-no-board-gating", "todo", None,
     [("submitted", "high")], False),
    ("done-completed-gating", "done", "completed",
     [("submitted", "high")], False),
    ("done-no-board-gating", "done", None,
     [("submitted", "high")], False),
    ("closed-completed-gating", "closed", "completed",
     [("submitted", "high")], False),
    ("closed-no-board-gating", "closed", None,
     [("submitted", "high")], False),
    ("closed-in_progress-board-gating", "closed", "in_progress",
     [("submitted", "high")], False),
]


@pytest.mark.parametrize(
    "task_status,board_status,findings,archived", [
        pytest.param(*case[1:], id=case[0]) for case in MATRIX_CASES])
def test_board_facts_state_matrix(conn, task_status, board_status, findings,
                                  archived):
    _seed_state(conn, task_status=task_status, board_status=board_status,
                findings=findings, archived=archived)

    facts = board_facts.derive_facts(conn, task_ids=["T1"])
    assert len(facts) == 1
    fact = facts[0]
    assert fact.task_status == task_status
    assert fact.board_status == board_status
    assert fact.archived is archived
    assert fact.changes_requested == any(
        status == "changes_requested" for status, _ in findings)
    assert fact.gating_submitted == sum(
        1 for status, severity in findings
        if status == "submitted" and severity == "high")

    active = not archived and task_status in _ACTIVE
    waiting = _expected_waiting(
        task_status=task_status, board_status=board_status,
        findings=findings, archived=archived)
    assert fact.waiting_for_human is waiting
    assert fact.inbox_board_card is (waiting and task_status == "in_review")
    assert fact.final_summary_card is (waiting and task_status == "in_review")
    assert fact.suppresses_per_finding is True
    assert fact.legacy_finding_card is (
        board_status is None and active and task_status == "in_review"
        and not any(status == "changes_requested" for status, _ in findings)
        and any(status in ("submitted", "draft") for status, _ in findings))

    assert [f.task_id for f in board_facts.waiting_boards(conn)] == (
        ["T1"] if waiting else [])
    assert [f.task_id for f in board_facts.inbox_board_facts(conn)] == (
        ["T1"] if waiting and task_status == "in_review" else [])
    assert [f.task_id for f in board_facts.legacy_finding_facts(conn)] == (
        ["T1"] if fact.legacy_finding_card else [])


def test_waiting_boards_filters_by_task_ids_and_statuses(conn):
    for tid in ("T-REVIEW", "T-PROGRESS", "T-DONE"):
        _task(conn, tid)
    # Task status drives the filter.
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-REVIEW'")
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T-PROGRESS'")
    conn.execute("UPDATE tasks SET status='done' WHERE id='T-DONE'")
    for tid in ("T-REVIEW", "T-PROGRESS", "T-DONE"):
        _board(conn, tid, status="completed")
        _finding(conn, f"F-{tid}", tid, status="submitted", severity="high")
    conn.execute(
        "UPDATE task_finding_boards SET completed_at=? WHERE task_id='T-PROGRESS'",
        (OLD,))
    conn.commit()

    # S7/waiting facts are final-review scoped: in_progress collection is not
    # awaiting a human.
    assert [f.task_id for f in board_facts.waiting_boards(conn)] == [
        "T-REVIEW"]
    assert board_facts.waiting_boards(
        conn, task_ids=["T-PROGRESS"]) == []
    assert [f.task_id for f in board_facts.waiting_boards(
        conn, task_statuses=("in_review",))] == ["T-REVIEW"]
    assert board_facts.waiting_boards(conn, task_ids=[]) == []
    assert board_facts.waiting_boards(conn, task_ids=["T-DONE"]) == []
    assert [f.task_id for f in board_facts.inbox_board_facts(conn)] == [
        "T-REVIEW"]


# ---------------------------------------------------------------------------
# Inbox entry-point matrix (``collect_inbox`` / API seam).
# ---------------------------------------------------------------------------

def _finding_cards(conn):
    return [item for item in collect_inbox(conn)["items"]
            if item["kind"] in ("finding", "finding_board")]


def test_inbox_board_card_is_single_item_with_legacy_identity(conn):
    _task(conn, status="in_review", title="登录修复")
    _board(conn, status="completed")
    _finding(conn, fid="F1", status="submitted", severity="high")
    _finding(conn, fid="F2", status="submitted", severity="critical")
    _finding(conn, fid="F3", status="confirmed", severity="high")
    _finding(conn, fid="F4", status="false_positive", severity="low")

    cards = _finding_cards(conn)

    assert len(cards) == 1
    card = cards[0]
    assert card["id"] == "finding:T1"
    # The board bucket is separate from the main decision count/badge.
    assert collect_inbox(conn)["count"] == 0
    assert card["kind"] == "finding_board"
    assert card["object_type"] == "finding_board"
    assert card["task_id"] == "T1"
    assert card["title"] == "问题板待确认 — 登录修复"
    assert card["meta"]["finding_pending"] == 2
    assert card["meta"]["finding_confirmed"] == 1
    assert card["meta"]["finding_false_positive"] == 1


def test_inbox_board_matrix_hides_cards_outside_waiting_state(conn):
    # in_review + completed + gating -> the only case that produces a card.
    _task(conn, "T-INPROGRESS", status="in_progress")
    _board(conn, "T-INPROGRESS", status="completed")
    _finding(conn, "F-IP", "T-INPROGRESS", status="submitted")

    # changes_requested alongside submitted: role rework, not a human wait.
    _task(conn, "T-REWORK", status="in_review")
    _board(conn, "T-REWORK", status="completed")
    _finding(conn, "F-RW1", "T-REWORK", status="submitted", severity="high")
    _finding(conn, "F-RW2", "T-REWORK", status="changes_requested",
             severity="high")

    # reopened board (in_progress) with a submitted finding.
    _task(conn, "T-REOPEN", status="in_review")
    _board(conn, "T-REOPEN", status="in_progress")
    _finding(conn, "F-RE", "T-REOPEN", status="submitted")

    # archived / done / closed completed boards.
    _task(conn, "T-ARCH", status="in_review", archived_at=OLD)
    _task(conn, "T-DONE", status="done")
    _task(conn, "T-CLOSED", status="closed")
    for tid in ("T-ARCH", "T-DONE", "T-CLOSED"):
        _board(conn, tid, status="completed")
        _finding(conn, f"F-{tid}", tid, status="submitted")

    assert _finding_cards(conn) == []

    # completed boards with only pending non-gating findings still surface the
    # reviewer's final summary confirmation card.
    _task(conn, "T-NONGATE", status="in_review", title="低风险汇总")
    _board(conn, "T-NONGATE", status="completed")
    _finding(conn, "F-LOW", "T-NONGATE", status="submitted", severity="low")
    cards = _finding_cards(conn)
    assert [card["id"] for card in cards] == ["finding:T-NONGATE"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["meta"]["finding_pending"] == 1
    assert cards[0]["meta"]["gating_pending"] == 0
    assert cards[0]["meta"]["final_summary"] == "待确认"
    assert not any(
        item["id"] == "review:T-NONGATE" for item in collect_inbox(conn)["items"])


def test_inbox_board_matrix_archived_and_terminal_hide_legacy_cards(conn):
    _task(conn, "T-ARCH", status="in_progress", archived_at=OLD)
    _task(conn, "T-DONE", status="done")
    _task(conn, "T-CLOSED", status="closed")
    for index, tid in enumerate(("T-ARCH", "T-DONE", "T-CLOSED")):
        _finding(conn, f"F-LEG{index}", tid, status="submitted")

    assert _finding_cards(conn) == []


@pytest.mark.parametrize("task_status", ["todo", "in_progress"])
def test_inbox_legacy_boardless_tasks_have_no_intermediate_cards(
        conn, task_status):
    _task(conn, status=task_status)
    _finding(conn, fid="F-GATE", status="submitted", severity="high")
    _finding(conn, fid="F-LOW", status="submitted", severity="low")
    _finding(conn, fid="F-CONF", status="confirmed", severity="high")

    assert _finding_cards(conn) == []


def test_inbox_legacy_boardless_task_gets_one_summary_card_at_final_review(conn):
    _task(conn, status="in_review")
    _finding(conn, fid="F-GATE", status="submitted", severity="high")
    _finding(conn, fid="F-GATE2", status="submitted", severity="critical")
    _finding(conn, fid="F-LOW", status="submitted", severity="low")
    _finding(conn, fid="F-CONF", status="confirmed", severity="high")

    cards = _finding_cards(conn)

    assert [card["id"] for card in cards] == ["finding:T1"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["object_type"] == "finding_board"
    assert cards[0]["task_id"] == "T1"
    assert cards[0]["meta"]["finding_pending"] == 3
    assert cards[0]["meta"]["finding_total"] == 4
    assert cards[0]["meta"]["legacy"] is True
    assert not any(card["kind"] == "finding" for card in cards)
    # Summary card replaces the dead-end task review card while findings wait.
    review_items = [i for i in collect_inbox(conn)["items"]
                    if i["kind"] == "review"]
    assert review_items == []


def test_inbox_board_row_suppresses_per_finding_cards(conn):
    """Any board row suppresses per-finding cards, even a reopened board."""
    _task(conn, status="in_progress", issue_board_enabled=True)
    _board(conn, status="in_progress")
    _finding(conn, status="submitted", severity="high")

    assert _finding_cards(conn) == []


def test_inbox_no_reviewer_incomplete_board_card_only_at_final_review(conn):
    _task(conn, status="in_progress", issue_board_enabled=True)
    _board(conn, status="in_progress")
    _finding(conn, fid="F1", status="confirmed", severity="high")
    assert _finding_cards(conn) == []

    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    cards = _finding_cards(conn)
    assert [card["id"] for card in cards] == ["finding:T1"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["meta"]["human_can_complete"] is True
    assert cards[0]["meta"]["finding_total"] == 1
    assert cards[0]["meta"]["finding_pending"] == 0
    assert cards[0]["meta"]["finding_summary"]
    review_items = [i for i in collect_inbox(conn)["items"]
                    if i["kind"] == "review"]
    assert review_items == []


def test_inbox_empty_auto_pass_board_has_no_card_but_keeps_review(conn):
    _task(conn, status="in_review", issue_board_enabled=True)
    _board(conn, status="in_progress")

    body = collect_inbox(conn)
    assert _finding_cards(conn) == []
    assert any(i["id"] == "review:T1" for i in body["items"])


def test_inbox_reviewer_incomplete_board_hides_board_and_review_cards(conn):
    _task(conn, status="in_review", issue_board_enabled=True)
    conn.execute(
        "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
        "VALUES ('T1','auditor','human',?)", (OLD,))
    conn.commit()
    _board(conn, status="in_progress")
    _finding(conn, fid="F1", status="submitted", severity="high")

    body = collect_inbox(conn)
    assert _finding_cards(conn) == []
    # Dead-end review card suppressed until the reviewer completes the board.
    assert not any(i["id"] == "review:T1" for i in body["items"])


def test_inbox_enabled_task_without_board_row_is_not_legacy(conn):
    _task(conn, status="in_review", issue_board_enabled=True)
    _finding(conn, fid="F1", status="confirmed", severity="high")

    cards = _finding_cards(conn)
    assert [card["id"] for card in cards] == ["finding:T1"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["meta"]["legacy"] is False
    assert cards[0]["meta"]["human_can_complete"] is True
    body = collect_inbox(conn)
    assert not any(i["id"] == "review:T1" for i in body["items"])


def test_inbox_completed_board_with_low_finding_surfaces_final_summary(conn):
    _task(conn, status="in_review", issue_board_enabled=True)
    _board(conn, status="completed")
    _finding(conn, fid="F-low", status="submitted", severity="low")

    cards = _finding_cards(conn)
    assert [card["id"] for card in cards] == ["finding:T1"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["meta"]["finding_pending"] == 1
    assert cards[0]["meta"]["gating_pending"] == 0
    body = collect_inbox(conn)
    assert not any(i["id"] == "review:T1" for i in body["items"])

    # Once every finding is decided there is no human decision pending: the
    # summary card disappears and the ordinary final-review card returns.
    conn.execute(
        "UPDATE task_findings SET status='confirmed' WHERE id='F-low'")
    conn.commit()
    assert _finding_cards(conn) == []
    assert any(i["id"] == "review:T1" for i in collect_inbox(conn)["items"])


def test_inbox_legacy_boardless_low_findings_surface_one_summary_card(conn):
    _task(conn, status="in_review", title="无板低风险")
    _finding(conn, fid="F-low", status="submitted", severity="low")
    _finding(conn, fid="F-info", status="submitted", severity="info")

    cards = _finding_cards(conn)
    assert [card["id"] for card in cards] == ["finding:T1"]
    assert cards[0]["kind"] == "finding_board"
    assert cards[0]["meta"]["legacy"] is True
    assert cards[0]["meta"]["finding_pending"] == 2
    assert cards[0]["meta"]["finding_total"] == 2
    assert cards[0]["meta"]["gating_pending"] == 0
    body = collect_inbox(conn)
    assert not any(i["id"] == "review:T1" for i in body["items"])

    conn.execute(
        "UPDATE task_findings SET status='confirmed' WHERE id IN ('F-low','F-info')")
    conn.commit()
    assert _finding_cards(conn) == []
    assert any(i["id"] == "review:T1" for i in collect_inbox(conn)["items"])


def test_inbox_legacy_boardless_confirmed_only_has_no_summary_card(conn):
    _task(conn, status="in_review")
    _finding(conn, fid="F-ok", status="confirmed", severity="high")
    _finding(conn, fid="F-fp", status="false_positive", severity="low")

    assert _finding_cards(conn) == []
    assert any(i["id"] == "review:T1" for i in collect_inbox(conn)["items"])


def test_inbox_one_board_card_per_task(conn):
    for tid in ("T-A", "T-B"):
        _task(conn, tid, status="in_review", title=f"任务 {tid}")
        _board(conn, tid, status="completed")
        _finding(conn, f"F-{tid}-1", tid, status="submitted")
        _finding(conn, f"F-{tid}-2", tid, status="submitted")

    cards = _finding_cards(conn)

    assert sorted(card["id"] for card in cards) == [
        "finding:T-A", "finding:T-B"]
    assert all(card["kind"] == "finding_board" for card in cards)
    assert all(card["meta"]["finding_pending"] == 2 for card in cards)


# ---------------------------------------------------------------------------
# Cross-surface parity: inbox, human_wait and reconcile reach the same wait
# conclusion from the same BoardFacts derivation (#409).
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "task_status,board_status,findings,archived", [
        pytest.param(*case[1:], id=case[0]) for case in MATRIX_CASES])
def test_wait_conclusions_agree_across_inbox_human_wait_and_reconcile(
        conn, task_status, board_status, findings, archived):
    from anvil.services import human_wait, reconcile

    _seed_state(conn, task_status=task_status, board_status=board_status,
                findings=findings, archived=archived)
    waiting = _expected_waiting(
        task_status=task_status, board_status=board_status,
        findings=findings, archived=archived)

    fact = board_facts.derive_facts(conn, task_ids=["T1"])[0]
    assert fact.waiting_for_human is waiting

    items = collect_inbox(conn)["items"]
    board_cards = [i for i in items if i["kind"] == "finding_board"]
    assert [i["task_id"] for i in board_cards] == (
        ["T1"] if fact.inbox_board_card else [])
    finding_cards = [i for i in items if i["kind"] == "finding"]
    assert finding_cards == []

    task_row = dict(conn.execute(
        "SELECT id, title, status, archived_at FROM tasks WHERE id='T1'"
    ).fetchone())
    task_signals = {human_wait.SIGNAL_FINDINGS}
    matched = human_wait.evaluate_task_signals(
        conn, ["T1"], signals=task_signals)
    assert ("T1" in matched) is waiting
    if waiting:
        assert matched["T1"].id == "findings"

    single = human_wait.task_awaiting_human(
        conn, task_row, require_in_progress=False)
    assert single.awaiting is waiting
    assert single.reason == ("findings" if waiting else None)
    batch = human_wait.task_awaiting_human_batch(
        conn, [task_row], require_in_progress=False)["T1"]
    assert (batch.awaiting, batch.reason, batch.signal) == (
        single.awaiting, single.reason, single.signal)

    # S7 is final-review scoped: the default task read model derives it at
    # in_review (while workflow signals remain in_progress-only).
    default_single = human_wait.task_awaiting_human(conn, task_row)
    default_batch = human_wait.task_awaiting_human_batch(
        conn, [task_row])["T1"]
    assert default_single.awaiting is waiting
    assert default_batch.awaiting is waiting

    # Reconcile consumes workflow-scoped RECONCILE_SIGNALS only: a board-only
    # wait never exempts a trailing workflow (ADR-0015).
    assert reconcile._workflow_waiting_human(conn, "W-none", "T1") is False
