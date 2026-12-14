"""BoardFacts: the single owner of issue-board wait facts.

Answers two questions for a task's finding board:

* Is the board waiting on a human confirmation? (``waiting_for_human``)
* Should per-finding inbox cards be suppressed in favour of the board?
  (``suppresses_per_finding``)

One derivation gathers the raw facts — task status, board status, gating
submitted findings, changes_requested presence, and archived/terminal state —
and every caller (HumanTodo sources, ``human_wait``, reconcile) reads the
same derived predicates instead of re-encoding status filters.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable

#: Task statuses that end a task; they never wait on a human.
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"done", "closed"})

#: Only a task in final review gets the single ``finding_board`` inbox card;
#: an ``in_progress`` task is still being worked and has nothing actionable yet
#: (#289). ``waiting_for_human`` itself is status-agnostic for callers such as
#: ``human_wait`` that already scoped the task.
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
    board_status: str | None = None
    completed_at: str | None = None
    summary: str = ""
    gating_submitted: int = 0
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
    def waiting_for_human(self) -> bool:
        """The completed board is a human confirmation wait.

        A finding in ``changes_requested`` means role rework is still pending,
        so the board is not a human wait even if it is still marked completed.
        Non-gating low/info findings never create a wait (H6).
        """
        return (self.board_status == "completed"
                and self.active
                and not self.changes_requested
                and self.gating_submitted > 0)

    @property
    def inbox_board_card(self) -> bool:
        """Whether this task derives the single finding-board inbox card."""
        return (self.waiting_for_human
                and self.task_status in BOARD_CARD_TASK_STATUSES)

    @property
    def suppresses_per_finding(self) -> bool:
        """A board row means confirmation happens inside the board.

        This includes reopened/in-progress boards: per-finding cards never
        duplicate a task that has an issue board.
        """
        return self.has_board

    @property
    def legacy_finding_card(self) -> bool:
        """Legacy (board-less, active) task keeps per-finding cards."""
        return (not self.has_board
                and self.active
                and self.gating_submitted > 0)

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
                "SELECT id, title, status, archived_at FROM tasks "
                f"WHERE id IN ({marks})", chunk).fetchall():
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

    rework: set[str] = set()
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                "SELECT DISTINCT task_id FROM task_findings "
                f"WHERE task_id IN ({marks}) AND status='changes_requested'",
                chunk).fetchall():
            rework.add(str(row["task_id"]))

    gating = findings_service.gating_pending_batch(
        conn, ids, statuses=("submitted",))
    counts: dict[str, dict[str, int]] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                "SELECT task_id, status, COUNT(*) AS n FROM task_findings "
                f"WHERE task_id IN ({marks}) "
                "AND status IN ('confirmed','false_positive') "
                "GROUP BY task_id, status", chunk).fetchall():
            counts.setdefault(str(row["task_id"]), {})[str(row["status"])] = (
                int(row["n"]))

    out: list[BoardFacts] = []
    for tid in ids:
        task = tasks[tid]
        board = boards.get(tid)
        task_counts = counts.get(tid, {})
        out.append(BoardFacts(
            task_id=tid,
            title=str(task.get("title") or ""),
            task_status=str(task.get("status") or ""),
            archived=task.get("archived_at") is not None,
            board_status=(str(board["status"]) if board is not None else None),
            completed_at=(board.get("completed_at")
                          if board is not None else None),
            summary=(str(board.get("summary") or "")
                     if board is not None else ""),
            gating_submitted=len(gating.get(tid) or []),
            confirmed=int(task_counts.get("confirmed", 0)),
            false_positive=int(task_counts.get("false_positive", 0)),
            changes_requested=tid in rework,
        ))
    return out


def waiting_boards(
        conn: sqlite3.Connection, *,
        task_ids: Iterable[str] | None = None,
        task_statuses: tuple[str, ...] | None = None) -> list[BoardFacts]:
    """Completed issue boards waiting on a human confirmation.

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
    card task-status rule remains.
    """
    return [
        fact for fact in waiting_boards(conn)
        if fact.task_status in BOARD_CARD_TASK_STATUSES
    ]


def legacy_finding_facts(conn: sqlite3.Connection) -> list[BoardFacts]:
    """Active board-less tasks whose gating submitted findings surface one by one."""
    return [
        fact for fact in derive_facts(conn)
        if fact.legacy_finding_card
    ]
