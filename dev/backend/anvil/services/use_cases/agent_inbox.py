"""Agent inbox pull-mode use cases (#486)."""
from __future__ import annotations

from ... import run_status
from .. import access_control as access
from .. import agent_inbox as inbox_service
from . import inputs
from .errors import BadRequest, Forbidden, NotFound, ValidationFailed
from .principal import Principal
from .unit_of_work import UnitOfWork


def _require_agent(principal: Principal | None) -> Principal:
    if principal is None or not principal.role or principal.role == "human":
        raise BadRequest("agent session required")
    return principal


def _current_run_context(conn, principal: Principal):
    if not principal.run_id:
        return None, None, None
    row = conn.execute(
        "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
        (principal.run_id,)).fetchone()
    if row is None:
        return None, None, None
    return (row["task_id"], row["cycle_key"],
            str(row["step_id"] or "").strip() or None)


def _default_task(conn, principal: Principal, auth_task: str | None) -> str:
    if auth_task:
        return auth_task
    row = conn.execute(
        "SELECT task_id FROM runs WHERE role_slug=? AND task_id IS NOT NULL "
        f"AND status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)}) "
        "ORDER BY started_at DESC LIMIT 1", (principal.role,)
    ).fetchone()
    return row["task_id"] if row else ""


def check_inbox(conn, principal: Principal | None, *, task_id: str | None = None,
                limit: int = 30, cycle_id: str | None = None,
                slice_id: str | None = None, task_wide: bool = False) -> dict:
    p = _require_agent(principal)
    auth_task, auth_cycle, auth_slice = _current_run_context(conn, p)
    if p.task_id:
        if task_id and task_id != p.task_id:
            raise Forbidden("session is bound to another task")
        task_id = p.task_id
    if not task_id:
        task_id = auth_task or _default_task(conn, p, auth_task)
    if not task_id:
        raise ValidationFailed("task_id is required")
    access.assert_task_read(conn, p, task_id)
    effective = cycle_id
    if not task_wide and effective is None and task_id == auth_task:
        effective = auth_cycle
    if task_wide:
        effective = None
    effective_slice = slice_id if slice_id is not None else (
        None if task_wide or cycle_id else auth_slice)
    if effective_slice:
        effective = effective if effective is not None else auth_cycle
    items = inbox_service.items(
        conn, p.role, task_id, limit=limit, cycle_key=effective,
        slice_id=effective_slice)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_id": effective_slice,
        "cursor": inbox_service._cursor(
            conn, p.role, task_id, cycle_key=effective,
            slice_id=effective_slice),
        "unread": inbox_service.unread_count(
            conn, p.role, task_id, cycle_key=effective,
            slice_id=effective_slice),
        "items": items,
    }


def commit_inbox(conn, principal: Principal | None, body) -> dict:
    p = _require_agent(principal)
    data = inputs.payload(body)
    inputs.reject_legacy_execution_inputs(data)
    auth_task, auth_cycle, auth_slice = _current_run_context(conn, p)
    task_id = str(data.get("task_id") or "")
    if p.task_id:
        if task_id and task_id != p.task_id:
            raise Forbidden("session is bound to another task")
        task_id = p.task_id
    if not task_id:
        task_id = auth_task or _default_task(conn, p, auth_task)
    task_wide = bool(data.get("task_wide"))
    effective = data.get("cycle_id")
    requested_slice = data.get("slice_id")
    if task_wide:
        effective = None
    elif effective is None and task_id == auth_task:
        effective = auth_cycle
    effective_slice = (
        str(requested_slice).strip() if requested_slice else
        (None if task_wide or data.get("cycle_id") else auth_slice))
    up_to = int(data.get("up_to") or 0)
    if not task_id or up_to <= 0:
        raise ValidationFailed("task_id and up_to are required")
    access.assert_task_read(conn, p, task_id)
    with UnitOfWork(conn).transaction():
        cursor = inbox_service.commit(
            conn, p.role, task_id, up_to, cycle_key=effective,
            slice_id=effective_slice)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_id": effective_slice,
        "cursor": cursor,
    }
