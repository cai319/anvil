"""Planning-feedback status use case (#486)."""
from __future__ import annotations

from .. import planning_feedback
from .errors import BadRequest, NotFound
from .unit_of_work import UnitOfWork


def list_open(conn, task_id: str, limit: int = 10) -> dict:
    items = planning_feedback.list_open(conn, task_id=task_id, limit=limit)
    return {"count": len(items), "items": items}


def update_status(conn, anomaly_id: int, status: str, *,
                  actor: str | None = None) -> dict:
    try:
        with UnitOfWork(conn).transaction():
            item = planning_feedback.acknowledge(
                conn, anomaly_id, status, actor=actor or "human")
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    if item is None:
        raise NotFound("planning feedback not found")
    return item
