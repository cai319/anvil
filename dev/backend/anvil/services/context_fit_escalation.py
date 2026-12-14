"""R4 structured human escalation (#388).

Only acceptance/scope/requirements changes and unattributable operations
problems become a HumanTodo. Planning/scoping problems are recorded as
PlanningFeedback instead. The todo is advisory for unrelated work; the
existing HITL gate blocks the affected step.
"""
from __future__ import annotations

import sqlite3

from ..util import jloads, now_iso
from . import human_todos, ledger

SOURCE = "context_fit_r4"
ACTION = "escalate"
AUDIT_ACTION = "context.fit_human_escalated"


def _attempted(conn: sqlite3.Connection, step_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT suggested_level, cause, COUNT(*) AS n "
        "FROM context_remediations WHERE step_id=? "
        "GROUP BY suggested_level, cause ORDER BY suggested_level",
        (step_id,)).fetchall()
    return [
        {"level": row["suggested_level"], "cause": row["cause"],
         "count": int(row["n"])}
        for row in rows
    ]


def _open_anomaly(conn: sqlite3.Connection, step_id: str):
    return conn.execute(
        "SELECT id, cause, severity, recommendation FROM context_fit_anomalies "
        "WHERE step_id=? AND status='open' "
        "ORDER BY CASE severity WHEN 'elevated' THEN 0 ELSE 1 END, "
        "id DESC LIMIT 1", (step_id,)).fetchone()


def _audit_once(conn: sqlite3.Connection, object_id: str, payload: dict,
                now: str) -> None:
    event_type = f"audit.{AUDIT_ACTION}"
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=? "
        "ORDER BY id DESC LIMIT 100", (event_type,)).fetchall()
    for row in rows:
        data = jloads(row["payload_json"], {})
        if str(data.get("object_id") or "") == object_id:
            return
    ledger.emit_audit(
        conn, role_slug=payload.get("role"), task_id=payload.get("task_id"),
        action=AUDIT_ACTION, payload={**payload, "object_id": object_id},
        now=now)


def escalate(conn: sqlite3.Connection, *, decision, task_id: str | None,
             workflow_id: str, step_id: str, role_slug: str | None,
             run_id: str | None, now: str | None = None) -> dict:
    """Create/refresh exactly one structured HumanTodo for the step."""
    stamp = now or now_iso()
    object_id = f"{workflow_id}:{step_id}"
    params = dict(decision.parameters or {})
    requires_acceptance = bool(params.get("requires_acceptance_change"))
    kind = "l2_request" if requires_acceptance else "l3_ops"
    attempted = _attempted(conn, step_id)
    anomaly = _open_anomaly(conn, step_id)
    recommendation = (
        anomaly["recommendation"] if anomaly is not None
        else ("adjust_acceptance_or_scope" if requires_acceptance
              else "handle_manually_or_ops"))
    cause = getattr(decision.cause, "value", decision.cause)
    context = {
        "object_id": object_id,
        "task_id": task_id,
        "workflow_id": workflow_id,
        "step_id": step_id,
        "role": role_slug,
        "run_id": run_id,
        "cause": cause,
        "confidence": decision.confidence,
        "reason": decision.reason,
        "attempted_levels": attempted,
        "recommendation": recommendation,
        "planning_feedback_id": (
            int(anomaly["id"]) if anomaly is not None else None),
        "expected_cost": (
            f"已记录 {sum(item['count'] for item in attempted)} 次自动修复尝试；"
            "继续自动重试预计没有增量效果"),
        "do_not_auto_retry": [
            "same_cic_retry", "same_strategy", "same_budget",
            "same_tool_catalog",
        ],
        "hitl_gate_required": requires_acceptance,
    }
    todo = human_todos.upsert(
        conn,
        object_type="workflow_step", object_id=object_id,
        action=ACTION, kind=kind, source=SOURCE, blocking=False,
        title=f"上下文修复需要人工裁决：{step_id}",
        task_id=task_id, context=context,
        expected_action=(
            "调整验收/范围、请 Cindy 规划修订、换策略或人工处理；"
            "在决定前不要重新自动恢复"),
        provenance=SOURCE, now=stamp)
    _audit_once(
        conn, object_id,
        {"task_id": task_id, "workflow_id": workflow_id, "step_id": step_id,
         "role": role_slug, "run_id": run_id, "cause": cause,
         "confidence": decision.confidence, "kind": kind,
         "recommendation": recommendation},
        stamp)
    return todo.as_dict()
