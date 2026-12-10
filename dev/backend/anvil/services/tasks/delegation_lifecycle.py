"""Delegation publisher closeout (#302).

``withdraw`` closes a delegation child before the owner submits; ``covered``
accepts it as already satisfied. Both release the parent delegation gate and
wake the parent exactly once. ``transition.py`` keeps the public names and the
single-writer rule for ``tasks.status``; this module owns the closeout body so
the state machine does not grow into a second god module.
"""
from __future__ import annotations

import sqlite3

from ...util import ConflictError, now_iso


def closeout(conn: sqlite3.Connection, tid: str, actor: str | None, *,
             action: str, reason: str | None = None) -> dict:
    """Publisher closeout before owner submission; the audit row is the retry key."""
    # Lazy imports: transition.py re-exports the public entry points, so a
    # module-level import here would close an import cycle.
    from ._common import _audit
    from .query import get
    from .transition import _release_or_defer_claims, transition_task

    target, event = (
        ("closed", "withdrawn") if action == "withdraw" else ("done", "covered"))
    audit_action = f"delegation.{action}"
    reason = (reason or "").strip() or (
        "publisher withdrew before owner submission" if action == "withdraw"
        else "accepted as covered without owner submission")
    now = now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        t = get(conn, tid)
        if t is None:
            raise LookupError(tid)
        if not t.get("parent_step_id"):
            raise ConflictError(f"task {tid} is not a delegation task")
        status = str(t.get("status") or "")
        prior = conn.execute(
            "SELECT 1 FROM audit WHERE task_id=? AND action=? LIMIT 1",
            (tid, audit_action)).fetchone()  # retry key
        if status == target and prior is not None:
            conn.rollback()
            return get(conn, tid)
        if status == "in_review":
            raise ConflictError(
                f"task {tid} is in_review; the owner has submitted. "
                "Use delegation accept/reject instead of publisher closeout")
        if status not in ("todo", "in_progress"):
            raise ConflictError(
                f"task {tid} is {status}; closeout requires todo or in_progress")
        if not transition_task(
                conn, tid, target, from_statuses=("todo", "in_progress"),
                fields={"lease_expires_at": None}, now=now):
            raise ConflictError(
                f"task {tid} state changed; refresh before closeout")
        from .. import runs as runs_service
        runs_service.abandon_active_runs_for_task(conn, tid, commit=False)
        _release_or_defer_claims(conn, tid, None, False, now)
        conn.execute(
            "UPDATE wake_requests SET status='skipped', claimed_at=?, detail=? "
            "WHERE task_id=? AND status='pending'",
            (now, f"delegation {event}", tid))
        from .. import child_handoff
        handoff = child_handoff.notify(
            conn, get(conn, tid) or t, event, actor=actor, summary=reason)
        _audit(conn, actor, tid, audit_action, {
            "delegator": t.get("created_by"), "owner": t.get("assignee"),
            "reason": reason, "outcome": event, "status": target,
            "idempotency_key": f"{audit_action}:{tid}",
            "parent_wake": {
                "status": "enqueued" if handoff.wake_id else "none",
                "wake_id": handoff.wake_id, "reason": handoff.wake_reason,
                "audience": handoff.audience, "publisher": handoff.publisher},
        })
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return get(conn, tid)
