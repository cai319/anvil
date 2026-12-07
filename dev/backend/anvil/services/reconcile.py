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
    "expired_tokens", "stale_runs", "stale_workflows", "legacy_context_slots",
    "state_drift")

# 等待人工的挂起不是"陈旧"：默认不修复，除非人工逐条确认。
WAITING_HUMAN_SUSPEND_KIND = "waiting_human"

# Task/Run 状态不一致（投影/端点改任务后图未 pump 的崩溃窗口）。这些是真实漂移，
# 但 tick 内的对账 phase 只报告、不写入；修复必须由 human 显式触发。
STATE_DRIFT_TASK_IN_REVIEW_RUN_OPEN = "task_in_review_run_open"
STATE_DRIFT_TASK_DONE_RUN_REVIEWING = "task_done_run_reviewing"
STATE_DRIFT_TASK_REOPENED_RUN_REVIEWING = "task_reopened_run_reviewing"


def _is_waiting_human(status, suspend_kind) -> bool:
    return (status == "suspended"
            and suspend_kind == WAITING_HUMAN_SUSPEND_KIND)


def _workflow_waiting_human(conn: sqlite3.Connection, workflow_id: str,
                            task_id: str | None) -> bool:
    """该 running workflow 是否正在等人类，而不是陈旧。

    判定统一由 ``services.human_wait`` 提供；本调用方声明它关心的信号子集
    （``RECONCILE_SIGNALS``），覆盖 pending_human 决策包、submitted 的
    decision/gate 步骤、suspended run、slice 决策与旧式 @human 提及（#288）。
    任务已结束或归档时不豁免，避免等待中的 workflow 永久残留。
    """
    from . import human_wait
    return human_wait.workflow_awaiting_human(
        conn, workflow_id, task_id,
        signals=human_wait.RECONCILE_SIGNALS).awaiting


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


def _latest_step_run_activity(conn: sqlite3.Connection,
                              workflow_ids: list[str]) -> dict[str, str]:
    """Map workflow id -> the latest timestamp seen on its steps or runs.

    A running workflow whose ``workflows.updated_at`` is old may still be
    making real progress: step transitions write ``workflow_steps.updated_at``
    and runs record ``started_at``/``ended_at`` (the workflow row is only
    touched on gate submission). Staleness must therefore consider the newest
    of workflow, step and run activity so a live workflow is not classified
    stale just because its workflow row was not refreshed.
    """
    latest: dict[str, str] = {}
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return latest
    ph = ",".join("?" for _ in ids)
    for row in conn.execute(
            f"SELECT workflow_id, MAX(updated_at) AS updated_at, "
            f"MAX(started_at) AS started_at, MAX(ended_at) AS ended_at "
            f"FROM workflow_steps WHERE workflow_id IN ({ph}) "
            f"GROUP BY workflow_id", ids):
        candidate = max(
            (v for v in (row["updated_at"], row["started_at"], row["ended_at"])
             if v), default=None)
        if candidate:
            latest[str(row["workflow_id"])] = candidate
    for row in conn.execute(
            f"SELECT workflow_id, MAX(started_at) AS started_at, "
            f"MAX(ended_at) AS ended_at FROM runs "
            f"WHERE workflow_id IN ({ph}) GROUP BY workflow_id", ids):
        candidate = max(
            (v for v in (row["started_at"], row["ended_at"]) if v),
            default=None)
        wid = str(row["workflow_id"])
        if candidate and (wid not in latest or candidate > latest[wid]):
            latest[wid] = candidate
    return latest


def _state_drift_kind(task_status, run_status) -> str | None:
    """Map a (task, run)状态组合到漂移类别；一致/正常组合返回 None。

    与旧 scheduler `_reconcile` 的三类自愈条件一一对应，但这里只做分类，
    不产生任何写入。
    """
    if task_status == "in_review" and run_status in ("running", "submitted"):
        return STATE_DRIFT_TASK_IN_REVIEW_RUN_OPEN
    if task_status == "done" and run_status == "reviewing":
        return STATE_DRIFT_TASK_DONE_RUN_REVIEWING
    if task_status == "in_progress" and run_status == "reviewing":
        return STATE_DRIFT_TASK_REOPENED_RUN_REVIEWING
    return None


