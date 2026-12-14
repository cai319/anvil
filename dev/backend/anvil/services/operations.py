"""Operator kill switches: four distinct, individually callable operations (#343).

Each operation has exactly one job and one audit action:

* :func:`stop_cycles` / :func:`resume_cycles` stop new RSI cycles and evaluation
  admission. Publishing and in-flight workflows keep working.
* :func:`stop_publishing` / :func:`resume_publishing` refuse new snapshot
  publishes. In-flight workflows keep their pinned maps and nothing is
  terminated; stopping cycles is independent.
* :func:`pause_workflow` / :func:`terminate_workflow` delegate to the
  workflow-scoped #340 seams, so only the named workflow is affected and its
  ``role -> snapshot`` map never changes.
* :func:`rollback_role` delegates to :func:`anvil.services.role_space.rollback`,
  which moves the publish pointer for new workflows only.

The two boolean switches persist in ``settings`` so they survive a restart and
cannot be confused with the feature flags they compose with.
"""
from __future__ import annotations

import sqlite3

from ..util import now_iso
from . import ledger

CYCLES_STOPPED_KEY = "operations.cycles_stopped"
PUBLISHING_STOPPED_KEY = "operations.publishing_stopped"

ACTION_CYCLES_STOP = "operations.cycles.stop"
ACTION_CYCLES_RESUME = "operations.cycles.resume"
ACTION_PUBLISHING_STOP = "operations.publishing.stop"
ACTION_PUBLISHING_RESUME = "operations.publishing.resume"
ACTION_PUBLISHING_BLOCKED = "operations.publishing.blocked"


def _stopped(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return bool(row is not None and str(row["value"]) == "1")


def _set_stopped(conn: sqlite3.Connection, key: str, stopped: bool) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (key, "1" if stopped else "0", now_iso()))


def cycles_stopped(conn: sqlite3.Connection) -> bool:
    """True when new RSI cycles/evaluation admission must not start."""
    return _stopped(conn, CYCLES_STOPPED_KEY)


def publishing_stopped(conn: sqlite3.Connection) -> bool:
    """True when new snapshot publishes must be refused."""
    return _stopped(conn, PUBLISHING_STOPPED_KEY)


def stop_cycles(conn: sqlite3.Connection, *, actor: str = "human",
                reason: str | None = None) -> dict:
    """Stop new RSI cycles/evaluation without touching publishing/workflows."""
    changed = not cycles_stopped(conn)
    if changed:
        _set_stopped(conn, CYCLES_STOPPED_KEY, True)
        ledger.emit_audit(
            conn, role_slug=actor, task_id=None, action=ACTION_CYCLES_STOP,
            payload={"operation": "cycles", "stopped": True,
                     "reason": reason, "actor": actor})
    conn.commit()
    return {"operation": "cycles", "stopped": True, "changed": changed,
            "reason": reason, "actor": actor}


def resume_cycles(conn: sqlite3.Connection, *, actor: str = "human",
                  reason: str | None = None) -> dict:
    """Allow new RSI cycles/evaluation again; publishing was never stopped."""
    changed = cycles_stopped(conn)
    if changed:
        _set_stopped(conn, CYCLES_STOPPED_KEY, False)
        ledger.emit_audit(
            conn, role_slug=actor, task_id=None, action=ACTION_CYCLES_RESUME,
            payload={"operation": "cycles", "stopped": False,
                     "reason": reason, "actor": actor})
    conn.commit()
    return {"operation": "cycles", "stopped": False, "changed": changed,
            "reason": reason, "actor": actor}


class PublishingStopped(ValueError):
    """A new publish was refused because an operator stopped publishing."""


def guard_publishing(conn: sqlite3.Connection, *, role: str,
                     entry: str) -> None:
    """Refuse a publish while the publishing switch is stopped; audit it.

    In-flight workflows are not touched: the publish pointer is only the
    default for new workflows. Callers must not catch this and publish anyway.
    """
    if not publishing_stopped(conn):
        return
    ledger.emit_audit(
        conn, role_slug=role or "system", task_id=None,
        action=ACTION_PUBLISHING_BLOCKED,
        payload={"entry": entry, "role": role, "operation": "publishing"},
        now=now_iso())
    conn.commit()
    raise PublishingStopped(
        "publishing is stopped by an operator (operations.publishing.stop)")


def stop_publishing(conn: sqlite3.Connection, *, actor: str = "human",
                    reason: str | None = None) -> dict:
    """Stop new snapshot publishes; never terminates or switches workflows."""
    changed = not publishing_stopped(conn)
    if changed:
        _set_stopped(conn, PUBLISHING_STOPPED_KEY, True)
        ledger.emit_audit(
            conn, role_slug=actor, task_id=None, action=ACTION_PUBLISHING_STOP,
            payload={"operation": "publishing", "stopped": True,
                     "reason": reason, "actor": actor})
    conn.commit()
    return {"operation": "publishing", "stopped": True, "changed": changed,
            "reason": reason, "actor": actor}


def resume_publishing(conn: sqlite3.Connection, *, actor: str = "human",
                      reason: str | None = None) -> dict:
    """Allow new snapshot publishes again; cycles state is independent."""
    changed = publishing_stopped(conn)
    if changed:
        _set_stopped(conn, PUBLISHING_STOPPED_KEY, False)
        ledger.emit_audit(
            conn, role_slug=actor, task_id=None, action=ACTION_PUBLISHING_RESUME,
            payload={"operation": "publishing", "stopped": False,
                     "reason": reason, "actor": actor})
    conn.commit()
    return {"operation": "publishing", "stopped": False, "changed": changed,
            "reason": reason, "actor": actor}


def pause_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                   reason: str, actor: str = "human") -> dict:
    """Pause one workflow via the #340 seam; its version map stays fixed."""
    from . import workflow as workflow_service
    result = workflow_service.pause_workflow(
        conn, workflow_id, reason=reason, actor=actor)
    return {"operation": "pause", **result}


def terminate_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                       reason: str, actor: str = "human") -> dict:
    """Terminate one workflow via the #340 seam; other workflows are untouched."""
    from . import workflow as workflow_service
    result = workflow_service.terminate_workflow(
        conn, workflow_id, reason=reason, actor=actor)
    return {"operation": "terminate", **result}


_UNSET = object()


def rollback_role(conn: sqlite3.Connection, slug: str, version: int, *,
                  actor: str = "human", reason: str | None = None,
                  expected_version: int | None | object = _UNSET) -> dict:
    """Move new-workflow defaults to a prior snapshot; never rewrites in-flight.

    Delegates to the #340 CAS rollback seam, which also emits ``role.rollback``.
    Other roles and already-created workflow maps are untouched.
    """
    from . import role_space
    kwargs: dict = {}
    if expected_version is not _UNSET:
        kwargs["expected_version"] = expected_version
    result = role_space.rollback(
        conn, slug, version, actor=actor, reason=reason, **kwargs)
    return {"operation": "rollback", **result}


def status(conn: sqlite3.Connection) -> dict:
    """Current switch state; workflows/pause state is per-workflow, not here."""
    return {
        "cycles": {"stopped": cycles_stopped(conn)},
        "publishing": {"stopped": publishing_stopped(conn)},
    }
