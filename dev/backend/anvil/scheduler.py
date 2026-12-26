"""后台调度器（threading.Thread）：替代手动 `POST /control/tick` 的常驻循环。

每 `SCHEDULER_INTERVAL` 秒：
  0. 重启恢复 —— 每 tick 恢复 `suspended/system_restart` 的步骤与非步骤 run
     （早于 advance；被角色忙/退避/瞬态失败跳过的 run 下个 tick 继续）。
  1. `governance.tick` —— 回收过期租约 + 为 todo 任务建 run（status=created，不 spawn）。
  2. 派发 —— pump 每个 `created` run 的 `wake` 事件（走图 project→spawn 拉起子进程）。
  3. monitor —— probe 每个 `running` run 的 session，已退出则 pump `process_exit`。
  4. reconcile —— 对账任务态与 run 态，愈合「端点改任务→图 pump」之间的崩溃窗口。

phase 实现按域拆在 ``anvil.scheduler_phases``；本模块只保留 tick 循环、phase
顺序/事务/计时与低频 cadence。仅 `server.py`（`scheduler_enabled=True`）启动；
默认 `create_app` 不启线程（测试安全）。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path

from . import config, diagnostics, perf_metrics, request_context, slo_metrics
from . import scheduler_dirty
from . import shutdown as shutdown_service
from .api.events import publish
from .db import open_conn
from .scheduler_watchdog import SchedulerWatchdog
from .scheduler_phases import RecoveryHelpersMixin
from .scheduler_phases.advance import AdvancePhases
from .scheduler_phases.autoheal import AutohealPhases
from .scheduler_phases.dispatch import DispatchPhases
from .scheduler_phases.evolution import EvolutionPhases
from .scheduler_phases.finalize import FinalizePhases
from .scheduler_phases.governance import GovernancePhases
from .scheduler_phases.maintenance import MaintenancePhases
from .scheduler_phases.monitor import MonitorPhases
from .scheduler_phases.reap import ReapPhases
from .scheduler_phases.reconcile import ReconcilePhases
from .scheduler_phases.recovery import RecoveryPhases
from .scheduler_phases.restart_recovery import RestartRecoveryPhases
from .scheduler_phases.wake import WakePhases
from .services import daemon as daemon_service
from .util import now_utc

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
    "reconcile.cleanup_run_homes",
    "reconcile.cleanup_sandbox",
    "reconcile.self_heal",
    "reconcile.human_todo_sync",
    "reconcile.hitl_sla",
    "reconcile.reconcile",
})

# 低频但自带节奏的 phase：phase key -> config 属性名（秒）。
# 与 SLOW_PHASES 的 15s 节奏分开，例如经验整合 pool job 默认每小时一次；
# 不在集合内的 phase 仍每 tick 运行。
PHASE_INTERVALS = {
    "maintenance.consolidate_lessons":
        "LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS",
    "maintenance.history_retention":
        "HISTORY_RETENTION_INTERVAL_SECONDS",
}


class Scheduler(
    RecoveryHelpersMixin,
    RestartRecoveryPhases,
    GovernancePhases,
    AdvancePhases,
    WakePhases,
    MaintenancePhases,
    EvolutionPhases,
    FinalizePhases,
    DispatchPhases,
    RecoveryPhases,
    AutohealPhases,
    MonitorPhases,
    ReapPhases,
    ReconcilePhases,
):
    def __init__(self, db_path: str, orchestrator, interval: float | None = None,
                 daemon=_UNINJECTED, graph_db_path: str | None = None,
                 background_jobs=None) -> None:
        self.db_path = db_path
        self.orchestrator = orchestrator
        self.graph_db_path = graph_db_path
        # daemon 可注入（create_app 传入当前 manager）；未注入时保持旧的全局查找。
        self._daemon = None if daemon is None else daemon
        self._daemon_injected = daemon is not _UNINJECTED
        self.interval = interval if interval is not None else config.SCHEDULER_INTERVAL
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._watchdog = SchedulerWatchdog(self._stop, lambda: publish("tick", {}))
        self._last_advance_wall = None
        self._heartbeat_persisted_at = None
        self._heartbeat_changes = 0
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
        # #451: persistent dirty generations seen by the last run of each phase,
        # plus per-tick observability (total ms / run-skipped / slow / dirty).
        self._dirty_generation_seen: dict[str, int] = {}
        self.last_phase_skipped: list[str] = []
        self.last_tick_metrics: dict[str, object] = {}
        self._monotonic = time.monotonic
        # v1.70 P1-4 / #156：tick 仅在状态变化时发布；`_state_dirty` 由成功的 pump
        # 置位（pump 走 orchestrator 的独立连接，不体现在本连接 total_changes）。
        self._state_dirty = False
        self.last_tick_changed = False
        self._last_tick_publish = self._monotonic()
        # v1.70 rollback：关闭 RESTART_RECOVERY_RECURRING 时回到 v1.69 的一次性
        # 启动恢复；第一次成功 resume 后置位，本进程不再重试被跳过的 run。
        self._startup_recovery_done = False
        # #455: expose this scheduler's latest tick in /system/metrics.
        perf_metrics.note_scheduler_state(
            enabled=True, interval_seconds=self.interval)
        # #487: optional background-job manager wired by the app factory; the
        # scheduler only triggers periodic durable-queue reconcile.
        self.background_jobs = background_jobs

    def _get_daemon(self):
        """当前 daemon：显式注入优先，否则回退到进程级 manager（旧行为）。"""
        if self._daemon_injected:
            return self._daemon
        return daemon_service.get_manager()

    def mark_phase_dirty(self, key: str) -> None:
        """标记某个低频 phase 需要立即运行一次（绕过 cadence）。"""
        self._dirty_phases.add(key)

    def _phase_interval(self, key: str) -> float:
        """phase 的运行间隔（秒）；热 phase 返回 0（每 tick 运行）。"""
        attr = PHASE_INTERVALS.get(key)
        if attr is not None:
            return float(getattr(config, attr, 0.0) or 0.0)
        if key in SLOW_PHASES:
            return self.slow_phase_interval
        return 0.0

    @staticmethod
    def _is_slow_phase(key: str) -> bool:
        return key in SLOW_PHASES or key in PHASE_INTERVALS

    def _tracked_phase_keys(self) -> list[str]:
        """Low-frequency phase keys whose persistent dirty markers are read."""
        return sorted(
            key for key in (*SLOW_PHASES, *PHASE_INTERVALS)
            if self._phase_interval(key) > 0 or key in SLOW_PHASES)

    def _dirty_generation_changed(
            self, key: str, dirty_generations: dict[str, int] | None) -> bool:
        if not dirty_generations or key not in dirty_generations:
            return False
        return dirty_generations[key] != self._dirty_generation_seen.get(
            key, 0)

    def _phase_due(self, key: str, now: float,
                   dirty_generations: dict[str, int] | None = None) -> bool:
        """热 phase 每 tick 运行；低频 phase 按 cadence 或 dirty 标记运行。"""
        if not self._is_slow_phase(key):
            return True
        if key in self._dirty_phases:
            return True
        if self._dirty_generation_changed(key, dirty_generations):
            return True
        interval = self._phase_interval(key)
        last = self._phase_last_run.get(key)
        return last is None or (now - last) >= interval

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        perf_metrics.note_scheduler_state(
            enabled=True, running=True, interval_seconds=self.interval)
        self._watchdog.mark("startup")
        self._thread = threading.Thread(target=self._run, daemon=True, name="anvil-scheduler")
        self._thread.start()
        if not self._watchdog.is_alive():
            self._watchdog.start()
        self._start_backup_thread()

    def begin_shutdown(self) -> None:
        """干净停机：先打进程级标记，再让调度循环停止派发/巡检。"""
        shutdown_service.begin_shutdown()
        perf_metrics.note_scheduler_state(running=False)
        self._stop.set()

    def stop(self) -> None:
        self.begin_shutdown()
        if self._watchdog.is_alive():
            self._watchdog.join(timeout=2)
        if self._thread:
            self._thread.join(timeout=5)
        if self._backup_thread:
            self._backup_thread.join(timeout=5)
        perf_metrics.note_scheduler_state(running=False)

    def _run(self) -> None:
        while not self._stop.is_set() and not shutdown_service.is_shutting_down():
            self._watchdog.mark("tick.open")
            tick_started = time.perf_counter()
            try:
                self.tick_once()
            except Exception:  # noqa: BLE001 —— 单轮异常不终止循环
                diagnostics.record("ERROR", "scheduler", "tick_failed")
                logger.exception("scheduler tick failed")
                try:
                    slo_metrics.note_scheduler_tick(
                        duration_ms=(time.perf_counter() - tick_started) * 1000.0,
                        failed=True)
                except Exception:  # noqa: BLE001 —— telemetry must not break loop
                    pass
            self._watchdog.mark("tick.wait", sleep_seconds=self.interval)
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
            logger.exception(
                "scheduler pump failed run=%s event=%s request_id=%s",
                run_id, event, request_context.get_request_id() or "-")
            return False

    def _phase_domains(self, conn) -> tuple:
        """按域组织阶段；域的先后与域内阶段的顺序即调度顺序（不可随意调整）。"""
        return (
            # 重启恢复是每 tick 的常规阶段，必须早于 advance：否则 advance 的
            # 看门狗会先按 STEP_NUDGE_SECONDS 唤醒 system_restart 的挂起 run，
            # 绕过恢复上限计数。角色忙/退避/pump 失败而跳过的 run 下个 tick 继续。
            ("restart_recovery", (
                ("resume_restarted_runs",
                 lambda: self._resume_restarted_runs(conn)),
                ("recover_orphan_clarify_runs",
                 lambda: self._recover_orphan_clarify_runs(conn)),
            )),
            ("governance", (
                ("governance", lambda: self._governance_tick(conn)),
            )),
            ("advance", (
                ("advance_workflows", lambda: self._advance_workflows(conn)),
            )),
            ("wake", (
                ("flush_wake_requests", lambda: self._flush_wake_requests(conn)),
            )),
            ("maintenance", (
                ("reap_revision_drafts",
                 lambda: self._reap_revision_drafts(conn)),
                ("reconcile_knowledge_completion",
                 lambda: self._reconcile_knowledge_completion(conn)),
                ("backfill_knowledge_harvest",
                 lambda: self._backfill_knowledge_harvest(conn)),
                ("consolidate_lessons",
                 lambda: self._consolidate_lessons(conn)),
                ("history_retention",
                 lambda: self._history_retention(conn)),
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
                 lambda: self._resolve_dispatch_returns(conn)),
                ("retry_dispatch_notifications",
                 lambda: self._retry_dispatch_notifications(conn)),
                ("resolve_context_returns",
                 lambda: self._resolve_context_returns(conn)),
            )),
            ("recovery", (
                ("recover_failed_runs", lambda: self._recover_failed_runs(conn)),
                ("pump_created", lambda: self._pump_created(conn)),
                ("autoheal", lambda: self._autoheal(conn)),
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
                 lambda: self._release_requested_claims(conn)),
                ("reap_orphaned_step_runs",
                 lambda: self._reap_orphaned_step_runs(conn)),
                ("reap_stalled_phases", lambda: self._reap_stalled_phases(conn)),
                ("reap_context_slots",
                 lambda: self._reap_context_slots(conn)),
            )),
            ("reconcile", (
                ("mention_delivery", lambda: self._mention_delivery(conn)),
                ("cleanup_workspaces", lambda: self._cleanup_workspaces(conn)),
                ("cleanup_run_homes", lambda: self._cleanup_run_homes(conn)),
                ("cleanup_sandbox", lambda: self._cleanup_sandbox(conn)),
                ("self_heal", lambda: self._self_heal(conn)),
                ("human_todo_sync", lambda: self._human_todo_sync(conn)),
                ("hitl_sla", lambda: self._hitl_sla(conn)),
                ("reconcile", lambda: self._reconcile(conn)),
            )),
        )

    @staticmethod
    def _rollback(conn: sqlite3.Connection) -> None:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass

    def _commit_phase(self, conn: sqlite3.Connection, domain: str,
                      name: str) -> bool:
        """收口单个 phase 的事务；提交失败等价于该 phase 失败（回滚，继续后续）。"""
        try:
            conn.commit()
            return True
        except Exception:  # noqa: BLE001 — commit failure = phase failure, rollback
            logger.exception(
                "scheduler phase %s.%s commit failed", domain, name)
            self._rollback(conn)
            return False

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
            diagnostics.record("WARNING", "scheduler", "phase_slow", phase=key, duration_ms=elapsed_ms)
            logger.warning(
                "scheduler phase %s took %.1fms (threshold %.1fms) "
                "request_id=%s",
                key, elapsed_ms, threshold,
                request_context.get_request_id() or "-")
        return elapsed_ms

    def tick_once(self) -> None:
        # 停机后不再推进任何阶段：避免 monitor/恢复在关闭窗口把正常退出判失败。
        if self._stop.is_set() or shutdown_service.is_shutting_down():
            return
        tick_started = time.perf_counter()
        self.last_phase_timings_ms = {}
        self.last_phase_skipped = []
        self.last_tick_metrics = {}
        self._state_dirty = False
        background = threading.current_thread() is self._thread
        cadence_now = self._monotonic()
        self._heartbeat_changes = 0
        # 每日备份已移出调度线程（见 _backup_loop），tick 不再同步执行备份 I/O。
        # 调度 tick 可能跨多个慢 phase 长时间持连接；使用独立连接，避免占用
        # 请求路径的共享连接池槽位（#446）。
        conn = open_conn(self.db_path, pooled=False)
        changes_before = conn.total_changes
        changed = False
        phases_run = 0
        phase_failures = 0
        slow_run: list[str] = []
        dirty_run: list[str] = []
        try:
            dirty_generations = scheduler_dirty.generations(
                conn, self._tracked_phase_keys())
            for domain, phases in self._phase_domains(conn):
                for name, phase in phases:
                    key = f"{domain}.{name}"
                    if not self._phase_due(key, cadence_now,
                                           dirty_generations):
                        self.last_phase_skipped.append(key)
                        continue
                    dirty_hit = (
                        key in self._dirty_phases
                        or self._dirty_generation_changed(
                            key, dirty_generations))
                    if background:
                        self._watchdog.mark(key)
                    phase_started = time.perf_counter()
                    # 每个 phase 是一个独立事务边界：成功提交、失败回滚。
                    # 避免一个 tick 用长隐式写事务跨所有 phase 锁住 API/daemon 写入。
                    phase_error: str | None = None
                    phase_failed = False
                    try:
                        phase()
                    except Exception as exc:  # noqa: BLE001 —— 一个阶段失败不阻断后续阶段
                        phase_failed = True
                        phase_error = f"{type(exc).__name__}: {exc}"
                        logger.exception(
                            "scheduler phase %s.%s failed", domain, name)
                        self._rollback(conn)
                    else:
                        if not self._commit_phase(conn, domain, name):
                            phase_failed = True
                            phase_error = "sqlite3.Error: commit failed"
                    finally:
                        elapsed_ms = self._record_phase_timing(
                            domain, name, phase_started)
                        try:
                            slo_metrics.note_scheduler_phase(
                                domain, name, duration_ms=elapsed_ms,
                                failed=phase_failed, error=phase_error)
                        except Exception:  # noqa: BLE001 —— telemetry must not break tick
                            pass
                        if phase_failed:
                            diagnostics.record("ERROR", "scheduler", "phase_failed",
                                               phase=f"{domain}.{name}", duration_ms=elapsed_ms,
                                               reason=(phase_error or "unknown").partition(":")[0])
                            phase_failures += 1
                            # #470: rollback happened above; keep the phase
                            # dirty and never advance run/seen markers so the
                            # next tick retries it (even inside cadence).
                            self._dirty_phases.add(key)
                        else:
                            self._phase_last_run[key] = cadence_now
                            self._dirty_phases.discard(key)
                            if key in dirty_generations:
                                self._dirty_generation_seen[key] = (
                                    dirty_generations[key])
                    phases_run += 1
                    if self._is_slow_phase(key):
                        slow_run.append(key)
                    if dirty_hit or phase_failed:
                        dirty_run.append(key)
        finally:
            if background:
                self._watchdog.mark("tick.finalize")
            # 状态变化来源：本连接提交的行变更，或 orchestrator pump 推进的运行态。
            # The scheduler-internal stall heartbeat is bookkeeping, not a
            # domain state change; do not wake SSE subscribers for it.
            effective_changes = (
                conn.total_changes - changes_before
                - int(getattr(self, "_heartbeat_changes", 0) or 0))
            changed = self._state_dirty or effective_changes != 0
            conn.close()
        self.last_tick_ms = (time.perf_counter() - tick_started) * 1000.0
        self.last_tick_changed = changed
        self.last_tick_metrics = {
            "total_ms": self.last_tick_ms,
            "phases_run": phases_run,
            "phases_skipped": len(self.last_phase_skipped),
            "slow_phases": slow_run,
            "skipped_phases": list(self.last_phase_skipped),
            "dirty_phases": dirty_run,
            "changed": changed,
            "phase_failures": phase_failures,
        }
        perf_metrics.note_scheduler_tick(
            metrics=self.last_tick_metrics,
            phase_timings_ms=self.last_phase_timings_ms,
            last_tick_ms=self.last_tick_ms,
        )
        try:
            slo_metrics.note_scheduler_tick(
                duration_ms=self.last_tick_ms,
                phases_run=phases_run,
                phases_skipped=len(self.last_phase_skipped),
                phase_failures=phase_failures,
            )
        except Exception:  # noqa: BLE001 —— telemetry must not break tick
            pass
        tick_threshold = float(
            getattr(config, "SCHEDULER_TICK_WARN_MS", 0.0) or 0.0)
        slow = tick_threshold > 0 and self.last_tick_ms >= tick_threshold
        diagnostics.record("WARNING" if slow else "DEBUG", "scheduler", "tick",
                           duration_ms=self.last_tick_ms,
                           state="changed" if changed else "idle")
        if slow:
            logger.warning(
                "scheduler tick took %.1fms (phases=%d skipped=%d "
                "threshold %.1fms)",
                self.last_tick_ms, phases_run, len(self.last_phase_skipped),
                tick_threshold)
        # 仅在状态变化时推送；空闲时低频兜底，兼容仍按 tick 刷新的客户端。
        fallback = float(getattr(config, "SSE_TICK_FALLBACK_SECONDS", 30.0) or 0.0)
        now = self._monotonic()
        if changed or (now - self._last_tick_publish) >= fallback:
            self._last_tick_publish = now
            publish("tick", {})  # 通知前端刷新运行/任务状态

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
