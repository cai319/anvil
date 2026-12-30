"""常驻角色运行时（DaemonManager）：由 runtime/queue/context/subagent 组合。"""
from __future__ import annotations

import os
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..db import open_conn
from ..util import now_iso
from .daemon_common import (  # noqa: F401
    CONTEXT_SEP, CONTEXT_STAGE_SEP, GLOBAL_TASK_KEY, _ALL_SLOTS, _CONTEXT_OVERFLOW_MARKERS, _DeliveryError, _MODEL_VARIANT_SUFFIX, _PAYLOAD_OVERFLOW_MARKERS, _Queued, _Role, _SESSION_ENV_KEYS, _SpawnSpec, _USAGE_CAMEL, _aggregate_model_usage, _attachment_chars, _clean_env, _is_context_overflow, _is_payload_overflow, clear_session, clear_slice_sessions, context_key, context_parts, context_parts_full, extract_turn_usage, extract_usage, frame_user_message, logger, slice_key_of, stage_of, task_id_of, task_key,
)
from .context_engine import ContextEngineMixin
from .delivery_queue import DeliveryQueueMixin
from .runtime_process import RuntimeProcessMixin
from .subagent_tracker import SubagentTrackerMixin


def is_busy_or_queued(status: dict | None) -> bool:
    """daemon status 表示角色进程活着且正忙，或仍有排队消息等待投递。

    scheduler / api 原先各自内联同一判断：``alive and (status == "busy" or
    queue_len > 0)``。集中到一处，避免语义漂移。进程已死时即使 status 仍是
    ``busy`` 也不算忙（由调用方决定如何回收）。
    """
    st = status or {}
    return bool(st.get("alive")) and (
        st.get("status") == "busy" or int(st.get("queue_len") or 0) > 0)


