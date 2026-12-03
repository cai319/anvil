"""Agent Inbox 端点（拉模式）：check 只读、commit 推进 cursor。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import run_status, services
from ..deps import Auth, get_auth, get_db
from . import access
from .cycle_input import (
    reject_legacy_execution_inputs,
    reject_legacy_execution_query,
)

from ..api_models import ContractRouter

router = ContractRouter()


def _current_run_context(
        conn, auth: Auth) -> tuple[str | None, str | None, str | None]:
    """绑定 run 的 (task_id, cycle_key, slice_id/step_id)。"""
    if not auth.run_id:
        return None, None, None
    row = conn.execute(
        "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
        (auth.run_id,)).fetchone()
    if row is None:
        return None, None, None
    return (row["task_id"], row["cycle_key"],
            str(row["step_id"] or "").strip() or None)


@router.get("/me/inbox")
def check_inbox(request: Request, task_id: str | None = None, limit: int = 30,
                cycle_id: str | None = None,
                slice_id: str | None = None,
                task_wide: bool = False,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    reject_legacy_execution_query(request)
    if not auth.role or auth.role == "human":
        raise HTTPException(status_code=400, detail="agent session required")
    auth_task, auth_cycle, auth_slice = _current_run_context(conn, auth)
    if auth.task_id:
        if task_id and task_id != auth.task_id:
            raise HTTPException(status_code=403, detail="session is bound to another task")
        task_id = auth.task_id
    if not task_id:
        task_id = auth_task
        if not task_id:
            row = conn.execute(
                "SELECT task_id FROM runs WHERE role_slug=? AND task_id IS NOT NULL "
                f"AND status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)}) "
                "ORDER BY started_at DESC LIMIT 1", (auth.role,)
            ).fetchone()
            task_id = row["task_id"] if row else None
    if not task_id:
        raise HTTPException(status_code=422, detail="task_id is required")
    access.assert_task_read(conn, auth, task_id)
    effective = cycle_id
    if not task_wide and effective is None and task_id == auth_task:
        effective = auth_cycle
    if task_wide:
        effective = None
    # #222：run 绑定到具体 Slice 时，默认使用 per-Slice cursor + 可见性投影。
    # 显式 cycle_id/task_wide 仍走旧 cycle 路径（legacy 读保持可用）。
    effective_slice = slice_id if slice_id is not None else (
        None if task_wide or cycle_id else auth_slice)
    if effective_slice:
        effective = effective if effective is not None else auth_cycle
    items = services.agent_inbox.items(
        conn, auth.role, task_id, limit=limit, cycle_key=effective,
        slice_id=effective_slice)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_id": effective_slice,
        "cursor": services.agent_inbox._cursor(
            conn, auth.role, task_id, cycle_key=effective,
            slice_id=effective_slice),
        "unread": services.agent_inbox.unread_count(
            conn, auth.role, task_id, cycle_key=effective,
            slice_id=effective_slice),
        "items": items,
    }


@router.post("/me/inbox/commit")
def commit_inbox(body: dict, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    reject_legacy_execution_inputs(body)
    if not auth.role or auth.role == "human":
        raise HTTPException(status_code=400, detail="agent session required")
    auth_task, auth_cycle, auth_slice = _current_run_context(conn, auth)
    task_id = str(body.get("task_id") or "")
    if auth.task_id:
        if task_id and task_id != auth.task_id:
            raise HTTPException(status_code=403, detail="session is bound to another task")
        task_id = auth.task_id
    if not task_id:
        task_id = auth_task or ""
    if not task_id:
        row = conn.execute(
            "SELECT task_id FROM runs WHERE role_slug=? AND task_id IS NOT NULL "
            f"AND status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)}) "
            "ORDER BY started_at DESC LIMIT 1", (auth.role,)
        ).fetchone()
        task_id = row["task_id"] if row else ""
    task_wide = bool(body.get("task_wide"))
    effective = body.get("cycle_id")
    requested_slice = body.get("slice_id")
    if task_wide:
        effective = None
    elif effective is None and task_id == auth_task:
        effective = auth_cycle
    effective_slice = (
        str(requested_slice).strip() if requested_slice else
        (None if task_wide or body.get("cycle_id") else auth_slice))
    up_to = int(body.get("up_to") or 0)
    if not task_id or up_to <= 0:
        raise HTTPException(status_code=422, detail="task_id and up_to are required")
    access.assert_task_read(conn, auth, task_id)
    cursor = services.agent_inbox.commit(
        conn, auth.role, task_id, up_to, cycle_key=effective,
        slice_id=effective_slice)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_id": effective_slice,
        "cursor": cursor,
    }
