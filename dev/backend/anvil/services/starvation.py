"""委派饥饿追踪与升级告警（#36）。

委派子任务因治理闸门（并发/预算/冻结）无法启动时，仅在 audit 里留一条
`starvation` 不足以让 PM 发现。这里持久化首次阻塞时刻，超过阈值后向
PM（planner，或参与任务的 `pm` 角色）和父 step 角色发可见 mention，
并让子任务投影带上「被治理阻塞」原因。

状态只做记录/清理，不改变治理闸门本身；派发优先级由 delivery queue 负责。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .. import config
from ..util import jdumps, now_iso
from . import ledger


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def get(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT task_id, reason, first_seen_at, last_seen_at, alerted_at "
        "FROM task_starvation WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def record(conn: sqlite3.Connection, task_id: str, reason: str,
           now: str | None = None) -> dict:
    """记录首次被阻塞时刻（幂等）；后续 tick 只更新原因与最后出现时间。"""
    stamp = now or now_iso()
    reason = str(reason or "").strip() or "blocked by governance"
    if get(conn, task_id) is None:
        conn.execute(
            "INSERT INTO task_starvation "
            "(task_id, reason, first_seen_at, last_seen_at, alerted_at) "
            "VALUES (?,?,?,?,NULL)", (task_id, reason, stamp, stamp))
    else:
        conn.execute(
            "UPDATE task_starvation SET reason=?, last_seen_at=? WHERE task_id=?",
            (reason, stamp, task_id))
    return get(conn, task_id)  # type: ignore[return-value]


def clear(conn: sqlite3.Connection, task_id: str) -> None:
    conn.execute("DELETE FROM task_starvation WHERE task_id=?", (task_id,))


def prune(conn: sqlite3.Connection) -> int:
    """清掉已离开 todo 的追踪行；仍在 todo 的阻塞项保留首次时刻。"""
    cur = conn.execute(
        "DELETE FROM task_starvation WHERE task_id NOT IN ("
        "  SELECT id FROM tasks WHERE status='todo' AND archived_at IS NULL)")
    return int(cur.rowcount or 0)


def _role_enabled(conn: sqlite3.Connection, role: str | None) -> bool:
    if not role or role == "human":
        return False
    row = conn.execute("SELECT enabled FROM roles WHERE slug=?", (role,)).fetchone()
    return bool(row and row["enabled"])


def _is_participant(conn: sqlite3.Connection, task_id: str, role: str) -> bool:
    if conn.execute(
            "SELECT 1 FROM task_assignees WHERE task_id=? AND role_slug=? LIMIT 1",
            (task_id, role)).fetchone() is not None:
        return True
    row = conn.execute("SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
    return bool(row and row["assignee"] == role)


def _child(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, title, type, status, parent_id, parent_step_id, "
        "parent_workflow_id FROM tasks WHERE id=?", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _parent_step_role(conn: sqlite3.Connection, child: dict) -> str | None:
    step_id = child.get("parent_step_id")
    if not step_id:
        return None
    wf_id = child.get("parent_workflow_id")
    if wf_id:
        row = conn.execute(
            "SELECT role_slug FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wf_id, step_id)).fetchone()
    else:
        row = conn.execute(
            "SELECT ws.role_slug FROM workflow_steps ws "
            "JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND ws.step_id=? AND w.status='running' "
            "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
            (child.get("parent_id"), step_id)).fetchone()
    return row["role_slug"] if row is not None and row["role_slug"] else None


def alert_recipients(conn: sqlite3.Connection, child: dict) -> list[str]:
    """PM（planner 或参与任务的 pm）+ 父 step 角色；去重且只保留启用角色。"""
    parent_id = child.get("parent_id")
    roles: list[str] = []

    parent = conn.execute(
        "SELECT assignee, planner FROM tasks WHERE id=?", (parent_id,)).fetchone()
    planner = parent["planner"] if parent is not None else None
    if _role_enabled(conn, planner):
        roles.append(str(planner))
    elif _role_enabled(conn, "pm") and parent_id and _is_participant(conn, parent_id, "pm"):
        roles.append("pm")

    step_role = _parent_step_role(conn, child)
    if _role_enabled(conn, step_role):
        roles.append(str(step_role))

    if not roles and parent is not None and _role_enabled(conn, parent["assignee"]):
        roles.append(str(parent["assignee"]))

    out: list[str] = []
    for role in roles:
        if role not in out:
            out.append(role)
    return out


def _emit_mention(conn: sqlite3.Connection, child: dict, target: str,
                  message: str) -> None:
    """在父任务时间线写一条 system mention，进入目标角色的拉取式 inbox。"""
    ledger.emit(
        conn, "message.mention", task_id=child.get("parent_id"),
        workflow_id=child.get("parent_workflow_id"),
        step_id=child.get("parent_step_id"),
        actor_type="system", actor="system",
        payload={"target": target, "message": message,
                 "event": "delegation_starved"},
        mirror_activity=True, activity_kind="mention",
        activity_role="system")


def maybe_alert(conn: sqlite3.Connection, task_id: str,
                now: str | None = None) -> bool:
    """超过阈值时生成可见告警（幂等：只告警一次）。返回是否本次升级。"""
    rec = get(conn, task_id)
    if rec is None or rec.get("alerted_at"):
        return False
    start = _parse(rec.get("first_seen_at"))
    stamp = _parse(now) or datetime.now(timezone.utc)
    if start is None:
        return False
    elapsed = max(0.0, (stamp - start).total_seconds())
    if elapsed < float(config.STARVATION_ALERT_SECONDS):
        return False

    child = _child(conn, task_id)
    if (child is None or str(child.get("type") or "") != "delegation"
            or not child.get("parent_id") or not child.get("parent_step_id")):
        return False
    recipients = alert_recipients(conn, child)
    if not recipients:
        return False

    reason = rec.get("reason") or "blocked by governance"
    step = child.get("parent_step_id")
    message = (
        f"[委派被治理阻塞] 子任务 {task_id}《{child.get('title') or ''}》"
        f"已阻塞约 {int(elapsed)} 秒，父步骤 {step} 正在等待。"
        f"原因：{reason}。请检查并发/预算/冻结闸门，必要时调整任务优先级。")
    for role in recipients:
        _emit_mention(conn, child, role, message)
    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id, action="delegation.starved",
        payload=jdumps({
            "reason": reason,
            "blocked_seconds": int(elapsed),
            "step_id": step,
            "alerted_roles": recipients,
        }))
    conn.execute(
        "UPDATE task_starvation SET alerted_at=? WHERE task_id=?",
        (stamp.isoformat(), task_id))
    return True
