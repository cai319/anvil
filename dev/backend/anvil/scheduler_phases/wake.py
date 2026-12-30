"""wake phase domain (#191).

Delivers wake requests registered by the service layer. Target
resolution and spawn capability stay in the scheduler.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, diagnostics, request_context
from ..services import dispatch as dispatch_service
from ..services import knowledge_completion
from ..services import runs as runs_service
from ..services import slice_decisions
from ..services import leases, step_recovery, step_runtime
from ..services import tasks as tasks_service
from ..services import wake as wake_service
from ..services import workflow as workflow_service
from ..util import ConflictError, now_iso

logger = logging.getLogger("anvil.scheduler")


def _record_wake(req: dict, status: str) -> None:
    severity = "ERROR" if status == "failed" else "DEBUG"
    diagnostics.record(severity, "scheduler", "wake_result", state=status,
                       task_id=req.get("task_id"), step=req.get("step_id"),
                       role=req.get("role_slug"), request_id=req.get("request_id"))


class WakePhases:
    def _flush_wake_requests(self, conn) -> None:
        """投递服务层登记的唤醒请求；目标解析与 spawn 能力都只在调度器里。"""
        # #487: scheduler only drives periodic reconcile of every durable work
        # queue (claim-token/lease expiry + due background jobs) once per tick.
        try:
            from ..services import work_queue
            work_queue.reconcile_all(conn, commit=True)
        except Exception:  # noqa: BLE001 —— reconcile failure must not block wake
            logger.exception("durable work queue reconcile failed")
        mgr = getattr(self, "background_jobs", None)
        if mgr is None:
            from ..services import background_jobs as background_jobs_service
            mgr = background_jobs_service.manager_for_path(
                getattr(self, "db_path", None))
        if mgr is not None and hasattr(mgr, "reconcile"):
            try:
                mgr.reconcile()
            except Exception:  # noqa: BLE001
                logger.exception("background job reconcile failed")
        cutoff = (datetime.now(timezone.utc) - timedelta(
            seconds=max(1, int(config.WAKE_REQUEST_LEASE_SECONDS)))).isoformat()
        stale = wake_service.reset_stale(conn, cutoff)
        pruned = wake_service.prune(
            conn, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat())
        if stale or pruned:
            conn.commit()
        for req in wake_service.pending(conn):
            try:
                with request_context.request_scope(req.get("request_id")):
                    self._deliver_wake_request(conn, req)
            except Exception:  # noqa: BLE001 —— 单条失败不阻断其它请求
                _record_wake(req, "failed")
                logger.exception(
                    "wake request delivery failed id=%s request_id=%s",
                    req.get("id"), req.get("request_id") or "-")
                try:
                    conn.rollback()
                    wake_service.requeue(
                        conn, int(req["id"]), "delivery error",
                        claim=req.get("_claim"))
                    conn.commit()
                except sqlite3.Error:
                    pass

    def _deliver_wake_request(self, conn, req: dict) -> None:
        req_id = int(req["id"])
        claim = wake_service.claim(
            conn, req_id, worker_id="scheduler",
            lease_seconds=config.WAKE_REQUEST_LEASE_SECONDS)
        if claim is None:
            return  # 另一个调度器实例已领取或尚未到期
        req["_claim"] = claim
        req["attempts"] = claim.attempt
        if claim.attempt > config.WAKE_REQUEST_MAX_ATTEMPTS:
            self._wake_mark(conn, req, "failed", "max delivery attempts")
            conn.commit()
            return
        marker = f"wake-request #{req_id}"
        logger.debug(
            "wake request claimed id=%s workflow=%s step=%s request_id=%s",
            req_id, req.get("workflow_id"), req.get("step_id"),
            request_context.get_request_id() or "-")
        if req.get("workflow_id") and req.get("step_id"):
            self._deliver_step_wake(conn, req, marker)
        else:
            self._deliver_task_wake(conn, req, marker)

    @staticmethod
    def _wake_mark(conn, req: dict, status: str,
                   detail: str | None = None) -> bool:
        changed = wake_service.mark(
            conn, int(req["id"]), status, detail, claim=req.get("_claim"))
        if changed:
            _record_wake(req, status)
        return changed

    @staticmethod
    def _wake_requeue(conn, req: dict, detail: str | None = None, *,
                      next_available_at: str | None = None) -> bool:
        changed = wake_service.requeue(
            conn, int(req["id"]), detail, claim=req.get("_claim"),
            next_available_at=next_available_at)
        if changed:
            _record_wake(req, "requeued")
        return changed

    def _retry_or_persist_note(self, conn, req: dict, run: dict,
                               marker: str) -> None:
        """目标仍 running：持久化 note，保留 pending 重试到可投递状态。

        重试有上限；超过后 note 已持久化，标 done，等下一次 resume/nudge 消费。
        """
        req_id = int(req["id"])
        dispatch_service.append_wake_note(
            conn, run["id"], req["note"], once_marker=marker)
        attempts = int(req.get("attempts") or 0)
        if attempts >= config.WAKE_REQUEST_MAX_ATTEMPTS:
            self._wake_mark(conn, req, "done", "run running; note persisted")
        else:
            self._wake_requeue(conn, req, "run running; retrying")
        conn.commit()

    def _deliver_step_wake(self, conn, req: dict, marker: str) -> None:
        """唤醒父 step：suspended run → note+resume；无 run → 重置 pending 后 advance。"""
        req_id = int(req["id"])
        wf = workflow_service.get_workflow(conn, req["workflow_id"])
        if wf is None or wf["status"] != "running":
            self._wake_mark(conn, req, "skipped", "workflow not running")
            conn.commit()
            return
        task_row = conn.execute(
            "SELECT t.status, t.archived_at FROM workflows w "
            "JOIN tasks t ON t.id=w.task_id WHERE w.id=?",
            (req["workflow_id"],)).fetchone()
        if (task_row is None or task_row["status"] in ("done", "closed")
                or task_row["archived_at"]):
            self._wake_mark(conn, req, "skipped", "task not active")
            conn.commit()
            return
        step = next((s for s in wf["steps"]
                     if s["step_id"] == req["step_id"]), None)
        if step is None or step["status"] not in ("pending", "running"):
            self._wake_mark(
                conn, req, "skipped",
                f"step {req['step_id']} is {step['status'] if step else 'missing'}")
            conn.commit()
            return
        if req.get("reason") == step_runtime.COMPLETION_REASON:
            # Unlike a delegation, a native receipt belongs to one run only.
            rid = step.get("run_id")
            valid = (step["status"] == "running" and rid
                     and step.get("role_slug") == req["role_slug"]
                     and wf["task_id"] == req["task_id"]
                     and step_runtime.completion_key(rid) == req["idempotency_key"]
                     and conn.execute(
                         "SELECT 1 FROM runs WHERE id=? AND status='suspended' "
                         "AND suspend_kind='idle' AND workflow_id=? AND step_id=? "
                         "AND task_id=? AND role_slug=?",
                         (rid, req["workflow_id"], req["step_id"],
                          req["task_id"], req["role_slug"])).fetchone())
            if valid:
                try:
                    leases.assert_step(conn, step, rid)
                except ConflictError:
                    valid = False
            if not valid:
                self._wake_mark(conn, req, "skipped", "native completion superseded")
                conn.commit()
                return
        # 该 slice 有 pending 决策：不唤醒、不重启；human 答复后由 mention 端点驱动。
        # 结果 note 仍要留在 run 上，答复后随 resume 一起送到发布者，不能丢。
        if slice_decisions.pending_for_slice(
                conn, req["workflow_id"], req["step_id"]):
            self._persist_note_for_step(conn, wf, req["step_id"], req, marker)
            self._wake_mark(conn, req, "done",
                            "queued during pending decision")
            conn.commit()
            return
        if step["status"] == "pending":
            if step.get("next_retry_at"):
                if str(step["next_retry_at"]) > now_iso():
                    # advance would skip on backoff and the wake would be lost.
                    self._wake_requeue(conn, req, "step retry backoff")
                    conn.commit()
                    return
            # 新 run 由 advance 创建，续跑头会带上 child task 等待状态。
            self._wake_mark(conn, req, "done", "step pending; advance")
            conn.commit()
            self._advance_workflows(conn)
            return
        # 当前切片的 run_id 是权威绑定；历史/重置数据可能缺少 runs 上的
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
            self._wake_mark(conn, req, "skipped", "run is in HITL review")
            conn.commit()
            return
        if run is None or run["status"] not in (
                "created", "projecting", "running", "suspended"):
            # 步骤 running 但 run 丢失/终态：与 nudge 的恢复路径一致，释放 lease
            # 后重置 pending，重新启动。
            changed = step_recovery.requeue_step(
                conn, req["workflow_id"], req["step_id"],
                cause=step_recovery.ORPHANED_RUN,
                expected_run_id=str(step.get("run_id") or ""))
            if not changed:
                self._wake_mark(conn, req, "skipped", "step changed or cleanup pending")
                conn.commit()
                return
            self._wake_mark(conn, req, "done", "step reset to pending")
            conn.commit()
            self._advance_workflows(conn)
            return
        if run["status"] == "running":
            self._retry_or_persist_note(conn, req, run, marker)
            return
        # 旧 workflow 的 role+slice_key 等待（#10 迁移前保留最小兼容）。
        # 新 slice 级决策优先，且等待只作用于当前 slice / 本次 execution。
        # 不唤醒（HITL 优先），但把结果 note 留在 run 上，human 回复后一起送达。
        from ..services import wait_catalog
        if run is not None and wait_catalog.run_wait_fact(
                conn, {**dict(run), "task_id": run["task_id"] or wf["task_id"],
                       "step_id": run["step_id"] or req.get("step_id"),
                       "cycle_key": run["cycle_key"] or req.get("slice_key")}
        ).waiting_for_human:
            if run is not None:
                dispatch_service.append_wake_note(
                    conn, run["id"], req["note"], once_marker=marker)
            self._wake_mark(conn, req, "done",
                            "queued while waiting for human")
            conn.commit()
            return
        dispatch_service.append_wake_note(
            conn, run["id"], req["note"], once_marker=marker)
        conn.commit()
        if not self._pump(run["id"], "wake" if run["status"] == "created" else "resume"):
            self._wake_requeue(conn, req, "pump failed")
            conn.commit()
            return
        self._wake_mark(conn, req, "done", f"delivered to run {run['id']}")
        conn.commit()

    def _persist_note_for_step(self, conn, wf: dict, step_id: str,
                               req: dict, marker: str) -> None:
        """Keep a result note on the step run without resuming a HITL wait."""
        run = None
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is not None and step.get("run_id"):
            run = conn.execute(
                "SELECT id FROM runs WHERE id=?", (step["run_id"],)).fetchone()
        if run is None:
            run = conn.execute(
                "SELECT id FROM runs WHERE workflow_id=? AND step_id=? "
                "ORDER BY started_at DESC LIMIT 1",
                (req["workflow_id"], step_id)).fetchone()
        if run is not None:
            dispatch_service.append_wake_note(
                conn, run["id"], req["note"], once_marker=marker)

    def _deliver_task_wake(self, conn, req: dict, marker: str) -> None:
        """唤醒 child task 的责任角色（如委派被打回后返工）。"""
        from ..services import step_less_admission

        req_id = int(req["id"])
        task = tasks_service.get(conn, req["task_id"])
        if task is None or task["status"] in ("done", "closed"):
            self._wake_mark(conn, req, "skipped", "task not active")
            conn.commit()
            return
        # 先按任务状态门禁：in_review 的返工唤醒不能把 HITL run 拉回执行。
        if task["status"] not in ("todo", "in_progress"):
            self._wake_mark(
                conn, req, "skipped", f"task is {task['status']}")
            conn.commit()
            return
        from ..services import board
        role = req["role_slug"]
        reason = req.get("reason") or ""
        continuation = reason.startswith(board.ROLE_APPROVAL_WAKE)
        if continuation:
            # A task planner need not be an assignee. Never fall back to
            # another run, or create a generic reply after the plan changed.
            did = (req.get("idempotency_key") or "").removeprefix(board.ROLE_APPROVAL_WAKE)
            run = board.role_approval_target(conn, req["task_id"], role, did)
            if not run or reason != board.ROLE_APPROVAL_WAKE + run["id"]:
                self._wake_mark(conn, req, "skipped", "role approval plan superseded")
                conn.commit()
                return
            if run["status"] != "suspended":
                self._wake_requeue(conn, req, "waiting for planner to park")
                conn.commit()
                return
            req["note"] = f"{marker}: {req['note']}"
        elif role not in (task.get("assignees") or []) and task.get("assignee") != role:
            self._wake_mark(conn, req, "skipped", f"role {role} not assigned")
            conn.commit()
            return
        from ..services import roles as roles_service
        role_row = roles_service.get(conn, role)
        if role_row is None or not role_row.get("enabled", True):
            self._wake_mark(conn, req, "skipped", f"role {role} disabled")
            conn.commit()
            return
        task_id = req["task_id"]

        def _link_run(run, _outcome=None):
            knowledge_completion.link_run(
                conn, wake_request_id=req_id, run_id=run["id"],
                status="running")

        def _mark_blocked(outcome):
            self._wake_requeue(
                conn, req,
                "deferred by governance: "
                f"{outcome.reason or outcome.blocked_by or 'blocked'}")
            conn.commit()

        if not continuation:
            run = runs_service.find_active_run(conn, task_id, role)
        if run is not None:
            if run["status"] in ("submitted", "reviewing"):
                self._wake_mark(conn, req, "skipped", "run is in HITL review")
                conn.commit()
                return
            if run["status"] == "running":
                step_less_admission.admit_and_wake(
                    conn,
                    step_less_admission.AdmissionRequest(
                        task_id=task_id, role_slug=role, task=task,
                        stage=run.get("stage"), surface="wake.request",
                        existing_run=run, deferred_reason="target_running",
                        wake_note=req["note"], wake_note_once_marker=marker,
                    ),
                )
                attempts = int(req.get("attempts") or 0)
                if attempts >= config.WAKE_REQUEST_MAX_ATTEMPTS:
                    self._wake_mark(
                        conn, req, "done", "run running; note persisted")
                else:
                    self._wake_requeue(conn, req, "run running; retrying")
                conn.commit()
                return
            from ..services import wait_catalog
            if wait_catalog.run_wait_fact(conn, run).waiting_for_human:
                step_less_admission.admit_and_wake(
                    conn,
                    step_less_admission.AdmissionRequest(
                        task_id=task_id, role_slug=role, task=task,
                        stage=run.get("stage"), surface="wake.request",
                        existing_run=run,
                        deferred_reason="waiting_for_human",
                        wake_note=req["note"], wake_note_once_marker=marker,
                    ),
                )
                self._wake_mark(conn, req, "done",
                                "queued while waiting for human")
                conn.commit()
                return
            event = "wake" if run["status"] == "created" else "resume"

            def _reused_pumped(admitted, outcome):
                self._wake_mark(
                    conn, req, "done",
                    f"delivered to run {admitted['id']}")

            def _reused_failed(admitted, outcome, exc):
                self._wake_requeue(conn, req, "pump failed")

            outcome = step_less_admission.admit_and_wake(
                conn,
                step_less_admission.AdmissionRequest(
                    task_id=task_id, role_slug=role, task=task,
                    stage=run.get("stage"), surface="wake.request",
                    existing_run=run, wake_note=req["note"],
                    wake_note_once_marker=marker,
                    on_admitted=_link_run,
                    pump=lambda admitted, _event: self._pump(
                        admitted["id"], event),
                    pump_event=event,
                    on_pumped=_reused_pumped,
                    on_pump_failed=_reused_failed,
                ),
            )
            if outcome.status == step_less_admission.BLOCKED:
                _mark_blocked(outcome)
            return

        def _created_pumped(admitted, outcome):
            detail = (f"delivered to run {admitted['id']}"
                      if outcome.reused
                      else f"created run {admitted['id']}")
            self._wake_mark(conn, req, "done", detail)

        def _created_failed(admitted, outcome, exc):
            self._wake_requeue(conn, req, "pump failed after create")

        def _pump_admitted(admitted, _event):
            event = ("wake" if str(admitted.get("status") or "") == "created"
                     else "resume")
            return self._pump(admitted["id"], event)

        outcome = step_less_admission.admit_and_wake(
            conn,
            step_less_admission.AdmissionRequest(
                task_id=task_id, role_slug=role, task=task, stage=None,
                surface="wake.request",
                # #338: inherit the workflow's fixed map when the wake is
                # scoped to a step instead of re-resolving the publish pointer.
                workflow_id=req.get("workflow_id"),
                step_id=req.get("step_id"),
                wake_note=req["note"], wake_note_on_create=True,
                wake_note_once_marker=marker,
                reuse_existing=True, on_admitted=_link_run,
                pump=_pump_admitted, on_pumped=_created_pumped,
                on_pump_failed=_created_failed,
            ),
        )
        if outcome.status == step_less_admission.BLOCKED:
            _mark_blocked(outcome)

