"""后台调度器（threading.Thread）：替代手动 `POST /control/tick` 的常驻循环。

每 `SCHEDULER_INTERVAL` 秒：
  0. 重启恢复 —— 每 tick 恢复 `suspended/system_restart` 的步骤与非步骤 run
     （早于 advance；被角色忙/退避/瞬态失败跳过的 run 下个 tick 继续）。
  1. `governance.tick` —— 回收过期租约 + 为 todo 任务建 run（status=created，不 spawn）。
  2. 派发 —— pump 每个 `created` run 的 `wake` 事件（走图 project→spawn 拉起子进程）。
  3. monitor —— probe 每个 `running` run 的 session，已退出则 pump `process_exit`。
  4. reconcile —— 对账任务态与 run 态，愈合「端点改任务→图 pump」之间的崩溃窗口。

仅 `server.py`（`scheduler_enabled=True`）启动；默认 `create_app` 不启线程（测试安全）。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, run_status
from . import shutdown as shutdown_service
from .api.events import publish
from .db import open_conn, prefer_cycle_sql
from .platform import factory
from .services import board as board_service
from .services import daemon as daemon_service
from .services import dispatch as dispatch_service
from .services import (governance, knowledge_completion, knowledge_harvest, leases,
                       ledger, runs as runs_service, sandbox as sandbox_service,
                       slice_decisions, tasks as tasks_service)
from .services import wake as wake_service
from .services import workflow as workflow_service
from .util import ConflictError, now_iso, now_utc, seconds_since

logger = logging.getLogger(__name__)

# 默认值哨兵：区分“未注入（走全局 manager）”与“显式注入 None / fake”。
_UNINJECTED = object()

# 低频治理/对账 phase：稳态下不必每 5s 跑一次，按 cadence 或 dirty 标记触发。
# monitor、pump_created、重启恢复、advance 等热路径不在集合内，保持每 tick。
SLOW_PHASES = frozenset({
    "maintenance.reap_revision_drafts",
    "maintenance.reconcile_knowledge_completion",
    "maintenance.backfill_knowledge_harvest",
    "evolution.rsi_dispatch_reflections",
    "evolution.rsi_reap_runs",
    "evolution.rsi_soak_check",
    "evolution.runtime_proposal_detect",
    "reconcile.cleanup_workspaces",
    "reconcile.cleanup_sandbox",
    "reconcile.reconcile",
})


def _elapsed_seconds(started_at: str | None) -> float:
    elapsed = seconds_since(started_at)
    return elapsed if elapsed is not None else 0.0


class Scheduler:
    def __init__(self, db_path: str, orchestrator, interval: float | None = None,
                 daemon=_UNINJECTED) -> None:
        self.db_path = db_path
        self.orchestrator = orchestrator
        # daemon 可注入（create_app 传入当前 manager）；未注入时保持旧的全局查找。
        self._daemon = None if daemon is None else daemon
        self._daemon_injected = daemon is not _UNINJECTED
        self.interval = interval if interval is not None else config.SCHEDULER_INTERVAL
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # 每日备份走独立线程：备份 I/O 不再占用调度线程（v1.70 P1-2 / #152）。
        self._backup_thread: threading.Thread | None = None
        self.backup_interval = float(
            getattr(config, "BACKUP_CHECK_SECONDS", 3600.0) or 3600.0)
        # v1.70 M0 可观测性：最近一轮各 phase 耗时（ms），供基准脚本读取。
        self.last_phase_timings_ms: dict[str, float] = {}
        self.last_tick_ms: float = 0.0
        # v1.70 P1-2 / #153：低频 phase 的 cadence 与 dirty 标记。
        self.slow_phase_interval = float(
            getattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0) or 15.0)
        self._phase_last_run: dict[str, float] = {}
        self._dirty_phases: set[str] = set()
        self._monotonic = time.monotonic
        # v1.70 P1-4 / #156：tick 仅在状态变化时发布；`_state_dirty` 由成功的 pump
        # 置位（pump 走 orchestrator 的独立连接，不体现在本连接 total_changes）。
        self._state_dirty = False
        self.last_tick_changed = False
        self._last_tick_publish = self._monotonic()
        # v1.70 rollback：关闭 RESTART_RECOVERY_RECURRING 时回到 v1.69 的一次性
        # 启动恢复；第一次成功 resume 后置位，本进程不再重试被跳过的 run。
        self._startup_recovery_done = False

    def _get_daemon(self):
        """当前 daemon：显式注入优先，否则回退到进程级 manager（旧行为）。"""
        if self._daemon_injected:
            return self._daemon
        return daemon_service.get_manager()

    def mark_phase_dirty(self, key: str) -> None:
        """标记某个低频 phase 需要立即运行一次（绕过 cadence）。"""
        self._dirty_phases.add(key)

    def _phase_due(self, key: str, now: float) -> bool:
        """热 phase 每 tick 运行；低频 phase 按 cadence 或 dirty 标记运行。"""
        if key not in SLOW_PHASES:
            return True
        if key in self._dirty_phases:
            return True
        last = self._phase_last_run.get(key)
        return last is None or (now - last) >= self.slow_phase_interval

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="anvil-scheduler")
        self._thread.start()
        self._start_backup_thread()

    def begin_shutdown(self) -> None:
        """干净停机：先打进程级标记，再让调度循环停止派发/巡检。"""
        shutdown_service.begin_shutdown()
        self._stop.set()

    def stop(self) -> None:
        self.begin_shutdown()
        if self._thread:
            self._thread.join(timeout=5)
        if self._backup_thread:
            self._backup_thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set() and not shutdown_service.is_shutting_down():
            try:
                self.tick_once()
            except Exception:  # noqa: BLE001 —— 单轮异常不终止循环
                logger.exception("scheduler tick failed")
            self._stop.wait(self.interval)

    def _start_backup_thread(self) -> None:
        """启动每日备份线程；测试/内存库或关闭备份时退化为不启动。"""
        if not config.BACKUP_ENABLED or self.db_path == ":memory:":
            return
        if self._backup_thread and self._backup_thread.is_alive():
            return
        self._backup_thread = threading.Thread(
            target=self._backup_loop, daemon=True, name="anvil-backup")
        self._backup_thread.start()

    def _backup_loop(self) -> None:
        """在独立线程按间隔执行幂等的每日备份，不阻塞调度 tick。"""
        while not self._stop.is_set() and not shutdown_service.is_shutting_down():
            try:
                self._backup_daily()
            except Exception:  # noqa: BLE001 —— 备份失败不得拖垮线程
                logger.exception("scheduler backup failed")
            # _stop.wait 让停机可立即退出；否则下次间隔再检查（当天已有备份则跳过）。
            self._stop.wait(self.backup_interval)

    def _pump(self, run_id: str, event: str, payload: dict | None = None) -> bool:
        """投递单个事件；失败只影响该 run，不让整轮巡检/后续 run 饿死。"""
        try:
            self.orchestrator.pump(self.db_path, run_id, event, payload or {})
            # 图推进（spawn/process_exit/advance）会改变运行态，需推送 tick。
            self._state_dirty = True
            return True
        except Exception:  # noqa: BLE001
            logger.exception("scheduler pump failed run=%s event=%s", run_id, event)
            return False

    def _phase_domains(self, conn) -> tuple:
        """按域组织阶段；域的先后与域内阶段的顺序即调度顺序（不可随意调整）。"""
        return (
            # 重启恢复是每 tick 的常规阶段，必须早于 advance：否则 advance 的
            # 看门狗会先按 STEP_NUDGE_SECONDS 唤醒 system_restart 的挂起 run，
            # 绕过恢复上限计数。角色忙/退避/pump 失败而跳过的 run 下个 tick 继续。
            ("restart_recovery", (
                ("resume_restarted_runs", lambda: self._resume_restarted_runs(conn)),
            )),
            ("governance", (
                ("governance",
                 lambda: governance.tick(conn, dispatch=True, plans_only=True)),
            )),
            ("advance", (
                ("advance_workflows", lambda: self._advance_workflows(conn)),
            )),
            ("wake", (
                ("flush_wake_requests", lambda: self._flush_wake_requests(conn)),
            )),
            ("maintenance", (
                ("reap_revision_drafts",
                 lambda: board_service.reap_stale_revision_drafts(conn)),
                ("reconcile_knowledge_completion",
                 lambda: knowledge_completion.reconcile(conn)),
                ("backfill_knowledge_harvest",
                 lambda: knowledge_harvest.backfill(conn)),
            )),
            ("evolution", (
                ("rsi_dispatch_reflections", lambda: self._rsi_dispatch(conn)),
                ("rsi_reap_runs", lambda: self._rsi_reap(conn)),
                ("rsi_soak_check", lambda: self._rsi_soak(conn)),
                ("runtime_proposal_detect", lambda: self._runtime_detect(conn)),
            )),
            ("finalize", (
                ("finalize_ready_tasks", lambda: self._finalize_ready_tasks(conn)),
            )),
            ("dispatch", (
                ("resolve_dispatch_returns",
                 lambda: dispatch_service.resolve_dispatch_returns(
                     conn, lambda rid, ev: self._pump(rid, ev))),
                ("retry_dispatch_notifications",
                 lambda: self._retry_dispatch_notifications(conn)),
                ("resolve_context_returns",
                 lambda: dispatch_service.resolve_context_returns(
                     conn, lambda rid, ev: self._pump(rid, ev))),
            )),
            ("recovery", (
                ("recover_failed_runs", lambda: self._recover_failed_runs(conn)),
                ("pump_created", lambda: self._pump_created(conn)),
                ("repair_terminal_task_runs",
                 lambda: self._repair_terminal_task_runs(conn)),
            )),
            ("monitor", (
                ("monitor", lambda: self._monitor(conn)),
            )),
            ("reap", (
                ("clear_terminal_role_runs",
                 lambda: self._clear_terminal_role_runs(conn)),
                ("reap_interrupted_subagents",
                 lambda: self._reap_interrupted_subagents(conn)),
                ("reap_dead_runs", lambda: self._reap_dead_runs(conn)),
                ("release_requested_claims",
                 lambda: tasks_service.process_release_requests(conn)),
                ("reap_orphaned_step_runs",
                 lambda: self._reap_orphaned_step_runs(conn)),
                ("reap_stalled_phases", lambda: self._reap_stalled_phases(conn)),
            )),
            ("reconcile", (
                ("cleanup_workspaces", lambda: self._cleanup_workspaces(conn)),
                ("cleanup_sandbox", lambda: self._cleanup_sandbox(conn)),
                ("reconcile", lambda: self._reconcile(conn)),
            )),
        )

    def _rsi_dispatch(self, conn) -> None:
        from .services import rsi as rsi_service
        if not rsi_service.enabled():
            return
        active_count = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE status IN "
            f"({run_status.sql_list(run_status.ACTIVE_RUN_STATUSES)})").fetchone()[0]
        if int(active_count) >= int(
                getattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 2)):
            return
        roles = conn.execute(
            "SELECT slug FROM roles WHERE enabled=1 ORDER BY updated_at").fetchall()
        for row in roles:
            role = str(row["slug"])
            if not rsi_service.role_enabled(conn, role):
                continue
            active = conn.execute(
                "SELECT 1 FROM runs WHERE role_slug=? AND origin='rsi_reflect' "
                f"AND status IN ({run_status.sql_list(run_status.ACTIVE_RUN_STATUSES)}) "
                "LIMIT 1", (role,)).fetchone()
            if active is not None:
                continue
            busy = conn.execute(
                "SELECT 1 FROM runs WHERE role_slug=? "
                "AND COALESCE(origin,'') != 'rsi_reflect' "
                f"AND status IN ({run_status.sql_list(run_status.ACTIVE_RUN_STATUSES)}) "
                "LIMIT 1", (role,)).fetchone()
            if busy is not None:
                rsi_service.record_deferred(conn, role, reason="role_busy")
                continue
            decision = rsi_service.due(conn, role)
            if not decision.get("due"):
                continue
            run = rsi_service.start_reflection(
                conn, role,
                prompt_body=f"触发原因：{decision.get('reason')}；"
                            f"观测数：{decision.get('observations')}")
            if run is None:
                continue
            active_count += 1
            if int(active_count) >= int(
                    getattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 2)):
                break

    def _rsi_reap(self, conn) -> None:
        from .services import rsi as rsi_service
        if not rsi_service.enabled():
            return
        rsi_service.reap_reflections(conn)

    def _rsi_soak(self, conn) -> None:
        from .services import rsi as rsi_service
        if not rsi_service.enabled() or not bool(
                getattr(config, "ROLE_RSI_AUTO_ROLLBACK", False)):
            return
        rows = conn.execute(
            "SELECT slug, version FROM role_versions WHERE kind='evolution' "
            "AND status='active'").fetchall()
        for row in rows:
            rsi_service.soak_check(conn, str(row["slug"]), int(row["version"]))

    def _runtime_detect(self, conn) -> None:
        from .services import runtime_signals
        if not bool(getattr(config, "RUNTIME_PROPOSAL_DETECTOR", False)):
            return
        runtime_signals.scan(conn)

    @staticmethod
    def _rollback(conn: sqlite3.Connection) -> None:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass

    def _commit_phase(self, conn: sqlite3.Connection, domain: str,
                      name: str) -> None:
        """收口单个 phase 的事务；提交失败等价于该 phase 失败（回滚，继续后续）。"""
        try:
            conn.commit()
        except sqlite3.Error:
            logger.exception(
                "scheduler phase %s.%s commit failed", domain, name)
            self._rollback(conn)

    def _record_phase_timing(self, domain: str, name: str,
                             started: float) -> float:
        """记录单个 phase 耗时（ms）；超过阈值写 warning。

        阈值来自 ``ANVIL_SCHEDULER_PHASE_WARN_MS``（默认 500ms，0 关闭）。
        """
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        key = f"{domain}.{name}"
        self.last_phase_timings_ms[key] = elapsed_ms
        threshold = float(
            getattr(config, "SCHEDULER_PHASE_WARN_MS", 0.0) or 0.0)
        if threshold > 0 and elapsed_ms >= threshold:
            logger.warning(
                "scheduler phase %s took %.1fms (threshold %.1fms)",
                key, elapsed_ms, threshold)
        return elapsed_ms

    def tick_once(self) -> None:
        # 停机后不再推进任何阶段：避免 monitor/恢复在关闭窗口把正常退出判失败。
        if self._stop.is_set() or shutdown_service.is_shutting_down():
            return
        tick_started = time.perf_counter()
        self.last_phase_timings_ms = {}
        self._state_dirty = False
        cadence_now = self._monotonic()
        # 每日备份已移出调度线程（见 _backup_loop），tick 不再同步执行备份 I/O。
        conn = open_conn(self.db_path)
        changes_before = conn.total_changes
        changed = False
        try:
            for domain, phases in self._phase_domains(conn):
                for name, phase in phases:
                    key = f"{domain}.{name}"
                    if not self._phase_due(key, cadence_now):
                        continue
                    phase_started = time.perf_counter()
                    # 每个 phase 是一个独立事务边界：成功提交、失败回滚。
                    # 避免一个 tick 用长隐式写事务跨所有 phase 锁住 API/daemon 写入。
                    try:
                        phase()
                    except Exception:  # noqa: BLE001 —— 一个阶段失败不阻断后续阶段
                        logger.exception(
                            "scheduler phase %s.%s failed", domain, name)
                        self._rollback(conn)
                    else:
                        self._commit_phase(conn, domain, name)
                    finally:
                        self._record_phase_timing(
                            domain, name, phase_started)
                        self._phase_last_run[key] = cadence_now
                        self._dirty_phases.discard(key)
        finally:
            # 状态变化来源：本连接提交的行变更，或 orchestrator pump 推进的运行态。
            changed = self._state_dirty or conn.total_changes != changes_before
            conn.close()
        self.last_tick_ms = (time.perf_counter() - tick_started) * 1000.0
        self.last_tick_changed = changed
        # 仅在状态变化时推送；空闲时低频兜底，兼容仍按 tick 刷新的客户端。
        fallback = float(getattr(config, "SSE_TICK_FALLBACK_SECONDS", 30.0) or 0.0)
        now = self._monotonic()
        if changed or (now - self._last_tick_publish) >= fallback:
            self._last_tick_publish = now
            publish("tick", {})  # 通知前端刷新运行/任务状态

    def _cleanup_workspaces(self, conn: sqlite3.Connection) -> None:
        """每天清理一次过期 task workspace；跳过 active/busy 槽。"""
        if not config.TASK_WORKSPACE_ENABLED or not config.TASK_WORKSPACE_CLEANUP_ENABLED:
            return
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT value FROM settings WHERE key='workspace.cleanup_date'").fetchone()
        if row is not None and row["value"] == today:
            return
        from .services import task_workspace
        result = task_workspace.cleanup_stale(conn)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("workspace.cleanup_date", today, now_iso()),
        )
        conn.commit()
        if result.get("removed"):
            logger.info("workspace cleanup removed=%s skipped=%s",
                        len(result["removed"]), len(result["skipped"]))

    def _cleanup_sandbox(self, conn: sqlite3.Connection) -> None:
        """每天清理一次过期沙箱作业/实例目录（保留 DB 元数据与 evidence）。"""
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT value FROM settings WHERE key='sandbox.cleanup_date'").fetchone()
        if row is not None and row["value"] == today:
            return
        from .services import sandbox as sandbox_service
        result = sandbox_service.cleanup_orphans(conn)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("sandbox.cleanup_date", today, now_iso()),
        )
        conn.commit()
        if result.get("jobs") or result.get("instances"):
            logger.info("sandbox cleanup jobs=%s instances=%s",
                        result.get("jobs"), result.get("instances"))

    def _backup_daily(self) -> None:
        """每天一次 SQLite 在线备份，并清理超过保留期的备份。"""
        if not config.BACKUP_ENABLED or self.db_path == ":memory:":
            return
        backups = Path(config.DATA_DIR) / "backups"
        try:
            backups.mkdir(parents=True, exist_ok=True)
            try:
                backups.chmod(0o700)
            except OSError:
                pass
            stamp = now_utc().strftime("%Y%m%d")
            target = backups / f"anvil-{stamp}.db"
            if not target.exists():
                src = sqlite3.connect(self.db_path)
                try:
                    dst = sqlite3.connect(str(target))
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                finally:
                    src.close()
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
            cutoff = now_utc().timestamp() - config.BACKUP_KEEP_DAYS * 86400
            for old in backups.glob("anvil-*.db"):
                try:
                    if old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 —— 备份失败不应阻断调度
            pass

    def _advance_workflows(self, conn) -> None:
        """推进所有 running workflow：依赖满足且角色空闲的步骤创建 run。"""
        self._renew_step_leases(conn)
        leases.reap_expired(conn)
        # A holder that never renewed loses the step; the retry path re-dispatches
        # with a new fence so a zombie run cannot submit.
        expired = conn.execute(
            "SELECT s.workflow_id, s.step_id FROM workflow_steps s "
            "JOIN leases l ON l.id=s.lease_id "
            "WHERE s.status='running' AND l.status='expired'").fetchall()
        for row in expired:
            workflow_service.fail_step(
                conn, row["workflow_id"], row["step_id"],
                "lease_expired", "environment", failure_class="lease_expired")
        for wf in conn.execute(
                "SELECT w.id FROM workflows w JOIN tasks t ON t.id=w.task_id "
                "WHERE w.status='running' "
                "AND t.status NOT IN ('done','closed','in_review') "
                "AND t.archived_at IS NULL").fetchall():
            wid = wf["id"]

            def starter(role, task_id, prompt, step, _wid=wid):
                return runs_service.create_run(
                    conn, role, task_id, prompt=prompt,
                    step_id=step["step_id"], workflow_id=_wid,
                    slice_key=step.get("cycle_key") or step.get("slice_key"),
                    stage=step.get("stage"), origin="step")

            try:
                workflow_service.advance(conn, wid, starter=starter)
            except Exception:  # noqa: BLE001 —— 单个 workflow 异常不阻断其它 workflow
                logger.exception("advance workflow failed workflow=%s", wid)
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
        # run 失败/失联 → 步骤进入自动恢复队列（指数退避重试，不 @human）
        rows = conn.execute(
            """SELECT s.workflow_id, s.step_id, r.status AS rs, r.failure_class
                 FROM workflow_steps s JOIN runs r ON r.id = s.run_id
                WHERE s.status='running' AND r.status IN ('failed','abandoned')"""
        ).fetchall()
        for r in rows:
            fc = r["failure_class"] or r["rs"]
            category = (
                "environment"
                if fc in ("platform_timeout", "spawn_error", "runtime_env_error")
                else "agent_error")
            workflow_service.fail_step(conn, r["workflow_id"], r["step_id"], fc, category,
                                       failure_class=fc)
        self._nudge_stalled(conn)

    def _flush_wake_requests(self, conn) -> None:
        """投递服务层登记的唤醒请求；目标解析与 spawn 能力都只在调度器里。"""
        cutoff = (datetime.now(timezone.utc) - timedelta(
            seconds=max(1, int(config.WAKE_REQUEST_LEASE_SECONDS)))).isoformat()
        stale = wake_service.reset_stale(conn, cutoff)
        pruned = wake_service.prune(
            conn, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat())
        if stale or pruned:
            conn.commit()
        for req in wake_service.pending(conn):
            try:
                self._deliver_wake_request(conn, req)
            except Exception:  # noqa: BLE001 —— 单条失败不阻断其它请求
                logger.exception("wake request delivery failed id=%s", req.get("id"))
                try:
                    conn.rollback()
                    wake_service.requeue(conn, int(req["id"]), "delivery error")
                    conn.commit()
                except sqlite3.Error:
                    pass

    def _deliver_wake_request(self, conn, req: dict) -> None:
        req_id = int(req["id"])
        cur = conn.execute(
            "UPDATE wake_requests SET status='processing', claimed_at=? "
            "WHERE id=? AND status='pending'", (now_iso(), req_id))
        conn.commit()
        if cur.rowcount != 1:
            return  # 另一个调度器实例已领取
        if int(req.get("attempts") or 0) >= config.WAKE_REQUEST_MAX_ATTEMPTS:
            wake_service.mark(conn, req_id, "failed", "max delivery attempts")
            conn.commit()
            return
        marker = f"wake-request #{req_id}"
        if req.get("workflow_id") and req.get("step_id"):
            self._deliver_step_wake(conn, req, marker)
        else:
            self._deliver_task_wake(conn, req, marker)

    def _retry_or_persist_note(self, conn, req: dict, run: dict,
                               marker: str) -> None:
        """目标仍 running：持久化 note，保留 pending 重试到可投递状态。

        重试有上限；超过后 note 已持久化，标 done，等下一次 resume/nudge 消费。
        """
        req_id = int(req["id"])
        dispatch_service.append_wake_note(
            conn, run["id"], req["note"], once_marker=marker)
        attempts = int(req.get("attempts") or 0) + 1
        if attempts >= config.WAKE_REQUEST_MAX_ATTEMPTS:
            wake_service.mark(conn, req_id, "done", "run running; note persisted")
        else:
            wake_service.requeue(conn, req_id, "run running; retrying")
        conn.commit()

    def _deliver_step_wake(self, conn, req: dict, marker: str) -> None:
        """唤醒父 step：suspended run → note+resume；无 run → 重置 pending 后 advance。"""
        req_id = int(req["id"])
        wf = workflow_service.get_workflow(conn, req["workflow_id"])
        if wf is None or wf["status"] != "running":
            wake_service.mark(conn, req_id, "skipped", "workflow not running")
            conn.commit()
            return
        task_row = conn.execute(
            "SELECT t.status, t.archived_at FROM workflows w "
            "JOIN tasks t ON t.id=w.task_id WHERE w.id=?",
            (req["workflow_id"],)).fetchone()
        if (task_row is None or task_row["status"] in ("done", "closed")
                or task_row["archived_at"]):
            wake_service.mark(conn, req_id, "skipped", "task not active")
            conn.commit()
            return
        step = next((s for s in wf["steps"]
                     if s["step_id"] == req["step_id"]), None)
        if step is None or step["status"] not in ("pending", "running"):
            wake_service.mark(
                conn, req_id, "skipped",
                f"step {req['step_id']} is {step['status'] if step else 'missing'}")
            conn.commit()
            return
        # 该 slice 有 pending 决策：不唤醒、不重启；human 答复后由 mention 端点驱动。
        if slice_decisions.pending_for_slice(
                conn, req["workflow_id"], req["step_id"]):
            wake_service.mark(conn, req_id, "skipped", "pending decision")
            conn.commit()
            return
        if step["status"] == "pending":
            # 新 run 由 advance 创建，续跑头会带上 child task 等待状态。
            wake_service.mark(conn, req_id, "done", "step pending; advance")
            conn.commit()
            self._advance_workflows(conn)
            return
        # workflow_steps.run_id 是权威绑定；历史/重置数据可能缺少 runs 上的
        # workflow_id/step_id，不能只按 run 字段反查。
        run = None
        if step.get("run_id"):
            run = conn.execute(
                "SELECT * FROM runs WHERE id=?", (step["run_id"],)).fetchone()
        if run is None:
            run = conn.execute(
                "SELECT * FROM runs WHERE workflow_id=? AND step_id=? "
                "ORDER BY started_at DESC LIMIT 1",
                (req["workflow_id"], req["step_id"])).fetchone()
        if run is not None and run["status"] in ("submitted", "reviewing"):
            wake_service.mark(conn, req_id, "skipped", "run is in HITL review")
            conn.commit()
            return
        if run is None or run["status"] not in (
                "created", "projecting", "running", "suspended"):
            # 步骤 running 但 run 丢失/终态：与 nudge 的恢复路径一致，释放 lease
            # 后重置 pending，重新启动。
            lease_row = conn.execute(
                "SELECT lease_id FROM workflow_steps WHERE workflow_id=? AND step_id=?",
                (req["workflow_id"], req["step_id"])).fetchone()
            leases.release(
                conn, lease_row["lease_id"] if lease_row else None, commit=False)
            conn.execute(
                "UPDATE workflow_steps SET status='pending', run_id=NULL, "
                "started_at=NULL, next_retry_at=NULL, lease_id=NULL, "
                "fence_token=0, updated_at=? "
                "WHERE workflow_id=? AND step_id=? AND status='running'",
                (now_iso(), req["workflow_id"], req["step_id"]))
            wake_service.mark(conn, req_id, "done", "step reset to pending")
            conn.commit()
            self._advance_workflows(conn)
            return
        if run["status"] == "running":
            self._retry_or_persist_note(conn, req, run, marker)
            return
        # 旧 workflow 的 role+slice_key 等待（#10 迁移前保留最小兼容）。
        # 新 slice 级决策优先，且等待只作用于当前 slice / 本次 execution。
        if tasks_service.waiting_for_human(
                conn, wf["task_id"], req["role_slug"], req.get("slice_key"),
                step_id=req.get("step_id"),
                since=run["started_at"] if run is not None else None):
            wake_service.mark(conn, req_id, "skipped", "waiting for human")
            conn.commit()
            return
        dispatch_service.append_wake_note(
            conn, run["id"], req["note"], once_marker=marker)
        conn.commit()
        if not self._pump(run["id"], "wake" if run["status"] == "created" else "resume"):
            wake_service.requeue(conn, req_id, "pump failed")
            conn.commit()
            return
        wake_service.mark(conn, req_id, "done", f"delivered to run {run['id']}")
        conn.commit()

    def _deliver_task_wake(self, conn, req: dict, marker: str) -> None:
        """唤醒 child task 的责任角色（如委派被打回后返工）。"""
        req_id = int(req["id"])
        task = tasks_service.get(conn, req["task_id"])
        if task is None or task["status"] in ("done", "closed"):
            wake_service.mark(conn, req_id, "skipped", "task not active")
            conn.commit()
            return
        # 先按任务状态门禁：in_review 的返工唤醒不能把 HITL run 拉回执行。
        if task["status"] not in ("todo", "in_progress"):
            wake_service.mark(
                conn, req_id, "skipped", f"task is {task['status']}")
            conn.commit()
            return
        role = req["role_slug"]
        assignees = task.get("assignees") or []
        if role not in assignees and task.get("assignee") != role:
            wake_service.mark(conn, req_id, "skipped", f"role {role} not assigned")
            conn.commit()
            return
        from .services import roles as roles_service
        role_row = roles_service.get(conn, role)
        if role_row is None or not role_row.get("enabled", True):
            wake_service.mark(conn, req_id, "skipped", f"role {role} disabled")
            conn.commit()
            return
        run = runs_service.find_active_run(conn, req["task_id"], role)
        if run is not None:
            if run["status"] in ("submitted", "reviewing"):
                wake_service.mark(conn, req_id, "skipped", "run is in HITL review")
                conn.commit()
                return
            if run["status"] == "running":
                self._retry_or_persist_note(conn, req, run, marker)
                return
            if tasks_service.waiting_for_human(
                    conn, req["task_id"], role,
                    run.get("cycle_key") or run.get("slice_key"),
                    step_id=run.get("step_id"), since=run.get("started_at")):
                wake_service.mark(conn, req_id, "skipped", "waiting for human")
                conn.commit()
                return
            knowledge_completion.link_run(
                conn, wake_request_id=req_id, run_id=run["id"], status="running")
            dispatch_service.append_wake_note(
                conn, run["id"], req["note"], once_marker=marker)
            conn.commit()
            if not self._pump(
                    run["id"], "wake" if run["status"] == "created" else "resume"):
                wake_service.requeue(conn, req_id, "pump failed")
                conn.commit()
                return
            wake_service.mark(conn, req_id, "done", f"delivered to run {run['id']}")
            conn.commit()
            return
        created = runs_service.create_run(conn, role, req["task_id"])
        knowledge_completion.link_run(
            conn, wake_request_id=req_id, run_id=created["id"], status="running")
        dispatch_service.append_wake_note(
            conn, created["id"], req["note"], once_marker=marker)
        conn.commit()
        if not self._pump(created["id"], "wake"):
            wake_service.requeue(conn, req_id, "pump failed after create")
            conn.commit()
            return
        wake_service.mark(conn, req_id, "done", f"created run {created['id']}")
        conn.commit()

    def _retry_dispatch_notifications(self, conn) -> None:
        """补投派遣完成通知：target task done 但 result_notified_at 仍为空。"""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
        rows = conn.execute(
            "SELECT d.* FROM task_dispatches d JOIN tasks t ON t.id=d.target_task_id "
            "WHERE d.result_notified_at IS NULL AND t.status='done' "
            "AND COALESCE(d.updated_at, d.created_at) < ? "
            "ORDER BY COALESCE(d.updated_at, d.created_at) LIMIT 20",
            (cutoff,)).fetchall()
        for row in rows:
            try:
                dispatch_service.retry_completed_notification(conn, dict(row))
                conn.commit()
            except Exception:  # noqa: BLE001 —— 单条通知失败下次重试
                logger.exception("dispatch notification retry failed id=%s", row["id"])
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

    def _finalize_ready_tasks(self, conn) -> None:
        """兜底：workflow 已 done 但 task 仍在 in_progress 时重试进入最终评审。"""
        rows = conn.execute(
            "SELECT DISTINCT w.task_id FROM workflows w "
            "JOIN tasks t ON t.id=w.task_id "
            "WHERE w.status='done' AND t.status IN ('in_progress','todo') "
            "AND t.review_rejected_at IS NULL"
        ).fetchall()
        for row in rows:
            try:
                workflow_service.finalize_task_review_if_ready(
                    conn, row["task_id"])
            except Exception:  # noqa: BLE001 —— 单个 task 异常不阻断
                logger.exception(
                    "finalize ready task failed task=%s", row["task_id"])
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

    @staticmethod
    def _waiting_for_human(conn, task_id: str, role: str,
                           slice_key: str | None = None, *,
                           step_id: str | None = None,
                           since: str | None = None) -> bool:
        """角色最后一条 @ 是 @human 且之后没有人类回复 → 合法 HITL 等待，不自动重试。"""
        return tasks_service.waiting_for_human(
            conn, task_id, role, slice_key, step_id=step_id, since=since)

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
                        (_elapsed_seconds(c.get("created_at")) for c in wait["children"]),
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
        rows = conn.execute(
            f"""SELECT s.workflow_id, s.step_id, s.role_slug, s.run_id, s.last_nudge_at,
                      s.nudge_count, r.status AS run_status,
                      {prefer_cycle_sql('slice_key', qualifier='r')} AS run_slice_key,
                      r.suspend_kind AS run_suspend_kind,
                      r.recovery_exhausted AS run_recovery_exhausted,
                      w.task_id AS task_id,
                      (SELECT MAX(a.created_at) FROM activities a WHERE a.run_id=s.run_id) AS last_act,
                      s.started_at
                 FROM workflow_steps s
                 JOIN workflows w ON w.id = s.workflow_id
                 JOIN tasks t ON t.id = w.task_id
                 LEFT JOIN runs r ON r.id = s.run_id
                WHERE s.status='running' AND t.status NOT IN ('done','closed')
                  AND t.archived_at IS NULL"""
        ).fetchall()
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
                step_row = conn.execute(
                    "SELECT lease_id FROM workflow_steps WHERE workflow_id=? AND step_id=?",
                    (r["workflow_id"], r["step_id"])).fetchone()
                cur = conn.execute(
                    "UPDATE workflow_steps SET status='pending', run_id=NULL, "
                    "started_at=NULL, next_retry_at=NULL, lease_id=NULL, "
                    "fence_token=0, updated_at=? "
                    "WHERE workflow_id=? AND step_id=? AND status='running'",
                    (now.isoformat(), r["workflow_id"], r["step_id"]))
                if cur.rowcount == 1:
                    leases.release(
                        conn, step_row["lease_id"] if step_row else None,
                        commit=False)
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
                "slice_key": r["run_slice_key"],
                "started_at": r["started_at"],
                "suspend_kind": r["run_suspend_kind"],
            }):
                continue
            # 等待另一个角色且对方仍在运行：同样不打断。
            if r["task_id"] and self._waiting_for_busy_role(
                    conn, r["task_id"], r["role_slug"], r["run_slice_key"]):
                continue
            last = r["last_act"] or r["started_at"]
            if not last:
                continue
            elapsed = seconds_since(last, now=now)
            if elapsed is None:
                continue
            if elapsed < config.STEP_NUDGE_SECONDS:
                continue
            if r["last_nudge_at"]:
                since = seconds_since(r["last_nudge_at"], now=now)
                if since is None:
                    since = config.STEP_NUDGE_SECONDS
                if since < config.STEP_NUDGE_SECONDS:
                    continue
            if int(r["nudge_count"] or 0) >= config.STEP_MAX_NUDGES:
                workflow_service.fail_step(
                    conn, r["workflow_id"], r["step_id"],
                    f"步骤停滞：{r['nudge_count']} 次唤醒后仍未提交", "environment",
                    failure_class="step_stalled")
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
                f"{int(config.STEP_NUDGE_SECONDS)} 秒未推进；{detail}",
                once_marker=marker)
            conn.commit()
            if not self._pump(r["run_id"], "resume"):
                continue
            conn.execute(
                "UPDATE workflow_steps SET last_nudge_at=?, nudge_count=nudge_count+1, updated_at=? "
                "WHERE workflow_id=? AND step_id=?",
                (now.isoformat(), now.isoformat(), r["workflow_id"], r["step_id"]))
            ledger.emit_audit(
                conn, role_slug=r["role_slug"],
                task_id=r["task_id"],
                action="step_nudge",
                payload=__import__("json").dumps({"workflow_id": r["workflow_id"],
                                           "step_id": r["step_id"]}, ensure_ascii=False),
                now=now.isoformat())
            conn.commit()

    _RUN_NON_RETRYABLE = {
        "human_rejected", "cancelled", "canceled", "out_of_scope",
        "permission_denied", "spec_error", "contract_violation",
        "governance_denied", "abandoned_by_user",
    }

    @staticmethod
    def _run_recovery_backoff(attempt: int) -> float:
        base = max(1.0, float(config.AUTO_RECOVER_BACKOFF_SECONDS))
        cap = max(base, float(config.AUTO_RECOVER_MAX_BACKOFF_SECONDS))
        return min(cap, base * (2 ** max(0, int(attempt) - 1)))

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

    def _exhaust_restart_recovery(self, conn, run: dict) -> None:
        """连续重启自动恢复超限：转 environment 并写系统通知，不标 failed。"""
        max_attempts = max(1, int(config.RUN_AUTO_RECOVER_MAX_ATTEMPTS))
        conn.execute(
            "UPDATE runs SET suspend_kind=?, recovery_exhausted=1 "
            "WHERE id=? AND status='suspended'",
            (runs_service.SUSPEND_ENVIRONMENT, run["id"]))
        ledger.emit(
            conn, "run.recovery_exhausted",
            task_id=run.get("task_id"), workflow_id=run.get("workflow_id"),
            step_id=run.get("step_id"),
            slice_key=run.get("cycle_key") or run.get("slice_key"),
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
            if not self._pump(run_id, "resume"):
                # 失败尝试也计入恢复预算与退避：持久 pump 失败不能每 5 秒无限重试。
                # 用 ended_at 记录本次失败时间，下一 tick 的指数退避以它为起点；
                # 达到上限转 environment 并写通知（不标 failed）。
                conn.execute(
                    "UPDATE runs SET recovery_count=?, ended_at=? WHERE id=?",
                    (attempts, now_dt.isoformat(), run_id))
                conn.commit()
                if attempts >= max_attempts:
                    self._exhaust_restart_recovery(
                        conn, {**run, "recovery_count": attempts})
                continue
            conn.execute(
                "UPDATE runs SET recovery_count=recovery_count+1 WHERE id=?",
                (run_id,))
            ledger.emit(
                conn, "run.restart_recovery",
                task_id=run.get("task_id"), workflow_id=run.get("workflow_id"),
                step_id=run.get("step_id"),
                slice_key=run.get("cycle_key") or run.get("slice_key"),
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

    def _recover_failed_runs(self, conn) -> None:
        """普通任务/回复/派遣 run 失败后的自恢复：有限次 + 指数退避 + 新上下文。"""
        if not config.RUN_AUTO_RECOVER_ENABLED:
            return
        now_dt = datetime.now(timezone.utc)
        cutoff = (now_dt - timedelta(
            seconds=config.RUN_AUTO_RECOVER_MAX_AGE_SECONDS)).isoformat()
        rows = conn.execute(
            "SELECT r.* FROM runs r JOIN tasks t ON t.id=r.task_id "
            "WHERE r.status='failed' AND r.task_id IS NOT NULL "
            "AND (r.step_id IS NULL OR r.step_id='') "
            "AND COALESCE(r.recovered_by,'')='' "
            "AND COALESCE(r.recovery_exhausted,0)=0 "
            # 派遣/委派子任务的 run 在负责人 claim 之前就已创建；失败时任务仍是 todo，
            # 若只恢复 in_progress 会永久卡住该子任务。
            "AND (t.status='in_progress' OR (t.status='todo' "
            "AND COALESCE(t.type,'') IN ('dispatch','dispatched','delegation'))) "
            "AND t.archived_at IS NULL "
            "AND COALESCE(r.ended_at,r.started_at) >= ? "
            "ORDER BY COALESCE(r.ended_at,r.started_at) LIMIT 20",
            (cutoff,)).fetchall()
        for raw in rows:
            run = dict(raw)
            role = run["role_slug"]
            task_id = run["task_id"]
            slice_key = run.get("cycle_key") or run.get("slice_key")
            attempts = int(run.get("recovery_count") or 0) + 1
            fc = str(run.get("failure_class") or "")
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
            if fc in self._RUN_NON_RETRYABLE:
                conn.execute(
                    "UPDATE runs SET recovery_exhausted=1 WHERE id=?", (run["id"],))
                ledger.emit(
                    conn, "run.recovery_exhausted", task_id=task_id,
                    slice_key=slice_key, run_id=run["id"],
                    actor_type="system", actor="scheduler",
                    payload={"reason": "non_retryable", "failure_class": fc},
                    mirror_activity=True, activity_kind="comment",
                    activity_role="system")
                conn.commit()
                continue
            # 同一 context 已有活跃/HITL run：不并发恢复。
            q = ("SELECT 1 FROM runs WHERE role_slug=? AND task_id=? AND id<>? "
                 "AND status IN ('created','projecting','running','submitted','reviewing')")
            params: list = [role, task_id, run["id"]]
            if slice_key:
                q += f" AND {prefer_cycle_sql('slice_key')}=?"
                params.append(slice_key)
            else:
                q += f" AND {prefer_cycle_sql('slice_key')} IS NULL"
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
                conn.execute(
                    "UPDATE runs SET recovery_exhausted=1 WHERE id=?", (run["id"],))
                ledger.emit(
                    conn, "run.recovery_exhausted", task_id=task_id,
                    slice_key=slice_key, run_id=run["id"],
                    actor_type="system", actor="scheduler",
                    payload={"reason": "max_attempts", "attempts": attempts - 1,
                             "failure_class": fc},
                    mirror_activity=True, activity_kind="comment",
                    activity_role="system")
                conn.commit()
                continue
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
            new = runs_service.create_run(
                conn, role, task_id, prompt=run.get("prompt"),
                slice_key=slice_key, stage=run.get("stage"),
                origin=run.get("origin") or "recovery")
            conn.execute(
                "UPDATE runs SET recovery_count=?, recovery_of_run_id=?, "
                "wake_note=? WHERE id=?",
                (attempts, run["id"], note, new["id"]))
            conn.execute(
                "UPDATE runs SET recovered_by=?, next_retry_at=NULL WHERE id=?",
                (new["id"], run["id"]))
            ledger.emit(
                conn, "run.auto_recovery", task_id=task_id, slice_key=slice_key,
                run_id=new["id"], actor_type="system", actor="scheduler",
                payload={"recovered_run_id": run["id"], "attempt": attempts,
                         "failure_class": fc},
                mirror_activity=True, activity_kind="run", activity_role=role)
            conn.commit()

    def _pump_created(self, conn) -> None:
        for r in conn.execute("SELECT id FROM runs WHERE status='created'").fetchall():
            self._pump(r["id"], "wake")

    def _monitor(self, conn) -> None:
        # 干净停机早退：活跃 run 由 suspend_active 统一挂起，不判失败。
        if self._stop.is_set() or shutdown_service.is_shutting_down():
            return
        pm = factory.get_platform()[0]
        rows = conn.execute(
            "SELECT id, task_id, " + prefer_cycle_sql("slice_key") + " AS slice_key, "
            "step_id, stage, native_session_id, started_at, timeout_seconds "
            "FROM runs WHERE status='running' AND native_session_id IS NOT NULL"
        ).fetchall()
        for r in rows:
            if not r["native_session_id"]:
                continue
            timeout = r["timeout_seconds"] or config.RUN_TIMEOUT_SECONDS
            # 常驻会话（rs:<role>）：进程空闲等待是正常态，只有「忙」超时才回收。
            sid = r["native_session_id"]
            if sid.startswith("rs:"):
                role = sid[3:]
                mgr = self._get_daemon()
                st = mgr.status(role) if mgr else {"alive": False}
                if st.get("switching"):
                    # 计划内上下文切换中：旧进程已退出、新进程尚未拉起，不是故障。
                    continue
                if not st.get("alive"):
                    # 常驻进程刚拉起时，daemon 可能尚未登记 pid/proc；此时 status
                    # 会短暂返回 dead，但进程其实已经开始工作。宽限期内不判死，
                    # 否则会把正在规划的 run 误标 agent_exit_process。
                    if _elapsed_seconds(r["started_at"]) < config.RUN_DEAD_GRACE_SECONDS:
                        continue
                    env_error = st.get("runtime_env_error")
                    payload = {
                        "exit_code": 1,
                        "failure_class": ("runtime_env_error" if env_error
                                          else "agent_exit_process"),
                        "observed_started_at": r["started_at"],
                    }
                    if env_error:
                        payload["failure_message"] = str(env_error)
                    self._pump(r["id"], "process_exit", payload)
                    continue
                # 只有 daemon 真正绑定的 current_run 才拥有这个进程的 busy 计时。
                # 仅比较 task_id 不够：同一 task 可能有两个 run，global run 也没有 task_id。
                if st.get("current_run_id") != r["id"]:
                    continue
                if st.get("busy_since") and _elapsed_seconds(st["busy_since"]) > timeout:
                    # 超时失败也按“新上下文重试”：终止常驻进程并清当前任务槽，
                    # 避免下一次唤醒继续 --resume 卡死的上下文；其它任务上下文保留。
                    # 换新上下文，但注入 CIC（记忆/工作流决策/知识快照），
                    # 避免自动恢复后的新会话对历史一无所知。
                    mgr.reset_session(  # type: ignore[union-attr]
                        role, cic=True, task_id=r["task_id"],
                        slice_key=r["slice_key"],
                        slice_id=str(r["step_id"] or "").strip() or None,
                        stage=r["stage"])
                    self._pump(r["id"], "process_exit", {
                        "exit_code": 1, "failure_class": "platform_timeout",
                        "observed_started_at": r["started_at"],
                    })
                continue
            # 超时回收（P0-2）：run 级 timeout_seconds（spawn 时冻结自运行时 YAML）优先，
            # RUN_TIMEOUT_SECONDS 仅作未冻结时的兜底。续跑已重置 started_at（P0-1）。
            if _elapsed_seconds(r["started_at"]) > timeout:
                try:
                    pm.terminate(r["native_session_id"])
                except Exception:  # noqa: BLE001
                    pass
                self._pump(r["id"], "process_exit", {
                    "exit_code": 1, "failure_class": "platform_timeout",
                    "observed_started_at": r["started_at"],
                })
                continue
            try:
                probe = pm.probe(r["native_session_id"])
            except Exception:  # noqa: BLE001
                continue
            if not probe.alive:
                self._pump(r["id"], "process_exit", {
                    "exit_code": probe.exit_code,
                    "observed_started_at": r["started_at"],
                })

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
            elif run_status != "running":
                reason = f"run_{run_status}"
            elif managed:
                run_id = row["run_id"]
                if run_id not in active_cache:
                    try:
                        active_cache[run_id] = set(
                            mgr.active_subagent_ids(run_id))
                    except Exception:  # noqa: BLE001 —— 观测失败不误伤
                        active_cache[run_id] = None
                active = active_cache[run_id]
                reason = (None if active is None or row["tool_use_id"] in active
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

    def _repair_terminal_task_runs(self, conn) -> None:
        """任务已 done/closed 但仍有活跃 run → 收尾，避免 suspended 永久残留。"""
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
            "SELECT r.id, r.role_slug, r.task_id, "
            + prefer_cycle_sql("slice_key", qualifier="r") + " AS slice_key, "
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
                        task_id=row["task_id"], slice_key=row["slice_key"],
                        slice_id=str(row["step_id"] or "").strip() or None,
                        stage=row["stage"])
                except Exception:  # noqa: BLE001
                    pass
            from .services import runs as runs_service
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

    def _renew_step_leases(self, conn) -> None:
        """步骤仍在执行（run running/suspended）时续租，避免长步骤 lease_expired。

        lease 是 fencing 凭证，不是执行超时；只要 run 还活着就应续租。
        真正的卡死由 monitor（进程/运行超时）与 step watchdog（nudge 上限）处理。
        """
        rows = conn.execute(
            """SELECT s.lease_id
                 FROM workflow_steps s
                 JOIN runs r ON r.id=s.run_id
                 JOIN leases l ON l.id=s.lease_id AND l.status='active'
                WHERE s.status='running' AND r.status IN ('running','suspended')"""
        ).fetchall()
        renewed = False
        for row in rows:
            try:
                leases.renew(conn, row["lease_id"], commit=False)
                renewed = True
            except ConflictError:
                continue
        if renewed:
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
                 LEFT JOIN workflow_steps s
                   ON s.workflow_id=r.workflow_id AND s.step_id=r.step_id
                WHERE r.status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)})
                  AND r.workflow_id IS NOT NULL AND r.step_id IS NOT NULL
                  AND (s.step_id IS NULL OR s.status != 'running' OR s.run_id != r.id)"""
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
        for row in rows:
            if _elapsed_seconds(row["started_at"]) < config.RUN_PHASE_STALL_SECONDS:
                continue
            if row["native_session_id"]:
                from .services import runs as runs_service
                runs_service.set_status(
                    conn, row["id"], "running", from_statuses=("projecting",))
                continue
            self._pump(row["id"], "wake")  # 失败下一轮 tick 继续尝试

    def _reconcile(self, conn) -> None:
        """对账 phase：稳态只读（v1.70 P2-1 / #164）。

        先做只读的状态漂移检测；稳态（无漂移）时不写任何行，也不重新 pump 图。
        真实漂移默认只记录日志，由 human 通过 ``/system/reconcile/repair`` 的
        ``state_drift`` 动作显式修复。``SCHEDULER_RECONCILE_AUTO_REPAIR`` 可临时
        恢复旧版 tick 内自动修复（保留一个 release）。
        """
        from .services import reconcile as reconcile_service

        drift = reconcile_service.detect_state_drift(conn)
        if not drift:
            return
        if not config.SCHEDULER_RECONCILE_AUTO_REPAIR:
            logger.warning(
                "reconcile detected %d state drift row(s); repair requires "
                "explicit human action (POST /system/reconcile/repair "
                "action=state_drift): %s",
                len(drift),
                ", ".join(f"{r['run_id']}:{r['kind']}" for r in drift[:10]))
            return
        # 旧路径（默认关闭）：tick 内自动修复，保留一个 release 便于回退。
        for r in drift:
            kind = r["kind"]
            if kind == reconcile_service.STATE_DRIFT_TASK_IN_REVIEW_RUN_OPEN:
                self._pump(r["run_id"], "submit")
            elif kind == reconcile_service.STATE_DRIFT_TASK_DONE_RUN_REVIEWING:
                try:
                    self.orchestrator.resume_review(
                        self.db_path, r["run_id"], True)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "scheduler resume_review failed run=%s", r["run_id"])
            elif kind == reconcile_service.STATE_DRIFT_TASK_REOPENED_RUN_REVIEWING:
                try:
                    self.orchestrator.resume_review(
                        self.db_path, r["run_id"], False)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "scheduler resume_review failed run=%s", r["run_id"])
