"""PlanningFeedback (#391): advisory signals for Cindy's later planning.

The service records *why* a Slice repeatedly failed to fit and what the
planner could change next time. It never creates, splits or rewrites a
Slice/Step, never changes acceptance, and never releases a HITL gate. Any real
plan change remains Cindy's normal planning/revision output.
"""
from __future__ import annotations

import sqlite3

from ..util import jdumps, jloads, now_iso
from . import ledger

TRIGGER_R2_USED = "r2_used"
TRIGGER_R2_EXHAUSTED = "r2_exhausted"
TRIGGER_REPEAT = "repeat"
TRIGGER_PLANNING_EXHAUSTED = "planning_exhausted"
TRIGGER_R4_SCOPING = "r4_scoping"
TRIGGERS = frozenset({
    TRIGGER_R2_USED, TRIGGER_R2_EXHAUSTED, TRIGGER_REPEAT,
    TRIGGER_PLANNING_EXHAUSTED, TRIGGER_R4_SCOPING,
})

SEVERITY_LOW = "low"
SEVERITY_ELEVATED = "elevated"
SEVERITIES = frozenset({SEVERITY_LOW, SEVERITY_ELEVATED})

STATUS_OPEN = "open"
STATUS_ACKNOWLEDGED = "acknowledged"
STATUS_APPLIED = "applied"
STATUS_DISMISSED = "dismissed"
STATUSES = frozenset({
    STATUS_OPEN, STATUS_ACKNOWLEDGED, STATUS_APPLIED, STATUS_DISMISSED,
})

RECOMMEND_SPLIT_ACCEPTANCE = "split_by_acceptance"
RECOMMEND_SPLIT_ARTIFACT = "split_by_artifact"
RECOMMEND_MERGE = "merge_steps"
RECOMMEND_ADJUST_ENTRY = "adjust_entry_acceptance"
RECOMMEND_KEEP = "keep_watching"

AUDIT_RECORDED = "context.fit_planning_anomaly_recorded"
AUDIT_ACKNOWLEDGED = "context.fit_planning_anomaly_acknowledged"


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _pattern_key(cause: str, role: str | None, evidence: dict) -> str:
    acceptance = _as_int(evidence.get("acceptance_item_count"))
    artifacts = _as_int(evidence.get("artifact_count"))
    return f"{cause}:{role or '-'}:acceptance={acceptance}:artifacts={artifacts}"


def _recommendation(cause: str, evidence: dict) -> str:
    if cause == "intrinsic_scope":
        if _as_int(evidence.get("acceptance_item_count")) >= 6:
            return RECOMMEND_SPLIT_ACCEPTANCE
        if _as_int(evidence.get("artifact_count")) >= 4:
            return RECOMMEND_SPLIT_ARTIFACT
    if cause == "repeated_reread":
        return RECOMMEND_KEEP
    return RECOMMEND_KEEP


def _reasoning(cause: str, trigger: str, severity: str,
               evidence: dict) -> str:
    parts = [
        f"cause={cause}",
        f"trigger={trigger}",
        f"severity={severity}",
        f"acceptance_items={_as_int(evidence.get('acceptance_item_count'))}",
        f"artifacts={_as_int(evidence.get('artifact_count'))}",
    ]
    for key in ("window_before", "window_after", "occurrences",
                "cold_cic_tokens", "tool_output_tokens"):
        if key in evidence:
            parts.append(f"{key}={evidence[key]}")
    if severity == SEVERITY_ELEVATED:
        parts.append("context remained too large after the enabled ladder")
    return "; ".join(parts)


def _row_dict(row) -> dict:
    item = dict(row)
    item["evidence"] = jloads(item.pop("evidence_json", "{}"), {})
    return item


def get(conn: sqlite3.Connection, anomaly_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM context_fit_anomalies WHERE id=?",
        (int(anomaly_id),)).fetchone()
    return _row_dict(row) if row is not None else None


def record(conn: sqlite3.Connection, *, cause: str, trigger: str,
           task_id: str | None = None, workflow_id: str | None = None,
           step_id: str | None = None, slice_id: str | None = None,
           role_slug: str | None = None, run_id: str | None = None,
           confidence: float = 0.0, severity: str | None = None,
           evidence: dict | None = None,
           now: str | None = None) -> int | None:
    """Upsert one advisory anomaly; ``(slice, cause, trigger)`` is the key."""
    if trigger not in TRIGGERS:
        return None
    evidence = dict(evidence or {})
    slice_key = str(slice_id or step_id or run_id or "__task__")
    severity = severity or (
        SEVERITY_LOW if trigger == TRIGGER_R2_USED else SEVERITY_ELEVATED)
    if severity not in SEVERITIES:
        severity = SEVERITY_ELEVATED
    pattern = _pattern_key(cause, role_slug, evidence)
    recommendation = _recommendation(cause, evidence)
    reasoning = _reasoning(cause, trigger, severity, evidence)
    stamp = now or now_iso()
    existing = conn.execute(
        "SELECT id FROM context_fit_anomalies "
        "WHERE slice_id=? AND cause=? AND trigger=?",
        (slice_key, cause, trigger)).fetchone()
    if existing is not None:
        anomaly_id = int(existing["id"])
        conn.execute(
            "UPDATE context_fit_anomalies SET "
            "task_id=COALESCE(?, task_id), "
            "workflow_id=COALESCE(?, workflow_id), "
            "step_id=COALESCE(?, step_id), role_slug=COALESCE(?, role_slug), "
            "confidence=?, pattern_key=?, severity=?, evidence_json=?, "
            "reasoning=?, recommendation=?, updated_at=? WHERE id=?",
            (task_id, workflow_id, step_id, role_slug, float(confidence),
             pattern, severity, jdumps(evidence), reasoning, recommendation,
             stamp, anomaly_id))
        return anomaly_id
    cur = conn.execute(
        "INSERT INTO context_fit_anomalies "
        "(task_id, workflow_id, step_id, slice_id, role_slug, cause, "
        " confidence, pattern_key, severity, trigger, evidence_json, "
        " reasoning, recommendation, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (task_id, workflow_id, step_id, slice_key, role_slug, cause,
         float(confidence), pattern, severity, trigger, jdumps(evidence),
         reasoning, recommendation, STATUS_OPEN, stamp, stamp))
    anomaly_id = int(cur.lastrowid)
    ledger.emit_audit(
        conn, role_slug=role_slug, task_id=task_id, action=AUDIT_RECORDED,
        payload={
            "anomaly_id": anomaly_id, "task_id": task_id,
            "workflow_id": workflow_id, "step_id": step_id,
            "slice_id": slice_key, "cause": cause, "severity": severity,
            "trigger": trigger, "pattern_key": pattern,
            "recommendation": recommendation,
        }, now=stamp)
    return anomaly_id


