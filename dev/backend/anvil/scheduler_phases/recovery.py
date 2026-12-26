"""recovery phase domain (#191).

Recovers failed non-step runs, pumps created runs, and repairs runs left
behind by tasks that are already terminal.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .. import config, run_status, slo_metrics
from ..services import context_preflight, context_window_policy, ledger, replies
from ..services import finding_delivery, run_delivery
from ..services import runs as runs_service
from ..services import sandbox as sandbox_service
from ..services import tasks as tasks_service
from ..util import now_iso, seconds_since

logger = logging.getLogger("anvil.scheduler")


def _stop_recovery(conn, run: dict, reason: str, message: str, **details) -> None:
    fc = run.get("failure_class") or ""
    runs_service.mark_recovery_exhausted(conn, run["id"])
    slo_metrics.note_recovery_failed(kind="run", cause=fc or reason, key=run["id"])
    slo_metrics.note_recovery_exhausted(kind="run", cause=fc or reason, key=run["id"])
    ledger.emit(
        conn, "run.recovery_exhausted", task_id=run["task_id"],
        slice_key=run.get("cycle_key"), run_id=run["id"],
        actor_type="system", actor="scheduler",
        payload={"reason": reason, "failure_class": fc, "body": message, **details},
        mirror_activity=True, activity_kind="comment", activity_role="system")
    conn.commit()


class RecoveryPhases:
    @staticmethod
    def _waiting_for_human(conn, task_id: str, role: str,
                           slice_key: str | None = None, *,
                           step_id: str | None = None,
                           since: str | None = None) -> bool:
        """角色最后一条 @ 是 @human 且之后没有人类回复 → 合法 HITL 等待，不自动重试。"""
        return tasks_service.waiting_for_human(
            conn, task_id, role, slice_key, step_id=step_id, since=since)

    def _recover_failed_runs(self, conn) -> None:
        """普通任务/回复/派遣 run 失败后的自恢复：有限次 + 指数退避 + 新上下文。"""
        if not config.RUN_AUTO_RECOVER_ENABLED:
            return
        now_dt = datetime.now(timezone.utc)
        cutoff = (now_dt - timedelta(
            seconds=config.RUN_AUTO_RECOVER_MAX_AGE_SECONDS)).isoformat()
        # Keep scans bounded even when a full page is waiting on humans,
        # runtime availability or admission. Wrap without skipping ties.
        after = getattr(self, "_run_recovery_cursor", ("", ""))
        rows = conn.execute(
            "SELECT r.* FROM runs r JOIN tasks t ON t.id=r.task_id "
            "WHERE ((r.status='failed') OR "
            "(r.status='abandoned' AND COALESCE(r.failure_class,'')='')) "
            "AND r.task_id IS NOT NULL "
            "AND (r.step_id IS NULL OR r.step_id='') "
            "AND COALESCE(r.recovered_by,'')='' "
            "AND COALESCE(r.recovery_exhausted,0)=0 "
            # 派遣/委派子任务的 run 在负责人 claim 之前就已创建；失败时任务仍是 todo，
            # 若只恢复 in_progress 会永久卡住该子任务。
            "AND (t.status='in_progress' OR (t.status='todo' "
            "AND COALESCE(t.type,'') IN ('dispatch','dispatched','delegation'))) "
            "AND t.archived_at IS NULL "
            "AND COALESCE(r.ended_at,r.started_at) >= ? "
            "ORDER BY (COALESCE(r.ended_at,r.started_at),r.id) <= (?,?), "
            "COALESCE(r.ended_at,r.started_at),r.id LIMIT 20",
            (cutoff, *after)).fetchall()
        if len(rows) == 20:
            last_row = rows[-1]
            self._run_recovery_cursor = (last_row["ended_at"] or last_row["started_at"],
                                         last_row["id"])
        else:
            self._run_recovery_cursor = ("", "")
        for raw in rows:
            run = dict(raw)
            role = run["role_slug"]
            task_id = run["task_id"]
            slice_key = run.get("cycle_key")
            attempts = int(run.get("recovery_count") or 0) + 1
            fc = str(run.get("failure_class") or "")
            if finding_delivery.superseded(conn, run):
                runs_service.mark_recovery_exhausted(conn, run["id"])
                conn.commit()
                continue
            # v1.81 #282: pinned planner run whose brief moved on must not be
            # requeued. Marking exhaustion here also prevents a second human
            # notification if the cold-wake path already stopped this run.
            from ..services import clarification as clarification_service
            brief_reason = clarification_service.planner_brief_current(conn, run)
            if brief_reason is not None:
                clarification_service.fail_run_for_brief_change(
                    conn, run, brief_reason)
                continue
            # 环境错误只有在修复后（金丝雀重新通过）才允许自动恢复；否则反复重试
            # 只会继续烧模型调用。这里不消耗恢复预算，等 human 修复后自然恢复。
            if fc == "runtime_env_error":
                try:
                    ready, _msg = sandbox_service.runtime_dispatch_guard(
                        conn, role_slug=role, task=tasks_service.get(conn, task_id))
                except Exception:  # noqa: BLE001 —— 检查失败按不可恢复处理
                    ready = False
                if not ready:
                    continue
            if fc in self._RUN_NON_RETRYABLE or fc.startswith(("semantic", "human_")):
                _stop_recovery(conn, run, "non_retryable",
                               f"运行无法自动恢复（{fc}），请核查失败原因。")
                continue
            # 同一 context 已有活跃/HITL run：不并发恢复。
            q = ("SELECT 1 FROM runs WHERE role_slug=? AND task_id=? AND id<>? "
                 "AND status IN ('created','projecting','running','submitted','reviewing')")
            params: list = [role, task_id, run["id"]]
            if slice_key:
                q += " AND cycle_key=?"
                params.append(slice_key)
            else:
                q += " AND cycle_key IS NULL"
            if conn.execute(q + " LIMIT 1", params).fetchone():
                continue
            # 等 human 的 HITL 场景不自动重试。
            if self._waiting_for_human(
                    conn, task_id, role, slice_key,
                    step_id=run.get("step_id"), since=run.get("started_at")):
                continue
            last = run.get("ended_at") or run.get("started_at")
            if last:
                elapsed = seconds_since(last, now=now_dt)
                if elapsed is not None and elapsed < self._run_recovery_backoff(attempts):
                    continue
            if attempts > max(1, int(config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)):
                _stop_recovery(conn, run, "max_attempts",
                               f"已自动恢复 {attempts - 1} 次，仍未成功，已停止重试。",
                               attempts=attempts - 1)
                continue
            new = None
            if run.get("stage") == context_window_policy.REPLY_STAGE:
                check = context_preflight.preflight_run(conn, run["id"])
                if check["status"] == context_preflight.STATUS_ERROR:
                    # The check itself failed. Retry inspection within the
                    # recovery age window without spending a model attempt.
                    continue
                if not check["ok"]:
                    _stop_recovery(conn, run, "reply_inputs_unavailable",
                                   "回复上下文未通过检查，已停止自动重试。请核对原消息后重新提及。")
                    continue
                try:
                    new = replies.recover_reply_run(conn, run)
                except replies.ReplyBlocked:
                    continue  # pending human decision
                except (replies.InvalidAddress, replies.UnauthorizedReply):
                    _stop_recovery(conn, run, "reply_target_unavailable",
                                   "回复目标或授权已变化，已停止自动恢复。")
                    continue
                if not new:
                    conn.commit()
                    continue  # concurrent work, freeze, budget or circuit
            if attempts >= 2:
                # 连续失败：换新上下文，但保留 CIC/MEMORY/知识快照。
                try:
                    self._get_daemon().mark_needs_fresh_context(
                        role, f"run auto recovery #{attempts}",
                        task_id=task_id, slice_key=slice_key,
                        slice_id=str(run.get("step_id") or "").strip() or None,
                        stage=run.get("stage"))
                except Exception:  # noqa: BLE001
                    pass
            note = (
                f"上一次运行失败（{fc or 'failed'}），这是自动恢复第 {attempts} 次。"
                "请先检查失败原因/现场，再继续未完成的工作；不要重复提交已完成内容。")
            if new is None:
                new = runs_service.create_run(
                    conn, role, task_id, prompt=run.get("prompt"),
                    slice_key=slice_key, stage=run.get("stage"),
                    # #338: inherit the workflow's fixed role map.
                    workflow_id=run.get("workflow_id"), step_id=run.get("step_id"),
                    origin=run.get("origin") or "recovery",
                    completion_policy=run.get("completion_policy"))
            elif run.get("wake_note"):
                note = f"{run['wake_note']}\n{note}"
            runs_service.link_recovery_run(
                conn, new["id"], recovered_run_id=run["id"],
                attempt=attempts, wake_note=note)
            runs_service.mark_recovered_by(conn, run["id"], new["id"])
            ledger.emit(
                conn, "run.auto_recovery", task_id=task_id, slice_key=slice_key,
                run_id=new["id"], actor_type="system", actor="scheduler",
                payload={"recovered_run_id": run["id"], "attempt": attempts,
                         "failure_class": fc,
                         "message": f"上次运行失败（{fc or '未知原因'}），已安排第 {attempts} 次自动恢复。"},
                mirror_activity=True, activity_kind="run", activity_role=role)
            slo_metrics.note_recovery_attempt(
                kind="run", cause=fc or "failed", key=run["id"])
            slo_metrics.note_retry(
                "run_auto_recovery",
                backoff_seconds=self._run_recovery_backoff(attempts),
                task_id=task_id)
            conn.commit()

    def _reap_idle_suspended_runs(self, conn, *, now: str | None = None) -> int:
        """Bounded TTL cleanup for idle step-less suspended runs on active tasks."""
        return runs_service.reap_idle_suspended_runs(conn, now=now)

    def _pump_created(self, conn) -> None:
        rows = conn.execute(
            # Keep failed review pumps under the outbox's version check and
            # retry clock. A generic created-run pump must not race its lease.
            "SELECT id, recovery_of_run_id FROM runs r WHERE status='created' "
            "AND NOT EXISTS (SELECT 1 FROM mention_deliveries d WHERE "
            "d.task_id=r.task_id AND d.state IN ('pending','notified') AND d.wake_ref=r.id)"
        ).fetchall()
        queued = run_delivery.active_run_ids(conn)
        for r in rows:
            # #444: already-enqueued runs are reconciled by the delivery queue,
            # never re-pumped through project→spawn every tick.
            if r["id"] in queued:
                continue
            payload = (
                {"recovery_reason": "auto_recovery"}
                if str(r["recovery_of_run_id"] or "").strip() else None)
            self._pump(r["id"], "wake", payload)
        self._reconcile_run_deliveries(conn)

    def _reconcile_run_deliveries(self, conn) -> None:
        """Deliver persisted queued runs directly when their role is free.

        This only reconciles unqueued/queued-due delivery state; it never
        re-pumps a queued run's wake graph. A busy role keeps its queue until
        the turn-end flush in the daemon.
        """
        mgr = self._get_daemon()
        if mgr is None or not hasattr(mgr, "reconcile_persisted_deliveries"):
            return
        try:
            mgr.reconcile_persisted_deliveries(conn)
        except Exception:  # noqa: BLE001 —— queue reconciliation cannot kill tick
            logger.exception("persisted delivery reconciliation failed")

    def _repair_terminal_task_runs(self, conn) -> None:
        """任务已 done/closed 但仍有活跃 run → 收尾，避免 suspended 永久残留。

        Also applies the bounded TTL to idle step-less suspended runs on active
        tasks (reaped as abandoned, never physically deleted).
        """
        self._reap_idle_suspended_runs(conn)
        rows = conn.execute(
            "SELECT r.id, r.role_slug, t.status AS task_status "
            "FROM runs r JOIN tasks t ON t.id=r.task_id "
            "WHERE t.status IN ('done','closed') "
            f"AND r.status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})"
        ).fetchall()
        changed = False
        for row in rows:
            target = "completed" if row["task_status"] == "done" else "abandoned"
            if not runs_service.set_status(
                    conn, row["id"], target, ended_at=now_iso(),
                    from_statuses=("created", "projecting", "running",
                                   "suspended", "submitted", "reviewing")):
                continue
            try:
                mgr = self._get_daemon()
                if mgr is not None:
                    mgr.clear_run(row["role_slug"], row["id"])
            except Exception:  # noqa: BLE001
                logger.exception(
                    "clear terminal run state failed role=%s run=%s",
                    row["role_slug"], row["id"])
            changed = True
        if changed:
            conn.commit()