def detect_state_drift(conn: sqlite3.Connection) -> list[dict]:
    """只读：返回 task 状态与负责人 run 状态不一致的行。

    不写任何表；scheduler 的 reconcile phase 与报告接口共用此函数。只有任务
    负责人（assignee）的 run 才代表任务状态；同一任务的协作角色 run 不参与。
    """
    rows = conn.execute(
        "SELECT r.id AS run_id, r.role_slug AS role_slug, r.task_id AS task_id, "
        "r.status AS run_status, t.status AS task_status, "
        "t.assignee AS task_assignee "
        "FROM runs r JOIN tasks t ON t.id = r.task_id "
        "WHERE r.status IN ('running','submitted','reviewing') "
        "AND t.status IN ('in_progress','in_review','done') "
        "ORDER BY r.started_at, r.id"
    ).fetchall()
    drift: list[dict] = []
    for row in rows:
        if row["task_assignee"] and row["role_slug"] != row["task_assignee"]:
            continue
        kind = _state_drift_kind(row["task_status"], row["run_status"])
        if kind is None:
            continue
        drift.append({
            "kind": kind,
            "run_id": row["run_id"],
            "role_slug": row["role_slug"],
            "task_id": row["task_id"],
            "run_status": row["run_status"],
            "task_status": row["task_status"],
        })
    return drift


def report(conn: sqlite3.Connection, *, now: str | None = None,
           stale_hours: float | None = None,
           include_waiting_human: bool = False) -> dict:
    """返回只读对账结果；不写任何表。

    ``waiting_human`` 的 suspended run 是 HITL 等待，不是陈旧；默认从
    ``stale_runs`` 中排除，仅在 ``include_waiting_human=True``（修复时逐条确认）
    时纳入。同一个开关也作用于 ``stale_workflows``：正在等 pending_human 决策包、
    已提交的 decision/gate 步骤、suspended/waiting_human run、pending slice 决策或
    旧式 @human 回复的 workflow 默认不算陈旧。陈旧判定使用 workflow/step/run 中
    最新的真实活动时间，避免 workflow 行未被 touch 的活跃流程被误判。
    """
    stamp = _parse(now) or datetime.now(timezone.utc)
    hours = float(config.RECONCILE_STALE_HOURS if stale_hours is None else stale_hours)
    cutoff_dt = stamp - timedelta(hours=hours)
    cutoff = cutoff_dt.isoformat()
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

    # Only workflows whose row is older than the cutoff can be stale; for those
    # consider the newest real step/run activity before classifying them.
    stale_candidates = conn.execute(
        "SELECT id, task_id, status, updated_at FROM workflows "
        "WHERE status='running' AND updated_at IS NOT NULL "
        "AND updated_at < ? ORDER BY updated_at", (cutoff,)).fetchall()
    activity = _latest_step_run_activity(
        conn, [r["id"] for r in stale_candidates])
    stale_workflows = []
    for r in stale_candidates:
        last_activity = _parse(activity.get(str(r["id"])))
        if last_activity is not None and last_activity >= cutoff_dt:
            continue
        if (not include_waiting_human
                and _workflow_waiting_human(conn, r["id"], r["task_id"])):
            continue
        stale_workflows.append({
            "workflow_id": r["id"], "task_id": r["task_id"],
            "status": r["status"], "updated_at": r["updated_at"]})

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

    # 只读的状态漂移检测：复用 scheduler reconcile phase 的分类。
    state_drift = detect_state_drift(conn)

    counts = {
        "expired_role_tokens": len(expired_tokens),
        "stale_runs": len(stale_runs),
        "stale_workflows": len(stale_workflows),
        "missing_or_disabled_runtimes": len(missing_runtimes),
        "legacy_context_slots": legacy_slots,
        "state_drift": len(state_drift),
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
        "state_drift": state_drift,
    }


