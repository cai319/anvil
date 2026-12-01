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

# 等待人工的挂起不是"陈旧"：默认不修复，除非人工逐条确认。
WAITING_HUMAN_SUSPEND_KIND = "waiting_human"


def _is_waiting_human(status, suspend_kind) -> bool:
    return (status == "suspended"
            and suspend_kind == WAITING_HUMAN_SUSPEND_KIND)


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
           stale_hours: float | None = None,
           include_waiting_human: bool = False) -> dict:
    """返回只读对账结果；不写任何表。

    ``waiting_human`` 的 suspended run 是 HITL 等待，不是陈旧；默认从
    ``stale_runs`` 中排除，仅在 ``include_waiting_human=True``（修复时逐条确认）
    时纳入。
    """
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
         "started_at": r["started_at"], "suspend_kind": r["suspend_kind"]}
        for r in conn.execute(
            "SELECT id, role_slug, task_id, status, started_at, suspend_kind "
            "FROM runs WHERE status IN ('running','suspended') "
            "AND started_at IS NOT NULL AND started_at < ? "
            "ORDER BY started_at", (cutoff,)).fetchall()
        if include_waiting_human
        or not _is_waiting_human(r["status"], r["suspend_kind"])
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
           now: str | None = None, confirm_run_ids=None,
           snapshot: dict | None = None) -> dict:
    """执行一个明确授权的修复动作；写审计并返回修复前后对账。

    ``snapshot`` 允许调用方传入此前获取的报告：修复按该快照中的状态集合做
    CAS，并逐行重读、跳过报告后已变化的行。``confirm_run_ids`` 是人工对
    ``waiting_human`` suspended run 的逐条确认；未确认的默认不修复。
    """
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
        confirmed = {str(run_id) for run_id in (confirm_run_ids or ())}
        # 报告时快照：优先使用调用方传入的快照（报告与修复之间的真实竞态窗口），
        # 否则重新生成包含 waiting_human 行的报告，以便逐条确认后仍可修复。
        source = snapshot if snapshot is not None else report(
            conn, now=stamp, include_waiting_human=True)
        for row in source["stale_runs"]:
            run_id = row["run_id"]
            if (_is_waiting_human(row.get("status"), row.get("suspend_kind"))
                    and run_id not in confirmed):
                continue
            # 逐行重读：报告后状态或挂起分类已变化的行直接跳过，绝不覆盖已完成
            # 或已转为等待人工的 run。
            current = conn.execute(
                "SELECT status, suspend_kind FROM runs WHERE id=?",
                (run_id,)).fetchone()
            if current is None:
                continue
            if (_is_waiting_human(current["status"], current["suspend_kind"])
                    and run_id not in confirmed):
                continue
            if current["status"] != row["status"]:
                continue
            # 按报告时状态做 CAS，终态（completed/failed/abandoned）不可被覆盖。
            if runs_service.set_status(
                    conn, run_id, "abandoned", ended_at=stamp,
                    failure_class="stale_reconcile",
                    failure_message="abandoned by runtime reconciliation",
                    from_statuses=(row["status"],)):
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
