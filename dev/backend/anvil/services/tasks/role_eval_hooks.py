"""Terminal role-evaluation hooks for task transitions (REE-COMPLETE).

Extracted from :mod:`anvil.services.tasks.transition` so the task state machine
stays within its size gate. Every done/closed terminal event records a shadow
evaluation with an explicit, stable completion key; failures never block the
transition. Behavior is identical to the previous inline implementations.
"""
from __future__ import annotations

import logging
import sqlite3

from ...util import now_iso

logger = logging.getLogger("anvil.tasks.role_eval_hooks")


def _completion_key(conn: sqlite3.Connection, tid: str, prefix: str) -> str:
    """Stable key for one terminal event: prefix + persisted ``updated_at``.

    The transition already wrote ``tasks.updated_at`` for this event, so a
    duplicate hook invocation (or a retry in the same event) derives the same
    key and cannot create a second row. Never reads audit.review/audit.submit.
    """
    row = conn.execute(
        "SELECT updated_at FROM tasks WHERE id=?", (tid,)).fetchone()
    stamp = (row["updated_at"] if row is not None else None) or now_iso()
    return f"{prefix}:{tid}:{stamp}"


completion_key = _completion_key


def record(conn: sqlite3.Connection, tid: str, *, completion_key: str,
           terminal_status: str, commit: bool = True) -> None:
    """Best-effort shadow evaluation at a terminal seam.

    Never raises: a scoring failure must not block completion or change task
    state. ``commit=False`` stages the rows in the caller's transaction for
    callers that own the commit boundary.
    """
    try:
        from .. import role_evaluation
        role_evaluation.evaluate_task(
            conn, tid, completion_key=completion_key,
            terminal_status=terminal_status, commit=commit)
    except Exception:  # noqa: BLE001 —— 评分失败不影响任务完成
        logger.exception(
            "role evaluation failed task=%s key=%s", tid, completion_key)


def run_pending(conn: sqlite3.Connection,
                pending: list[dict] | None) -> None:
    """Evaluate deferred terminal events after the caller's commit boundary."""
    for item in pending or ():
        record(
            conn, str(item["task_id"]),
            completion_key=str(item["completion_key"]),
            terminal_status=str(item.get("terminal_status") or "closed"))


def done_hook(conn: sqlite3.Connection, tid: str, *,
              completion_key: str | None = None,
              completion_prefix: str = "done",
              terminal_status: str = "done") -> None:
    """Stage the evaluation and commit the explicit done boundary."""
    key = completion_key or _completion_key(conn, tid, completion_prefix)
    record(conn, tid, completion_key=key, terminal_status=terminal_status,
           commit=False)
    conn.commit()


def closed_event(conn: sqlite3.Connection, tid: str, prefix: str) -> dict:
    """A pending closed evaluation for a child task closed by its parent."""
    return {
        "task_id": tid,
        "completion_key": _completion_key(conn, tid, prefix),
        "terminal_status": "closed",
    }


def closed_hook(conn: sqlite3.Connection, tid: str, *,
                completion_key: str | None = None,
                completion_prefix: str = "cancel",
                pending: list[dict] | None = None) -> None:
    """Record a closed event now, or append it to a caller-owned batch.

    When ``pending`` is given the caller owns the larger commit boundary and
    evaluates only after committing the closeout; otherwise this commits the
    closeout first and evaluates immediately.
    """
    key = completion_key or _completion_key(conn, tid, completion_prefix)
    if pending is not None:
        pending.append({
            "task_id": tid,
            "completion_key": key,
            "terminal_status": "closed",
        })
        return
    conn.commit()
    record(conn, tid, completion_key=key, terminal_status="closed")


def close_dispatch_children(conn: sqlite3.Connection,
                            tid: str) -> list[dict]:
    """Close a cancelled parent's dispatch children; return pending evals."""
    from .transition import _release_or_defer_claims, transition_task

    child_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') IN ('dispatch','dispatched') "
        "AND status NOT IN ('done','closed')", (tid,)).fetchall()]
    pending: list[dict] = []
    for cid in child_ids:
        moved = transition_task(
            conn, cid, "closed",
            fields={"lease_expires_at": None}, now=now_iso())
        if moved:
            pending.append(closed_event(conn, cid, "cancel_child"))
        _release_or_defer_claims(conn, cid, None, False, now_iso())
        for row in conn.execute(
                "SELECT id, source_task_id FROM task_dispatches "
                "WHERE target_task_id=? AND status IN "
                "('open','return_ready','returning')", (cid,)).fetchall():
            if row["source_task_id"] != tid:
                conn.execute(
                    "UPDATE task_dispatches SET status='cancelled', "
                    "updated_at=? WHERE id=?", (now_iso(), row["id"]))
    return pending


def close_delegation_children(conn: sqlite3.Connection,
                              tid: str) -> list[dict]:
    """Close a cancelled parent's delegation children; return pending evals."""
    from .. import runs as runs_service
    from .transition import transition_task

    child_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
        "AND parent_step_id IS NOT NULL "
        "AND status NOT IN ('done','closed')", (tid,)).fetchall()]
    pending: list[dict] = []
    for cid in child_ids:
        moved = transition_task(
            conn, cid, "closed",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"lease_expires_at": None}, now=now_iso())
        if moved:
            pending.append(closed_event(conn, cid, "cancel_child"))
        conn.execute(
            "UPDATE task_role_claims SET status='released', "
            "lease_expires_at=NULL, updated_at=? WHERE task_id=? "
            "AND status IN ('pending','working')", (now_iso(), cid))
        runs_service.abandon_active_runs_for_task(conn, cid, commit=False)
    return pending


def delete_for_task(conn: sqlite3.Connection, tid: str) -> None:
    """Physical task deletion is the only cleanup path (annotations first).

    Delegates to the owning module so ``role_evaluation`` stays the sole
    physical writer of ``role_evaluations`` / ``role_evaluation_annotations``.
    """
    from .. import role_evaluation
    role_evaluation.delete_for_task(conn, tid)


__all__ = [
    "close_delegation_children",
    "close_dispatch_children",
    "closed_event",
    "closed_hook",
    "completion_key",
    "delete_for_task",
    "done_hook",
    "record",
    "run_pending",
]