def repair(conn: sqlite3.Connection, action: str, *, actor: str = "human",
           now: str | None = None, confirm_run_ids=None,
           confirm_workflow_ids=None, snapshot: dict | None = None,
           orchestrator=None, db_path: str | None = None) -> dict:
    """执行一个明确授权的修复动作；写审计并返回修复前后对账。

    ``snapshot`` 允许调用方传入此前获取的报告：修复按该快照中的状态集合做
    CAS，并逐行重读、跳过报告后已变化的行。``confirm_run_ids`` 是人工对
    ``waiting_human`` suspended run 的逐条确认；未确认的默认不修复。
    ``confirm_workflow_ids`` 同理：正在等人工的 workflow 默认不终止，只有
    被显式点名的才终止。要确认一个默认被豁免的 workflow，请省略 snapshot，
    或传入 `include_waiting_human=True` 的报告。

    ``state_drift`` 修复需要图编排器（``orchestrator`` + ``db_path``），因为
    任务/run 状态漂移必须 pump 生命周期图才能推进，而不是只改 DB 行。该动作
    只能由 human 通过 API 触发；scheduler tick 永不调用。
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
        confirmed = {str(wid) for wid in (confirm_workflow_ids or ())}
        # 与 stale_runs 同口径：默认报告已排除等待人工的 workflow；显式确认
        # 时使用包含 waiting-human 的报告，但仍逐条重读当前状态。
        source = snapshot if snapshot is not None else report(
            conn, now=stamp, include_waiting_human=True)
        terminated: list[tuple[str, str]] = []
        for row in source["stale_workflows"]:
            wid = row["workflow_id"]
            current = conn.execute(
                "SELECT status, task_id FROM workflows WHERE id=?",
                (wid,)).fetchone()
            if current is None or current["status"] != "running":
                continue
            task_id = current["task_id"] or row.get("task_id")
            if (wid not in confirmed
                    and _workflow_waiting_human(conn, wid, task_id)):
                continue
            if workflow_service._terminate_running_workflow(
                    conn, wid, "reconcile_stale", stamp):
                changed += 1
                if task_id:
                    terminated.append((str(task_id), wid))
        # 人工确认终止后任务不能永久停在 in_progress：#290 落 closed
        # （latest workflow terminated → reopen 回 todo）。这是 repair 端点
        # 的人类动作；后台 tick 不会自动终止/关闭。
        if terminated:
            from . import tasks as tasks_service
            for task_id, wid in terminated:
                tasks_service.close_after_workflow_termination(
                    conn, task_id, reason="reconcile_stale", actor=actor,
                    workflow_id=wid)
    elif action == "legacy_context_slots":
        cur = conn.execute(
            "DELETE FROM role_task_sessions "
            "WHERE slice_id IS NULL AND slice_key IS NOT NULL")
        changed = int(cur.rowcount or 0)
    elif action == "state_drift":
        if orchestrator is None or not db_path:
            raise ValueError(
                "state_drift repair requires an orchestrator and db_path")
        source = snapshot if snapshot is not None else before
        for row in source.get("state_drift", []):
            run_id = row["run_id"]
            # 逐行重读：报告后状态已变化的行跳过，绝不重复 pump 已推进的图。
            current = conn.execute(
                "SELECT r.status AS run_status, t.status AS task_status "
                "FROM runs r JOIN tasks t ON t.id=r.task_id WHERE r.id=?",
                (run_id,)).fetchone()
            if current is None:
                continue
            kind = _state_drift_kind(
                current["task_status"], current["run_status"])
            if row.get("kind") and kind != row["kind"]:
                continue
            if kind == STATE_DRIFT_TASK_IN_REVIEW_RUN_OPEN:
                try:
                    orchestrator.pump(db_path, run_id, "submit", {})
                    changed += 1
                except Exception:  # noqa: BLE001 —— 修复尽力而为，报告仍反映真实状态
                    pass
            elif kind == STATE_DRIFT_TASK_DONE_RUN_REVIEWING:
                if orchestrator.resume_review(db_path, run_id, True):
                    changed += 1
            elif kind == STATE_DRIFT_TASK_REOPENED_RUN_REVIEWING:
                if orchestrator.resume_review(db_path, run_id, False):
                    changed += 1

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
