"""Human-confirmed repair of legacy stuck tasks (#294).

The operator CLI ``anvil migrate-stuck-tasks`` is the only entry point; nothing
here runs on startup or in a background tick. The default path is a read-only
dry-run. ``apply`` mutates only the explicitly whitelisted task ids and only
when their live conditions still match:

- supersede orphaned pending packets on terminated workflows;
- close an ``in_progress`` task whose latest workflow is terminated and which
  has no other running workflow (#290 conditions);
- clear ``review_rejected_at`` once rework completed after the rejection, i.e.
  the latest workflow is ``done`` and the issue board (when enabled) completed
  after the rejection (#289 convergence).

Every change goes through the existing single-writer helpers
(``reviews.supersede_pending_packets``, ``tasks.close_after_workflow_termination``
and ``tasks.update_task_fields``) and writes a ``migration.*`` audit entry with
actor ``system`` plus before/after state and a reason. Re-running is safe: a
second apply finds nothing actionable and writes no duplicate audit rows.
"""
from __future__ import annotations

import sqlite3

from ..util import parse_utc
from . import ledger, reviews
from . import tasks as tasks_service

MIGRATION_REASON = "stuck_task_migration"
PENDING_PACKET_STATUSES = ("pending_human", "pending_ai")


class UnknownTasksError(Exception):
    """``apply`` was asked for task ids that do not exist (fail closed)."""

    def __init__(self, task_ids: list[str]) -> None:
        self.task_ids = task_ids
        super().__init__("unknown task ids: " + ", ".join(task_ids))


def _after(value, since) -> bool:
    completed = parse_utc(value)
    rejected = parse_utc(since)
    return completed is not None and rejected is not None and completed > rejected


def _latest_workflow(conn: sqlite3.Connection, tid: str):
    return conn.execute(
        "SELECT id, status, termination_reason, terminated_at, finished_at, "
        "updated_at FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()


def _has_running_workflow(conn: sqlite3.Connection, tid: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
        (tid,)).fetchone() is not None


def _orphaned_packets(conn: sqlite3.Connection, tid: str) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in PENDING_PACKET_STATUSES)
    return conn.execute(
        "SELECT gp.id, gp.workflow_id, gp.status FROM gate_packets gp "
        "JOIN workflows w ON w.id=gp.workflow_id "
        "WHERE gp.task_id=? AND w.status='terminated' "
        f"AND gp.status IN ({placeholders}) "
        "ORDER BY gp.created_at, gp.id",
        (tid, *PENDING_PACKET_STATUSES)).fetchall()


def _close_eligible(task, latest, running: bool) -> bool:
    return (task["status"] == "in_progress" and latest is not None
            and latest["status"] == "terminated" and not running)


def _board_completed_after(conn: sqlite3.Connection, tid: str, since) -> bool:
    board = conn.execute(
        "SELECT status, completed_at FROM task_finding_boards WHERE task_id=?",
        (tid,)).fetchone()
    return (board is not None and board["status"] == "completed"
            and _after(board["completed_at"], since))


def _clear_rejected_eligible(conn: sqlite3.Connection, task, latest,
                             running: bool) -> bool:
    rejected_at = task["review_rejected_at"]
    if not rejected_at:
        return False
    if task["status"] in ("done", "closed"):
        return False
    if latest is None or latest["status"] != "done" or running:
        return False
    if task["issue_board_enabled"]:
        # The board is the rework signal for issue-board tasks: it must have
        # been completed after the rejection (#289).
        return _board_completed_after(conn, task["id"], rejected_at)
    # Without a board, the latest workflow itself must have completed after the
    # rejection; an old done workflow that merely still exists did not finish
    # the rework.
    workflow_completed = latest["finished_at"] or latest["updated_at"]
    return _after(workflow_completed, rejected_at)


def _inspect(conn: sqlite3.Connection, task) -> dict:
    latest = _latest_workflow(conn, task["id"])
    packets = _orphaned_packets(conn, task["id"])
    running = _has_running_workflow(conn, task["id"])
    actions: list[str] = []
    if packets:
        actions.append("supersede_packets")
    if _close_eligible(task, latest, running):
        actions.append("close_task")
    if _clear_rejected_eligible(conn, task, latest, running):
        actions.append("clear_review_rejected_at")
    return {
        "task_id": task["id"],
        "title": task["title"],
        "status": task["status"],
        "latest_workflow_id": latest["id"] if latest else None,
        "latest_workflow_status": latest["status"] if latest else None,
        "termination_reason": (
            latest["termination_reason"] if latest else None),
        "orphaned_packet_ids": [p["id"] for p in packets],
        "review_rejected_at": task["review_rejected_at"],
        "recommended_actions": actions,
        "actionable": bool(actions),
    }


