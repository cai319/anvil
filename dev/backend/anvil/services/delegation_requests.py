"""结构化委派请求（#35）：PM 登记意图，父 step 角色消费后创建 delegation。

原则「谁委派谁创建」：
- 请求本身不是 delegation，不写 tasks 行；
- 请求只唤醒父 step 角色；
- 父 step 角色消费请求时，才以 `created_by=agent:<父 step 角色>` 建工单。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import (
    artifact_sync, delegation_lineage, roles as roles_service,
    tasks as tasks_service,
)
from . import wake as wake_service


def _actor_label(role: str | None) -> str:
    role = str(role or "").strip()
    return "human" if role in ("", "human") else f"agent:{role}"


def _role_slug(actor: str | None) -> str:
    actor = str(actor or "").strip()
    return actor[len("agent:"):] if actor.startswith("agent:") else actor


def _due_at(ttl: int | None) -> str | None:
    if not ttl:
        return None
    try:
        seconds = int(ttl)
    except (TypeError, ValueError) as exc:
        raise ConflictError(f"ttl must be an integer number of seconds: {ttl!r}") from exc
    if seconds <= 0:
        raise ConflictError("ttl must be a positive number of seconds")
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _step_titles(conn: sqlite3.Connection, workflow_id: str | None,
                 *step_ids: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {sid: None for sid in step_ids if sid}
    if not workflow_id:
        return out
    for sid in list(out):
        row = conn.execute(
            "SELECT title FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (workflow_id, sid)).fetchone()
        out[sid] = row["title"] if row is not None else None
    return out


def _row(conn: sqlite3.Connection, row) -> dict:
    d = dict(row)
    d["scope_paths"] = jloads(d.pop("scope_paths_json", "[]"), [])
    d["acceptance"] = jloads(d.pop("acceptance_json", "[]"), [])
    titles = _step_titles(
        conn, d.get("workflow_id"), d.get("artifact_step_id"),
        d.get("blocking_step_id"))
    d["artifact_step_title"] = titles.get(d.get("artifact_step_id"))
    d["blocking_step_title"] = titles.get(d.get("blocking_step_id"))
    d["lineage"] = delegation_lineage.lineage_label(
        d.get("artifact_step_id"), d.get("blocking_step_id"))
    return d


def get_request(conn: sqlite3.Connection, request_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM delegation_requests WHERE id=?", (request_id,)).fetchone()
    return _row(conn, row) if row is not None else None


def list_requests(conn: sqlite3.Connection, task_id: str,
                  status: str | None = None) -> list[dict]:
    if task_id and tasks_service.get(conn, task_id) is None:
        raise LookupError(task_id)
    sql = "SELECT * FROM delegation_requests WHERE task_id=?"
    params: list = [task_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY created_at, rowid"
    return [_row(conn, r) for r in conn.execute(sql, params).fetchall()]


def cancel_stale(conn: sqlite3.Connection, *, now: str | None = None) -> int:
    """取消父 workflow 已收口 / 任务已终态的 pending 请求。

    这类请求已无法被父 step 角色消费（consume 会拒绝），不能长期留在 inbox
    或 pending 指标里；状态由本函数单写。
    """
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE delegation_requests SET status='cancelled', updated_at=? "
        "WHERE status='pending' AND ("
        "  workflow_id IN (SELECT id FROM workflows WHERE status!='running') "
        "  OR task_id IN (SELECT id FROM tasks WHERE status IN ('done','closed'))"
        ")", (stamp,))
    return int(cur.rowcount or 0)


def create_request(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    parent_step_id: str,
    assignee: str,
    artifact_step_id: str | None = None,
    blocking_step_id: str | None = None,
    scope_paths: list[str] | None = None,
    acceptance: list[str] | None = None,
    title: str | None = None,
    description: str | None = None,
    reason: str | None = None,
    ttl: int | None = None,
    requested_by: str | None = None,
    template: str | None = None,
    commit: bool = True,
) -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    actor_role = _role_slug(requested_by) or "human"
    if actor_role != "human" and not tasks_service.is_task_participant(
            conn, task_id, actor_role):
        raise ConflictError(
            f"requester {actor_role} is not a participant of task {task_id}")

    info = delegation_lineage.validate_lineage(
        conn, task_id=task_id, parent_step_id=parent_step_id,
        artifact_step_id=artifact_step_id, blocking_step_id=blocking_step_id,
        require_window=True)
    parent = info["parent_step"]
    parent_role = str(parent.get("role_slug") or "")
    if assignee == parent_role:
        raise ConflictError(
            f"cannot delegate to the current step's own role {parent_role}: "
            "the parent step would wait on itself")
    role_row = roles_service.get(conn, assignee)
    if role_row is None or not role_row.get("enabled", True):
        raise LookupError(f"delegate role not found or disabled: {assignee}")

    if template and template != artifact_sync.TEMPLATE_NAME:
        raise ConflictError(f"unknown delegation template: {template!r}")
    if template == artifact_sync.TEMPLATE_NAME:
        if not artifact_step_id:
            raise ConflictError(
                "artifact-sync template requires artifact_step_id")
        resolved = artifact_sync.resolve(
            scope_paths=scope_paths, acceptance=acceptance, ttl=ttl)
        scope_paths = resolved["scope_paths"]
        acceptance = resolved["acceptance"]
        ttl = resolved["ttl"]
        due_at = resolved["due_at"]
    else:
        due_at = _due_at(ttl)
    rid = new_id()
    now = now_iso()
    conn.execute(
        "INSERT INTO delegation_requests (id, task_id, workflow_id, "
        "parent_step_id, assignee, artifact_step_id, blocking_step_id, "
        "scope_paths_json, acceptance_json, title, description, reason, "
        "ttl_seconds, due_at, requested_by, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)",
        (rid, task_id, info["workflow"]["id"], parent_step_id, assignee,
         artifact_step_id or None, info["blocking_step_id"],
         jdumps(scope_paths or []), jdumps(acceptance or []),
         title or None, description or None, reason or None,
         int(ttl) if ttl else None, due_at, _actor_label(requested_by),
         now, now))
    label = title or f"修复 {artifact_step_id or '产物'}"
    wake_service.enqueue(
        conn, task_id=task_id, role_slug=parent_role,
        reason="delegation.requested", workflow_id=info["workflow"]["id"],
        step_id=parent_step_id,
        note=(f"结构化委派请求 {rid}：{label}；"
              f"{info['workflow']['id']} step {parent_step_id}。"
              f"请执行 `anvil task delegation-consume {rid}` 创建委派。"))
    if commit:
        conn.commit()
    return get_request(conn, rid)  # type: ignore[return-value]


def consume_request(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    actor: str | None,
    title: str | None = None,
    commit: bool = True,
) -> dict:
    """父 step 角色消费请求并创建 delegation；请求标记 consumed。"""
    req = get_request(conn, request_id)
    if req is None:
        raise LookupError(request_id)
    if req["status"] != "pending":
        raise ConflictError(
            f"delegation request {request_id} is {req['status']}, not pending")
    if req.get("workflow_id"):
        wf_row = conn.execute(
            "SELECT status FROM workflows WHERE id=?",
            (req["workflow_id"],)).fetchone()
        if wf_row is None or wf_row["status"] != "running":
            raise ConflictError(
                f"delegation request {request_id} belongs to workflow "
                f"{req['workflow_id']} which is no longer running; "
                "re-submit the request in the current execution")

    info = delegation_lineage.validate_lineage(
        conn, task_id=req["task_id"], parent_step_id=req["parent_step_id"],
        artifact_step_id=req.get("artifact_step_id"),
        blocking_step_id=req.get("blocking_step_id"),
        workflow_id=req.get("workflow_id"), require_window=True)
    parent = info["parent_step"]
    parent_role = str(parent.get("role_slug") or "")
    actor_role = _role_slug(actor)
    if actor_role != parent_role:
        raise ConflictError(
            f"only the parent step role '{parent_role}' can consume delegation "
            f"request {request_id} (谁委派谁创建); got {actor or 'anonymous'}")

    task_title = (title or req.get("title")
                  or f"修复 {req.get('artifact_step_id') or '产物'}")
    # 同一父 step 已有同名活跃委派时，消费请求只做幂等关联，不再重复建单。
    existing = conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? AND parent_step_id=? "
        "AND COALESCE(type,'')='delegation' AND COALESCE(assignee,'')=? "
        "AND title=? AND COALESCE(artifact_step_id,'')=? "
        "AND COALESCE(blocking_step_id,'')=? "
        "AND status NOT IN ('done','closed') AND archived_at IS NULL "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (req["task_id"], req["parent_step_id"], req["assignee"], task_title,
         req.get("artifact_step_id") or "", req.get("blocking_step_id") or ""),
    ).fetchone()
    if existing is not None:
        task = tasks_service.get(conn, str(existing["id"]))
    else:
        task = tasks_service.create(
            conn,
            title=task_title,
            type="delegation", assignee=req["assignee"],
            scope_paths=req.get("scope_paths") or [],
            acceptance=req.get("acceptance") or [],
            description=req.get("description"),
            created_by=f"agent:{parent_role}",
            parent_id=req["task_id"], parent_step_id=req["parent_step_id"],
            due_at=req.get("due_at"), reason=req.get("reason"),
            artifact_step_id=req.get("artifact_step_id"),
            blocking_step_id=req.get("blocking_step_id"),
            commit=False)
    cur = conn.execute(
        "UPDATE delegation_requests SET status='consumed', created_task_id=?, "
        "consumed_at=?, consumed_by=?, updated_at=? "
        "WHERE id=? AND status='pending'",
        (task["id"], now_iso(), _actor_label(actor or parent_role), now_iso(),
         request_id))
    if cur.rowcount != 1:
        conn.rollback()
        raise ConflictError(
            f"delegation request {request_id} was consumed concurrently")
    if commit:
        conn.commit()
    return task
