"""Agent access boundaries owned by the service layer (#486).

The FastAPI adapter re-exports these helpers from ``anvil.api.access`` for
backward compatibility; use cases import them directly. Permission failures
raise API-neutral :class:`UseCaseError` subclasses with stable codes.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from .use_cases.errors import Conflict, Forbidden, NotFound


def is_agent(auth: Any) -> bool:
    # ANVIL_TEST_AUTH is a full test bypass identity, not a real Agent session.
    return bool(getattr(auth, "role", None)
                and getattr(auth, "role", None) != "human"
                and not getattr(auth, "test_bypass", False))


def _assert_task_bound(conn: sqlite3.Connection, auth: Any, tid: str) -> None:
    if getattr(auth, "task_id", None) and auth.task_id != tid:
        raise Forbidden("session is bound to another task")


def assert_task_bound(conn: sqlite3.Connection, auth: Any, tid: str) -> None:
    """Validate run-level binding only; claims still return 409 on contention."""
    _assert_task_bound(conn, auth, tid)


def task_read_filter(conn: sqlite3.Connection,
                     auth: Any) -> tuple[str | None, list]:
    """SQL predicate mirroring :func:`can_task_read` for paginated lists."""
    if not is_agent(auth):
        return None, []
    if getattr(auth, "task_id", None):
        return "t.id = ?", [auth.task_id]
    if _is_onboarding(conn, auth.role):
        return None, []
    role = auth.role or ""
    clause = (
        "(t.assignee=? OR t.planner=?"
        " OR EXISTS(SELECT 1 FROM task_assignees a WHERE a.task_id=t.id"
        " AND a.role_slug=?)"
        " OR EXISTS(SELECT 1 FROM task_reviewers rv WHERE rv.task_id=t.id"
        " AND rv.role_slug=?)"
        " OR (COALESCE(t.assignee,'')='' AND COALESCE(t.planner,'')=''"
        " AND NOT EXISTS(SELECT 1 FROM task_assignees a2 WHERE a2.task_id=t.id)"
        " AND NOT EXISTS(SELECT 1 FROM task_reviewers rv2 WHERE rv2.task_id=t.id)))"
    )
    return clause, [role, role, role, role]


def can_task_read(conn: sqlite3.Connection, auth: Any, tid: str) -> bool:
    """Non-raising participation check used for list filtering."""
    try:
        assert_task_read(conn, auth, tid)
        return True
    except (Forbidden, NotFound, Conflict):
        return False


def assert_task_read(conn: sqlite3.Connection, auth: Any, tid: str) -> None:
    """Agent read boundary; humans pass through."""
    if not is_agent(auth):
        return
    _assert_task_bound(conn, auth, tid)
    row = conn.execute(
        "SELECT assignee, planner FROM tasks WHERE id=?", (tid,)
    ).fetchone()
    if row is None:
        return  # caller decides 404
    if getattr(auth, "task_id", None):
        return
    bound: set[str] = set()
    if row["assignee"]:
        bound.add(str(row["assignee"]))
    if row["planner"]:
        bound.add(str(row["planner"]))
    bound.update(
        str(r["role_slug"]) for r in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?", (tid,)
        ).fetchall()
    )
    bound.update(
        str(r["role_slug"]) for r in conn.execute(
            "SELECT role_slug FROM task_reviewers WHERE task_id=?", (tid,)
        ).fetchall()
    )
    if not bound:
        return
    if auth.role in bound:
        return
    if _is_onboarding(conn, auth.role or ""):
        return
    raise Forbidden("agent is not a participant of this task")


def _is_onboarding(conn: sqlite3.Connection, role: str | None) -> bool:
    if not role:
        return False
    from . import roles as roles_service
    return roles_service.is_onboarding(conn, role)


def _workspace_member_write(conn: sqlite3.Connection, ws_id: str,
                            role: str | None) -> bool:
    if not role:
        return False
    row = conn.execute(
        "SELECT access FROM workspace_members WHERE workspace_id=? AND role_slug=?",
        (ws_id, role)).fetchone()
    return bool(row and row["access"] in ("write", "admin"))


def _task_in_workspace_for_role(conn: sqlite3.Connection, ws_id: str,
                                role: str | None, *, task_id: str | None = None) -> bool:
    if not role:
        return False
    sql = (
        "SELECT 1 FROM tasks t WHERE t.workspace_id=? AND ("
        " t.assignee=? OR t.planner=? OR EXISTS("
        "   SELECT 1 FROM task_assignees a WHERE a.task_id=t.id AND a.role_slug=?"
        " ))"
    )
    params: list = [ws_id, role, role, role]
    if task_id:
        sql += " AND t.id=?"
        params.append(task_id)
    return conn.execute(sql + " LIMIT 1", params).fetchone() is not None


def assert_workspace_read(conn: sqlite3.Connection, auth: Any, ws_id: str) -> None:
    if not is_agent(auth):
        return
    if _is_onboarding(conn, auth.role):
        return
    if _task_in_workspace_for_role(conn, ws_id, auth.role):
        return
    raise Forbidden("agent has no participating task in this workspace")


def assert_workspace_write(conn: sqlite3.Connection, auth: Any, ws_id: str,
                           task_id: str | None = None) -> None:
    if not is_agent(auth):
        return
    if getattr(auth, "task_id", None):
        if task_id and task_id != auth.task_id:
            raise Forbidden("session is bound to another task")
        if not _task_in_workspace_for_role(
                conn, ws_id, auth.role, task_id=auth.task_id):
            raise Forbidden("agent is not a participant of this workspace task")
        return
    if _is_onboarding(conn, auth.role) or _workspace_member_write(conn, ws_id, auth.role):
        return
    if _task_in_workspace_for_role(conn, ws_id, auth.role, task_id=task_id):
        return
    raise Forbidden("agent cannot write this workspace's knowledge")


def can_workspace_read(conn: sqlite3.Connection, auth: Any, ws_id: str) -> bool:
    try:
        assert_workspace_read(conn, auth, ws_id)
        return True
    except (Forbidden, NotFound, Conflict):
        return False


def assert_role_self(conn: sqlite3.Connection, auth: Any, slug: str) -> None:
    if not is_agent(auth):
        return
    if auth.role != slug:
        raise Forbidden("agent cannot read another role")


def assert_role_read(conn: sqlite3.Connection, auth: Any, slug: str) -> None:
    if not is_agent(auth):
        return
    if auth.role == slug or _is_onboarding(conn, auth.role):
        return
    raise Forbidden("agent cannot read another role")


def assert_run_read(conn: sqlite3.Connection, auth: Any, run: dict) -> None:
    if not is_agent(auth):
        return
    if getattr(auth, "task_id", None):
        if str(run.get("task_id") or "") != auth.task_id:
            raise Forbidden("session is bound to another task")
        return
    if run.get("role_slug") == auth.role:
        return
    if run.get("task_id"):
        assert_task_read(conn, auth, str(run["task_id"]))
        return
    raise Forbidden("run belongs to another role")


def enforce_task_permission(conn, task_id: str, action: str) -> None:
    """Apply the H10 permission matrix to a human-only task action."""
    from . import permissions
    from . import tasks as tasks_service

    task = tasks_service.get(conn, task_id)
    if task is None:
        raise NotFound("task not found")
    decision = permissions.can(
        "human", action,
        permissions.Target(type="task", id=str(task_id),
                           task_id=str(task_id)),
        permissions.Stage(task_id=str(task_id),
                          task_status=str(task["status"])))
    if decision.allowed:
        return
    if decision.kind == permissions.CONFLICT:
        raise Conflict(decision.reason)
    raise Forbidden(decision.reason)
