"""Agent Inbox 端点（拉模式）：check 只读、commit 推进 cursor。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import run_status, services
from ..deps import Auth, get_auth, get_db
from . import access

router = APIRouter()


def _current_run_context(conn, auth: Auth) -> tuple[str | None, str | None]:
    """绑定 run 的 (task_id, cycle_key)；旧行缺 cycle_key 时回退 slice_key。"""
    if not auth.run_id:
        return None, None
    row = conn.execute(
        "SELECT task_id, COALESCE(cycle_key, slice_key) AS cycle_key "
        "FROM runs WHERE id=?", (auth.run_id,)).fetchone()
    if row is None:
        return None, None
    return row["task_id"], row["cycle_key"]


def _effective_cycle(cycle_key: str | None, slice_key: str | None) -> str | None:
    """输入归一：cycle_key 优先；旧调用点只传 slice_key 时回退。"""
    return cycle_key if cycle_key is not None else slice_key


@router.get("/me/inbox")
def check_inbox(task_id: str | None = None, limit: int = 30,
                slice_key: str | None = None, cycle_key: str | None = None,
                task_wide: bool = False,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    if not auth.role or auth.role == "human":
        raise HTTPException(status_code=400, detail="agent session required")
    auth_task, auth_cycle = _current_run_context(conn, auth)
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
    effective = _effective_cycle(cycle_key, slice_key)
    if not task_wide and effective is None and task_id == auth_task:
        effective = auth_cycle
    if task_wide:
        effective = None
    items = services.agent_inbox.items(
        conn, auth.role, task_id, limit=limit, cycle_key=effective)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_key": effective,  # deprecated：contract 前保留旧字段
        "cursor": services.agent_inbox._cursor(
            conn, auth.role, task_id, cycle_key=effective),
        "unread": services.agent_inbox.unread_count(
            conn, auth.role, task_id, cycle_key=effective),
        "items": items,
    }


@router.post("/me/inbox/commit")
def commit_inbox(body: dict, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    if not auth.role or auth.role == "human":
        raise HTTPException(status_code=400, detail="agent session required")
    auth_task, auth_cycle = _current_run_context(conn, auth)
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
    effective = _effective_cycle(body.get("cycle_key"), body.get("slice_key"))
    if task_wide:
        effective = None
    elif effective is None and task_id == auth_task:
        effective = auth_cycle
    up_to = int(body.get("up_to") or 0)
    if not task_id or up_to <= 0:
        raise HTTPException(status_code=422, detail="task_id and up_to are required")
    access.assert_task_read(conn, auth, task_id)
    cursor = services.agent_inbox.commit(
        conn, auth.role, task_id, up_to, cycle_key=effective)
    return {
        "task_id": task_id,
        "cycle_key": effective,
        "slice_key": effective,  # deprecated：contract 前保留旧字段
        "cursor": cursor,
    }
