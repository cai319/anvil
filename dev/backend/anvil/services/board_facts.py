"""BoardFacts: the single owner of issue-board wait facts.

Answers the questions every caller (HumanTodo sources, ``human_wait``,
reconcile and task readiness) needs about a task's finding board:

* Is the board waiting on a human confirmation? (``waiting_for_human``)
* Does the task need human completion of a no-reviewer board?
  (``human_can_complete``)
* Is final review blocked by board/finding readiness? (``final_review_blocked``)
* Should one final summary card surface at the final-review stage?
  (``final_summary_card`` / ``inbox_board_card``)

One derivation gathers the raw facts — task status/flag, board status, bound
reviewers, all finding status counts, gating pending/submitted findings,
changes_requested presence, and archived/terminal state — and every caller
reads the same derived predicates instead of re-encoding status filters.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable

#: Task statuses that end a task; they never wait on a human.
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"done", "closed"})

#: Only a task in final review gets the single ``finding_board`` summary card;
#: collection/intermediate stages never push finding/board cards (#289,
#: v1.87.7). Waiting facts (including HumanWait S7) are scoped to the same
#: final-review state so derived "awaiting human" is always actionable.
BOARD_CARD_TASK_STATUSES: tuple[str, ...] = ("in_review",)


def task_is_active(task_status: str | None, archived_at) -> bool:
    """Shared active-task predicate: not archived and not terminal."""
    return (not archived_at
            and str(task_status or "") not in TERMINAL_TASK_STATUSES)


@dataclass(frozen=True)
class BoardFacts:
    """Derived board facts for one task."""

    task_id: str
    title: str = ""
    task_status: str = ""
    archived: bool = False
    issue_board_enabled: bool = False
    board_status: str | None = None
    completed_at: str | None = None
    summary: str = ""
    reviewers: tuple[str, ...] = ()
    total_active: int = 0
    pending_findings: int = 0
    gating_submitted: int = 0
    gating_pending: int = 0
    confirmed: int = 0
    false_positive: int = 0
    changes_requested: bool = False

    @property
    def has_board(self) -> bool:
        """The task has an issue-board row (any board status)."""
        return self.board_status is not None

    @property
    def active(self) -> bool:
        """Not archived and not in a terminal task status."""
        return task_is_active(self.task_status, self.archived)

    @property
    def has_reviewers(self) -> bool:
        return bool(self.reviewers)

    @property
    def empty(self) -> bool:
        """No active (non-withdrawn) findings on the board."""
        return self.total_active == 0

    @property
    def auto_passed(self) -> bool:
        """Empty enabled board with no bound reviewer: final review auto-passes."""
        return (self.issue_board_enabled
                and self.empty
                and not self.has_reviewers)

    @property
    def human_can_complete(self) -> bool:
        """Safe human completion: no reviewers, board open, all findings decided.

        Empty boards are allowed too, though ``auto_passed`` already removes
        the need for an explicit completion.
        """
        return (self.issue_board_enabled
                and self.active
                and self.board_status != "completed"
                and not self.has_reviewers
                and self.pending_findings == 0)

    @property
    def waiting_for_human(self) -> bool:
        """The board genuinely needs a human confirmation/decision now.

        Only a final-review (``in_review``) task can be waiting on the human
        for board cleanup/confirmation; collection/intermediate stages never
        produce a human wait.

        * Completed board with pending decisions (submitted/draft, including
          non-gating low/info): human confirmation of the final summary.
          Confirmed/false_positive-only and empty boards need no human action.
        * Enabled, incomplete (or missing) board with no bound reviewer and
          non-empty findings: human decides/completes the final summary.
          Reviewer-bound incomplete boards wait on the reviewer instead.
        * Boardless legacy task with pending/submitted findings (including
          low/info) or with a gating pending finding.
        * ``changes_requested`` is role rework, not a human wait; an empty
          enabled board without reviewers auto-passes (no human wait).
        """
        if not self.active or self.changes_requested:
            return False
        if self.task_status not in BOARD_CARD_TASK_STATUSES:
            return False
        if self.auto_passed:
            return False
        if self.has_board:
            if self.board_status == "completed":
                return self.pending_findings > 0
            if not self.issue_board_enabled:
                return False
            if self.has_reviewers:
                return False
            return not self.empty
        if self.issue_board_enabled:
            if self.has_reviewers:
                return False
            return not self.empty
        return self.pending_findings > 0

    @property
    def inbox_board_card(self) -> bool:
        """Whether this task derives the single final board summary card."""
        return (self.waiting_for_human
                and self.task_status in BOARD_CARD_TASK_STATUSES)

    @property
    def final_summary_card(self) -> bool:
        """Alias: at most one board-level summary card, only at final review."""
        return self.inbox_board_card

    @property
    def final_review_blocked(self) -> bool:
        """Board/finding readiness blocks final review for this task."""
        if not self.issue_board_enabled or not self.active:
            return False
        if self.auto_passed:
            return False
        if self.board_status != "completed":
            return True
        return self.gating_pending > 0

    @property
    def suppresses_per_finding(self) -> bool:
        """v1.87.7: per-finding inbox cards are suppressed for every task."""
        return True

    @property
    def legacy_finding_card(self) -> bool:
        """Boardless legacy task gets one summary card only at final review."""
        return (not self.has_board
                and not self.issue_board_enabled
                and self.waiting_for_human)

    @property
    def pending(self) -> int:
        return self.gating_submitted

    def as_board_dict(self) -> dict:
        """Legacy ``human_wait`` board payload shape."""
        return {
            "task_id": self.task_id,
            "completed_at": self.completed_at,
            "summary": self.summary,
            "title": self.title,
            "task_status": self.task_status,
            "pending": self.gating_submitted,
            "confirmed": self.confirmed,
            "false_positive": self.false_positive,
        }


def _chunks(items: list[str], size: int = 500):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _candidate_task_ids(conn: sqlite3.Connection,
                        task_ids: list[str] | None) -> list[str]:
    if task_ids is not None:
        return list(dict.fromkeys(
            str(t) for t in task_ids if str(t)))
    candidates: set[str] = set()
    try:
        for row in conn.execute(
                "SELECT task_id FROM task_finding_boards").fetchall():
            candidates.add(str(row["task_id"]))
    except sqlite3.OperationalError:
        pass
    for row in conn.execute(
            "SELECT DISTINCT task_id FROM task_findings "
            "WHERE status IN ('submitted','changes_requested')").fetchall():
        candidates.add(str(row["task_id"]))
    # Enabled boards may be missing a board row (lazy/legacy data); include
    # active enabled tasks so auto-pass and no-reviewer summary cards still
    # derive safely and never deadlock.
    for row in conn.execute(
            "SELECT id FROM tasks WHERE issue_board_enabled=1 "
            "AND archived_at IS NULL AND status NOT IN ('done','closed')"
    ).fetchall():
        candidates.add(str(row["id"]))
    return sorted(candidates)


def derive_facts(
        conn: sqlite3.Connection, *,
        task_ids: Iterable[str] | None = None) -> list[BoardFacts]:
    """Derive :class:`BoardFacts` for the candidate tasks.

    With ``task_ids`` only those tasks are considered; otherwise every task
    with an issue-board row or a submitted/changes_requested finding is
    derived. Missing task rows are skipped.
    """
    from . import findings as findings_service

    requested = (None if task_ids is None
                 else [str(t) for t in task_ids if t])
    candidate_ids = _candidate_task_ids(conn, requested)
    if not candidate_ids:
        return []

    tasks: dict[str, dict] = {}
    for chunk in _chunks(candidate_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                "SELECT id, title, status, archived_at, issue_board_enabled "
                f"FROM tasks WHERE id IN ({marks})", chunk).fetchall():
            tasks[str(row["id"])] = dict(row)
    if not tasks:
        return []
    ids = sorted(tasks)

    boards: dict[str, dict] = {}
    try:
        for chunk in _chunks(ids):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    "SELECT task_id, status, summary, completed_at "
                    "FROM task_finding_boards "
                    f"WHERE task_id IN ({marks})", chunk).fetchall():
                boards[str(row["task_id"])] = dict(row)
    except sqlite3.OperationalError:
        boards = {}

    reviewers: dict[str, list[str]] = {tid: [] for tid in ids}
    try:
        for chunk in _chunks(ids):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    "SELECT task_id, role_slug FROM task_reviewers "
                    f"WHERE task_id IN ({marks}) ORDER BY added_at, role_slug",
                    chunk).fetchall():
                tid = str(row["task_id"])
                if tid in reviewers:
                    reviewers[tid].append(str(row["role_slug"]))
    except sqlite3.OperationalError:
        reviewers = {tid: [] for tid in ids}

    counts: dict[str, dict[str, int]] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                "SELECT task_id, status, COUNT(*) AS n FROM task_findings "
                f"WHERE task_id IN ({marks}) GROUP BY task_id, status",
                chunk).fetchall():
            counts.setdefault(str(row["task_id"]), {})[str(row["status"])] = (
                int(row["n"]))

    gating_all = findings_service.gating_pending_batch(
        conn, ids, statuses=findings_service.PENDING_FINDING_STATUSES)

    out: list[BoardFacts] = []
    for tid in ids:
        task = tasks[tid]
        board = boards.get(tid)
        task_counts = counts.get(tid, {})
        gating_items = gating_all.get(tid) or []
        gating_submitted = sum(
            1 for item in gating_items
            if str(item.get("status") or "") == "submitted")
        total_active = sum(
            n for status, n in task_counts.items() if status != "withdrawn")
        pending_findings = (
            task_counts.get("submitted", 0)
            + task_counts.get("changes_requested", 0)
            + task_counts.get("draft", 0))
        out.append(BoardFacts(
            task_id=tid,
            title=str(task.get("title") or ""),
            task_status=str(task.get("status") or ""),
            archived=task.get("archived_at") is not None,
            issue_board_enabled=bool(task.get("issue_board_enabled")),
            board_status=(str(board["status"]) if board is not None else None),
            completed_at=(board.get("completed_at")
                          if board is not None else None),
            summary=(str(board.get("summary") or "")
                     if board is not None else ""),
            reviewers=tuple(reviewers.get(tid) or ()),
            total_active=total_active,
            pending_findings=pending_findings,
            gating_submitted=gating_submitted,
            gating_pending=len(gating_items),
            confirmed=int(task_counts.get("confirmed", 0)),
            false_positive=int(task_counts.get("false_positive", 0)),
            changes_requested=bool(task_counts.get("changes_requested", 0)),
        ))
    return out


def waiting_boards(
        conn: sqlite3.Connection, *,
        task_ids: Iterable[str] | None = None,
        task_statuses: tuple[str, ...] | None = None) -> list[BoardFacts]:
    """Issue boards genuinely waiting on a human confirmation/completion.

    Optional ``task_ids`` and ``task_statuses`` narrow the query; ordering is
    by ``completed_at`` (SQLite NULLs first), matching the historical
    ``completed_boards_with_submitted_findings`` contract.
    """
    if task_ids is not None:
        ids = list(task_ids)
        if not ids:
            return []
        task_ids = ids
    statuses = (tuple(str(s) for s in task_statuses)
                if task_statuses else None)
    facts = [
        fact for fact in derive_facts(conn, task_ids=task_ids)
        if fact.waiting_for_human
        and (statuses is None or fact.task_status in statuses)
    ]
    facts.sort(key=lambda fact: (
        fact.completed_at is not None, fact.completed_at or "", fact.task_id))
    return facts


def inbox_board_facts(conn: sqlite3.Connection) -> list[BoardFacts]:
    """Board facts that derive the single inbox ``finding_board`` card.

    ``waiting_boards`` already filtered to ``waiting_for_human``; only the
    final-review task-status rule remains (one summary card per task, never
    intermediate collection cards, never empty auto-pass boards).
    """
    return [
        fact for fact in waiting_boards(conn)
        if fact.task_status in BOARD_CARD_TASK_STATUSES
    ]


def legacy_finding_facts(conn: sqlite3.Connection) -> list[BoardFacts]:
    """Boardless legacy tasks whose final review emits one summary card."""
    return [
        fact for fact in derive_facts(conn)
        if fact.legacy_finding_card
    ]
