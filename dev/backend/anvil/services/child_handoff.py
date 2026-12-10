"""Child-result handoff: who owns a delegated/dispatched result, and where it goes.

A delegation result belongs to the role that published the child (the parent
step role), not to the human inbox. Whether a human later sees the result is
decided by the publisher's own slice: its gate/acceptance, if any, raises the
normal human-facing surfaces. This module therefore only classifies the
audience (publisher / human / ops) and moves the result there; it never invents
a second human decision path.

``workflow_steps`` remains the scheduler write surface and ``workflow_slices``
its read model; parent coordinates are resolved from the workflow step, with a
fallback to the task's latest running workflow when legacy rows point at an old
execution.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from ..util import jdumps

AUDIENCE_PUBLISHER = "publisher"
AUDIENCE_HUMAN = "human"
AUDIENCE_OPS = "ops"

DISPATCH_TYPES = ("dispatch", "dispatched")

#: A handoff that cannot be re-delivered is retried at most once per window.
_HANDOFF_RETRY_SECONDS = 600


@dataclass(frozen=True)
class ChildHandoff:
    audience: str
    publisher: str | None = None
    task_id: str | None = None          # parent task
    workflow_id: str | None = None
    step_id: str | None = None
    reason: str = ""
    child_id: str | None = None
    #: Wake request created by :func:`notify` for the publisher, when one was
    #: enqueued. Closeout audit records this as the parent-wake result.
    wake_id: int | None = None
    wake_reason: str | None = None

    @property
    def is_human(self) -> bool:
        return self.audience == AUDIENCE_HUMAN

    @property
    def is_publisher(self) -> bool:
        return self.audience == AUDIENCE_PUBLISHER


def _as_dict(value) -> dict:
    if value is None:
        return {}
    return value if isinstance(value, dict) else dict(value)


def _agent_role(created_by) -> str | None:
    text = str(created_by or "")
    if not text.startswith("agent:"):
        return None
    role = text[len("agent:"):].strip()
    return role or None


def _role_available(conn: sqlite3.Connection, role: str | None) -> bool:
    if not role:
        return False
    try:
        row = conn.execute(
            "SELECT enabled FROM roles WHERE slug=?", (role,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row is not None and row["enabled"])


def parent_target(conn: sqlite3.Connection, child: dict) -> dict | None:
    """Resolve the child's parent task/workflow/step and current step role.

    ``parent_workflow_id`` may point at an execution that no longer has the
    step (old execution after a restart); fall back to the task's latest
    running workflow so a handoff is not silently dropped.
    """
    parent_id = str(child.get("parent_id") or "")
    step_id = str(child.get("parent_step_id") or "")
    if not parent_id or not step_id:
        return None
    workflow_id = str(child.get("parent_workflow_id") or "")
    row = None
    if workflow_id:
        row = conn.execute(
            "SELECT workflow_id, step_id, role_slug FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?",
            (workflow_id, step_id)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT ws.workflow_id, ws.step_id, ws.role_slug "
            "FROM workflow_steps ws JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND ws.step_id=? AND w.status='running' "
            "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
            (parent_id, step_id)).fetchone()
    if row is None:
        return None
    role = str(row["role_slug"] or "")
    return {
        "task_id": parent_id,
        "workflow_id": str(row["workflow_id"]),
        "step_id": str(row["step_id"]),
        "role_slug": role or None,
    }


def _dispatch_row(conn: sqlite3.Connection, child_id: str) -> dict | None:
    row = conn.execute(
        "SELECT requested_by, source_task_id, source_workflow_id, source_step_id "
        "FROM task_dispatches WHERE target_task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (child_id,)).fetchone()
    return dict(row) if row is not None else None


def route(conn: sqlite3.Connection, child) -> ChildHandoff:
    """Classify where a child result belongs."""
    child = _as_dict(child)
    child_id = str(child.get("id") or "")
    child_type = str(child.get("type") or "")
    if child_type in DISPATCH_TYPES:
        dispatch = _dispatch_row(conn, child_id)
        if dispatch is None:
            return ChildHandoff(AUDIENCE_OPS, reason="dispatch_missing",
                                child_id=child_id)
        requester = str(dispatch.get("requested_by") or "")
        base = dict(
            publisher=requester or None,
            task_id=str(dispatch.get("source_task_id") or "") or None,
            workflow_id=str(dispatch.get("source_workflow_id") or "") or None,
            step_id=str(dispatch.get("source_step_id") or "") or None,
            child_id=child_id,
        )
        if requester == "human":
            return ChildHandoff(AUDIENCE_HUMAN, reason="dispatch_human", **base)
        if _role_available(conn, requester):
            return ChildHandoff(AUDIENCE_PUBLISHER, reason="dispatch_publisher",
                                **base)
        return ChildHandoff(AUDIENCE_OPS,
                            reason="dispatch_publisher_unavailable", **base)

    parent = parent_target(conn, child)
    assignee = str(child.get("assignee") or "")
    original = _agent_role(child.get("created_by"))
    current = (parent or {}).get("role_slug")
    base = dict(
        task_id=(parent or {}).get("task_id") or str(child.get("parent_id") or "") or None,
        workflow_id=(parent or {}).get("workflow_id"),
        step_id=(parent or {}).get("step_id") or str(child.get("parent_step_id") or "") or None,
        child_id=child_id,
    )
    candidate = current or original
    if candidate:
        if candidate == assignee:
            return ChildHandoff(AUDIENCE_HUMAN, reason="self_delegation", **base)
        if _role_available(conn, candidate):
            return ChildHandoff(AUDIENCE_PUBLISHER, publisher=candidate,
                                reason="agent_publisher", **base)
        return ChildHandoff(AUDIENCE_OPS, publisher=candidate,
                            reason="publisher_unavailable", **base)
    return ChildHandoff(AUDIENCE_HUMAN, reason="human_publisher", **base)


def result_summary(conn: sqlite3.Connection, task_id: str | None,
                   limit: int = 1500) -> str:
    """Latest human-readable submit summary for a child task."""
    if not task_id:
        return ""
    row = conn.execute(
        "SELECT summary FROM task_role_claims WHERE task_id=? AND summary IS NOT NULL "
        "AND summary<>'' ORDER BY submitted_at DESC LIMIT 1",
        (task_id,)).fetchone()
    text = str(row["summary"] or "") if row else ""
    if not text:
        row = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id=? AND action='submit' "
            "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
        if row is not None:
            try:
                import json
                payload = json.loads(row["payload_json"] or "{}")
                text = str(payload.get("summary") or "")
            except (TypeError, ValueError):
                text = ""
    if not text:
        row = conn.execute(
            "SELECT title, description FROM tasks WHERE id=?", (task_id,)).fetchone()
        text = ((str(row["title"] or "") if row else "")
                or (str(row["description"] or "") if row else ""))
    return text[:limit]


def _review_children(conn: sqlite3.Connection,
                     handoff: ChildHandoff) -> list[dict]:
    if not handoff.task_id or not handoff.step_id:
        return []
    sql = (
        "SELECT id, title FROM tasks WHERE parent_id=? AND parent_step_id=? "
        "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
        "AND status='in_review'")
    params: list = [handoff.task_id, handoff.step_id]
    if handoff.workflow_id:
        sql += " AND (parent_workflow_id IS NULL OR parent_workflow_id=?)"
        params.append(handoff.workflow_id)
    sql += " ORDER BY created_at, id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _submitted_note(conn: sqlite3.Connection, handoff: ChildHandoff,
                    child_id: str, summary: str) -> str:
    children = _review_children(conn, handoff)
    if not children:
        children = [{"id": child_id, "title": ""}]
    labels = "、".join(
        f"{row['id']}《{str(row.get('title') or '')[:60]}》" for row in children)
    note = (
        f"[委派待验收] {labels} 已提交。先 `anvil task show <子任务ID>` 查看产出，"
        "再 `anvil task delegation-accept` 或 `delegation-reject`；处理完继续父步骤。")
    if summary:
        note += f" 最近结果：{summary[:800]}"
    return note


def _event_note(conn: sqlite3.Connection, handoff: ChildHandoff, event: str,
                child_id: str, summary: str) -> tuple[str, str]:
    """Return (wake reason, note) for a publisher handoff event."""
    title = str(_child_title(conn, child_id) or "")[:60]
    if event == "submitted":
        return "delegation.submitted", _submitted_note(
            conn, handoff, child_id, summary)
    if event == "accepted":
        return "delegation.accepted", (
            f"[委派已解除] 子任务 {child_id}《{title}》已验收通过；父步骤 "
            f"{handoff.step_id} 的委派门已释放，继续推进并提交。"
            + (f" 结果：{summary[:800]}" if summary else ""))
    if event == "cancelled":
        return "delegation.cancelled", (
            f"[委派已取消] 子任务 {child_id}《{title}》被人工终止，视为已解除；"
            f"父步骤 {handoff.step_id} 不再被阻塞，继续推进并提交。")
    if event == "withdrawn":
        return "delegation.withdrawn", (
            f"[委派已撤回] 子任务 {child_id}《{title}》由发布者撤回，视为已解除；"
            f"父步骤 {handoff.step_id} 不再被阻塞，继续推进并提交。"
            + (f" 原因：{summary[:800]}" if summary else ""))
    if event == "covered":
        return "delegation.covered", (
            f"[委派已覆盖] 子任务 {child_id}《{title}》无需负责人提交即被视为已覆盖；"
            f"父步骤 {handoff.step_id} 不再被阻塞，继续推进并提交。"
            + (f" 原因：{summary[:800]}" if summary else ""))
    return "delegation.updated", (
        f"[委派更新] 子任务 {child_id}《{title}》{event}；请查看后继续父步骤。")


def _child_title(conn: sqlite3.Connection, child_id: str) -> str:
    row = conn.execute("SELECT title FROM tasks WHERE id=?", (child_id,)).fetchone()
    return str(row["title"] or "") if row is not None else ""


def _enqueue(conn: sqlite3.Connection, handoff: ChildHandoff, event: str,
             child_id: str, summary: str) -> tuple[int | None, str | None]:
    from . import wake as wake_service
    if not handoff.publisher or not handoff.task_id or not handoff.step_id:
        return None, None
    reason, note = _event_note(conn, handoff, event, child_id, summary)
    return wake_service.enqueue(
        conn, task_id=handoff.task_id, role_slug=handoff.publisher,
        workflow_id=handoff.workflow_id, step_id=handoff.step_id,
        reason=reason, note=note), reason


def _ops_alert(conn: sqlite3.Connection, handoff: ChildHandoff, child: dict,
               event: str, summary: str) -> None:
    """Platform/data defect: keep it out of the human business inbox."""
    from . import human_todos, ledger
    child_id = str(child.get("id") or "")
    title = _child_title(conn, child_id)
    ledger.emit_audit(
        conn, role_slug=None, task_id=handoff.task_id or child_id,
        action="delegation.handoff_ops",
        payload=jdumps({
            "child_id": child_id, "event": event,
            "reason": handoff.reason, "publisher": handoff.publisher,
            "step_id": handoff.step_id,
        }))
    try:
        human_todos.upsert(
            conn, object_type="task", object_id=child_id, action="repair",
            kind="l3_ops", blocking=False,
            title=f"委派发布者不可用：{title or child_id}",
            task_id=handoff.task_id,
            expected_action="修复发布者角色，或人工关闭该委派",
            context={"source": "child_handoff", "event": event,
                     "reason": handoff.reason, "child_id": child_id,
                     "publisher": handoff.publisher,
                     "parent_step_id": handoff.step_id,
                     "summary": summary[:800]},
            provenance="child_handoff")
    except Exception:  # noqa: BLE001 —— ops 记录失败不影响业务写入
        pass


def ops_alert(conn: sqlite3.Connection, child, event: str,
              summary: str = "") -> ChildHandoff:
    """Record a handoff that cannot reach a publisher as an L3 ops item."""
    child = _as_dict(child)
    handoff = route(conn, child)
    _ops_alert(conn, handoff, child, event, summary)
    return handoff


def notify(conn: sqlite3.Connection, child, event: str, *,
           actor: str | None = None,
           summary: str | None = None) -> ChildHandoff:
    """Write the handoff mention/wake and return the audience it used.

    The caller owns the transaction. Events handled here are result handoffs:
    ``submitted``, ``accepted``, ``cancelled`` plus the publisher closeout
    events ``withdrawn`` and ``covered``. Rejecting a child wakes its owner for
    rework and stays on the existing task-level wake path.
    """
    child = _as_dict(child)
    child_id = str(child.get("id") or "")
    handoff = route(conn, child)
    title = _child_title(conn, child_id)
    text = summary if summary is not None else result_summary(conn, child_id)
    text = str(text or "")

    from .tasks.timeline import mention
    from .mention_intent import MentionContext

    if handoff.audience == AUDIENCE_PUBLISHER:
        target = handoff.publisher
        if event == "submitted":
            mention(conn, child_id, actor or "system", target,
                    f"委派已提交，请验收：{text[:800]}")
            if handoff.task_id:
                mention(
                    conn, handoff.task_id, actor or "system", target,
                    f"委派 {child_id}《{title}》已提交，请验收。"
                    + (f"结果：{text[:800]}" if text else ""))
        elif event == "accepted":
            if actor != target:
                mention(
                    conn, child_id, actor or "system", target,
                    "委派已验收，请继续父 step")
            if handoff.task_id:
                mention(
                    conn, handoff.task_id, actor or "system", target,
                    f"委派 {child_id}《{title}》已验收通过；父步骤门已释放，继续推进。"
                    + (f"结果：{text[:800]}" if text else ""))
        elif event == "cancelled" and handoff.task_id:
            mention(
                conn, handoff.task_id, actor or "system", target,
                f"委派 {child_id}《{title}》已取消，视为解除；父步骤可继续。")
        elif event == "withdrawn" and handoff.task_id:
            mention(
                conn, handoff.task_id, actor or "system", target,
                f"委派 {child_id}《{title}》已由发布者撤回；父步骤门已释放。"
                + (f"原因：{text[:800]}" if text else ""))
        elif event == "covered" and handoff.task_id:
            mention(
                conn, handoff.task_id, actor or "system", target,
                f"委派 {child_id}《{title}》已按「无需提交即覆盖」关闭；"
                "父步骤门已释放。"
                + (f"原因：{text[:800]}" if text else ""))
        wake_id, wake_reason = _enqueue(conn, handoff, event, child_id, text)
        if wake_id is not None:
            handoff = replace(
                handoff, wake_id=wake_id, wake_reason=wake_reason)
        return handoff

    if handoff.audience == AUDIENCE_HUMAN:
        if event == "submitted":
            mention(
                conn, child_id, actor or "system", "human",
                f"委派 {child_id}《{title}》已提交，请验收：{text[:800]}",
                context=MentionContext.DELEGATION_SUBMITTED)
        return handoff

    _ops_alert(conn, handoff, child, event, text)
    return handoff


def ensure_wake(conn: sqlite3.Connection, child) -> bool:
    """Re-enqueue a missing publisher wake for an already-submitted child.

    Used by the reconcile phase to repair rows that submitted while the old
    code routed their review to the human inbox. Idempotent: a pending wake or
    a recent ``delegation.handoff_ensured`` audit entry skips the enqueue.
    """
    child = _as_dict(child)
    child_id = str(child.get("id") or "")
    if not child_id:
        return False
    handoff = route(conn, child)
    if not handoff.is_publisher or not handoff.publisher:
        return False
    if str(child.get("status") or "") != "in_review":
        return False
    if not (handoff.task_id and handoff.workflow_id and handoff.step_id):
        return False
    existing = conn.execute(
        "SELECT 1 FROM wake_requests WHERE status='pending' AND task_id=? "
        "AND role_slug=? AND COALESCE(workflow_id,'')=? "
        "AND COALESCE(step_id,'')=? AND reason='delegation.submitted' LIMIT 1",
        (handoff.task_id, handoff.publisher, handoff.workflow_id,
         handoff.step_id)).fetchone()
    if existing is not None:
        return False
    cutoff = (datetime.now(timezone.utc)
              - timedelta(seconds=_HANDOFF_RETRY_SECONDS)).isoformat()
    recent = conn.execute(
        "SELECT 1 FROM audit WHERE action='delegation.handoff_ensured' "
        "AND payload_json LIKE ? AND created_at > ? LIMIT 1",
        (f"%\"child_id\": \"{child_id}\"%", cutoff)).fetchone()
    if recent is not None:
        return False
    summary = result_summary(conn, child_id)
    wake_id, _wake_reason = _enqueue(
        conn, handoff, "submitted", child_id, summary)
    if wake_id is None:
        return False
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=None, task_id=handoff.task_id,
        action="delegation.handoff_ensured",
        payload=jdumps({"child_id": child_id, "wake_id": wake_id,
                        "publisher": handoff.publisher,
                        "step_id": handoff.step_id}))
    return True


def reconcile(conn: sqlite3.Connection, limit: int = 50) -> int:
    """Repair submitted delegation handoffs missing a publisher wake."""
    rows = conn.execute(
        "SELECT id, title, type, parent_id, parent_step_id, parent_workflow_id, "
        "assignee, created_by, status FROM tasks WHERE type='delegation' "
        "AND status='in_review' ORDER BY updated_at, id LIMIT ?",
        (max(1, int(limit)),)).fetchall()
    return sum(1 for row in rows if ensure_wake(conn, dict(row)))