def _candidate_tasks(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in PENDING_PACKET_STATUSES)
    return conn.execute(
        "SELECT t.id, t.title, t.status, t.review_rejected_at, "
        "t.issue_board_enabled FROM tasks t "
        "WHERE t.review_rejected_at IS NOT NULL "
        "OR t.status='in_progress' "
        "OR EXISTS (SELECT 1 FROM gate_packets gp "
        "           JOIN workflows w ON w.id=gp.workflow_id "
        "           WHERE gp.task_id=t.id AND w.status='terminated' "
        f"          AND gp.status IN ({placeholders})) "
        "ORDER BY t.id", PENDING_PACKET_STATUSES).fetchall()


def report(conn: sqlite3.Connection) -> list[dict]:
    """Read-only dry-run: tasks with an actionable repair or a rejection flag."""
    items: list[dict] = []
    for task in _candidate_tasks(conn):
        item = _inspect(conn, task)
        # Surface stuck tasks and every task still carrying review_rejected_at
        # (even when rework is not complete yet, so the operator sees the hold).
        if item["actionable"] or item["review_rejected_at"]:
            items.append(item)
    return items


def _audit(conn: sqlite3.Connection, tid: str, action: str, *,
           before: dict, after: dict, extra: dict | None = None) -> None:
    payload = {
        "reason": MIGRATION_REASON,
        "task_id": tid,
        "before": before,
        "after": after,
    }
    if extra:
        payload.update(extra)
    ledger.emit_audit(
        conn, role_slug=None, task_id=tid, action=f"migration.{action}",
        payload=payload)


def _apply_task(conn: sqlite3.Connection, task) -> list[str]:
    applied: list[str] = []

    packets = _orphaned_packets(conn, task["id"])
    if packets:
        by_workflow: dict[str, list[str]] = {}
        for packet in packets:
            by_workflow.setdefault(packet["workflow_id"], []).append(
                packet["id"])
        superseded: list[str] = []
        for workflow_id in sorted(by_workflow):
            moved = reviews.supersede_pending_packets(
                conn, workflow_id, reason=MIGRATION_REASON)
            if moved:
                superseded.extend(by_workflow[workflow_id])
        if superseded:
            _audit(
                conn, task["id"], "supersede_packets",
                before={"orphaned_packet_ids": sorted(superseded)},
                after={"superseded_packet_ids": sorted(superseded),
                       "packet_status": "superseded"})
            applied.append("supersede_packets")

    latest = _latest_workflow(conn, task["id"])
    if _close_eligible(task, latest, _has_running_workflow(conn, task["id"])):
        closed = tasks_service.close_after_workflow_termination(
            conn, task["id"], reason=MIGRATION_REASON, actor=None,
            workflow_id=latest["id"])
        if closed:
            _audit(
                conn, task["id"], "close_task",
                before={"status": "in_progress"},
                after={"status": "closed"},
                extra={"workflow_id": latest["id"],
                       "termination_reason": latest["termination_reason"]})
            applied.append("close_task")

    # Re-read: closing the task above rejects the clear path, so conditions are
    # always evaluated against the current row, never a stale snapshot.
    current = conn.execute(
        "SELECT id, title, status, review_rejected_at, issue_board_enabled "
        "FROM tasks WHERE id=?", (task["id"],)).fetchone()
    latest = _latest_workflow(conn, task["id"])
    if current is not None and _clear_rejected_eligible(
            conn, current, latest, _has_running_workflow(conn, task["id"])):
        rejected_at = current["review_rejected_at"]
        if tasks_service.update_task_fields(
                conn, task["id"], fields={"review_rejected_at": None}):
            _audit(
                conn, task["id"], "clear_review_rejected_at",
                before={"review_rejected_at": rejected_at},
                after={"review_rejected_at": None})
            applied.append("clear_review_rejected_at")

    return applied


def apply(conn: sqlite3.Connection, task_ids: list[str]) -> list[dict]:
    """Apply to an explicit whitelist; unknown ids fail closed before writes."""
    ids = list(dict.fromkeys(tid for tid in task_ids if tid))
    missing = [tid for tid in ids if conn.execute(
        "SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone() is None]
    if missing:
        raise UnknownTasksError(missing)

    results: list[dict] = []
    for tid in ids:
        task = conn.execute(
            "SELECT id, title, status, review_rejected_at, "
            "issue_board_enabled FROM tasks WHERE id=?", (tid,)).fetchone()
        if task is None:
            continue
        item = _inspect(conn, task)
        try:
            applied = _apply_task(conn, task)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        # Report the converged row: `--apply` must not print `[in_progress]` for
        # a task it just closed (or a rejection flag it just cleared).
        post = conn.execute(
            "SELECT id, title, status, review_rejected_at, issue_board_enabled "
            "FROM tasks WHERE id=?", (tid,)).fetchone()
        if post is not None:
            item.update(_inspect(conn, post))
        item["applied_actions"] = applied
        results.append(item)
    return results
