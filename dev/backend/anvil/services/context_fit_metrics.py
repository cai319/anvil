"""Context-fit metrics and historical replay (#389).

Aggregates the additive ledgers and audits; never changes workflow state.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime

from ..util import jloads
from . import (
    context_fit, planning_feedback, planning_metrics, remediation_read_model,
)


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _task_clause(task_id: str | None) -> tuple[str, tuple]:
    if task_id:
        return "WHERE task_id=? ", (task_id,)
    return "", ()


def _rate(numerator: int, denominator: int) -> float:
    return round(float(numerator) / float(denominator), 4) if denominator else 0.0


def _resolution_seconds(conn: sqlite3.Connection,
                        task_id: str | None) -> dict:
    clause, params = _task_clause(task_id)
    where = clause + ("AND " if clause else "WHERE ") + "status IN (?,?) "
    rows = conn.execute(
        "SELECT created_at, updated_at FROM context_fit_anomalies " + where,
        (*params, planning_feedback.STATUS_ACKNOWLEDGED,
         planning_feedback.STATUS_APPLIED)).fetchall()
    values: list[float] = []
    for row in rows:
        try:
            start = datetime.fromisoformat(
                str(row["created_at"]).replace("Z", "+00:00"))
            end = datetime.fromisoformat(
                str(row["updated_at"]).replace("Z", "+00:00"))
            values.append(max(0.0, (end - start).total_seconds()))
        except ValueError:
            continue
    return {
        "resolved": len(values),
        "avg_seconds": round(sum(values) / len(values), 2) if values else 0.0,
    }


def summary(conn: sqlite3.Connection, *, task_id: str | None = None) -> dict:
    clause, params = _task_clause(task_id)
    rows = conn.execute(
        "SELECT cause, suggested_level, mode, confidence "
        "FROM context_remediations " + clause, params).fetchall()
    by_cause = Counter(row["cause"] for row in rows)
    by_level = Counter(row["suggested_level"] for row in rows)
    by_mode = Counter(row["mode"] for row in rows)
    confidences = [float(row["confidence"]) for row in rows]

    succeeded = Counter()
    events = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE event_type='audit.context.remediation_succeeded' "
        "ORDER BY id").fetchall()
    for event in events:
        payload = jloads(event["payload_json"], {})
        if task_id and str(payload.get("task_id") or "") != task_id:
            continue
        succeeded[str(payload.get("level") or "")] += 1

    escalations = 0
    for event in conn.execute(
            "SELECT payload_json FROM events "
            "WHERE event_type='audit.context.fit_human_escalated' "
            "ORDER BY id").fetchall():
        payload = jloads(event["payload_json"], {})
        if task_id and str(payload.get("task_id") or "") != task_id:
            continue
        escalations += 1

    cache_read = input_tokens = output_tokens = 0
    usage = conn.execute(
        "SELECT SUM(cache_read_tokens), SUM(input_tokens), "
        "SUM(output_tokens) FROM token_usage WHERE run_id IN ("
        "SELECT run_id FROM context_remediations " + clause + ")",
        params).fetchone()
    if usage is not None:
        cache_read = _as_int(usage[0])
        input_tokens = _as_int(usage[1])
        output_tokens = _as_int(usage[2])
    step_row = conn.execute(
        "SELECT COUNT(DISTINCT step_id) FROM context_remediations " + clause,
        params).fetchone()
    steps = _as_int(step_row[0] if step_row else 0)

    group_clause, group_params = _task_clause(task_id)
    repeated = conn.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT step_id, cause FROM context_remediations " + group_clause +
        "GROUP BY step_id, cause HAVING COUNT(*) > 1)",
        group_params).fetchone()
    total_groups = conn.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT step_id, cause FROM context_remediations " + group_clause +
        "GROUP BY step_id, cause)", group_params).fetchone()
    repeated_n = _as_int(repeated[0] if repeated else 0)
    total_groups_n = _as_int(total_groups[0] if total_groups else 0)

    planning_contracts = planning_metrics.summary(conn, task_id=task_id)
    feedback_summary = planning_feedback.summary(conn, task_id=task_id)
    feedback_summary["contract_validation"] = planning_contracts
    return {
        "remediations": {
            "total": len(rows),
            "by_cause": dict(by_cause),
            "by_level": dict(by_level),
            "by_mode": dict(by_mode),
            "confidence": {
                "avg": round(sum(confidences) / len(confidences), 4)
                if confidences else 0.0,
                "min": round(min(confidences), 4) if confidences else 0.0,
                "max": round(max(confidences), 4) if confidences else 0.0,
            },
        },
        "success": {
            "succeeded": sum(succeeded.values()),
            "by_level": dict(succeeded),
            "rate_by_level": {
                level: _rate(succeeded.get(level, 0), count)
                for level, count in by_level.items()
            },
        },
        "escalations": {
            "count": escalations,
            "rate": _rate(escalations, len(rows)),
        },
        "cost": {
            "cache_read_tokens": cache_read,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "steps_resolved": steps,
            "cache_read_per_step": (
                round(cache_read / steps, 2) if steps else 0.0),
        },
        "recurrence": {
            "repeated_groups": repeated_n,
            "total_groups": total_groups_n,
            "rate": _rate(repeated_n, total_groups_n),
        },
        "planning_feedback": feedback_summary,
        "planning_contracts": planning_contracts,
        "evidence_remediation": remediation_read_model.fallback_metrics(
            conn, task_id=task_id),
        "resolution": _resolution_seconds(conn, task_id),
    }


def replay(conn: sqlite3.Connection, *, run_id: str) -> dict | None:
    """Read-only historical replay; writes no business state."""
    return context_fit.replay_classification(conn, run_id=run_id)
