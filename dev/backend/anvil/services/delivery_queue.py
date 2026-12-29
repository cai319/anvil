"""投递队列：合并、上下文切换、发送与失败重试。"""
from __future__ import annotations

import time
from pathlib import Path

from .. import config, diagnostics, perf_metrics, run_status
from ..db import open_conn
from ..util import jdumps, now_iso, parse_utc
from . import context_delivery, ledger, run_delivery
from .delivery_writer import DeliveryWriterMixin, StdinTimeout
from .wake_context import WakeMemo
from .daemon_common import (
    _DeliveryError, _Queued, _Role, _SpawnSpec, clear_session, context_key,
    context_parts, frame_user_message, logger, task_id_of,
)


def _queue_rank(item: "_Queued", now: float) -> int:
    """有效优先级：原始 priority 按等待时长老化（数值越小越先投递）。

    老化确保持续到来的高优先级消息（return/delegation）不会把普通步骤
    永久压在队尾；同有效优先级仍由稳定排序保持 FIFO。
    """
    priority = int(getattr(item, "priority", 100))
    interval = float(config.DELIVERY_QUEUE_AGING_SECONDS or 0)
    step = int(config.DELIVERY_QUEUE_AGING_STEP or 0)
    if interval <= 0 or step <= 0:
        return priority
    enqueued = float(getattr(item, "enqueued_at", now))
    age = max(0.0, now - enqueued)
    boost = int(age // interval) * step
    return max(0, priority - boost)


def order_queue(items, *, now: float | None = None) -> list:
    """按「优先级 + 等待时长老化」排序（稳定排序，等键保持 FIFO）。"""
    stamp = time.time() if now is None else now
    return sorted(items, key=lambda item: _queue_rank(item, stamp))


class DeliveryQueueMixin(DeliveryWriterMixin):
    # ---- persistent run delivery queue (#444) --------------------------

    @staticmethod
    def _queued_item_from_row(row: dict) -> _Queued:
        return _Queued(
            text="", run_id=row["run_id"], task_id=row.get("task_id"),
            spec=None, slice_key=row.get("slice_key"),
            slice_id=row.get("slice_id"), stage=row.get("stage"),
            priority=int(row.get("priority") or 100),
            enqueued_at=run_delivery.epoch_of(row.get("enqueued_at")),
            wake_note=None, persistent=True, lazy=True)

    @staticmethod
    def _merge_light_item(target: _Queued, source: _Queued) -> None:
        target.priority = min(int(target.priority), int(source.priority))
        target.enqueued_at = min(float(target.enqueued_at), float(source.enqueued_at))
        if source.task_id is not None:
            target.task_id = source.task_id
        if source.slice_key is not None:
            target.slice_key = source.slice_key
        if source.slice_id is not None:
            target.slice_id = source.slice_id
        if source.stage is not None:
            target.stage = source.stage

    @staticmethod
    def _queue_max_depth() -> int:
        try:
            return max(1, int(getattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 100)))
        except (TypeError, ValueError):
            return 100

    @staticmethod
    def _persisted_queue_count(conn, role: str) -> int:
        """Queued + in-flight rows in the authoritative persisted table."""
        row = conn.execute(
            "SELECT COUNT(*) FROM run_deliveries WHERE role_slug=? "
            "AND status IN ('queued','delivering')", (role,)).fetchone()
        return int(row[0] or 0) if row is not None else 0

    def _observe_queue_state(self, r: _Role, *,
                             persisted: int | None = None) -> None:
        perf_metrics.note_delivery_queue_state(
            r.role, in_memory=len(r.queue), persisted=persisted,
            max_depth=self._queue_max_depth(),
            saturated=bool(r.queue_overflow))

    def _observe_queue_after_change_locked(self, conn, r: _Role) -> None:
        """Refresh gauges/overflow marker from the authoritative persisted rows."""
        try:
            persisted = self._persisted_queue_count(conn, r.role)
        except Exception:  # noqa: BLE001 — observation must not break delivery
            return
        in_memory_persisted = sum(
            1 for q in r.queue if q.persistent and q.run_id)
        r.queue_overflow = persisted > in_memory_persisted
        if not r.queue_overflow:
            r.queue_backpressure_logged = False
        self._observe_queue_state(r, persisted=persisted)

    def _signal_backpressure(self, conn, r: _Role, *, run_id: str | None = None,
                             task_id: str | None = None,
                             persisted: int | None = None,
                             reason: str = "queue_full") -> None:
        r.queue_overflow = True
        max_depth = self._queue_max_depth()
        perf_metrics.note_delivery_queue_state(
            r.role, in_memory=len(r.queue), persisted=persisted,
            max_depth=max_depth, saturated=True)
        perf_metrics.note_delivery_backpressure(
            r.role, run_id=run_id, task_id=task_id, in_memory=len(r.queue),
            persisted=persisted, max_depth=max_depth, reason=reason)
        if r.queue_backpressure_logged:
            return
        r.queue_backpressure_logged = True
        self._log(
            r.role,
            f"[anvil] delivery queue backpressure role={r.role} "
            f"in_memory={len(r.queue)}/{max_depth} persisted={persisted} "
            f"run={run_id}")
        if conn is None:
            return
        try:
            ledger.emit_audit(
                conn, role_slug=r.role, task_id=task_id,
                action="queue.backpressure",
                payload=jdumps({
                    "role": r.role, "run_id": run_id,
                    "max_depth": max_depth, "in_memory": len(r.queue),
                    "persisted": persisted, "reason": reason,
                }),
                now=now_iso())
            conn.commit()
        except Exception:  # noqa: BLE001 —— 观测信号失败不阻断入队
            pass

    @classmethod
    def _trim_queue_locked(cls, r: _Role) -> list[_Queued]:
        """Keep at most ``max_depth`` in-memory items (worst-ranked evicted).

        Evicted persistent items stay queued in ``run_deliveries``; the DB row
        remains authoritative and is re-hydrated when a slot frees up.
        """
        max_depth = cls._queue_max_depth()
        evicted: list[_Queued] = []
        while len(r.queue) > max_depth:
            dropped = r.queue.pop()
            evicted.append(dropped)
            if not dropped.persistent:
                logger.warning(
                    "delivery queue backpressure dropped non-persistent "
                    "message role=%s run=%s", r.role, dropped.run_id)
        return evicted

    def _hydrate_persisted_queue(self) -> None:
        """Restore persisted queued runs into bounded lightweight in-memory refs.

        Runs once per manager construction: a previous process may have died
        while rows were ``queued`` or mid-delivery (``delivering`` is returned
        to ``queued`` so the message is never lost). Only the first
        ``DELIVERY_QUEUE_MAX_DEPTH`` rows per role are referenced in memory;
        overflow rows stay queued in the authoritative table for later
        reconciliation. Nothing is rendered or spawned here.
        """
        try:
            conn = open_conn(self.db_path)
        except Exception:  # noqa: BLE001 —— DB unavailable during early tests
            return
        try:
            run_delivery.reset_delivering(conn)
            rows = run_delivery.all_queued(conn)
            max_depth = self._queue_max_depth()
            persisted_counts: dict[str, int] = {}
            for row in rows:
                role = str(row["role_slug"])
                persisted_counts[role] = persisted_counts.get(role, 0) + 1
            for row in rows:
                role = str(row["role_slug"])
                r = self._role(role)
                with r.lock:
                    if any(q.run_id == row["run_id"] for q in r.queue):
                        continue
                    if len(r.queue) >= max_depth:
                        r.queue_overflow = True
                        perf_metrics.note_delivery_backpressure(
                            role, run_id=row["run_id"],
                            task_id=row.get("task_id"),
                            in_memory=len(r.queue),
                            persisted=persisted_counts.get(role),
                            max_depth=max_depth, reason="hydration_cap")
                        continue
                    r.queue.append(self._queued_item_from_row(row))
                    r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
            for role, persisted in persisted_counts.items():
                r = self._role(role)
                with r.lock:
                    self._observe_queue_state(r, persisted=persisted)
        except Exception:  # noqa: BLE001 —— schema/legacy test DB best effort
            logger.debug("persisted queue hydration skipped", exc_info=True)
        finally:
            conn.close()

    def _sync_persisted_items_locked(self, conn, r: _Role) -> None:
        """Rebuild the bounded role queue from authoritative persisted rows.

        Only the top ``max_depth`` queued rows are fetched/kept in memory;
        overflow rows remain queued in ``run_deliveries``. Stale persistent
        references are dropped and a backpressure marker is maintained.
        """
        max_depth = self._queue_max_depth()
        total_queued = int(conn.execute(
            "SELECT COUNT(*) FROM run_deliveries WHERE role_slug=? "
            "AND status='queued'", (r.role,)).fetchone()[0] or 0)
        rows = conn.execute(
            "SELECT * FROM run_deliveries WHERE role_slug=? AND status='queued' "
            "ORDER BY priority ASC, enqueued_at ASC, id ASC LIMIT ?",
            (r.role, max_depth)).fetchall()
        limited_rows = [dict(row) for row in rows]
        non_persistent = [
            q for q in r.queue if not (q.persistent and q.run_id)]
        existing_by_run = {
            q.run_id: q for q in r.queue if q.run_id is not None}
        rebuilt: list[_Queued] = []
        for row in limited_rows:
            run_id = row["run_id"]
            existing = existing_by_run.get(run_id)
            if existing is not None and not existing.persistent:
                # Keep the legacy concrete item (already in non_persistent);
                # the persisted row is mirrored by it with no duplicate.
                continue
            incoming = self._queued_item_from_row(row)
            if existing is not None and existing.persistent:
                self._merge_light_item(existing, incoming)
                rebuilt.append(existing)
            else:
                rebuilt.append(incoming)
        r.queue = non_persistent + rebuilt
        r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
        trimmed = self._trim_queue_locked(r)
        loaded_persisted = sum(
            1 for q in r.queue if q.persistent and q.run_id)
        r.queue_overflow = bool(
            trimmed or total_queued > loaded_persisted)
        if not r.queue_overflow:
            r.queue_backpressure_logged = False
        self._observe_queue_state(r, persisted=total_queued)

    @staticmethod
    def _role_has_running_run(conn, role: str, exclude_run_id: str | None = None) -> bool:
        """DB-side guard: another running run means the role is busy even if the
        in-memory process state was just reconstructed (e.g. tests/seams)."""
        row = conn.execute(
            "SELECT 1 FROM runs WHERE role_slug=? AND status='running' "
            "AND id<>? LIMIT 1",
            (role, exclude_run_id or "")).fetchone()
        return row is not None

    def enqueue_run_delivery(self, conn, run_id: str, *,
                             priority: int = 100) -> dict:
        """Persist and queue one run delivery; repeated calls coalesce."""
        row = run_delivery.enqueue(conn, run_id, priority=priority, commit=True)
        if row is None:
            return {"error": "run not found", "queued": False,
                    "queue_len": 0, "run_status": None}
        r = self._role(row["role_slug"])
        with r.lock:
            if self.delivery_in_progress(r.role, run_id):
                return {"session_id": r.session_id, "pid": r.proc.pid, "alive": True,
                        "queued": True, "queue_len": len(r.queue), "run_status": "running",
                        "error": None}
            item = self._queued_item_from_row(row)
            item.wake_note = self._run_wake_note(conn, run_id)
            existing = next(
                (q for q in r.queue if q.run_id == run_id), None)
            if existing is None:
                r.queue.append(item)
            else:
                self._merge_light_item(existing, item)
                existing.wake_note = item.wake_note
            r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
            trimmed = self._trim_queue_locked(r)
            in_memory = any(q.run_id == run_id for q in r.queue)
            overflow = bool(trimmed) or not in_memory
            if overflow:
                persisted_before = self._persisted_queue_count(conn, r.role)
                self._signal_backpressure(
                    conn, r, run_id=run_id, task_id=row.get("task_id"),
                    persisted=persisted_before, reason="queue_full")
            if not r.busy and not self._role_has_running_run(conn, r.role, run_id):
                self._flush_next_locked(conn, r)
            try:
                persisted = self._persisted_queue_count(conn, r.role)
            except Exception:  # noqa: BLE001
                persisted = None
            self._observe_queue_state(r, persisted=persisted)
            queued = (
                any(q.run_id == run_id for q in r.queue)
                or run_delivery.is_queued(conn, run_id))
            from . import runs as runs_service
            db_row = conn.execute(
                "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
            run_status = db_row["status"] if db_row else None
            delivery_error = None
            if (not queued and run_status is not None
                    and not runs_service.is_dispatchable_status(run_status)):
                delivery_error = f"run delivery failed (status={run_status})"
            return {
                "session_id": r.session_id,
                "pid": r.proc.pid if r.proc else None,
                "alive": bool(r.proc),
                "queued": queued,
                "queue_len": len(r.queue),
                "persisted_queue_len": persisted,
                "queue_backpressure": overflow,
                "task_id": row.get("task_id"),
                "run_status": run_status,
                "error": delivery_error,
            }

    def reconcile_persisted_deliveries(self, conn, *,
                                       now: str | None = None) -> None:
        """Scheduler reconciliation: hydrate due rows and deliver when idle.

        Already-queued runs are never re-pumped through project→spawn. If the
        role is busy the item stays queued; a later turn-end flush delivers it.
        """
        from datetime import datetime, timedelta, timezone
        from ..util import parse_utc
        stamp = now or now_iso()
        now_dt = parse_utc(stamp) or datetime.now(timezone.utc)
        from . import work_queue
        lease = work_queue.default_lease_seconds(work_queue.QUEUE_DELIVERY)
        stale_before = (now_dt - timedelta(seconds=lease)).isoformat()
        run_delivery.reset_delivering(conn, before=stale_before, now=stamp)
        roles = sorted({row["role_slug"] for row in run_delivery.all_queued(conn)})
        for role in roles:
            r = self._role(role)
            with r.lock:
                self._sync_persisted_items_locked(conn, r)
                if r.busy or r.switching or not r.queue:
                    continue
                if any(self._role_has_running_run(conn, r.role, q.run_id)
                       for q in r.queue):
                    continue
                self._flush_next_locked(conn, r)

    @staticmethod
    def _item_due(conn, item: _Queued, *, now: str | None = None) -> bool:
        """Queued persistent rows with a future next_delivery_at wait for it."""
        if not item.persistent or not item.run_id:
            return True
        row = run_delivery.active_for_run(conn, item.run_id)
        if row is None:
            return True
        next_at = parse_utc(row.get("next_delivery_at"))
        if next_at is None:
            return True
        stamp = parse_utc(now or now_iso())
        return stamp is None or next_at <= stamp

    def _schedule_retry_after_failure(
            self, conn, r: _Role, item: _Queued, *, reason: str,
            error: Exception | None = None) -> bool:
        """Release a persisted delivery failure for backoff retry (#444).

        Returns ``False`` when the caller must finalize the failure (not a
        persisted queue item, run became non-dispatchable, or attempts are
        exhausted). Retry schedule records next_delivery_at + reason on the
        queue row, an audit row and retry metrics.
        """
        if not (item.persistent and item.run_id):
            return False
        from . import failure_taxonomy
        if failure_taxonomy.context_packet_failure_class(error) is not None:
            # Deterministic context/input errors cannot be fixed by retrying
            # the same delivery; fail fast instead of burning retry backoff.
            return False
        row = run_delivery.active_for_run(conn, item.run_id)
        if row is None:
            return False
        attempts = int(row.get("attempts") or 0)
        max_attempts = max(1, int(getattr(
            config, "DELIVERY_RETRY_MAX_ATTEMPTS", 3) or 3))
        if attempts <= 0 or attempts >= max_attempts:
            return False
        from . import runs as runs_service
        run_row = conn.execute(
            "SELECT status FROM runs WHERE id=?", (item.run_id,)).fetchone()
        if (run_row is None
                or runs_service.is_terminal_status(run_row["status"])):
            return False
        if str(run_row["status"]) != "projecting":
            if not runs_service.set_status(
                    conn, item.run_id, "projecting",
                    from_statuses=("created", "projecting", "running",
                                   "suspended")):
                return False
        retry_at = run_delivery.next_retry_at(attempts)
        claim = getattr(item, "delivery_claim", None)
        released = run_delivery.release(
            conn, item.run_id, retry_at=retry_at, reason=reason,
            claim=claim, commit=False)
        if not released:
            # A fenced stale owner must not overwrite the new owner's row or
            # continue into terminal failure handling.
            return claim is not None
        payload = {
            "run_id": item.run_id,
            "role": r.role,
            "task_id": item.task_id,
            "attempt": attempts,
            "next_attempt": attempts + 1,
            "reason": reason,
            "next_delivery_at": retry_at,
            "error": (str(error)[:300] if error is not None else None),
        }
        ledger.emit_audit(
            conn, role_slug=r.role, task_id=item.task_id,
            action="queue.delivery_retry", payload=jdumps(payload),
            now=now_iso())
        conn.commit()
        perf_metrics.note_delivery_retry(
            r.role, attempt=attempts + 1, run_id=item.run_id,
            task_id=item.task_id, reason=reason)
        self._log(
            r.role,
            f"[anvil] delivery retry scheduled run={item.run_id} "
            f"attempt={attempts}/{max_attempts} reason={reason} "
            f"next={retry_at}")
        return True

    def _resolve_lazy_item(self, conn, r: _Role, item: _Queued) -> bool:
        """Resolve spec/prompt/snapshot at delivery time for a queued run."""
        if item.run_id and item.persistent:
            before = run_delivery.get(conn, item.run_id)
            already_counted = bool(
                before
                and before.get("status") == run_delivery.QUEUED
                and int(before.get("attempts") or 0) >= 1
                and before.get("dropped_reason"))
            claim = run_delivery.claim_delivery(
                conn, item.run_id, worker_id=f"daemon:{r.role}",
                commit=True)
            if claim is None:
                return False
            attempt = claim.attempt
            item.delivery_claim = claim
            item.claim_token = claim.claim_token
            item.fence = claim.fence
            item.claim_lease_expires_at = claim.lease_expires_at
            item.delivery_attempt = attempt
            perf_metrics.note_delivery_attempt(
                r.role, attempt=attempt, run_id=item.run_id,
                task_id=item.task_id, count_retry=not already_counted)
        resolver = getattr(self, "on_resolve_delivery", None)
        try:
            if resolver is not None:
                plan = resolver(conn, item.run_id)
            else:
                from ..graph import nodes as graph_nodes
                plan = graph_nodes.resolve_delivery_plan(conn, item.run_id)
        except Exception as exc:  # noqa: BLE001 —— plan/render failure fails run
            self._log(
                r.role,
                f"[anvil] delivery plan failed run={item.run_id}: {exc}")
            if self._schedule_retry_after_failure(
                    conn, r, item, reason="spawn_error", error=exc):
                return False
            if item.run_id:
                from . import runs as runs_service
                runs_service.set_status(
                    conn, item.run_id, "failed", ended_at=now_iso(),
                    failure_class="spawn_error",
                    from_statuses=("created", "projecting", "suspended"))
                if item.persistent:
                    run_delivery.mark_dropped(
                        conn, item.run_id, "spawn_error",
                        claim=getattr(item, "delivery_claim", None))
            return False
        if plan is None:
            return False
        policy = dict(getattr(plan, "sandbox_policy", {}) or {})
        item.spec = _SpawnSpec(
            executable=plan.executable,
            args_new=list(plan.args_new), args_resume=list(plan.args_resume),
            ctx=dict(plan.ctx), cwd=str(plan.cwd), env=dict(plan.env),
            model_pool=[str(m).strip() for m in (plan.model_pool or [])
                        if str(m).strip()],
            context_window_floor=getattr(plan, "context_window_floor", None),
            runtime_id=getattr(plan, "runtime_id", None),
            workspace_path=getattr(plan, "workspace_path", None),
            timeout_seconds=getattr(plan, "timeout_seconds", None),
            sandbox_policy=policy,
            sandbox_policy_digest=(str(policy.get("policy_digest"))
                                   if policy.get("policy_digest") else None),
        )
        item.text = str(getattr(plan, "prompt", "") or "")
        if getattr(plan, "task_id", None) is not None:
            item.task_id = plan.task_id
        if getattr(plan, "slice_key", None) is not None:
            item.slice_key = plan.slice_key
        if getattr(plan, "slice_id", None) is not None:
            item.slice_id = plan.slice_id
        if getattr(plan, "stage", None) is not None:
            item.stage = plan.stage
        item.rendered_wake_note = getattr(plan, "wake_note", None)
        item.wake_note = item.rendered_wake_note
        item.lazy = False
        item.resolved = True
        return True

    def ensure_and_deliver(self, conn, role: str, *, executable: str, args_new: list[str],
                           args_resume: list[str], ctx: dict, cwd: str, env: dict,
                           prompt: str, run_id: str | None = None,
                           task_id: str | None = None,
                           slice_key: str | None = None,
                           slice_id: str | None = None,
                           stage: str | None = None,
                           priority: int = 100,
                           model_pool: list[str] | None = None,
                           context_window_floor: int | None = None,
                           runtime_id: str | None = None,
                           workspace_path: str | None = None,
                           sandbox_policy: dict | None = None,
                           timeout_seconds: float | None = None) -> dict:
        """确保角色进程存活（必要时 --resume/新建）并投递一条消息。

        消息按 task_id 进入角色队列；如果角色正忙（或前面排着别的任务），
        返回 `queued=True`，由调用方决定 run 的展示状态。真正投递时才决定
        是否切换上下文槽。
        """
        spec = _SpawnSpec(
            executable=executable, args_new=list(args_new), args_resume=list(args_resume),
            ctx=dict(ctx or {}), cwd=str(cwd), env=dict(env or {}),
            model_pool=[str(m).strip() for m in (model_pool or []) if str(m).strip()],
            context_window_floor=(int(context_window_floor)
                                  if context_window_floor not in (None, "", 0) else None),
            runtime_id=runtime_id, workspace_path=workspace_path,
            timeout_seconds=(float(timeout_seconds)
                             if timeout_seconds not in (None, "") else None),
            sandbox_policy=dict(sandbox_policy or {}),
            sandbox_policy_digest=(str(sandbox_policy.get("policy_digest"))
                                   if isinstance(sandbox_policy, dict)
                                   and sandbox_policy.get("policy_digest") else None),
        )
        r = self._role(role)
        with r.lock:
            backpressured = self._deliver_locked(conn, r, _Queued(
                text=prompt, run_id=run_id, task_id=task_id, spec=spec,
                slice_key=slice_key, slice_id=slice_id, stage=stage,
                priority=priority,
                wake_note=self._run_wake_note(conn, run_id)))
            queued = any(item.run_id == run_id for item in r.queue) if run_id else bool(r.queue)
            queued = queued or self.delivery_in_progress(role, run_id)
            if (run_id and backpressured
                    and run_delivery.is_queued(conn, run_id)):
                # The legacy concrete item was evicted under backpressure; the
                # persisted row remains authoritative and will be delivered by
                # the persistent queue.
                queued = True
            run_status = None
            delivery_error = None
            if run_id:
                from . import runs as runs_service
                row = conn.execute(
                    "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
                run_status = row["status"] if row else None
                # 投递失败/被门禁丢弃时，spawn_node 不能继续把 run 标成 running。
                if (not queued and run_status is not None
                        and not runs_service.is_dispatchable_status(run_status)):
                    delivery_error = f"run delivery failed (status={run_status})"
            return {
                "session_id": r.session_id,
                "pid": r.proc.pid if r.proc else None,
                "alive": bool(r.proc),
                "queued": queued,
                "queue_len": len(r.queue),
                "task_id": task_id,
                "run_status": run_status,
                "error": delivery_error,
            }

    def cancel_task(self, role: str, task_id: str) -> bool:
        """任务删除：丢弃该任务的消息、删除其上下文槽。

        - 当前加载/正忙于此任务：杀进程、清内存上下文，然后处理剩余队列；
        - 加载/正忙其它任务：不动进程，只删该任务槽与队列项。
        返回是否终止了进程。
        """
        r = self._roles.get(role)
        conn = open_conn(self.db_path)
        try:
            kill = False
            if r is not None:
                with r.lock:
                    removed = [item for item in r.queue if item.task_id == task_id]
                    r.queue = [item for item in r.queue if item.task_id != task_id]
                    for item in removed:
                        if item.persistent and item.run_id:
                            run_delivery.mark_dropped(
                                conn, item.run_id, "task_cancelled",
                                claim=getattr(item, "delivery_claim", None),
                                commit=False)
                    run_delivery.drop_for_task(
                        conn, task_id, "task_cancelled", commit=False)
                    if task_id_of(r.context_key) == task_id:
                        r.suppress_exit = True
                        self._slot_persist(r, status="idle", conn=conn)
                        self._clear_current_locked(r)
                        self._kill_locked(r, graceful=True)
                        r.suppress_exit = False
                        self._slot_clear_memory(r)
                        r.cic_pending = False
                        kill = True
                        self._db_upsert(conn, r, status="idle")
                        if r.queue:
                            # 当前槽已删除；把队列里属于其它任务的消息继续处理。
                            self._flush_next_locked(conn, r)
            run_delivery.drop_for_task(conn, task_id, "task_cancelled")
            clear_session(conn, role, "task deleted", task_key_value=task_id,
                          all_slices=True)
            return kill
        finally:
            conn.close()

    def clear_run(self, role: str, run_id: str) -> bool:
        """run 进入终态后清掉角色上对应的 busy/current 状态。

        run 可能先被 scheduler/process_exit 标为 failed，而常驻进程仍在等待；
        此时必须主动终止该进程，否则 UI 会长期显示“进行中”，且 new run 无法投递。
        只清当前 run 精确匹配的状态，避免误伤已切到新 run 的进程。
        """
        r = self._roles.get(role)
        if r is None:
            # daemon 未加载该角色（服务重启/仅 API 模式）：至少清掉 DB 镜像里的
            # 幽灵 current_*，否则详情页会一直显示旧的 current_task/run。
            conn = open_conn(self.db_path)
            try:
                run_delivery.drop_for_run(
                    conn, run_id, "run_became_non_dispatchable", commit=False)
                cur = conn.execute(
                    "UPDATE role_sessions SET status='dead', pid=NULL, busy_since=NULL, "
                    "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
                    "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
                    "updated_at=? WHERE role_slug=? AND current_run_id=?",
                    (now_iso(), role, run_id))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()
        with r.lock:
            if r.current_run_id != run_id:
                conn = open_conn(self.db_path)
                try:
                    run_delivery.drop_for_run(
                        conn, run_id, "run_became_non_dispatchable")
                finally:
                    conn.close()
                return False
            logger.warning(
                "clearing terminal run from role state role=%s run=%s", role, run_id)
            self._log(r.role, f"[anvil] clearing terminal run {run_id} from role state")
            self._slot_persist(r)
            r.suppress_exit = True
            try:
                if r.proc is not None and r.proc.poll() is None:
                    self._kill_locked(r, graceful=True)
            finally:
                r.suppress_exit = False
            self._clear_current_locked(r)
            conn = open_conn(self.db_path)
            try:
                run_delivery.drop_for_run(
                    conn, run_id, "run_became_non_dispatchable", commit=False)
                self._db_upsert(conn, r, status="idle")
                # 失败 run 之后如果还有排队消息，继续处理下一条。
                if r.queue:
                    self._flush_next_locked(conn, r)
            finally:
                conn.close()
            return True

    def clear_current(self, role: str, run_id: str) -> bool:
        """清掉角色上指向 run 的当前绑定，但不要求 run 已终态。

        用于 reaper 把死进程的 running run 转 suspended 后，清除角色镜像里残留的
        current_task/current_run；不杀进程、不清队列。
        """
        r = self._roles.get(role)
        if r is None:
            conn = open_conn(self.db_path)
            try:
                cur = conn.execute(
                    "UPDATE role_sessions SET status='dead', busy_since=NULL, "
                    "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
                    "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
                    "updated_at=? WHERE role_slug=? AND current_run_id=?",
                    (now_iso(), role, run_id))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()
        with r.lock:
            if r.current_run_id != run_id:
                return False
            if r.pending_write:
                self._kill_locked(r, graceful=False)
            self._clear_current_locked(r)
            conn = open_conn(self.db_path)
            try:
                status = "idle" if (r.proc is not None and r.proc.poll() is None) else "dead"
                self._db_upsert(conn, r, status=status)
            finally:
                conn.close()
            return True

    def flush_queue(self, role: str) -> None:
        """重启后补投递角色队列（目标 run 已先 pump 时使用）。"""
        r = self._roles.get(role)
        if r is None:
            conn = open_conn(self.db_path)
            try:
                if not run_delivery.queued_for_role(conn, role):
                    return
                r = self._role(role)
                with r.lock:
                    self._sync_persisted_items_locked(conn, r)
                    if r.busy or not r.queue:
                        return
                    self._flush_next_locked(conn, r)
            finally:
                conn.close()
            return
        with r.lock:
            conn = open_conn(self.db_path)
            try:
                self._sync_persisted_items_locked(conn, r)
                if r.busy or not r.queue:
                    return
                self._flush_next_locked(conn, r)
            finally:
                conn.close()

    def _deliver_locked(self, conn, r: _Role, item: _Queued) -> bool:
        """Enqueue a concrete in-memory item; return True if it was evicted.

        The in-memory queue is bounded by ``DELIVERY_QUEUE_MAX_DEPTH``. A
        persistent run's DB row stays queued when its light reference cannot
        fit; the caller reports it as queued instead of delivering twice.
        """
        # 同一 run 只保留一条队列项：scheduler/mention/回切可能并发 pump 同一个
        # suspended run；重复投递会造成同一 turn 执行两次。新文本可能包含刚追加的
        # wake_note，用最新 text/spec 覆盖旧项。
        if item.run_id:
            for queued in r.queue:
                if queued.run_id == item.run_id:
                    if queued.persistent and queued.lazy and not queued.resolved:
                        # #454 keep persisted queue refs lightweight: a
                        # duplicate wake must not attach the full prompt/spec.
                        self._merge_light_item(queued, item)
                        if item.wake_note is not None:
                            queued.wake_note = item.wake_note
                    else:
                        queued.text = item.text
                        queued.spec = item.spec
                        queued.slice_key = item.slice_key
                        queued.slice_id = item.slice_id
                        queued.stage = item.stage
                        queued.task_id = item.task_id
                        queued.wake_note = item.wake_note
                        queued.priority = min(int(queued.priority), int(item.priority))
                    r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
                    if not r.busy:
                        self._flush_next_locked(conn, r)
                    return False
        r.queue.append(item)
        # 稳定排序：同 priority 内保持 FIFO；return/step 可以插到普通 mention 前。
        r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
        trimmed = self._trim_queue_locked(r)
        evicted_item = any(dropped is item for dropped in trimmed)
        if trimmed:
            persisted = self._persisted_queue_count(conn, r.role)
            self._signal_backpressure(
                conn, r, run_id=item.run_id, task_id=item.task_id,
                persisted=persisted, reason="queue_full")
            self._observe_queue_state(r, persisted=persisted)
        if not r.busy:
            self._flush_next_locked(conn, r)
        return evicted_item

    @staticmethod
    def _clear_current_locked(r: _Role) -> None:
        """清掉角色当前执行绑定；调用方必须持有 r.lock。"""
        r.busy = False
        r.busy_since = None
        r.current_run_id = None
        r.current_task_id = None
        r.current_step_id = None
        r.current_log_path = None
        r.active_subagents.clear()

    def _mark_idle_locked(self, conn, r: _Role) -> None:
        self._clear_current_locked(r)
        if r.context_key:
            self._slot_persist(r, status="idle", conn=conn)
        self._db_upsert(conn, r, status="idle")

    # Ordinary queue delivery must not resurrect HITL wait states; explicit
    # human reply/resume goes through the graph resume path (which clears
    # suspend_kind by moving to projecting) and is therefore not blocked here.
    _DROP_STALE_STEP_WAKE = "stale_step_wake"
    _DROP_NON_DISPATCHABLE = "run_became_non_dispatchable"

    def _delivery_status(self, conn, run_id: str | None) -> tuple[str | None, str | None]:
        """Recheck at dequeue, before projection and when committing delivery."""
        if not run_id:
            return None, None
        from . import runs as runs_service
        target = runs_service.session_target(conn, run_id)
        if not target or not runs_service.is_dispatchable_status(
                target["status"], target["suspend_kind"]):
            return None, self._DROP_NON_DISPATCHABLE
        if target["stale_step"]:
            return None, self._DROP_STALE_STEP_WAKE
        if target["decision_pending"]:
            return None, self._DROP_NON_DISPATCHABLE
        return target["status"], None

    def _run_dispatchable(self, conn, run_id: str | None) -> bool:
        """队列项对应的 run 是否仍可投递。无 run_id 的角色级消息始终可投递。"""
        return self._delivery_status(conn, run_id)[1] is None

    def _queue_drop(self, conn, r: _Role, item: _Queued, reason: str) -> None:
        if reason == self._DROP_STALE_STEP_WAKE:
            self._audit_session(
                conn, r.role, item.task_id, "delivery.stale_step_wake",
                {"run_id": item.run_id})
        self._log(
            r.role,
            f"[anvil] dropping queued message run={item.run_id} task={item.task_id}: {reason}",
        )
        self._audit_session(
            conn, r.role, item.task_id, "queue.dropped",
            {"run_id": item.run_id, "reason": reason},
        )

    def _resume_fallback_locked(self, conn, r: _Role, item: _Queued,
                                error: Exception) -> None:
        """A stored session vanished on disk: forget it and start fresh.

        Claude Code exits immediately when ``--resume <id>`` has no session on
        disk, so the prompt write hits a dead stdin. Retrying the same wake on
        a new session preserves the run instead of failing it as
        ``delivery_error``. The local CIC still carries task/workflow context.
        """
        old_session = str(r.session_id or "")
        if r.context_key:
            clear_session(
                conn, r.role,
                f"resume session unavailable: {str(error)[:200]}",
                task_key_value=r.context_key)
            conn.commit()
        self._audit_session(
            conn, r.role, item.task_id, "session.resume_fallback",
            {"run_id": item.run_id, "session_id": old_session,
             "error": str(error)[:300]})
        self._log(
            r.role,
            f"[anvil] resume failed ({error}); starting a new session "
            f"for run={item.run_id}")
        r.session_id = None
        r.session_provisional = False
        r.context_tokens = 0
        r.payload_chars = 0
        r.cic_pending = True
        r.handoff_pending = ""
        r.handoff_selected_ids = []
        r.handoff_seen_intervals = []

    def _delivery_failed(self, conn, r: _Role, item: _Queued, error: Exception) -> None:
        from . import runs as runs_service
        from . import clarification as clarification_service
        from . import failure_taxonomy
        deterministic_class = failure_taxonomy.context_packet_failure_class(error)
        self._log(
            r.role,
            f"[anvil] delivery failed run={item.run_id} task={item.task_id}: {error}",
        )
        claim = getattr(item, "delivery_claim", None)
        if claim is not None and not run_delivery.claim_still_active(
                conn, item.run_id, claim):
            self._log(
                r.role,
                f"[anvil] stale delivery claim fenced run={item.run_id}; "
                "leaving state to the new owner")
            self._clear_current_locked(r)
            if r.proc is not None and r.proc.poll() is None:
                r.suppress_exit = True
                try:
                    self._kill_locked(r, graceful=True)
                finally:
                    r.suppress_exit = False
            self._db_upsert(conn, r, status="dead", error=str(error)[:500])
            return
        self._clear_current_locked(r)
        brief_error = isinstance(
            error, clarification_service.BriefExpiredError)
        if (not brief_error and deterministic_class is None
                and self._schedule_retry_after_failure(
                    conn, r, item, reason=("stdin_timeout" if isinstance(error, StdinTimeout)
                                           else "delivery_error"), error=error)):
            # Retry owns the run/queue state; clear the broken process and
            # leave the persisted row queued for its next_delivery_at.
            if r.proc is not None and r.proc.poll() is None:
                r.suppress_exit = True
                try:
                    self._kill_locked(r, graceful=True)
                finally:
                    r.suppress_exit = False
            self._db_upsert(conn, r, status="dead", error=str(error)[:500])
            return
        marked = False
        if item.run_id:
            row = conn.execute(
                "SELECT origin, task_id, stage, brief_version "
                "FROM runs WHERE id=?", (item.run_id,)).fetchone()
            if brief_error:
                # v1.81 #282: a pinned planner run whose live brief moved on is
                # stopped here. This path also sets recovery exhaustion so the
                # failed-run recovery query skips it and the human is notified
                # exactly once (no brief is rendered).
                run = ({"id": item.run_id, "task_id": item.task_id,
                        "stage": "planning"}
                       if row is None else
                       {"id": item.run_id, "task_id": row["task_id"],
                        "stage": row["stage"],
                        "brief_version": row["brief_version"]})
                marked = clarification_service.fail_run_for_brief_change(
                    conn, run, error.reason)
            else:
                marked = runs_service.set_status(
                    conn, item.run_id, "failed", ended_at=now_iso(),
                    failure_class=deterministic_class or "delivery_error",
                    failure_message=(
                        str(error)[:2000] if deterministic_class or isinstance(error, StdinTimeout) else None),
                    from_statuses=run_status.ACTIVE_RUN_STATUSES,
                )
                if marked and row is not None:
                    if (str(row["origin"] or "") == "clarify"
                            and row["task_id"]):
                        # 同步投递失败不会走 process_exit；任务必须从「澄清中」
                        # 恢复到可重试状态，否则 UI 没有「开始澄清」入口。
                        clarification_service.recover_after_failed_run(
                            conn, row["task_id"], run_id=item.run_id,
                            reason=f"delivery failed: {str(error)[:200]}")
        diagnostics.record("ERROR", "runtime", "delivery_failed", role=r.role,
                           task_id=item.task_id, run_id=item.run_id, reason=deterministic_class)
        self._audit_session(
            conn, r.role, item.task_id, "queue.delivery_failed",
            {"run_id": item.run_id, "error": str(error)[:500],
             "failure_class": deterministic_class or "delivery_error"},
        )
        if r.proc is not None and r.proc.poll() is None:
            r.suppress_exit = True
            try:
                self._kill_locked(r, graceful=True)
            finally:
                r.suppress_exit = False
        if item.persistent and item.run_id:
            run_delivery.mark_dropped(
                conn, item.run_id, deterministic_class or "delivery_error",
                claim=getattr(item, "delivery_claim", None), commit=False)
        self._db_upsert(conn, r, status="dead", error=str(error)[:500])

    def _flush_next_locked(self, conn, r: _Role) -> None:
        """FIFO 处理队列；跳过已终态/不可投递 run，单条投递失败不阻塞后续消息。"""
        if r.pending_write or r.writer_blocked():
            return
        r.retiring_write = None
        r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
        while True:
            if r.queue_overflow and len(r.queue) < self._queue_max_depth():
                self._sync_persisted_items_locked(conn, r)
                r.queue.sort(key=lambda q: _queue_rank(q, time.time()))
            if not r.queue:
                break
            due_index = next(
                (i for i, queued in enumerate(r.queue)
                 if self._item_due(conn, queued)),
                None)
            if due_index is None:
                break
            item = r.queue[due_index]
            drop_reason = self._delivery_status(conn, item.run_id)[1]
            if drop_reason:
                self._queue_drop(conn, r, item, drop_reason)
                if item.persistent and item.run_id:
                    run_delivery.mark_dropped(
                        conn, item.run_id, drop_reason,
                        claim=getattr(item, "delivery_claim", None))
                # Publish dequeue only after recording why the wake was dropped.
                r.queue.pop(due_index)
                continue
            r.queue.pop(due_index)
            # 一次唤醒的上下文去重缓存：投影与上下文包共享，末尾统一提交命中。
            item.wake_memo = WakeMemo()
            if item.lazy and item.run_id:
                if not self._resolve_lazy_item(conn, r, item):
                    active = (run_delivery.active_for_run(conn, item.run_id)
                              if item.persistent else None)
                    if active is not None and active.get("status") == (
                            run_delivery.QUEUED):
                        # A delivery failure scheduled a backoff retry: the
                        # row stays queued and the next reconcile delivers it.
                        continue
                    stored = (run_delivery.get(conn, item.run_id)
                              if item.persistent else None)
                    if stored is not None and stored.get("status") == (
                            run_delivery.DROPPED) and stored.get(
                                "dropped_reason"):
                        drop_reason = str(stored["dropped_reason"])
                    else:
                        drop_reason = (
                            self._delivery_status(conn, item.run_id)[1]
                            or self._DROP_NON_DISPATCHABLE)
                        if item.persistent and item.run_id:
                            run_delivery.mark_dropped(
                                conn, item.run_id, drop_reason,
                                claim=getattr(item, "delivery_claim", None))
                    self._queue_drop(conn, r, item, drop_reason)
                    continue
            if item.spec is None:
                # Legacy/defensive path: an item without a resolved plan is
                # dropped rather than crashing the queue.
                drop_reason = self._DROP_NON_DISPATCHABLE
                self._queue_drop(conn, r, item, drop_reason)
                if item.persistent and item.run_id:
                    run_delivery.mark_dropped(
                        conn, item.run_id, drop_reason,
                        claim=getattr(item, "delivery_claim", None))
                continue
            target_key = context_key(item.task_id, item.slice_key,
                                     stage=item.stage, slice_id=item.slice_id)
            force_fresh = self._run_forces_fresh(conn, item.run_id)
            same_context = (
                r.proc is not None
                and r.proc.poll() is None
                and r.context_key == target_key
                and r.sandbox_policy_digest == item.spec.sandbox_policy_digest
                and not force_fresh
            )
            try:
                if r.cic_pending or force_fresh:
                    from . import context_preflight
                    pf = context_preflight.preflight_context(
                        conn, run_id=item.run_id, task_id=item.task_id,
                        slice_id=item.slice_id, stage=item.stage or None,
                        role_slug=r.role)
                    if context_preflight.should_intercept(pf):
                        raise context_preflight.missing_error(
                            conn, pf, role_slug=r.role)
                if same_context:
                    delivered = self._send_locked(conn, r, item)
                else:
                    delivered = self._switch_context_locked(conn, r, item)
            except Exception as exc:  # noqa: BLE001 —— 单条消息失败不能阻塞队列
                self._delivery_failed(conn, r, item, exc)
                claim_lost = (
                    getattr(item, "delivery_claim", None) is not None
                    and not run_delivery.claim_still_active(
                        conn, item.run_id, item.delivery_claim))
                if (not claim_lost and item.persistent and item.run_id
                        and not run_delivery.is_queued(conn, item.run_id)):
                    run_delivery.mark_dropped(
                        conn, item.run_id, "delivery_error")
                continue
            if delivered:
                if r.pending_write:
                    return  # the writer owns the receipt and queue claim
                if item.persistent and item.run_id:
                    marked = run_delivery.mark_delivered(
                        conn, item.run_id,
                        claim=getattr(item, "delivery_claim", None))
                    if not marked:
                        self._log(
                            r.role,
                            f"[anvil] delivery claim lost after send run={item.run_id}")
                self._observe_queue_after_change_locked(conn, r)
                return
            # run 在投递前变成不可投递（并发失败/取消/等待人工）：继续下一条。
            reason = item.drop_reason or self._DROP_NON_DISPATCHABLE
            self._queue_drop(conn, r, item, reason)
            if item.persistent and item.run_id:
                run_delivery.mark_dropped(
                    conn, item.run_id, reason,
                    claim=getattr(item, "delivery_claim", None))
        self._observe_queue_after_change_locked(conn, r)
        self._mark_idle_locked(conn, r)

    @staticmethod
    def _projection_files_present(item: _Queued) -> bool:
        """Whether the runtime's referenced MCP config still exists."""
        spec = getattr(item, "spec", None)
        if spec is None:
            return False
        templates = [
            str(a) for a in (*getattr(spec, "args_new", []),
                             *getattr(spec, "args_resume", []))
        ]
        if not any(".mcp.json" in a for a in templates):
            return True
        workspace = getattr(spec, "workspace_path", None) or getattr(spec, "cwd", None)
        if not workspace:
            return True
        return (Path(workspace) / ".mcp.json").is_file()

    def _project_before_delivery(self, conn, r: _Role, item: _Queued) -> None:
        """实际投递前投影当前任务；失败不阻断投递（spawn 仍可用旧投影）。"""
        if not item.run_id or self.on_project is None:
            return
        if getattr(item, "_projection_done", False):
            return
        if (r.last_projected_run_id == item.run_id
                and self._projection_files_present(item)):
            item._projection_done = True  # type: ignore[attr-defined]
            return
        try:
            self.on_project(
                r.role, item.run_id, item.task_id,
                item.spec.workspace_path or item.spec.cwd,
                memo=getattr(item, "wake_memo", None))
            r.last_projected_run_id = item.run_id
            item._projection_done = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 —— 投影失败不阻断消息
            self._log(r.role, f"[anvil] projection failed for run {item.run_id}")
            try:
                self._audit_session(
                    conn, r.role, item.task_id, "projection.error",
                    {"run_id": item.run_id})
            except Exception:  # noqa: BLE001
                pass

    def _switch_context_locked(self, conn, r: _Role, item: _Queued) -> bool:
        """在 turn 边界切换任务上下文：保存当前槽 → 重开进程 → 恢复目标槽。"""
        target_key = context_key(item.task_id, item.slice_key,
                                 stage=item.stage, slice_id=item.slice_id)
        rework_info = self._run_rework_info(conn, item.run_id)
        force_fresh = bool(
            rework_info and rework_info.get("mode") == "fresh_with_handoff")
        # 1) 保存当前上下文；rework 新 Attempt 与当前槽是同一切片时，旧原生
        #    会话必须丢弃而非回写持久化。
        if force_fresh and r.context_key == target_key:
            r.session_id = None
            r.context_tokens = 0
            r.cic_pending = True
            r.handoff_pending = ""
            r.handoff_selected_ids = []
            r.handoff_seen_intervals = []
        if r.context_key:
            self._slot_persist(r, status="idle", conn=conn)
        # 2) 计划内切换：旧进程退出不能触发 on_exit / 自动判失败。
        #    switching=True 让调度器在「杀旧进程 → 拉新进程」窗口内不要把它当死进程回收。
        r.switching = True
        try:
            return self._switch_context_inner(conn, r, item, target_key)
        finally:
            r.switching = False

    def _seed_slot_from_legacy_cycle(self, conn, r: _Role, item: _Queued,
                                     target_key: str):
        """旧 per-cycle 槽 → 新 per-slice 槽的非破坏性种子化。

        旧槽保留（不删除、不清 session）；新槽只继承 workspace/cwd/model 等
        稳定投影，不直接复用旧 native session（否则同一 cycle 的多个 slice
        会共享一份对话）。知识/摘要由 CIC 按 cycle 注入。
        """
        legacy_key = context_key(item.task_id, item.slice_key, stage=item.stage)
        legacy = self._slot_load(conn, r.role, legacy_key)
        if legacy is None:
            return None
        now = now_iso()
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug, task_key, task_id, slice_key, cycle_key, slice_id, "
            " session_id, runtime_id, cwd, workspace_path, model_id, status, "
            " context_tokens, last_seen_activity_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,'',?,?,?,?, 'idle', 0, 0, ?,?) "
            "ON CONFLICT(role_slug, task_key) DO NOTHING",
            (r.role, target_key, item.task_id, item.slice_id, item.slice_key,
             item.slice_id, legacy["runtime_id"], legacy["cwd"],
             legacy["workspace_path"], legacy["model_id"], now, now))
        conn.commit()
        self._audit_session(
            conn, r.role, item.task_id, "context.legacy_seeded",
            {"legacy_key": legacy_key, "target_key": target_key,
             "cycle_key": item.slice_key, "slice_id": item.slice_id})
        self._log(
            r.role,
            f"[anvil] seed per-slice context {target_key} from legacy {legacy_key}")
        return self._slot_load(conn, r.role, target_key)

    def _switch_context_inner(self, conn, r: _Role, item: _Queued,
                              target_key: str) -> bool:
        if r.proc is not None and r.proc.poll() is None:
            old_run_id = r.current_run_id
            r.suppress_exit = True
            self._kill_locked(r, graceful=True)
            r.suppress_exit = False
            self._clear_current_locked(r)
            # 计划内切走旧上下文：旧 run 不能永久停在 running，否则依赖它
            # 结束的 resolver/看门狗会一直等一个已经不在执行的 turn。
            # 这是正常上下文切换而非后端重启：用 idle 标记，避免混入
            # system_restart 恢复队列、消耗恢复预算并误导 UI。
            if old_run_id:
                from . import runs as runs_service
                runs_service.set_status(
                    conn, old_run_id, "suspended", from_statuses=("running",),
                    suspend_kind=runs_service.SUSPEND_IDLE)
            # 旧槽只是释放进程，session 仍可恢复：槽状态回到 idle。
            if r.context_key:
                self._slot_persist(r, status="idle", conn=conn)
        # 3) 加载目标槽
        row = self._slot_load(conn, r.role, target_key)
        if row is None and item.slice_id and item.slice_key \
                and item.slice_id != item.slice_key:
            row = self._seed_slot_from_legacy_cycle(conn, r, item, target_key)
        r.context_key = target_key
        r.current_slice_id = item.slice_id
        r.current_slice_key = item.slice_key
        r.loaded_spec = item.spec
        r.slot_seen_activity = int(row["last_seen_activity_id"] or 0) if row else 0
        r.model_id = (row["model_id"] if row else None)
        r.served_model_id = None
        r.context_tokens = int(row["context_tokens"] or 0) if row else 0
        r.payload_chars = 0
        r.handoff_pending = ""
        r.handoff_selected_ids = []
        r.handoff_seen_intervals = []
        rework_info = self._run_rework_info(conn, item.run_id)
        force_fresh = bool(
            rework_info and rework_info.get("mode") == "fresh_with_handoff")
        resume = bool(row and row["session_id"]) and not force_fresh
        rotate_reason = None
        if resume:
            old_cwd = str(row["cwd"] or "")
            new_cwd = str(item.spec.cwd or "")
            if old_cwd and new_cwd and old_cwd != new_cwd:
                # Claude Code 的会话按 cwd 分目录；cwd 变了就不能 --resume。
                self._audit_session(
                    conn, r.role, item.task_id, "session.cwd_changed_rotate",
                    {"from": old_cwd, "to": new_cwd})
                rotate_reason = "cwd-changed"
                resume = False
            elif int(row["context_tokens"] or 0) >= self._cic_threshold(r):
                rotate_reason = "context-high-on-resume"
                resume = False
        if rotate_reason:
            # 换新上下文前先固化该切片的决策/进度，CIC 才能接得上。
            try:
                from . import memory as memory_service
                memory_service.consolidate_context(
                    conn, r.role, item.task_id, rotate_reason, None,
                    cycle_key=item.slice_key)
            except Exception:  # noqa: BLE001 —— 快照失败不阻断恢复
                self._log(r.role, f"[anvil] knowledge snapshot failed ({rotate_reason})")
        r.session_id = row["session_id"] if resume else None
        r.cic_pending = not resume
        if not resume:
            # 新会话/CIC 的上下文从 0 重新计量；不能沿用旧槽的 context_tokens，
            # 否则首个无 usage 的 synthetic/API 事件会再次触发硬阈值轮换，形成死循环。
            r.context_tokens = 0
        if force_fresh:
            # #481: business rework creates a new Attempt with an explicit handoff;
            # never resume the old Slice conversation.
            r.session_id = None
            r.cic_pending = True
            r.handoff_pending = str(rework_info.get("handoff") or "")
            r.handoff_selected_ids = []
            r.handoff_seen_intervals = []
        elif resume:
            target_task_id = context_parts(target_key)[0]
            from .context_blocks import _parse_handoff_intervals
            loaded = (row["handoff_seen_intervals"]
                      if row is not None
                      and "handoff_seen_intervals" in row.keys()
                      else "[]")
            r.handoff_seen_intervals = _parse_handoff_intervals(loaded)
            # 交接按 cycle 过滤：上下文 identity 是 step_id，但时间线/inbox 属于 cycle。
            handoff = self._slot_handoff(
                conn, r.role, target_task_id, item.slice_key, r.slot_seen_activity,
                slice_id=item.slice_id,
                seen_intervals=r.handoff_seen_intervals)
            r.handoff_pending = handoff.text
            r.handoff_selected_ids = list(handoff.selected_ids)
        self._log(
            r.role,
            f"[anvil] context switch → {target_key} "
            f"({'resume ' + str(r.session_id) if resume else 'new session + CIC'})")
        # 4) 拉起目标槽并投递（投递前投影当前任务，避免排队任务互相覆盖 CLAUDE.md）
        self._project_before_delivery(conn, r, item)
        self._spawn(conn, r, item.spec)
        try:
            sent = self._send_locked(conn, r, item)
            if sent and r.pending_write:
                r.pending_write.resume = resume
            return sent
        except _DeliveryError as exc:
            if not resume:
                raise
            # CLI 找不到磁盘上的会话时会立刻退出；先尝试进程生存，warm 槽
            # 已无意义，改走新会话 + CIC，而不是把整个 run 判 delivery_error。
            self._resume_fallback_locked(conn, r, item, exc)
            perf_metrics.note_delivery_retry(
                r.role, run_id=item.run_id, task_id=item.task_id,
                reason="resume_fallback")
            self._spawn(conn, r, item.spec)
            return self._send_locked(conn, r, item)

    @staticmethod
    def _run_wake_note(conn, run_id: str | None) -> str | None:
        if not run_id:
            return None
        row = conn.execute("SELECT wake_note FROM runs WHERE id=?",
                           (run_id,)).fetchone()
        return row["wake_note"] if row else None

    @staticmethod
    def _run_rework_info(conn, run_id: str | None) -> dict | None:
        """#481: return fresh_with_handoff + packet text for rework Attempts."""
        if not run_id:
            return None
        try:
            row = conn.execute(
                "SELECT rework_packet_id, requested_session_mode FROM runs "
                "WHERE id=?", (run_id,)).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        packet_id = str(row["rework_packet_id"] or "").strip()
        mode = str(row["requested_session_mode"] or "").strip() or None
        if not packet_id and mode != "fresh_with_handoff":
            return None
        text = ""
        if packet_id:
            try:
                from . import rework
                packet = rework.get_packet(conn, packet_id)
                if packet is not None:
                    text = rework.render_packet_text(packet)
            except Exception:  # noqa: BLE001 —— handoff render failure must not kill delivery
                text = ""
        return {
            "packet_id": packet_id or None,
            "mode": mode or "fresh_with_handoff",
            "handoff": text,
        }

    @classmethod
    def _run_forces_fresh(cls, conn, run_id: str | None) -> bool:
        info = cls._run_rework_info(conn, run_id)
        return bool(info and info.get("mode") == "fresh_with_handoff")



    @staticmethod
    def _refresh_unread_block(conn, r: _Role, item: _Queued, text: str) -> str:
        """投递前按当前 cursor 重算“未读会话”，去掉排队期间已处理的消息。"""
        from . import agent_inbox
        start_marker = "<!-- ANVIL:UNREAD_START -->"
        end_marker = "<!-- ANVIL:UNREAD_END -->"
        start = text.find(start_marker)
        if start < 0:
            return text
        end = text.find(end_marker, start + len(start_marker))
        if end < 0:
            return text
        end += len(end_marker)
        if not item.task_id:
            return text[:start] + text[end:]
        unread = agent_inbox.unread_count(
            conn, r.role, item.task_id, cycle_key=item.slice_key,
            slice_id=item.slice_id)
        if not unread:
            return text[:start] + text[end:]
        items = agent_inbox.items(
            conn, r.role, item.task_id, limit=3, cycle_key=item.slice_key,
            slice_id=item.slice_id)
        lines = "\n".join(f"- [{i['role']}] {i['text'][:300]}" for i in items)
        block = (
            "<!-- ANVIL:UNREAD_START -->\n"
            f"## 未读会话（{unread} 条，最近 3 条）\n{lines}\n\n"
            f"处理完反馈后执行 `anvil inbox commit --task {item.task_id} --up-to <最大消息 id>`；"
            f"完整未读用 `anvil inbox check --task {item.task_id}` 按需拉取（拉模式）。\n"
            "<!-- ANVIL:UNREAD_END -->")
        return text[:start] + block + text[end:]

    @staticmethod
    def _bind_background_wait(conn, r: _Role, item: _Queued):
        """Carry observation only across adjacent automatic recoveries.

        A persistent process releases current_run_id on idle. Neither its PID
        nor the role name alone establishes ownership of a successor run.
        """
        from . import canonical_steps, step_recovery
        from .background_wait import DeliveryScope

        wait = r.background_wait
        prior = wait.owner(r.proc_generation)
        row = (conn.execute(
            "SELECT r.log_path, r.step_id, r.workflow_id, r.task_id, r.role_slug, "
            "r.stage, r.cycle_key, w.execution_no FROM runs r "
            "LEFT JOIN workflows w ON w.id=r.workflow_id AND w.task_id=r.task_id "
            "WHERE r.id=?", (item.run_id,)).fetchone() if item.run_id else None)
        scope = predecessor = None
        if (row and row["step_id"] and row["workflow_id"] and row["task_id"]
                and row["task_id"] == item.task_id and row["role_slug"] == r.role
                and row["execution_no"] is not None and r.context_key and r.proc):
            scope = DeliveryScope(
                row["task_id"], row["workflow_id"], row["execution_no"], row["step_id"],
                r.role, row["stage"], row["cycle_key"], r.context_key,
                r.sandbox_instance_id, id(r.proc))
            if prior and prior != item.run_id and scope == wait.scope:
                # Canonical Slice wins, including loop-only rows. Require this
                # exact run's live lease and its immediately preceding fence.
                previous = conn.execute(
                    "SELECT old.id FROM runs r "
                    "JOIN workflows w ON w.id=r.workflow_id AND w.status='running' "
                    f"{canonical_steps.RUN_BINDING_JOINS} "
                    "JOIN leases l ON l.id=COALESCE(c.lease_id,s.lease_id) "
                    "AND l.resource_type='step' AND l.resource_key=r.workflow_id||':'||r.step_id "
                    "AND l.fence=COALESCE(c.fence_token,s.fence_token) "
                    "AND l.status='active' AND l.expires_at>? AND l.holder=r.role_slug "
                    "AND l.run_id=r.id "
                    "JOIN leases p ON p.resource_type=l.resource_type "
                    "AND p.resource_key=l.resource_key AND p.fence=l.fence-1 "
                    "AND p.status='released' AND p.run_id=? "
                    "JOIN runs old ON old.id=p.run_id AND old.status='failed' "
                    "WHERE r.id=? AND r.status='running' "
                    "AND COALESCE(c.status,s.status)='running' "
                    "AND COALESCE(c.run_id,s.run_id)=r.id "
                    "AND COALESCE(c.last_cause,s.last_cause) IN (?,?) "
                    "AND COALESCE(c.recovery_count,s.recovery_count)>0",
                    (now_iso(), prior, item.run_id, step_recovery.AUTO_RETRY,
                     step_recovery.FAILED_AUTO_RETRY)).fetchone()
                if previous:
                    predecessor = previous["id"]
        wait.bind_delivery(item.run_id, r.proc_generation, scope, r.session_id,
                           predecessor=predecessor)
        return row

    def _send_locked(self, conn, r: _Role, item: _Queued) -> bool:
        # 状态门禁：队列项可能在排队期间被 scheduler/治理置为终态或 HITL 态。
        from . import runs as runs_service
        self._apply_context_resets(r)
        status_before, item.drop_reason = self._delivery_status(conn, item.run_id)
        if item.drop_reason:
            return False
        if r.cic_pending:
            from . import context_preflight
            pf = context_preflight.preflight_context(
                conn, run_id=item.run_id, task_id=item.task_id,
                slice_id=item.slice_id, stage=item.stage or None,
                role_slug=r.role)
            if context_preflight.should_intercept(pf):
                raise context_preflight.missing_error(
                    conn, pf, role_slug=r.role)
        self._project_before_delivery(conn, r, item)
        memo = getattr(item, "wake_memo", None)
        spec = item.spec
        r.loaded_spec = spec
        if spec.model_pool:
            r.model_pool = list(spec.model_pool)
        if spec.context_window_floor:
            r.context_window_floor = spec.context_window_floor
        # 上下文已按任务/切片切换；_context_hint 不应再提示“任务已切换，建议重置”。
        r.last_task_id = item.task_id
        r.last_slice_key = item.slice_key
        r.last_slice_id = item.slice_id
        r.current_slice_id = item.slice_id
        r.current_slice_key = item.slice_key
        task_prefix = (
            f"当前任务 ID：{item.task_id}\n"
            "（环境变量 ANVIL_TASK_ID 可能已过期，请以此为准）\n\n"
            if item.task_id else "")
        if item.slice_key:
            task_prefix += (f"当前切片：{item.slice_key}\n"
                            "（本切片的会话上下文与其他切片隔离）\n\n")
        rendered_note = self._run_wake_note(conn, item.run_id) if item.run_id else None
        rework_info = self._run_rework_info(conn, item.run_id)
        rework_fresh = bool(
            rework_info and rework_info.get("mode") == "fresh_with_handoff")
        handoff_text = r.handoff_pending
        if rework_fresh and not handoff_text:
            handoff_text = str(rework_info.get("handoff") or "")
        # Canonical Context Packet path (#482): handoff embedding and the
        # single manifest write live in the ContextDelivery facade.
        delivery = context_delivery.ContextDelivery().build(
            conn,
            context_delivery.ContextDeliveryRequest(
                role=r.role,
                run_id=item.run_id,
                task_id=item.task_id,
                cycle_key=item.slice_key,
                slice_id=item.slice_id,
                stage=item.stage or None,
                native_session_id=(None if rework_fresh else r.session_id),
                cic_pending=(True if rework_fresh else r.cic_pending),
                wake_note=rendered_note,
                handoff=handoff_text,
                handoff_selected_ids=tuple(r.handoff_selected_ids or ()),
                requested_session_mode=(
                    "fresh_with_handoff" if rework_fresh else None),
                actual_session_mode=(
                    "fresh_with_handoff" if rework_fresh else None),
                recovery_point_verified=(False if rework_fresh else None),
                degrade_reason=(None if rework_fresh else None),
                memo=memo,
                projection_written=bool(
                    item.run_id is not None
                    and r.last_projected_run_id == item.run_id),
                context_hint=self._context_hint(
                    r, item.task_id, item.slice_key,
                    slice_id=item.slice_id),
                task_prefix=task_prefix,
                body=item.text,
            ),
        )
        if not delivery.warm:
            r.cic_pending = False
        # 入队时的 text 只是快照；真正写 stdin 前重算一遍，纳入排队期间新增的
        # wake_note / 未读 / continuation 头。渲染失败退回快照（快照已含入队时的
        # wake_note，投递后即消费）；排队期间追加的新 note 仍保留给下一次投递。
        # Canonical Context Packet always replaces the queued body; keep the
        # legacy prefix branch only for externally mocked non-replacing results.
        plan_body = bool(getattr(item, "resolved", False))
        expected_wake_note = None
        consume_wake_note = False
        if delivery.replaces_body:
            text = delivery.rendered_text
            rendered_ok = True
            expected_wake_note = rendered_note
            consume_wake_note = True
        else:
            prefix = delivery.rendered_text
            rendered_ok = not item.run_id
            text = prefix + item.text
            if item.run_id:
                if (plan_body
                        and rendered_note == getattr(item, "rendered_wake_note", None)):
                    # Plan was resolved at delivery; its prompt already carries
                    # this exact wake_note snapshot. Avoid a second render.
                    rendered_ok = True
                    expected_wake_note = item.rendered_wake_note
                    consume_wake_note = True
                elif self.on_render is None:
                    # 没有重渲染回调：入队快照就是权威内容（仍做未读块刷新）。
                    rendered_ok = True
                    expected_wake_note = item.wake_note
                    consume_wake_note = True
                else:
                    try:
                        rendered = self.on_render(item.run_id)
                    except Exception as exc:  # noqa: BLE001
                        self._audit_session(
                            conn, r.role, item.task_id, "delivery.render_failed",
                            {"run_id": item.run_id, "error": str(exc)[:300]})
                        rendered = None
                    if rendered:
                        text = prefix + rendered
                        rendered_ok = True
                        expected_wake_note = rendered_note
                        consume_wake_note = True
            if self.on_render is None or not rendered_ok:
                text = self._refresh_unread_block(conn, r, item, text)
            if item.run_id and expected_wake_note is None:
                # Render failed and we fell back to the enqueue snapshot: it
                # already contains this wake_note, so consume exactly it.
                expected_wake_note = item.wake_note
                consume_wake_note = bool(
                    item.wake_note and item.wake_note in item.text)

        # 唤醒装配完成：投影与上下文包累积的知识/经验命中合并成一次批量写，
        # 在这里统一提交（装配中途不再各自 commit，减少写锁占用）。
        if memo is not None:
            memo.flush(conn)

        # 排队期间被标记 suspended/created 的 run，真正投递时恢复 running。
        # 已 running 的排队 run 不重复写；状态迁移必须走 set_status 以写 ledger。
        # 必须在设置 r.busy/current_* 之前完成 CAS，失败时不要留下幽灵 busy。
        if item.run_id:
            # Rendering can outlive the current step or a human decision request.
            with runs_service.session_transaction(conn):
                current, item.drop_reason = self._delivery_status(conn, item.run_id)
                if item.drop_reason:
                    return False
                if current != "running" and not runs_service.set_status(
                        conn, item.run_id, "running", from_statuses=(current,), commit=False):
                    item.drop_reason = self._DROP_NON_DISPATCHABLE
                    return False
                runs_service.mark_delivery_started(conn, item.run_id, started_at=now_iso())
            conn.commit()

        r.busy = True
        r.busy_since = time.time()
        from . import wake_accounting
        r.turn_output.begin(
            item.run_id, r.proc_generation,
            wake_id=wake_accounting.receipt_id(expected_wake_note) if consume_wake_note else None)
        row = self._bind_background_wait(conn, r, item)
        r.current_run_id = item.run_id
        r.current_task_id = item.task_id
        if item.run_id and r.sandbox_instance_id:
            try:
                runs_service.set_sandbox_instance(
                    conn, item.run_id, r.sandbox_instance_id)
            except Exception:  # noqa: BLE001 —— 观测列写入失败不阻断投递
                pass
        r.current_log_path = row["log_path"] if row else None
        r.current_step_id = row["step_id"] if row else None
        r.last_step_id = r.current_step_id
        # 投递成功后才推进「已看到」游标；失败时保留旧游标，下次恢复能补上未送达事件。
        self._slot_persist(r, status="busy", conn=conn)
        self._append_run_log(r, f"\n===== USER（上下文/提示词） @ {now_iso()} =====\n{text}\n")
        self._db_upsert(conn, r, status="busy")

        def acknowledge(conn):
            # 只在完整写入后推进游标并清 handoff_pending；水位只覆盖本次
            # 实际表示的事件，更早 pending 保留给下一次恢复（同一事务落库）。
            # facade 回传的 selected_ids 驱动本次 ack。
            ack = delivery.handoff
            from .context_blocks import _dump_handoff_intervals
            cursor, intervals = self._handoff_cursor_after_delivery(
                conn, r, item.task_id, item.slice_key,
                slice_id=item.slice_id,
                selected_ids=ack.selected_ids,
                intervals=r.handoff_seen_intervals)
            r.slot_seen_activity = cursor
            r.handoff_seen_intervals = intervals
            if ack.pending:
                r.handoff_pending = ""
            r.handoff_selected_ids = []
            self._slot_upsert_conn(conn, r, status="busy")
            if r.context_key:
                conn.execute(
                    "UPDATE role_task_sessions SET handoff_seen_intervals=? "
                    "WHERE role_slug=? AND task_key=?",
                    (_dump_handoff_intervals(intervals),
                     r.role, r.context_key))
            if item.run_id:
                # wake_note 是“投递即消费”的一次性 continuation。按写前读到的
                # 原文 CAS，不清掉渲染后追加的新 note。渲染失败退回入队快照时，
                # 快照已包含入队时的 note，也必须消费它，否则下一次唤醒会重复投递。
                if consume_wake_note:
                    runs_service.consume_wake_note(
                        conn, item.run_id, expected_wake_note)
                row_run = conn.execute(
                    "SELECT native_session_id FROM runs WHERE id=?",
                    (item.run_id,)).fetchone()
                if (row_run is not None
                        and not row_run["native_session_id"]
                        and status_before != "running"):
                    # Deferred (queued) spawn acceptance: promote/mark
                    # spawned only now that the message was actually
                    # written to the role process.
                    runs_service.mark_spawned(
                        conn, item.run_id, f"rs:{r.role}",
                        timeout_seconds=getattr(spec, "timeout_seconds", None), commit=False)

        self._start_write_locked(conn, r, item, frame_user_message(text).encode("utf-8"),
                                 acknowledge)
        return True

    def _audit_session(self, conn, role: str, task_id: str | None, action: str,
                       payload: dict) -> None:
        try:
            ledger.emit_audit(
                conn, role_slug=role,
                task_id=task_id,
                action=action,
                payload=jdumps(payload),
                now=now_iso())
            conn.commit()
        except Exception:  # noqa: BLE001 —— 审计失败不阻断运行
            pass
