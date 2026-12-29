"""reap phase domain (#191).

Clears terminal role/run state, reaps dead or orphaned runs and
interrupted subagents, and heals stalled projections.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .. import config, run_status
from ..services import daemon as daemon_service
from ..services import dispatch as dispatch_service
from ..services import canonical_steps, run_delivery
from ..services import runs as runs_service
from ..services import tasks as tasks_service
from ..util import now_iso, seconds_since
from . import elapsed_seconds

logger = logging.getLogger("anvil.scheduler")


class ReapPhases:
    def _release_requested_claims(self, conn) -> None:
        tasks_service.process_release_requests(conn)

    def _clear_terminal_role_runs(self, conn) -> None:
        """角色仍指向已失败/已结束的 run 时，清掉 busy/current 状态。

        兜底 process_exit 与 daemon 状态不同步：run 已经 failed/abandoned/completed，
        但角色运行时仍显示“进行中”，会阻塞后续投递并误导 UI。
        """
        mgr = self._get_daemon()
        if mgr is None or not getattr(mgr, "enabled", False):
            return
        rows = conn.execute(
            "SELECT role_slug, current_run_id FROM role_sessions "
            "WHERE current_run_id IS NOT NULL"
        ).fetchall()
        for row in rows:
            run = conn.execute(
                "SELECT status FROM runs WHERE id=?", (row["current_run_id"],)
            ).fetchone()
            if run is None or run["status"] not in ("completed", "failed", "abandoned"):
                continue
            role = row["role_slug"]
            run_id = row["current_run_id"]
            try:
                if mgr.clear_run(role, run_id):
                    continue
                # daemon 没有加载该角色，或内存已切到新 run：只清 DB 中仍指向
                # 这个终态 run 的旧镜像，不能误伤新 current。
                try:
                    st = mgr.status(role)
                except Exception:  # noqa: BLE001
                    st = {}
                if st.get("current_run_id") not in (None, run_id):
                    continue
                cur = conn.execute(
                    "UPDATE role_sessions SET status='dead', pid=NULL, busy_since=NULL, "
                    "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
                    "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
                    "updated_at=? WHERE role_slug=? AND current_run_id=?",
                    (now_iso(), role, run_id))
                conn.commit()
            except Exception:  # noqa: BLE001
                logger.exception(
                    "clear terminal role run failed role=%s run=%s", role, run_id)

    def _reap_interrupted_subagents(self, conn) -> None:
        """观测收尾：run 已非 running 或进程已不再持有该子代理 → interrupted。

        只写 run_subagents，不参与/不触发任何调度、唤醒或等待判定。
        """
        # JOIN 一次取回 run 状态，避免每个子代理再查一次 runs（N+1）。
        rows = conn.execute(
            "SELECT s.id, s.run_id, s.role_slug, s.tool_use_id, "
            "r.status AS run_status "
            "FROM run_subagents s LEFT JOIN runs r ON r.id=s.run_id "
            "WHERE s.status='running' LIMIT 500").fetchall()
        if not rows:
            return
        mgr = self._get_daemon()
        managed = mgr is not None and getattr(mgr, "enabled", False)
        now = now_iso()
        # 同一 run 的活跃子代理集合只问 daemon 一次，供该 run 的所有行复用。
        active_cache: dict[str, set[str] | None] = {}
        by_reason: dict[str, list[str]] = {}
        for row in rows:
            run_status = row["run_status"]
            if run_status is None:
                reason = "run_deleted"
            elif run_status != "running" and not (managed and run_status in ("suspended", "failed")):
                reason = f"run_{run_status}"
            elif managed:
                run_id = row["run_id"]
                if run_id not in active_cache:
                    try:
                        # A failed parent can still have live native children.
                        # Keep their original observations until receipt or expiry.
                        active_cache[run_id] = set(mgr.active_subagent_ids(
                            run_id, background_only=True) if run_status == "failed"
                            else mgr.active_subagent_ids(run_id))
                    except Exception:  # noqa: BLE001 —— 观测失败不误伤
                        active_cache[run_id] = None
                active = active_cache[run_id]
                reason = None
                if active is not None and row["tool_use_id"] not in active:
                    reason = ("run_failed" if run_status == "failed"
                              else "turn_ended_or_process_lost")
            else:
                reason = None
            if reason:
                by_reason.setdefault(reason, []).append(str(row["id"]))
        if not by_reason:
            return
        # 按 reason 批量更新；分块避免 SQLite 变量上限（默认 999）。
        chunk = 200
        for reason, ids in by_reason.items():
            for start in range(0, len(ids), chunk):
                batch = ids[start:start + chunk]
                placeholders = ",".join("?" for _ in batch)
                conn.execute(
                    "UPDATE run_subagents SET status='interrupted', "
                    "interrupt_reason=?, ended_at=COALESCE(ended_at, ?), updated_at=? "
                    f"WHERE id IN ({placeholders}) AND status='running'",
                    (reason, now, now, *batch))
        conn.commit()

    def _reap_dead_runs(self, conn) -> None:
        """常驻进程已死但 run 仍 running → 宽限期后转 suspended。

        process_exit 节点在「角色最后 @ 了别人」时会保留 running（等待对方），
        但如果进程实际已死（崩溃/被外部杀掉/上下文溢出回调未送达），这个 run
        会永久 running：workflow advance 不会再给该角色派步骤，看门狗也只处理
        suspended。这里做最后兜底，保证死进程不会永久占住角色。
        """
        mgr = self._get_daemon()
        if mgr is None or not getattr(mgr, "enabled", False):
            return
        rows = conn.execute(
            "SELECT r.id, r.role_slug, r.task_id, r.cycle_key AS cycle_key, "
            "r.step_id, r.stage, rs.updated_at "
            "FROM runs r "
            "JOIN role_sessions rs ON rs.role_slug=r.role_slug "
            "WHERE r.status='running' AND r.native_session_id LIKE 'rs:%'"
        ).fetchall()
        now = datetime.now(timezone.utc)
        changed = False
        for row in rows:
            try:
                st = mgr.status(row["role_slug"])
            except Exception:  # noqa: BLE001
                continue
            alive = bool(st.get("alive"))
            # 上下文切换窗口内进程暂时不在，不能按死进程回收。
            if st.get("switching"):
                continue
            # 进程活着但正忙（或在处理排队消息）→ 这个 run 可能就在队列里，不能动。
            # 活着却空闲且队列为空 → 没有任何人在处理这个 running run，按死进程回收。
            if daemon_service.is_busy_or_queued(st):
                continue
            updated_at = row["updated_at"]
            if not updated_at:
                continue
            dead_for = seconds_since(updated_at, now=now)
            if dead_for is None:
                continue
            if dead_for < config.RUN_DEAD_GRACE_SECONDS:
                continue
            if not alive:
                # 进程已死：下一次唤醒不要再 --resume 可能损坏的旧上下文。
                # 只清该 run 所属任务的槽，其它任务的上下文保持可恢复。
                try:
                    mgr.mark_needs_fresh_context(
                        row["role_slug"], "run reaped: dead role process",
                        task_id=row["task_id"], slice_key=row["cycle_key"],
                        slice_id=str(row["step_id"] or "").strip() or None,
                        stage=row["stage"])
                except Exception:  # noqa: BLE001
                    pass
            from ..services import runs as runs_service
            if not runs_service.set_status(
                    conn, row["id"], "suspended", from_statuses=("running",),
                    suspend_kind=runs_service.SUSPEND_ENVIRONMENT):
                continue
            try:
                mgr.clear_current(row["role_slug"], row["id"])
            except Exception:  # noqa: BLE001
                logger.exception("clear reaped role current failed role=%s run=%s",
                                 row["role_slug"], row["id"])
            changed = True
        if changed:
            conn.commit()

    def _reap_orphaned_step_runs(self, conn) -> None:
        """步骤已重排/结束，但关联 run 仍活跃 → 结束孤儿 run。

        fail_step 会把步骤重置为 pending 并清空 run_id；若旧 run 仍是
        created/projecting/running/suspended，advance 会认为该角色忙而永远跳过该步骤。
        这里兜底清理历史残留与异常窗口，保证重派不被僵尸 run 阻塞。
        """
        rows = conn.execute(
            f"""SELECT r.id, r.status AS run_status
                 FROM runs r
                 {canonical_steps.RUN_BINDING_JOINS}
                WHERE r.status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)})
                  AND r.workflow_id IS NOT NULL AND r.step_id IS NOT NULL
                  AND (COALESCE(c.status,s.status) IS NOT 'running'
                       OR COALESCE(c.run_id,s.run_id) IS NOT r.id)"""
        ).fetchall()
        for row in rows:
            dispatch_service.clear_inbound_context_returns(conn, row["id"])
            runs_service.set_status(
                conn, row["id"], "failed", ended_at=now_iso(),
                failure_class="orphaned_step_run",
                from_statuses=("created", "projecting", "running", "suspended"))

    def _reap_stalled_phases(self, conn) -> None:
        """run 卡在 projecting（编排器在 project→spawn 之间崩溃）→ 周期自愈。

        created run 每轮由 `_pump_created` 重投；这里只处理 projecting：
        - 已有 native_session_id：说明进程已拉起，只是状态没写回 → 修正为 running；
        - 没有会话：重新泵 wake，project/spawn 节点自身幂等。
        """
        rows = conn.execute(
            "SELECT id, native_session_id, started_at FROM runs WHERE status='projecting'"
        ).fetchall()
        queued = run_delivery.active_run_ids(conn)
        for row in rows:
            # #444/#457: an already-persisted queued run (queued/delivering)
            # belongs to the delivery queue. It must not be promoted to running
            # or marked delivered before the role actually delivers it, even if
            # an older native_session_id is still present; the queue row and
            # its eventually-idle delivery own the transition.
            if row["id"] in queued:
                continue
            if elapsed_seconds(row["started_at"]) < config.RUN_PHASE_STALL_SECONDS:
                continue
            if row["native_session_id"]:
                from ..services import runs as runs_service
                runs_service.set_status(
                    conn, row["id"], "running", from_statuses=("projecting",))
                continue
            self._pump(row["id"], "wake")  # 失败下一轮 tick 继续尝试

    def _reap_context_slots(self, conn) -> None:
        """TTL reaper for non-active session bindings (#224).

        Reclaims only expired, non-active Slice/Task/global slots; the row and
        the ``context_slot.reaped`` event stay for audit. Active slots (busy or
        held by a live lease) are skipped. The phase commit closes the write.
        """
        from ..services import session_slots
        session_slots.reap(conn, commit=False)

