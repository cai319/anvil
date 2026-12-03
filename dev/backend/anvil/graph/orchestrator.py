"""Orchestrator：把外部事件 pump 进运行生命周期图，每 run 一把锁串行化并发。

事件驱动而非长驻图：`pump` 每次用同一 thread_id（= run_id）invoke，图从检查点续跑、
迁移状态后即返回；子进程在外部运行。`resume_review` 用 `Command(resume=...)` 恢复
`await_review_node` 里的 interrupt。

`_locks` 按 run 引用计数淘汰（P2-3）：只有被 `pump`/`resume_review` 持有的锁存活，
超过 ``max_locks`` 时从最久未使用的空闲锁开始回收，因此长时间运行不会随 run 数
无界增长。正在等待/执行的锁不会被淘汰。
"""
from __future__ import annotations

import threading
from typing import Any

from langgraph.types import Command

from .. import config


class _LockHandle:
    """``with orchestrator._lock(run_id):`` 的句柄，退出时释放并触发淘汰。"""

    __slots__ = ("_owner", "_run_id", "_lock", "_acquired")

    def __init__(self, owner: "Orchestrator", run_id: str,
                 lock: threading.Lock) -> None:
        self._owner = owner
        self._run_id = run_id
        self._lock = lock
        self._acquired = False

    def __enter__(self) -> "_LockHandle":
        self._lock.acquire()
        self._acquired = True
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._acquired:
            self._acquired = False
            self._lock.release()
        self._owner._release(self._run_id)
        return False


class Orchestrator:
    def __init__(self, graph, checkpointer, max_locks: int | None = None) -> None:
        self.graph = graph
        self.checkpointer = checkpointer
        self.max_locks = max(1, int(
            config.ORCHESTRATOR_MAX_RUN_LOCKS if max_locks is None else max_locks))
        # 插入顺序即 LRU 顺序；每次取用把条目移到末尾。
        self._locks: dict[str, threading.Lock] = {}
        self._refs: dict[str, int] = {}
        self._guard = threading.Lock()

    def _lock(self, run_id: str) -> _LockHandle:
        with self._guard:
            lock = self._locks.get(run_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[run_id] = lock
            else:
                # 重新插入以维护 LRU 顺序（dict 保持插入顺序）。
                self._locks.pop(run_id)
                self._locks[run_id] = lock
            self._refs[run_id] = self._refs.get(run_id, 0) + 1
        return _LockHandle(self, run_id, lock)

    def _release(self, run_id: str) -> None:
        with self._guard:
            remaining = self._refs.get(run_id, 1) - 1
            if remaining > 0:
                self._refs[run_id] = remaining
                return
            self._refs.pop(run_id, None)
            self._evict_locked()

    def _evict_locked(self) -> None:
        """超出上限时回收最久未使用的空闲锁；活跃锁保留（上限是软约束）。"""
        while len(self._locks) > self.max_locks:
            for stale_id in list(self._locks):
                if not self._refs.get(stale_id):
                    del self._locks[stale_id]
                    break
            else:  # 全部仍在执行，无法安全淘汰
                break

    def _config(self, db_path: str, run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id, "db_path": db_path}}

    def pump(self, db_path: str, run_id: str, event: str, payload: dict[str, Any] | None = None) -> None:
        # RTP-23F: keep the role's long-lived CLI token valid before waking it;
        # a 30-day fixed expiry used to strand reminder runs with 401s.
        try:
            from ..services.session_tokens import renew_role_session_for_run
            renew_role_session_for_run(db_path, run_id)
        except Exception:  # noqa: BLE001 —— 续期失败不能阻断运行
            pass
        with self._lock(run_id):
            self.graph.invoke({"event": event, "payload": payload or {}}, self._config(db_path, run_id))

    def resume_review(self, db_path: str, run_id: str, approve: bool) -> bool:
        """恢复人审 interrupt。无挂起 interrupt（如 submit pump 未发生）时安全返回 False。"""
        with self._lock(run_id):
            cfg = self._config(db_path, run_id)
            try:
                if not self.graph.get_state(cfg).next:
                    return False  # 无待恢复的 interrupt
                self.graph.invoke(Command(resume={"approve": approve}), cfg)
                return True
            except Exception:  # noqa: BLE001 —— 图异常不向上抛，靠 reconcile 自愈
                return False

    def get_state(self, db_path: str, run_id: str):
        return self.graph.get_state(self._config(db_path, run_id))
