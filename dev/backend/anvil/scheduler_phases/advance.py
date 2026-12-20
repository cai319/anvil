"""advance phase domain (#191).

Advances running workflows, renews step leases, and nudges stalled
steps. Phase order and watchdog semantics are unchanged.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import cached_property

from .. import config, db, request_context, run_status
from ..services import canonical_steps
from ..services import daemon as daemon_service
from ..services import daemon_common
from ..services import dispatch as dispatch_service
from ..services import durable_recovery
from ..services import failure_taxonomy
from ..services import leases
from ..services import ledger
from ..services import runs as runs_service
from ..services import slice_decisions
from ..services import step_recovery
from ..services import step_wake_budget
from ..services import tasks as tasks_service
from ..services import workflow as workflow_service
from ..services import workflow_state
from ..util import ConflictError, parse_utc, seconds_since
from . import elapsed_seconds
from .workflow_candidates import WorkflowCandidates

logger = logging.getLogger("anvil.scheduler")
_UNSET = object()


class AdvancePhases:
    @cached_property
    def _workflow_candidates(self) -> WorkflowCandidates:
        return WorkflowCandidates()

    def _advance_workflows(self, conn) -> None:
        """推进变更、到期和轮转选中的工作流，保留全量租约和恢复检查。"""
        now_dt = datetime.now(timezone.utc)
        stall_gap = self._record_advance_clock(conn, now_dt)
        if (stall_gap is not None
                and stall_gap >= self._stall_gap_threshold()):
            self._rebase_timers_after_stall(conn, stall_gap, now_dt)
        self._renew_step_leases(conn, stall_gap=stall_gap)
        leases.reap_expired(conn)
        # A holder that never renewed loses the step; the retry path re-dispatches
        # with a new fence so a zombie run cannot submit.
        expired_ids = {
            str(row["id"]) for row in conn.execute(
                "SELECT id FROM leases WHERE status='expired'").fetchall()
        }
        expired_steps: list[tuple[str, str]] = []
        if expired_ids:
            candidate_wids = canonical_steps.workflow_ids_for_steps(
                conn,
                "SELECT workflow_id, slice_id AS step_id, lease_id "
                "FROM workflow_slices WHERE status='running' "
                "AND lease_id IS NOT NULL "
                "UNION SELECT workflow_id, step_id, lease_id "
                "FROM workflow_steps WHERE status='running' "
                "AND lease_id IS NOT NULL")
            for wid in candidate_wids:
                for row in canonical_steps.load_step_rows(conn, wid):
                    if (str(row.get("status") or "") == "running"
                            and str(row.get("lease_id") or "") in expired_ids):
                        expired_steps.append((wid, str(row["step_id"])))
        for wid, step_id in sorted(set(expired_steps)):
            workflow_service.fail_step(
                conn, wid, step_id,
                "lease_expired", "environment", failure_class="lease_expired",
                daemon=self._get_daemon())
        # #505: automatic evidence remediation before failed-Slice escalation
        # so deterministic missing-context Slices never become HumanTodos.
        try:
            from ..services import evidence_remediation
            remediated = evidence_remediation.scan_workflows(conn)
            for failure in remediated.get("errors", []):
                logger.warning("evidence remediation scan failed workflow=%s",
                               failure["workflow_id"])
            if (remediated.get("started")
                    or remediated.get("completed")
                    or remediated.get("budget_exhausted")):
                logger.info(
                    "evidence remediation started=%s completed=%s exhausted=%s",
                    len(remediated.get("started") or []),
                    len(remediated.get("completed") or []),
                    len(remediated.get("budget_exhausted") or []))
        except Exception:  # noqa: BLE001 — remediation scan cannot kill advance
            logger.exception("evidence remediation scan failed")
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        # #469: generic durable recovery scan for failed Slices (backoff retry
        # or aggregated escalation + failure-closure cleanup).
        try:
            recovered = durable_recovery.scan_failed_slices(
                conn, daemon=self._get_daemon())
            if recovered.get("retried") or recovered.get("escalated"):
                logger.info(
                    "durable recovery retried=%s escalated=%s skipped=%s",
                    len(recovered.get("retried") or []),
                    len(recovered.get("escalated") or []),
                    len(recovered.get("skipped") or []))
        except Exception:  # noqa: BLE001 — recovery scan cannot kill advance
            logger.exception("durable recovery scan failed")
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        for wf in self._workflow_candidates.select(conn, datetime.now(timezone.utc)):
            wid = wf["id"]
            wf_request_id = wf["request_id"]

            def starter(role, task_id, prompt, step, _wid=wid,
                        _request_id=wf_request_id, commit=True):
                return runs_service.create_run(
                    conn, role, task_id, prompt=prompt,
                    step_id=step["step_id"], workflow_id=_wid,
                    slice_key=step.get("cycle_key"),
                    stage=step.get("stage"), origin="step",
                    request_id=_request_id, commit=commit)

            try:
                with request_context.request_scope(wf_request_id):
                    result = workflow_service.advance(conn, wid, starter=starter)
                    self._workflow_candidates.observe(conn, wf, result or {})
                    started = (result or {}).get("started") or []
                    if started:
                        logger.info(
                            "advance workflow=%s started=%s request_id=%s",
                            wid, started,
                            request_context.get_request_id() or "-")
            except Exception:  # noqa: BLE001 —— 单个 workflow 异常不阻断其它 workflow
                logger.exception(
                    "advance workflow failed workflow=%s request_id=%s",
                    wid, wf_request_id or "-")
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
        # run 失败/失联 → 步骤进入自动恢复队列（指数退避重试，不 @human）
        failed_run_steps = {
            (str(row["workflow_id"]), str(row["step_id"]))
            for row in conn.execute(
                """SELECT s.workflow_id, s.step_id
                     FROM workflow_steps s JOIN runs r ON r.id = s.run_id
                    WHERE s.status='running'
                      AND r.status IN ('failed','abandoned')
                   UNION
                   SELECT s.workflow_id, s.slice_id AS step_id
                     FROM workflow_slices s JOIN runs r ON r.id = s.run_id
                    WHERE s.status='running'
                      AND r.status IN ('failed','abandoned')"""
            ).fetchall()
        }
        for wid, sid in sorted(failed_run_steps):
            step_row = canonical_steps.get_step_row(conn, wid, sid)
            run_id = str((step_row or {}).get("run_id") or "")
            if not run_id:
                continue
            run = conn.execute(
                "SELECT status, failure_class, failure_message FROM runs "
                "WHERE id=?", (run_id,)).fetchone()
            if run is None or str(run["status"]) not in ("failed", "abandoned"):
                continue
            rs = str(run["status"])
            fc = str(run["failure_class"] or rs)
            # Preserve the concrete delivery/context error for escalation and
            # step summaries instead of collapsing it to the class name.
            reason = str(run["failure_message"] or "").strip() or fc
            category = (
                "environment"
                if fc in ("platform_timeout", "spawn_error", "runtime_env_error")
                else "agent_error")
            workflow_service.fail_step(conn, wid, sid, reason, category,
                                       failure_class=fc, daemon=self._get_daemon())
        self._nudge_stalled(conn)

    def _waiting_for_busy_role(self, conn, task_id: str, role: str,
                               slice_key: str | None = None) -> bool:
        """角色最后一条 @ 指向另一个角色，且对方仍活跃 → 合法等待，不打断。

        对方有活跃 run（同任务或其它任务）或进程正忙/有排队消息，说明它还在处理；
        唤醒等待方只会重复 @、浪费一次 turn。对方空闲/失联时才唤醒等待方检查。
        """
        # 只取该角色最后一条 @（有界查询），不再把整段任务时间线载入内存。
        last = tasks_service.last_mention(
            conn, task_id, role, slice_key=slice_key)
        if last is None:
            return False
        target = (last.get("payload") or {}).get("target")
        if not target or target in ("human", role):
            return False
        # 对方已经 @ 回来 = 已响应
        if tasks_service.has_mention_after(
                conn, task_id, last, target=role, from_role=target,
                slice_key=slice_key):
            return False
        if conn.execute(
            "SELECT 1 FROM runs WHERE role_slug=? AND status IN "
            f"({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)}) LIMIT 1",
            (target, *run_status.EXECUTING_RUN_STATUSES),
        ).fetchone():
            return True
        mgr = self._get_daemon()
        if mgr is not None and getattr(mgr, "enabled", False):
            try:
                st = mgr.status(target)
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("switching") or daemon_service.is_busy_or_queued(st):
                return True
        return False

    def _awaiting_external_work(self, conn, run_id: str | None, role: str,
                                workflow_id: str | None = None,
                                step_id: str | None = None) -> bool:
        """该 suspended run 是否在等 child task/临时切片处理完成，而不是步骤停滞。

        等待必须有界：委派负责人长期无产出时恢复 nudge，由父 step 显式上报，
        最终走 step_stalled 的失败路径，不能永久静默。
        """
        if not run_id:
            return False
        # 只有“回切已经就绪/正在投递”才短暂等待；open 派遣不阻塞来源 watchdog。
        cutoff = (datetime.now(timezone.utc) - timedelta(
            seconds=max(1, int(config.DISPATCH_RETURN_WAIT_SECONDS)))).isoformat()
        if conn.execute(
                "SELECT 1 FROM task_dispatches WHERE return_run_id=? "
                "AND status IN ('return_ready','returning') "
                "AND COALESCE(updated_at, created_at) >= ? LIMIT 1",
                (run_id, cutoff)).fetchone():
            return True
        # 委派工单：负责人 todo/in_progress 时父 step 合法休眠；
        # in_review 表示“等父 step 验收”，必须让父 step 被唤醒而不是继续抑制。
        if workflow_id and step_id:
            wf = workflow_service.get_workflow(conn, workflow_id)
            if wf is not None and wf["status"] == "running":
                wait = workflow_service.child_task_wait_state(
                    conn, wf, step_id, run_id)
                if wait["state"] == "delegation":
                    oldest = min(
                        (elapsed_seconds(c.get("created_at")) for c in wait["children"]),
                        default=0.0)
                    if oldest < config.DELEGATION_WAIT_SECONDS:
                        return True
                elif wait["state"] == "dispatch":
                    return True
        # 临时切片只有在标记仍“可推进”时才等待：attempts 耗尽或超过 TTL 后
        # 必须放行，否则一条陈旧标记会永久抑制步骤 nudge。
        dispatch_service.expire_stale_context_returns(conn, run_id)
        if dispatch_service.context_return_is_blocking(conn, run_id):
            return True
        # 不再使用“角色有任意未完成 dispatched 任务”的角色级兜底；那会让无关派遣
        # 永久阻塞来源 step。角色真正忙碌由下面的 active run / daemon 检查处理。
        # 角色正在别的任务/上下文执行 turn：不要用看门狗把原切片拉回来。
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

    def _nudge_stalled(self, conn) -> None:
        """步骤 run 挂起且长时间无活动 → 唤醒角色续跑；超过上限交给自动恢复（退避重排队）。"""
        now = datetime.now(timezone.utc)
        active_workflows = conn.execute(
            """SELECT w.id AS workflow_id, w.task_id
                 FROM workflows w JOIN tasks t ON t.id = w.task_id
                WHERE t.status NOT IN ('done','closed')
                  AND t.archived_at IS NULL"""
        ).fetchall()
        rows: list[dict] = []
        for wf in active_workflows:
            wid = str(wf["workflow_id"])
            for step in canonical_steps.load_step_rows(conn, wid):
                if str(step.get("status") or "") != "running":
                    continue
                run_id = str(step.get("run_id") or "") or None
                run = None
                last_act = None
                if run_id:
                    run = conn.execute(
                        "SELECT status, cycle_key, suspend_kind, "
                        "recovery_exhausted, log_path FROM runs WHERE id=?",
                        (run_id,)).fetchone()
                    last_act = conn.execute(
                        "SELECT MAX(created_at) AS last_act FROM activities "
                        "WHERE run_id=?", (run_id,)).fetchone()["last_act"]
                rows.append({
                    "workflow_id": wid,
                    "step_id": str(step.get("step_id") or ""),
                    "role_slug": step.get("role_slug"),
                    "failure_reason": step.get("failure_reason"),
                    "run_id": run_id,
                    "last_nudge_at": step.get("last_nudge_at"),
                    "nudge_count": step.get("nudge_count"),
                    "recovery_count": step.get("recovery_count"),
                    "run_status": run["status"] if run is not None else None,
                    "run_cycle_key": run["cycle_key"] if run is not None else None,
                    "run_suspend_kind": (
                        run["suspend_kind"] if run is not None else None),
                    "run_recovery_exhausted": (
                        run["recovery_exhausted"] if run is not None else 0),
                    "run_log_path": (
                        run["log_path"] if run is not None else None),
                    "task_id": wf["task_id"],
                    "last_act": last_act,
                    "started_at": step.get("started_at"),
                })
        for r in rows:
            rs = r["run_status"]
            # 仍在执行/投影/评审的 run 下面只会 continue；先跳过昂贵的外部等待
            # 探测（会重新加载 workflow 定义），避免每 tick 的无谓读写。
            if rs not in (None, "completed", "suspended"):
                continue
            if self._awaiting_external_work(
                    conn, r["run_id"], r["role_slug"],
                    workflow_id=r["workflow_id"], step_id=r["step_id"]):
                continue
            # slice 有 pending 决策：不是“卡住”，保持挂起，human 答复后由 mention
            # 端点唤醒；也不得在此重置/advance，兄弟 slice 仍各自判断。
            if slice_decisions.pending_for_slice(
                    conn, r["workflow_id"], r["step_id"]):
                continue
            # run 丢失/已结束但步骤仍 running：重置为 pending，让 advance 重新启动
            if rs is None or rs == "completed":
                step_recovery.requeue_step(
                    conn, r["workflow_id"], r["step_id"],
                    cause=step_recovery.ORPHANED_RUN, now=now.isoformat())
                conn.commit()
                continue
            if rs != "suspended":
                continue  # 仍在运行/投影中
            # 重启恢复已达上限（environment + recovery_exhausted）：等人工处理，
            # 看门狗不得再自动 resume，否则会绕过上限形成无限重启循环。
            if int(r["run_recovery_exhausted"] or 0):
                continue
            # 等待人类决策不是“卡住”：保持挂起，human 回复后由 mention 端点唤醒。
            # suspend_kind=waiting_human 是权威分类；即使 @human 提醒已被别的活动
            # 隐藏，也不得走自动恢复。
            if not runs_service.suspended_auto_recoverable(conn, {
                "task_id": r["task_id"], "role_slug": r["role_slug"],
                "workflow_id": r["workflow_id"], "step_id": r["step_id"],
                "slice_key": r["run_cycle_key"],
                "started_at": r["started_at"],
                "suspend_kind": r["run_suspend_kind"],
            }):
                continue
            # 等待另一个角色且对方仍在运行：同样不打断。
            if r["task_id"] and self._waiting_for_busy_role(
                    conn, r["task_id"], r["role_slug"], r["run_cycle_key"]):
                continue
            last = r["last_act"] or r["started_at"]
            if not last:
                continue
            elapsed = seconds_since(last, now=now)
            if elapsed is None:
                continue
            # idle 挂起表示 agent 结束了 turn 但步骤还没提交；用更短的阈值
            # 补一次继续，避免等满 10 分钟看门狗。等待人类/外部工作的挂起
            # 已在上面的分支排除。
            nudge_seconds = (
                config.STEP_IDLE_NUDGE_SECONDS
                if r["run_suspend_kind"] == "idle"
                else config.STEP_NUDGE_SECONDS)
            if elapsed < nudge_seconds:
                continue
            if r["last_nudge_at"]:
                since = seconds_since(r["last_nudge_at"], now=now)
                if since is None:
                    since = nudge_seconds
                if since < nudge_seconds:
                    continue
            nudge_count = int(r["nudge_count"] or 0)
            recovery_count = int(r["recovery_count"] or 0)
            # #370: one total wake budget per step. Before nudging again,
            # refuse when the nudge would exceed it; the step fails with a
            # non-retryable class and one human escalation, and the watchdog
            # never touches it again (it is no longer running).
            wake_exempt = durable_recovery.recovery_policy(
                r.get("failure_reason")).wake_budget_exempt
            if (config.STEP_WAKE_BUDGET_ENFORCE
                    and not wake_exempt
                    and step_wake_budget.nudge_exhausted(
                        nudge_count, recovery_count)):
                # P3: the stalled run may have died on a provider quota limit
                # while the CLI still exited 0/None. Prefer the real class over
                # the mechanical "wake budget exhausted" one so the runtime
                # circuit opens and the failure is diagnosable.
                real_class = failure_taxonomy.provider_limit_failure(
                    runs_service.read_log_tail_text(r["run_log_path"]))
                failure_class = real_class or step_wake_budget.FAILURE_CLASS
                workflow_service.fail_step(
                    conn, r["workflow_id"], r["step_id"],
                    f"步骤唤醒预算耗尽：{step_wake_budget.units(nudge_count, recovery_count)}"
                    f"/{config.STEP_WAKE_BUDGET} 次唤醒后仍未提交",
                    failure_class, failure_class=failure_class,
                    daemon=self._get_daemon())
                continue
            if nudge_count >= config.STEP_MAX_NUDGES:
                # Same evidence re-read for the plain nudge cap: a quota/TPD
                # failure must surface as quota_exhausted/rate_limited instead
                # of an opaque step_stalled.
                real_class = failure_taxonomy.provider_limit_failure(
                    runs_service.read_log_tail_text(r["run_log_path"]))
                failure_class = real_class or "step_stalled"
                workflow_service.fail_step(
                    conn, r["workflow_id"], r["step_id"],
                    f"步骤停滞：{nudge_count} 次唤醒后仍未提交",
                    failure_class, failure_class=failure_class,
                    daemon=self._get_daemon())
                continue
            # 放行 nudge 前再清一次过期标记，避免 resolver 与本路径双投递。
            dispatch_service.expire_stale_context_returns(conn, r["run_id"])
            nudge_no = int(r["nudge_count"] or 0) + 1
            marker = f"step-nudge {r['step_id']} #{nudge_no}"
            wait = {"state": "none", "children": []}
            wf = workflow_service.get_workflow(conn, r["workflow_id"])
            if wf is not None:
                wait = workflow_service.child_task_wait_state(
                    conn, wf, r["step_id"], r["run_id"])
            if wait["state"] == "delegation_review":
                ids = "、".join(c["id"] for c in wait["children"][:3])
                detail = (f"委派 {ids} 已提交待验收：先执行 `anvil task delegation-accept` "
                          "或 `delegation-reject`，再继续本步骤。")
            elif wait["state"] == "delegation":
                ids = "、".join(c["id"] for c in wait["children"][:3])
                detail = (f"仍在等待委派 {ids}；若长期无产出，@human 说明情况并请求处理，"
                          "不要重复创建同一委派。")
            else:
                detail = "请先检查最近反馈是否已处理，再继续或提交。"
            dispatch_service.append_wake_note(
                conn, r["run_id"],
                f"[{marker}] 步骤 {r['step_id']} 已超过 "
                f"{int(nudge_seconds)} 秒未推进；{detail}",
                once_marker=marker)
            conn.commit()
            if not self._pump(r["run_id"], "resume"):
                continue
            workflow_state.record_step_nudge(
                conn, r["workflow_id"], r["step_id"], now=now.isoformat())
            ledger.emit_audit(
                conn, role_slug=r["role_slug"],
                task_id=r["task_id"],
                action="step_nudge",
                payload=__import__("json").dumps({"workflow_id": r["workflow_id"],
                                           "step_id": r["step_id"]}, ensure_ascii=False),
                now=now.isoformat())
            conn.commit()

    def _record_advance_clock(self, conn, now_dt) -> float | None:
        """Wall-clock gap since the previous advance pass (scheduler stall/sleep).

        The in-memory timestamp covers the normal long-lived Scheduler. A
        low-frequency ``settings`` heartbeat lets a fresh Scheduler instance
        (tests or a restarted worker) detect the same stall gap.
        """
        previous = getattr(self, "_last_advance_wall", None)
        last_persisted = getattr(self, "_heartbeat_persisted_at", None)
        stale_previous = (
            previous is not None and last_persisted is not None
            and (now_dt - last_persisted).total_seconds() >= 60.0)
        if previous is not None and last_persisted is not None \
                and not stale_previous:
            self._last_advance_wall = now_dt
            return self._positive_gap(previous, now_dt)
        heartbeat = None
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key='scheduler.heartbeat_at'"
            ).fetchone()
            heartbeat = parse_utc(row["value"] if row else None)
        except sqlite3.Error:
            heartbeat = None
        if previous is None:
            previous = heartbeat
        self._last_advance_wall = now_dt
        # Persist on the first sample of every Scheduler instance (even when a
        # DB heartbeat was loaded) so a restarted worker refreshes its liveness
        # instead of leaving the old timestamp behind for the next restart.
        if last_persisted is None or stale_previous:
            self._persist_heartbeat(conn, now_dt)
        return self._positive_gap(previous, now_dt) if previous else None

    @staticmethod
    def _positive_gap(previous, now_dt) -> float | None:
        gap = (now_dt - previous).total_seconds()
        return gap if gap > 0 else None

    def _persist_heartbeat(self, conn, now_dt) -> None:
        before = conn.total_changes
        try:
            db.set_setting(
                conn, "scheduler.heartbeat_at", now_dt.isoformat(),
                updated_at=now_dt.isoformat())
            self._heartbeat_persisted_at = now_dt
            self._heartbeat_changes = int(
                getattr(self, "_heartbeat_changes", 0)
                + (conn.total_changes - before))
        except sqlite3.Error:
            pass

    @staticmethod
    def _stall_gap_threshold() -> float:
        return max(1.0, float(config.LEASE_TTL_SECONDS) * 0.5)

    @staticmethod
    def _shift_iso_timestamp(value, gap: float, now_dt):
        parsed = parse_utc(value)
        if parsed is None:
            return None
        shifted = parsed + timedelta(seconds=gap)
        if shifted > now_dt:
            shifted = now_dt
        return shifted.isoformat()

    def _rebase_timers_after_stall(self, conn, gap: float, now_dt) -> None:
        """Discount host-sleep time from active run/role timeout clocks.

        A scheduler/host suspension stops lease renewals and also freezes the
        processes; the suspended interval must not count as execution timeout
        once the host resumes.
        """
        runs = conn.execute(
            "SELECT id, started_at FROM runs WHERE status IN "
            "('created','projecting','running') AND started_at IS NOT NULL"
        ).fetchall()
        for row in runs:
            shifted = self._shift_iso_timestamp(row["started_at"], gap, now_dt)
            if shifted and shifted != row["started_at"]:
                runs_service.rebase_started_at_after_stall(
                    conn, str(row["id"]), shifted)
        role_rows = conn.execute(
            "SELECT role_slug, busy_since, updated_at FROM role_sessions "
            "WHERE status IN ('starting','busy') OR busy_since IS NOT NULL"
        ).fetchall()
        for row in role_rows:
            busy_since = self._shift_iso_timestamp(
                row["busy_since"], gap, now_dt) if row["busy_since"] else None
            updated_at = self._shift_iso_timestamp(
                row["updated_at"], gap, now_dt) if row["updated_at"] else None
            daemon_common.rebase_role_session_after_stall(
                conn, str(row["role_slug"]),
                busy_since=(busy_since if busy_since
                            else row["busy_since"]),
                updated_at=(updated_at if updated_at
                            else row["updated_at"]))
        mgr = self._get_daemon()
        rebase = getattr(mgr, "rebase_after_stall", None) if mgr else None
        if callable(rebase):
            try:
                rebase(gap)
            except Exception:  # noqa: BLE001 — memory rebase is best effort
                logger.debug("daemon stall rebase failed", exc_info=True)

    def _run_process_alive_for_renew(self, run, *, run_id: str,
                                     daemon) -> bool:
        """Whether real liveness evidence supports renewing an expired lease.

        Missing/unknown evidence (no native session, no daemon, probe errors)
        must fail closed: the lease expires and the normal fail_step path runs
        instead of resurrecting an unverified run.
        """
        sid = str(run.get("native_session_id") or "").strip()
        if not sid:
            return False
        if sid.startswith("rs:"):
            role = str(run.get("role_slug") or sid[3:])
            mgr = daemon if daemon is not None else self._get_daemon()
            if mgr is None:
                return False
            try:
                status = mgr.status(role)
            except Exception:  # noqa: BLE001 — unknown probe cannot authorize
                return False
            if status.get("switching"):
                return True
            if not status.get("alive"):
                return False
            current = status.get("current_run_id")
            return not (current and str(current) != str(run_id))
        try:
            from ..platform import factory
            probe = factory.get_platform()[0].probe(sid)
            return bool(getattr(probe, "alive", False))
        except Exception:  # noqa: BLE001 — unknown probe cannot authorize
            return False

    def _renew_step_leases(self, conn, stall_gap=_UNSET) -> None:
        """步骤仍在执行（run running/suspended）时续租，避免长步骤 lease_expired。

        lease 是 fencing 凭证，不是执行超时；只要 run 还活着就应续租。
        真正的卡死由 monitor（进程/运行超时）与 step watchdog（nudge 上限）处理。
        宿主/调度器暂停（时长相等于或超过 lease 阈值）后恢复时，对仍绑定同一
        run/step 且进程证据存活的过期 lease 做显式 stall 续租，不把暂停误判成
        新的 lease 失败。
        """
        now_dt = datetime.now(timezone.utc)
        if stall_gap is _UNSET:
            stall_gap = self._record_advance_clock(conn, now_dt)
        daemon = self._get_daemon()
        candidate_wids = canonical_steps.workflow_ids_for_steps(
            conn,
            "SELECT workflow_id FROM workflow_slices "
            "WHERE status='running' AND run_id IS NOT NULL "
            "UNION SELECT workflow_id FROM workflow_steps "
            "WHERE status='running' AND run_id IS NOT NULL")
        renewed = False
        stall_reconcile = (
            stall_gap is not None
            and stall_gap >= self._stall_gap_threshold())
        for wid in candidate_wids:
            for row in canonical_steps.load_step_rows(conn, wid):
                if str(row.get("status") or "") != "running":
                    continue
                lease_id = str(row.get("lease_id") or "") or None
                run_id = str(row.get("run_id") or "") or None
                if not lease_id or not run_id:
                    continue
                run = conn.execute(
                    "SELECT status, role_slug, native_session_id "
                    "FROM runs WHERE id=?", (run_id,)).fetchone()
                if run is None or str(run["status"]) not in (
                        "running", "suspended"):
                    continue
                lease = conn.execute(
                    "SELECT status, expires_at FROM leases WHERE id=?",
                    (lease_id,)).fetchone()
                if lease is None:
                    continue
                lease_status = str(lease["status"])
                expires_at = parse_utc(lease["expires_at"])
                expired = bool(expires_at is not None and expires_at <= now_dt)
                if lease_status == "active" and not expired:
                    try:
                        leases.renew(
                            conn, lease_id, commit=False,
                            owner=row.get("role_slug"),
                            fence=row.get("fence_token"))
                        renewed = True
                    except ConflictError:
                        continue
                    continue
                if (stall_reconcile
                        and lease_status in ("active", "expired")
                        and expired
                        and self._run_process_alive_for_renew(
                            dict(run), run_id=run_id, daemon=daemon)):
                    try:
                        leases.reconcile_after_stall(
                            conn, lease_id, commit=False,
                            owner=row.get("role_slug"), run_id=run_id,
                            fence=row.get("fence_token"))
                        renewed = True
                        logger.info(
                            "reconciled expired lease after scheduler stall "
                            "workflow=%s step=%s run=%s gap=%.1fs",
                            wid, row.get("step_id"), run_id, stall_gap or 0.0)
                        continue
                    except ConflictError:
                        pass
                if lease_status == "active" and expired:
                    # Persist expiry exactly like the normal renew path so the
                    # expiry/cleanup loop below fails this step.
                    try:
                        leases.renew(
                            conn, lease_id, commit=False,
                            owner=row.get("role_slug"),
                            fence=row.get("fence_token"))
                    except ConflictError:
                        continue
        if renewed:
            conn.commit()
