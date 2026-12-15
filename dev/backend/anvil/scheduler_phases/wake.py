"""wake phase domain (#191).

Delivers wake requests registered by the service layer. Target
resolution and spawn capability stay in the scheduler.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config
from ..services import dispatch as dispatch_service
from ..services import knowledge_completion
from ..services import leases
from ..services import runs as runs_service
from ..services import slice_decisions
from ..services import tasks as tasks_service
from ..services import wake as wake_service
from ..services import workflow as workflow_service
from ..services import workflow_state
from ..util import now_iso

logger = logging.getLogger("anvil.scheduler")


class WakePhases:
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
        # 结果 note 仍要留在 run 上，答复后随 resume 一起送到发布者，不能丢。
        if slice_decisions.pending_for_slice(
                conn, req["workflow_id"], req["step_id"]):
            self._persist_note_for_step(conn, wf, req["step_id"], req, marker)
            wake_service.mark(conn, req_id, "done",
                              "queued during pending decision")
            conn.commit()
            return
        if step["status"] == "pending":
            retry = conn.execute(
                "SELECT next_retry_at FROM workflow_steps "
                "WHERE workflow_id=? AND step_id=?",
                (req["workflow_id"], req["step_id"])).fetchone()
            if retry is not None and retry["next_retry_at"]:
                if str(retry["next_retry_at"]) > now_iso():
                    # advance would skip on backoff and the wake would be lost.
                    wake_service.requeue(conn, req_id, "step retry backoff")
                    conn.commit()
                    return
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
            workflow_state.reset_step(
                conn, req["workflow_id"], req["step_id"],
                from_statuses=("running",),
                fields={"run_id": None, "started_at": None,
                        "next_retry_at": None, "lease_id": None,
                        "fence_token": 0})
            wake_service.mark(conn, req_id, "done", "step reset to pending")
            conn.commit()
            self._advance_workflows(conn)
            return
        if run["status"] == "running":
            self._retry_or_persist_note(conn, req, run, marker)
            return
        # 旧 workflow 的 role+slice_key 等待（#10 迁移前保留最小兼容）。
        # 新 slice 级决策优先，且等待只作用于当前 slice / 本次 execution。
        # 不唤醒（HITL 优先），但把结果 note 留在 run 上，human 回复后一起送达。
        if tasks_service.waiting_for_human(
                conn, wf["task_id"], req["role_slug"], req.get("slice_key"),
                step_id=req.get("step_id"),
                since=run["started_at"] if run is not None else None):
            if run is not None:
                dispatch_service.append_wake_note(
                    conn, run["id"], req["note"], once_marker=marker)
            wake_service.mark(conn, req_id, "done",
                              "queued while waiting for human")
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
        from ..services import roles as roles_service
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
                    run.get("cycle_key"),
                    step_id=run.get("step_id"), since=run.get("started_at")):
                dispatch_service.append_wake_note(
                    conn, run["id"], req["note"], once_marker=marker)
                wake_service.mark(conn, req_id, "done",
                                  "queued while waiting for human")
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
        from ..services import governance
        gate = governance.admission_gate(
            conn, task, role, surface="wake.request")
        if not gate.allowed:
            # Keep the request pending; retry on the next tick once capacity
            # frees. The admission gate already persisted the deduped reason.
            wake_service.mark(
                conn, req_id, "pending",
                f"deferred by governance: {gate.reason or gate.blocked_by or 'blocked'}")
            conn.commit()
            return
        created = runs_service.create_run(
            conn, role, req["task_id"],
            # #338: inherit the workflow's fixed map when the wake is scoped to
            # a step instead of re-resolving the publish pointer.
            workflow_id=req.get("workflow_id"), step_id=req.get("step_id"))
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

