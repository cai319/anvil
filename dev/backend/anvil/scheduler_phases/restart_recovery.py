"""restart_recovery phase domain (#191).

Resumes runs suspended by a backend restart. Must stay ahead of advance: the
advance watchdog would otherwise wake suspended ``system_restart`` runs first
and bypass the recovery attempt budget.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .. import config, run_status, slo_metrics
from ..services import clarification
from ..services import daemon as daemon_service
from ..services import dispatch as dispatch_service
from ..services import ledger
from ..services import run_delivery
from ..services import runs as runs_service
from ..services import slice_decisions
from ..services.daemon_common import clear_session, context_key
from ..util import jdumps, now_iso, seconds_since

logger = logging.getLogger("anvil.scheduler")


class RestartRecoveryPhases:
    def _exhaust_restart_recovery(self, conn, run: dict) -> None:
        """连续重启自动恢复超限：转 environment 并写系统通知，不标 failed。"""
        max_attempts = max(1, int(config.RUN_AUTO_RECOVER_MAX_ATTEMPTS))
        slo_metrics.note_recovery_failed(
            kind="restart", cause="system_restart_exhausted", key=run.get("id"))
        slo_metrics.note_recovery_exhausted(
            kind="restart", cause="system_restart_exhausted", key=run.get("id"))
        runs_service.mark_recovery_exhausted(
            conn, run["id"], suspend_kind=runs_service.SUSPEND_ENVIRONMENT,
            from_statuses=("suspended",))
        ledger.emit(
            conn, "run.recovery_exhausted",
            task_id=run.get("task_id"), workflow_id=run.get("workflow_id"),
            step_id=run.get("step_id"),
            slice_key=run.get("cycle_key"),
            run_id=run["id"], actor_type="system", actor="scheduler",
            payload={
                "reason": "system_restart_max_attempts",
                "attempts": int(run.get("recovery_count") or 0),
                "max_attempts": max_attempts,
                "body": (f"后端重启后的自动恢复已达上限（{max_attempts} 次），"
                         "该 run 已转为 environment 等待人工处理；未被标记为失败。"),
            },
            mirror_activity=True, activity_kind="comment",
            activity_role="system")
        conn.commit()

    def _role_busy_or_queued(self, conn, role: str, run_id: str) -> bool:
        """该角色是否已在执行/排队别的 run（同一角色串行，重启恢复不得叠跑）。"""
        if conn.execute(
                "SELECT 1 FROM runs WHERE role_slug=? AND id<>? "
                f"AND status IN ({run_status.sql_list(run_status.EXECUTING_RUN_STATUSES)}) LIMIT 1",
                (role, run_id)).fetchone():
            return True
        mgr = self._get_daemon()
        if mgr is not None and getattr(mgr, "enabled", False):
            try:
                st = mgr.status(role)
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("switching") or daemon_service.is_busy_or_queued(st):
                return True
        return False

    def _recover_orphan_clarify_runs(self, conn) -> None:
        """回收孤立挂起的 clarify run（进程已退出，任务仍停在「澄清中」）。

        只处理没有 step/workflow 的 ``suspended/idle`` clarify run；等人工、
        角色忙/排队或未到 ``CLARIFY_ORPHAN_SECONDS`` 的 run 一律跳过。
        重试前清掉该任务/阶段的会话槽，下一次 spawn 用新会话 + CIC；预算复用
        ``recovery_count``，耗尽后判 failed 并把任务从 in_progress 恢复到可重试态。
        """
        if not config.CLARIFY_ORPHAN_RECOVERY_ENABLED:
            return
        rows = conn.execute(
            "SELECT r.* FROM runs r JOIN tasks t ON t.id=r.task_id "
            "WHERE r.status='suspended' AND r.suspend_kind=? "
            "AND r.origin='clarify' "
            "AND (r.step_id IS NULL OR r.step_id='') "
            "AND (r.workflow_id IS NULL OR r.workflow_id='') "
            "AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
            "ORDER BY r.started_at",
            (runs_service.SUSPEND_IDLE,)).fetchall()
        now_dt = datetime.now(timezone.utc)
        for raw in rows:
            run = dict(raw)
            run_id = run["id"]
            role = run["role_slug"]
            task_id = run.get("task_id")
            if not task_id:
                continue
            if run_delivery.is_queued(conn, run_id):
                continue
            # waiting_human 绝不能自动恢复（新/旧两种分类都检查）。
            if not runs_service.suspended_auto_recoverable(conn, run):
                continue
            try:
                state = clarification.get_state(conn, task_id)
            except LookupError:
                continue
            if state.get("waiting_for_human"):
                continue
            if self._role_busy_or_queued(conn, role, run_id):
                continue
            last = run.get("ended_at") or run.get("started_at")
            if last:
                elapsed = seconds_since(last, now=now_dt)
                if (elapsed is not None
                        and elapsed < float(config.CLARIFY_ORPHAN_SECONDS)):
                    continue
            # 先清会话槽：即使进程还活着，下一次唤醒也不能 --resume 丢失的会话。
            note = "clarify orphan recovery: fresh session required"
            mgr = self._get_daemon()
            if mgr is not None:
                try:
                    mgr.mark_needs_fresh_context(
                        role, note, task_id=task_id, stage=run.get("stage"))
                except Exception:  # noqa: BLE001 —— 内存清理失败不阻断 DB 清理
                    pass
            clear_session(
                conn, role, note,
                task_key_value=context_key(task_id, stage=run.get("stage")))
            outcome = runs_service.recover_run_after_session_loss(
                conn, run_id, reason="clarify orphan suspended run")
            if outcome == "retry":
                ledger.emit_audit(
                    conn, role_slug=role, task_id=task_id,
                    action="session.clarify_orphan_recovery",
                    payload=jdumps({
                        "run_id": run_id,
                        "attempt": int(run.get("recovery_count") or 0) + 1}),
                    now=now_iso())
                conn.commit()
                self._pump(run_id, "wake",
                           {"recovery_reason": "clarify_orphan_recovery"})
            elif outcome == "failed":
                clarification.recover_after_failed_run(
                    conn, task_id, run_id=run_id,
                    reason="clarify orphan recovery exhausted")

    def _resume_restarted_runs(self, conn) -> None:
        """每 tick 恢复 `suspended/system_restart` 的步骤与非步骤 run。

        这是常规调度阶段（早于 advance），不再是一次性启动恢复：角色忙/排队、
        退避未到、pump 瞬态失败而跳过的 run 会在后续 tick 继续尝试。保留
        「同 tick 同角色只恢复一个」的串行规则，每次实际 resume 令
        ``runs.recovery_count`` +1，沿用 3 次上限与指数退避；超限转 environment
        并写系统通知（不标 failed），避免无限重启循环。
        """
        if not config.RUN_AUTO_RECOVER_ENABLED:
            return
        recurring = bool(getattr(config, "RESTART_RECOVERY_RECURRING", True))
        if not recurring and self._startup_recovery_done:
            return
        max_attempts = max(1, int(config.RUN_AUTO_RECOVER_MAX_ATTEMPTS))
        rows = conn.execute(
            "SELECT r.* FROM runs r LEFT JOIN tasks t ON t.id=r.task_id "
            "WHERE r.status='suspended' AND r.suspend_kind=? "
            "AND (t.id IS NULL OR (t.status NOT IN ('done','closed') "
            "AND t.archived_at IS NULL)) "
            "ORDER BY r.started_at",
            (runs_service.SUSPEND_SYSTEM_RESTART,)).fetchall()
        resumed_roles: set[str] = set()
        now_dt = datetime.now(timezone.utc)
        for raw in rows:
            run = dict(raw)
            run_id = run["id"]
            role = run["role_slug"]
            # #444 / ADR-0007: a run already in the persistent delivery queue
            # was only waiting for its role; restart recovery must not treat it
            # as an agent failure or consume recovery budget. The delivery
            # queue reconciles/delivers it in the same tick when the role is free.
            if run_delivery.is_queued(conn, run_id):
                continue
            attempts = int(run.get("recovery_count") or 0) + 1
            # 步骤 run 必须仍与 running step 绑定；孤立的旧 run 交给 reap 路径处理。
            if run.get("step_id"):
                step = conn.execute(
                    "SELECT status, run_id FROM workflow_steps "
                    "WHERE workflow_id=? AND step_id=?",
                    (run.get("workflow_id"), run["step_id"])).fetchone()
                if (step is None or step["status"] != "running"
                        or step["run_id"] != run_id):
                    continue
                # 该 slice 在等人工决策：重启恢复不得绕过 HITL。
                if slice_decisions.pending_for_slice(
                        conn, run.get("workflow_id"), run["step_id"]):
                    continue
            if not runs_service.suspended_auto_recoverable(conn, run):
                continue
            # P6/A5: do not resurrect step-less runs (any non-clarify origin)
            # that already hit the consecutive idle-suspension cap and have no
            # queued message; move them to idle so the bounded reaper handles
            # them instead of looping across restarts. A normal first restart
            # still resumes planner/mention/reply runs (existing contract).
            max_idle = max(0, int(getattr(
                config, "SUSPENDED_IDLE_MAX_SUSPENDS", 0) or 0))
            if (max_idle > 0
                    and not run.get("step_id") and not run.get("workflow_id")
                    and str(run.get("origin") or "") != "clarify"
                    and str(run.get("stage") or "") != "clarify"
                    and int(run.get("idle_suspend_count") or 0) >= max_idle
                    and not str(run.get("wake_note") or "").strip()):
                runs_service.set_status(
                    conn, run_id, "suspended",
                    suspend_kind=runs_service.SUSPEND_IDLE,
                    from_statuses=("suspended",), commit=False)
                conn.commit()
                continue
            # v1.81 #282: never resume a pinned planner run whose brief moved on.
            brief_reason = clarification.planner_brief_current(conn, run)
            if brief_reason is not None:
                clarification.fail_run_for_brief_change(
                    conn, run, brief_reason)
                continue
            # 上限优先于角色忙判断：已达上限的 run 不该再等角色空闲。
            if attempts > max_attempts:
                self._exhaust_restart_recovery(conn, run)
                continue
            if role in resumed_roles or self._role_busy_or_queued(
                    conn, role, run_id):
                continue
            # 首次恢复立即执行；后续恢复沿用指数退避（以 started_at 为上次尝试时间）。
            if attempts >= 2:
                last = run.get("ended_at") or run.get("started_at")
                if last:
                    elapsed = seconds_since(last, now=now_dt)
                    if elapsed is not None and elapsed < (
                            self._run_recovery_backoff(attempts)):
                        continue
            dispatch_service.append_wake_note(
                conn, run_id,
                f"[后端重启自动恢复 #{attempts}] 服务已重启，本次运行已自动恢复。"
                "请先检查已完成的现场，再继续未完成的工作；不要重复提交已完成内容。",
                once_marker=f"restart-recovery {run_id} #{attempts}")
            conn.commit()
            if not self._pump(
                    run_id, "resume",
                    {"recovery_reason": "restart_recovery"}):
                slo_metrics.note_retry(
                    "restart_recovery",
                    backoff_seconds=self._run_recovery_backoff(attempts),
                    task_id=run.get("task_id"))
                # 失败尝试也计入恢复预算与退避：持久 pump 失败不能每 5 秒无限重试。
                # 用 ended_at 记录本次失败时间，下一 tick 的指数退避以它为起点；
                # 达到上限转 environment 并写通知（不标 failed）。
                runs_service.record_recovery_attempt(
                    conn, run_id, attempts, ended_at=now_dt.isoformat())
                conn.commit()
                if attempts >= max_attempts:
                    self._exhaust_restart_recovery(
                        conn, {**run, "recovery_count": attempts})
                continue
            runs_service.increment_recovery_count(conn, run_id)
            slo_metrics.note_recovery_attempt(
                kind="restart", cause="system_restart", key=run_id)
            ledger.emit(
                conn, "run.restart_recovery",
                task_id=run.get("task_id"), workflow_id=run.get("workflow_id"),
                step_id=run.get("step_id"),
                slice_key=run.get("cycle_key"),
                run_id=run_id, actor_type="system", actor="scheduler",
                payload={"attempt": attempts,
                         "suspend_kind": runs_service.SUSPEND_SYSTEM_RESTART},
                mirror_activity=True, activity_kind="run", activity_role=role)
            resumed_roles.add(role)
            conn.commit()
            if not recurring:
                # v1.69 回滚路径：成功恢复一次即视为“启动恢复完成”，后续 tick
                # 不再重试因角色忙/退避被跳过的 run。
                self._startup_recovery_done = True
                break
