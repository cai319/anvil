"""Read-only runtime reconciliation for `anvil upgrade --doctor` (#42).

The report never mutates state. Each section is intentionally small and
actionable: expired role tokens, stale runs/workflows, sessions pointing at a
missing/disabled runtime, and legacy per-cycle context slots.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config
from ..util import now_iso
from . import ledger

REPAIR_ACTIONS = (
    "expired_tokens", "stale_runs", "stale_workflows", "legacy_context_slots")


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def report(conn: sqlite3.Connection, *, now: str | None = None,
           stale_hours: float | None = None) -> dict:
    """返回只读对账结果；不写任何表。"""
    stamp = _parse(now) or datetime.now(timezone.utc)
    hours = float(config.RECONCILE_STALE_HOURS if stale_hours is None else stale_hours)
    cutoff = (stamp - timedelta(hours=hours)).isoformat()
    now_iso = stamp.isoformat()

    expired_tokens = [
        {"role_slug": r["role_slug"], "expires_at": r["expires_at"]}
        for r in conn.execute(
            "SELECT role_slug, expires_at FROM sessions "
            "WHERE role_slug IS NOT NULL AND role_slug != 'human' "
            "AND expires_at IS NOT NULL AND expires_at < ? "
            "ORDER BY expires_at", (now_iso,)).fetchall()
    ]

    stale_runs = [
        {"run_id": r["id"], "role_slug": r["role_slug"],
         "task_id": r["task_id"], "status": r["status"],
         "started_at": r["started_at"]}
        for r in conn.execute(
            "SELECT id, role_slug, task_id, status, started_at FROM runs "
            "WHERE status IN ('running','suspended') "
            "AND started_at IS NOT NULL AND started_at < ? "
            "ORDER BY started_at", (cutoff,)).fetchall()
    ]

    stale_workflows = [
        {"workflow_id": r["id"], "task_id": r["task_id"],
         "status": r["status"], "updated_at": r["updated_at"]}
        for r in conn.execute(
            "SELECT id, task_id, status, updated_at FROM workflows "
            "WHERE status='running' AND updated_at IS NOT NULL "
            "AND updated_at < ? ORDER BY updated_at", (cutoff,)).fetchall()
    ]

    missing_runtimes = [
        {"role_slug": r["role_slug"], "task_key": r["task_key"],
         "runtime_id": r["runtime_id"], "runtime_status": r["runtime_status"],
         "runtime_enabled": r["runtime_enabled"]}
        for r in conn.execute(
            "SELECT s.role_slug, s.task_key, s.runtime_id, "
            "r.status AS runtime_status, r.enabled AS runtime_enabled "
            "FROM role_task_sessions s LEFT JOIN runtimes r "
            "ON r.id=s.runtime_id "
            "WHERE s.runtime_id IS NOT NULL AND s.runtime_id != '' "
            "AND (r.id IS NULL OR r.enabled=0) "
            "ORDER BY s.role_slug, s.task_key").fetchall()
    ]

    legacy_slots = int(conn.execute(
        "SELECT COUNT(*) FROM role_task_sessions "
        "WHERE slice_id IS NULL AND slice_key IS NOT NULL").fetchone()[0])

    counts = {
        "expired_role_tokens": len(expired_tokens),
        "stale_runs": len(stale_runs),
        "stale_workflows": len(stale_workflows),
        "missing_or_disabled_runtimes": len(missing_runtimes),
        "legacy_context_slots": legacy_slots,
    }
    return {
        "ok": not any(counts.values()),
        "stale_hours": hours,
        "checked_at": now_iso,
        "counts": counts,
        "expired_role_tokens": expired_tokens,
        "stale_runs": stale_runs,
        "stale_workflows": stale_workflows,
        "missing_or_disabled_runtimes": missing_runtimes,
    }


def repair(conn: sqlite3.Connection, action: str, *, actor: str = "human",
           now: str | None = None) -> dict:
    """执行一个明确授权的修复动作；写审计并返回修复前后对账。"""
    if action not in REPAIR_ACTIONS:
        raise ValueError(f"unknown reconcile action: {action!r}")
    stamp = now or now_iso()
    before = report(conn, now=stamp)
    changed = 0

    if action == "expired_tokens":
        cur = conn.execute(
            "DELETE FROM sessions WHERE role_slug IS NOT NULL "
            "AND role_slug != 'human' AND expires_at IS NOT NULL "
            "AND expires_at < ?", (stamp,))
        changed = int(cur.rowcount or 0)
    elif action == "stale_runs":
        from . import runs as runs_service
        for row in before["stale_runs"]:
            if runs_service.set_status(
                    conn, row["run_id"], "abandoned", ended_at=stamp,
                    failure_class="stale_reconcile",
                    failure_message="abandoned by runtime reconciliation"):
                changed += 1
    elif action == "stale_workflows":
        from . import workflow as workflow_service
        for row in before["stale_workflows"]:
            workflow_service._terminate_running_workflow(
                conn, row["workflow_id"], "reconcile_stale", stamp)
            changed += 1
    elif action == "legacy_context_slots":
        cur = conn.execute(
            "DELETE FROM role_task_sessions "
            "WHERE slice_id IS NULL AND slice_key IS NOT NULL")
        changed = int(cur.rowcount or 0)

    ledger.emit_audit(
        conn, role_slug=actor, task_id=None, action="reconcile.repair",
        payload={"action": action, "changed": changed, "at": stamp},
        now=stamp)
    conn.commit()
    after = report(conn, now=stamp)
    return {
        "action": action,
        "changed": changed,
        "before": before,
        "after": after,
    }