class DaemonManager(DeliveryQueueMixin, ContextEngineMixin,
                    RuntimeProcessMixin, SubagentTrackerMixin):
    """角色进程与投递会话管理器。"""

    def __init__(self, db_path: str, enabled: bool = True,
                 idle_release_minutes: float | None = None,
                 max_roles: int | None = None,
                 max_consecutive_turns: int | None = None,
                 rss_budget_mib: int | None = None,
                 rss_sample_interval_seconds: float | None = None) -> None:
        self.db_path = db_path
        self.enabled = enabled
        self.idle_release_minutes = (
            idle_release_minutes if idle_release_minutes is not None
            else config.ROLE_IDLE_RELEASE_MINUTES
        )
        # #454 计划内回收阈值：0 关闭对应触发条件。
        self.max_consecutive_turns = max(0, int(
            config.ROLE_MAX_CONSECUTIVE_TURNS
            if max_consecutive_turns is None else max_consecutive_turns))
        self.rss_budget_mib = max(0, int(
            config.ROLE_RSS_BUDGET_MIB
            if rss_budget_mib is None else rss_budget_mib))
        self.rss_sample_interval_seconds = max(0.0, float(
            config.ROLE_RSS_SAMPLE_INTERVAL_SECONDS
            if rss_sample_interval_seconds is None
            else rss_sample_interval_seconds))
        # P2-3 内存边界：角色表按 LRU 淘汰死亡且空闲的条目；活跃条目保留，
        # 因此上限是软约束（并发活跃角色数本身有系统级 MAX_ROLES 约束）。
        self.max_roles = max(1, int(
            config.DAEMON_ROLE_TABLE_MAX if max_roles is None else max_roles))
        # 进程树 RSS 采样快照缓存（同一轮状态查询/空闲扫描复用一次 ps 调用）。
        self._rss_lock = threading.Lock()
        self._rss_table = None
        self._rss_table_at = 0.0
        # 回调(role, exit_code, current_run_id)：由 create_app 注入，只泵实际执行的 run。
        self.on_exit = None
        # 回调(role, run_id, reason)：上下文溢出被主动/被动终止后，由 create_app
        # 负责清 run 的会话标记并用 CIC 新会话重投；daemon 不直接依赖编排器。
        self.on_context_overflow = None
        # 回调(role, run_id, task_id, workspace_path)：实际投递前投影当前任务。
        # 由 create_app 注入，避免 daemon 反向依赖 graph/nodes。
        self.on_project = None
        # 回调(run_id) -> prompt：写 stdin 前按最新 DB 重算提示词（wake_note/未读/
        # continuation 头）。失败时退回入队快照；快照已含的 wake_note 仍会消费，
        # 避免下一次唤醒重复投递。
        self.on_render = None
        # #444: 回调(conn, run_id) -> RunDeliveryPlan：真正投递前才解析
        # spawn 规格、物化 pinned snapshot 并渲染 prompt；排队期间不调用。
        self.on_resolve_delivery = None
        self._roles: dict[str, _Role] = {}
        self._guard = threading.Lock()
        self._stop = threading.Event()
        self._shutting_down = False
        self._idle_thread: threading.Thread | None = None
        if enabled:
            self._heal_db()
            # 进程重启后不可能有存活子代理；把上次运行残留的 running 标 interrupted。
            self._heal_subagents()
        # Restore persisted queued deliveries as lightweight refs (also resets
        # any old in-flight claims). Delivery itself happens on idle/turn-end.
        self._hydrate_persisted_queue()
        if enabled:
            self._ensure_idle_thread()

    def _ensure_idle_thread(self) -> None:
        """确保空闲扫描线程存活；线程异常退出后必须重建，不能重复 start()。

        threading.Thread 只能启动一次：旧实现保存单个 Thread 对象，线程死亡后
        其他角色 spawn 仍会对同一对象 start()，触发 "threads can only be
        started once"，导致所有后续 run 直接 delivery_error。这里在锁内重建。
        """
        if not self.enabled or self._shutting_down or self._stop.is_set():
            return
        with self._guard:
            current = self._idle_thread
            if current is not None and current.is_alive():
                return
            thread = threading.Thread(
                target=self._idle_loop, daemon=True, name="anvil-role-idle")
            self._idle_thread = thread
            thread.start()

    def run_wait_snapshot(self, role: str, run_id: str) -> tuple[bool, bool | None]:
        """Background activity and whether this attempt still holds the role.

        A released turn does not guarantee the role can take work right now.
        Reading a UI summary must never allocate a role or report to the watchdog.
        """
        r = self._roles.get(role)
        if r is None:
            return False, None
        proc, generation = r.proc, r.proc_generation
        active = self.waiting_for_background_agents(role, run_id, report=False)
        held = r.current_run_id == run_id and (r.busy or r.switching)
        if held and not active:
            try:
                if not proc or proc.poll() is not None:
                    return False, None
            except OSError:
                return False, None
        if (self._roles.get(role) is not r or r.proc is not proc
                or r.proc_generation != generation):
            return False, None
        return active, held

    def turn_output_at(self, role: str, run_id: str) -> str | None:
        return self._live_receipt(role, run_id, inherited=False)

    def background_completion_at(self, role: str, run_id: str) -> str | None:
        """Late child completion is a continuation signal, not submitted output."""
        return self._live_receipt(role, run_id, inherited=True)

    def _live_receipt(self, role: str, run_id: str, *, inherited: bool) -> str | None:
        r = self._roles.get(role)
        if r is None or r.current_run_id not in (None, run_id):
            return None
        proc, generation = r.proc, r.proc_generation
        stamp = (r.background_wait.completion_at(run_id, generation) if inherited
                 else r.turn_output.at(run_id, generation))
        if stamp and proc is not None:
            try:
                if (proc.poll() is None and self._roles.get(role) is r
                        and r.proc is proc and r.proc_generation == generation):
                    return stamp
            except OSError:
                pass
        return None

    def waiting_for_background_agents(self, role: str, run_id: str, *,
                                      report: bool = True) -> bool:
        return self.background_wait_state(role, run_id, report=report) == "waiting"

    def background_wait_state(self, role: str, run_id: str, *,
                              report: bool = True) -> str:
        """Expose the distinction between absent, expired and uncertain evidence."""
        r = self._roles.get(role)
        if not r or not run_id:
            return "unconfirmed"
        if r.current_run_id not in (None, run_id):
            return "owner_changed"
        proc, generation = r.proc, r.proc_generation
        state = r.background_wait.watchdog_state(run_id, generation)
        if state == "waiting":
            try:
                if not proc or proc.poll() is not None:
                    state = "process_exited"
                elif (self._roles.get(role) is not r or r.proc is not proc
                      or r.proc_generation != generation):
                    state = "process_replaced"
                elif r.current_run_id not in (None, run_id):
                    state = "owner_changed"
            except OSError:
                state = "probe_unknown"
        if report:
            r.background_wait.report(role, run_id, state)
        return state

    def _role(self, role: str) -> _Role:
        with self._guard:
            r = self._roles.get(role)
            if r is None:
                r = _Role(role=role)
                self._roles[role] = r
            # 访问时也尝试回收：早先因活跃而无法淘汰的条目在变为空闲后
            # 可以在下一次访问时被清理。
            self._evict_roles_locked(protect=role)
            return r

    @staticmethod
    def _role_evictable(r: _Role) -> bool:
        """只有进程已死且没有待办/绑定的角色才能从内存表移除。

        会话/槽状态已持久化在 role_sessions / role_task_sessions；下次访问会
        新建空 _Role 并从 DB 恢复槽，因此淘汰不改变对外行为。
        """
        proc = r.proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    return False
            except Exception:  # noqa: BLE001 —— 无法探测则保守保留
                return False
        reader = r.reader
        if reader is not None and reader.is_alive():
            return False
        return not (r.pending_write or r.writer_blocked() or r.busy or r.queue or r.switching or r.active_subagents
                    or r.current_run_id or r.current_task_id)

    def _evict_roles_locked(self, protect: str | None = None) -> None:
        """角色表超过 ``max_roles`` 时按最久未活跃淘汰空闲条目。"""
        if len(self._roles) <= self.max_roles:
            return
        candidates = sorted(
            (r for r in self._roles.values() if r.role != protect),
            key=lambda r: r.last_active or 0.0,
        )
        for r in candidates:
            if len(self._roles) <= self.max_roles:
                break
            if not r.lock.acquire(blocking=False):
                continue
            try:
                if r.role in self._roles and self._role_evictable(r):
                    del self._roles[r.role]
            finally:
                r.lock.release()

    def _db_upsert(self, conn, r: _Role, status: str, pid: int | None = -1,
                   error: str | None = None) -> None:
        if pid == -1:
            pid = r.proc.pid if r.proc else None
        # dead/idle 不得携带 current_*；即使调用方忘了先清内存，DB 也不能留下幽灵绑定。
        current_task = r.current_task_id if status not in ("dead", "idle") else None
        current_run = r.current_run_id if status not in ("dead", "idle") else None
        current_step = r.current_step_id if status not in ("dead", "idle") else None
        current_context = r.context_key if status not in ("dead", "idle") else None
        current_slice = slice_key_of(current_context) if current_context else None
        busy_since = (r.busy_since if status not in ("dead", "idle") else None)
        conn.execute(
            "INSERT INTO role_sessions (role_slug, session_id, token, model_id, pid, status, "
            "busy_since, last_active_at, last_context_tokens, last_error, "
            "current_task_id, current_run_id, current_step_id, current_context_key, "
            "current_slice_key, sandbox_instance_id, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(role_slug) DO UPDATE SET session_id=excluded.session_id, token=excluded.token, "
            "model_id=COALESCE(excluded.model_id, role_sessions.model_id), "
            "pid=excluded.pid, status=excluded.status, busy_since=excluded.busy_since, "
            "last_active_at=excluded.last_active_at, "
            "last_context_tokens=COALESCE(excluded.last_context_tokens, role_sessions.last_context_tokens), "
            "last_error=excluded.last_error, current_task_id=excluded.current_task_id, "
            "current_run_id=excluded.current_run_id, current_step_id=excluded.current_step_id, "
            "current_context_key=excluded.current_context_key, "
            "current_slice_key=excluded.current_slice_key, "
            "sandbox_instance_id=excluded.sandbox_instance_id, "
            "updated_at=excluded.updated_at",
            (r.role,
             "" if getattr(r, "session_provisional", False) else (r.session_id or ""),
             r.token, r.model_id, pid, status,
             datetime.fromtimestamp(busy_since, tz=timezone.utc).isoformat() if busy_since else None,
             datetime.fromtimestamp(r.last_active, tz=timezone.utc).isoformat() if r.last_active else None,
             r.context_tokens or None, error,
             current_task, current_run, current_step, current_context, current_slice,
             r.sandbox_instance_id, now_iso()),
        )
        conn.commit()
        # 当前任务上下文槽同步（session/水位/状态）；没有加载槽时跳过。
        if r.context_key:
            try:
                self._slot_upsert_conn(conn, r, status=status)
                conn.commit()
            except Exception:  # noqa: BLE001 —— 槽同步失败不应阻断进程状态写入
                pass

    def _heal_db(self) -> None:
        """启动自愈：终止上一实例遗留的孤儿角色进程，session_id 保留供 resume。"""
        conn = open_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT role_slug, pid FROM role_sessions WHERE pid IS NOT NULL").fetchall()
            for r in rows:
                pid = r["pid"]
                if not pid:
                    continue
                try:
                    # 只终止确实是 claude 的进程，避免 PID 复用误杀
                    out = subprocess.run(
                        ["ps", "-o", "command=", "-p", str(pid)],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=3).stdout
                    if "claude" in out:
                        os.kill(int(pid), 15)
                        self._log(r["role_slug"],
                                  f"[anvil] 启动自愈：终止上一实例遗留进程 pid={pid}")
                except Exception:  # noqa: BLE001
                    pass
            conn.execute(
                "UPDATE role_sessions SET status='dead', pid=NULL, busy_since=NULL, "
                "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
                "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
                "updated_at=? WHERE status IN ('starting','idle','busy')", (now_iso(),))
            conn.execute("UPDATE role_task_sessions SET status='dead', updated_at=? "
                         "WHERE status IN ('idle','busy')", (now_iso(),))
            try:
                from . import sandbox as sandbox_service
                sandbox_service.reconcile_startup(conn)
            except Exception:  # noqa: BLE001 —— 观测表问题不能阻断启动
                pass
            conn.commit()
        finally:
            conn.close()

    def _log(self, role: str, text: str) -> None:
        if not text:
            return
        try:
            p = Path(config.AGENTS_DIR) / role / "logs" / "role-session.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"[{now_iso()}] {text}\n")
        except OSError:
            pass


# ---- 进程级当前 manager（create_app 初始化/注入；测试可用 fake 替换） ----------

_manager: DaemonManager | None = None


def bind_manager(manager: DaemonManager | None) -> DaemonManager | None:
    """把 manager 绑定为当前应用的 daemon（create_app 注入路径使用）。

    API/服务层仍通过 `get_manager()` 读取，因此注入 fake 后无需测试再改模块全局；
    生产默认由 `init_manager` 绑定真实的 `DaemonManager`。
    """
    global _manager
    _manager = manager
    return _manager


def init_manager(db_path: str, enabled: bool) -> DaemonManager:
    global _manager
    _manager = DaemonManager(db_path, enabled=enabled)
    return _manager


def get_manager() -> DaemonManager | None:
    return _manager