def note_repeat(conn: sqlite3.Connection, *, task_id: str | None,
                workflow_id: str | None, step_id: str | None,
                role_slug: str | None, cause: str, confidence: float = 0.0,
                now: str | None = None) -> int | None:
    """Raise one elevated signal when the same Slice/cause recurs."""
    if not step_id:
        return None
    row = conn.execute(
        "SELECT COUNT(*) FROM context_remediations "
        "WHERE step_id=? AND cause=?", (step_id, cause)).fetchone()
    occurrences = _as_int(row[0] if row else 0)
    if occurrences < 2:
        return None
    return record(
        conn, cause=cause, trigger=TRIGGER_REPEAT, task_id=task_id,
        workflow_id=workflow_id, step_id=step_id, role_slug=role_slug,
        confidence=confidence, severity=SEVERITY_ELEVATED,
        evidence={"occurrences": occurrences}, now=now)


def list_open(conn: sqlite3.Connection, *, task_id: str | None = None,
              limit: int = 10) -> list[dict]:
    limit = max(1, min(50, _as_int(limit, 10)))
    clause = "WHERE status=? "
    params: list = [STATUS_OPEN]
    if task_id:
        clause += "AND task_id=? "
        params.append(task_id)
    rows = conn.execute(
        "SELECT * FROM context_fit_anomalies " + clause +
        "ORDER BY CASE severity WHEN 'elevated' THEN 0 ELSE 1 END, "
        "updated_at DESC, id DESC LIMIT ?",
        (*params, limit)).fetchall()
    return [_row_dict(row) for row in rows]


def render_block(conn: sqlite3.Connection, task_id: str | None,
                 limit: int = 5) -> str:
    """JIT top-k block for Cindy's planning/revision packet."""
    items = list_open(conn, task_id=task_id, limit=limit)
    if not items:
        return ""
    lines = ["## PlanningFeedback（供 Cindy 规划/修订评估）"]
    for item in items:
        lines.append(
            f"- [{item['severity']}] {item['cause']} "
            f"({item['pattern_key']})：{item['reasoning']}；"
            f"推荐：{item['recommendation']}；状态：{item['status']}")
    return "\n".join(lines)


def acknowledge(conn: sqlite3.Connection, anomaly_id: int, status: str, *,
                actor: str | None = None,
                now: str | None = None) -> dict | None:
    if status not in STATUSES:
        raise ValueError(f"unsupported status: {status}")
    row = conn.execute(
        "SELECT * FROM context_fit_anomalies WHERE id=?",
        (int(anomaly_id),)).fetchone()
    if row is None:
        return None
    old = row["status"]
    stamp = now or now_iso()
    conn.execute(
        "UPDATE context_fit_anomalies SET status=?, updated_at=? WHERE id=?",
        (status, stamp, int(anomaly_id)))
    ledger.emit_audit(
        conn, role_slug=actor, task_id=row["task_id"],
        action=AUDIT_ACKNOWLEDGED,
        payload={
            "anomaly_id": int(anomaly_id), "old_status": old,
            "new_status": status, "actor": actor,
        }, now=stamp)
    return get(conn, anomaly_id)


def summary(conn: sqlite3.Connection, *, task_id: str | None = None) -> dict:
    clause = "WHERE task_id=? " if task_id else ""
    params = (task_id,) if task_id else ()
    rows = conn.execute(
        "SELECT trigger, severity, status, COUNT(*) AS n "
        "FROM context_fit_anomalies " + clause +
        "GROUP BY trigger, severity, status", params).fetchall()
    severities = {str(row["severity"]) for row in rows}
    triggers = {str(row["trigger"]) for row in rows}
    return {
        "by_trigger": {
            trigger: sum(row["n"] for row in rows
                         if str(row["trigger"]) == trigger)
            for trigger in triggers
        },
        "by_severity": {
            severity: sum(row["n"] for row in rows
                          if str(row["severity"]) == severity)
            for severity in severities
        },
        "total": sum(row["n"] for row in rows),
    }
