"""Workflow 评审层：决策/升级/人工评审与任务最终收口。"""
from __future__ import annotations

import sqlite3

from .. import config, run_status
from ..sandbox import job_status
from ..util import ConflictError, jdumps, jloads, now_iso, parse_utc
from ..workflow_limits import UNLIMITED_REWORK
from . import (
    dossier, interrupt_policy, leases, ledger, rework_closure, reviews,
    slice_decisions, workflow_state,
)
from .mention_intent import MentionContext, payload_with_intent
from .task_readiness import ReadinessPhase, evaluate_task_readiness
from .workflow_common import (
    STEP_DONE, _assert_current_run, _assert_delegations_done, _mention,
    _step_activity, _transitive_downstream, get_workflow, logger,
    reconcile_loop_headers, record_slice_completion, workflow_lifecycle_lock,
)


def _prepare_artifact_verification(conn: sqlite3.Connection, wf: dict,
                                   step: dict) -> dict | None:
    """在全局生命周期锁外按共享分支复验产物（git/文件系统读取）。

    返回产物 spec 指纹与复验结果；锁内若 spec 已被并发改写则重新复验。
    """
    if not step.get("artifact"):
        return None
    from . import artifact_gate
    return {
        "fingerprint": jdumps(step.get("artifact") or None),
        "verification": artifact_gate.verification_for_step(conn, wf, step),
    }


def _resolve_artifact_verification(conn: sqlite3.Connection, wf: dict,
                                   step: dict,
                                   prepared: dict | None) -> dict | None:
    """优先复用锁外复验结果；产物 spec 变化时回退到锁内实时复验。"""
    if not step.get("artifact"):
        return None
    if (prepared is not None
            and prepared.get("fingerprint") == jdumps(step.get("artifact") or None)):
        return prepared["verification"]
    from . import artifact_gate
    return artifact_gate.verification_for_step(conn, wf, step)


def decide_step(conn: sqlite3.Connection, wid: str, step_id: str, role: str | None,
                approve: bool, feedback: str | None = None,
                run_id: str | None = None,
                packet_id: str | None = None,
                rework_targets: list[str] | None = None,
                reasons: list[str] | None = None,
                override_reason: str | None = None,
                acknowledge_stale: bool = False,
                verdicts: list[dict] | None = None,
                evidence: list | None = None,
                acceptance_criteria: list[str] | None = None) -> dict:
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    prepared_artifact = None
    if (getattr(config, "WORKFLOW_LOCK_PREPARE_OUTSIDE", True)
            and approve and wf is not None):
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is not None:
            prepared_artifact = _prepare_artifact_verification(conn, wf, step)
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0,
            operation="decide_step"):
        return _decide_step_locked(
            conn, wid, step_id, role, approve, feedback, run_id, packet_id,
            rework_targets, reasons, override_reason, acknowledge_stale,
            verdicts, prepared_artifact=prepared_artifact, evidence=evidence,
            acceptance_criteria=acceptance_criteria)


def _decide_step_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                        role: str | None,
                        approve: bool, feedback: str | None = None,
                        run_id: str | None = None,
                        packet_id: str | None = None,
                        rework_targets: list[str] | None = None,
                        reasons: list[str] | None = None,
                        override_reason: str | None = None,
                        acknowledge_stale: bool = False,
                        verdicts: list[dict] | None = None,
                        prepared_artifact: dict | None = None,
                        evidence: list | None = None,
                        acceptance_criteria: list[str] | None = None) -> dict:
    """决策角色 approve/reject 一个 decision 步骤。

    reject 时把 on_reject 闭包内的步骤重置为 pending，并把 decision 自身重置为 pending；
    下一轮 advance 会先重跑目标步骤，再重跑 decision。超过 max_rework 时 decision failed
    并 @human（事件 rework_exhausted），不再自动推进；``max_rework=-1`` 表示不限次数。
    """
    now = now_iso()
    note = feedback or ("决策通过" if approve else "请按决策意见修改后重新提交")
    from . import runs as runs_service  # 惰性导入避免循环
    conn.execute("BEGIN IMMEDIATE")
    try:
        wf = get_workflow(conn, wid)
        if wf is None:
            raise LookupError(wid)
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is None:
            raise LookupError(step_id)
        blocked = slice_decisions.blocked_for_slice(conn, wid, step_id)
        if blocked:
            raise ConflictError(blocked)
        _assert_current_run(step, run_id)
        _assert_delegations_done(conn, wf, step_id)
        if step["status"] == "running":
            leases.assert_step(conn, step, run_id)
        if step.get("kind") != "decision":
            raise ConflictError(f"step {step_id} is not a decision step")
        # 逐项判定：引擎 verdict 由绿跑证据决定；manual verdict 只能由 decide 提交。
        from . import slice_verdicts
        try:
            built_verdicts = slice_verdicts.build_verdicts(
                conn, wf, step, verdicts)
        except slice_verdicts.VerdictError as exc:
            raise ConflictError(f"verdict_invalid: {exc}") from exc
        is_human = role == "human"
        if role and not is_human and role != step["role_slug"]:
            raise PermissionError(f"role {role} cannot decide step {step_id}")
        authority = reviews.authority_of(step)
        expected = ("running", "submitted") if is_human else ("running",)
        if step["status"] not in expected:
            raise ConflictError(
                f"step {step_id} is {step['status']}, expected {'/'.join(expected)}")
        if authority == "human" and not is_human:
            raise PermissionError(f"step {step_id} requires a human decision")
        if authority == "ai" and is_human and not override_reason:
            raise ConflictError(
                f"override_reason_required: human override of ai decision {step_id}")
        packet = reviews.ensure_packet(
            conn, wf, step, created_by=role or "system", commit=False)
        if evidence is not None:
            from . import evidence as evidence_service

            resolved = evidence_service.resolve(
                conn, evidence, task_id=wf["task_id"],
                run_id=run_id or step.get("run_id"))
            entries = resolved.as_entries()
            if entries:
                reviews.attach_packet_evidence(conn, packet["id"], entries)
                packet = reviews.latest_packet(conn, wid, step_id) or packet
        approval_triggers = reviews.escalation_triggers(
            step, packet, conn=conn, task_id=wf["task_id"],
            run_id=step.get("run_id"))
        if approve and reviews.packet_has_stale_evidence(packet) \
                and not acknowledge_stale and not override_reason:
            raise ConflictError(
                "evidence_stale: acknowledge stale evidence or refresh the packet")
        if approve and not is_human and approval_triggers:
            raise ConflictError(
                f"escalation_required: {', '.join(approval_triggers)}; "
                f"step {step_id} must be escalated instead of approved by AI")
        # 逐项判定：存在 unknown / unmet 时任何决策者都不能通过。
        blocking = slice_verdicts.blocking_verdicts(
            built_verdicts, approve=approve)
        if blocking:
            raise ConflictError(blocking)

        if authority == "joint" and approve and not is_human:
            # AI may only recommend approval under joint authority. The run is
            # finished, the step waits for a human, and the packet stays open.
            if step["run_id"]:
                # CAS 仅活跃态通过；set_status 内部 ledger/activity 与事务同提交。
                runs_service.set_status(
                    conn, step["run_id"], "completed", ended_at=now,
                    from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False)
            workflow_state.transition_step(
                conn, wid, step_id, "submitted",
                from_statuses=("running", "submitted"),
                fields={"submitted_at": now, "feedback": feedback}, now=now)
            _step_activity(conn, wf["task_id"], step["role_slug"], step, "submitted",
                           "AI 建议通过，等待人工确认")
            reviews.record_recommendation(
                conn, wf, step, actor=role or step["role_slug"], decision="approve",
                feedback=feedback, commit=False)
            leases.release(conn, step.get("lease_id"), commit=False)
            conn.commit()
            return get_workflow(conn, wid)  # type: ignore[return-value]

        acceptance_result = None
        if approve and step.get("accepts_task"):
            if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
                # 开关关闭：保持旧路径（decision 通过 -> workflow done -> in_review）。
                pass
            elif not is_human:
                raise PermissionError(
                    f"step {step_id} is the task acceptance step; "
                    "only a human can approve it")
            else:
                readiness = evaluate_task_readiness(
                    conn, wf["task_id"], ReadinessPhase.ACCEPTANCE,
                    workflow_id=wid, exclude_workflow_id=wid)
                if not readiness.ready:
                    raise ConflictError(
                        "acceptance_blocked: "
                        + "; ".join(
                            blocker.message for blocker in readiness.blockers))
                acceptance_result = {
                    "ready": readiness.ready,
                    "blockers": [
                        blocker.message for blocker in readiness.blockers],
                }

        if approve:
            # #33 decision 步骤也可能声明产物 spec：通过前按共享分支复验。
            # 复验通常已在全局锁外完成，锁内仅在 spec 变化时重跑。
            from . import artifact_gate
            artifact_verify = _resolve_artifact_verification(
                conn, wf, step, prepared_artifact)
            if artifact_verify is not None:
                artifact_gate.apply_verification(
                    conn, wid, step_id, artifact_verify)
                if packet:
                    reviews.set_packet_artifact(
                        conn, packet["id"],
                        artifact_gate.bundle(
                            step.get("artifact"), artifact_verify),
                        evidence_entry=artifact_gate.evidence_entry(
                            artifact_verify))
                if not artifact_verify["ok"]:
                    conn.commit()
                    raise ConflictError(
                        artifact_gate.failure_message(artifact_verify))

        if step["run_id"]:
            # CAS 仅活跃态通过；commit=False 保持外层 BEGIN IMMEDIATE 的原子性。
            runs_service.set_status(
                conn, step["run_id"], "completed", ended_at=now,
                from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False)

        if approve:
            workflow_state.transition_step(
                conn, wid, step_id, "approved",
                from_statuses=("running", "submitted"),
                # H9: a successful approval ends the reject streak; a later
                # reject must not inherit an old count and escalate early.
                fields={"ended_at": now, "rework_count": 0},
                expressions=(("feedback=COALESCE(?, feedback)", (feedback,)),),
                now=now)
            _step_activity(conn, wf["task_id"], step["role_slug"], step,
                           "approved", feedback or None)
            decision_reasons = reasons
            if is_human and approval_triggers:
                decision_reasons = sorted(
                    set(reasons or []) | set(approval_triggers))
            reviews.record_decision(
                conn, wf, step, actor_type="human" if role == "human" else "role",
                actor=role or step["role_slug"], decision="approve",
                feedback=feedback or note, reasons=decision_reasons,
                packet_id=packet_id,
                override_reason=override_reason or (
                    feedback if role == "human"
                    and (authority != "human" or approval_triggers) else None),
                verdicts=built_verdicts,
                commit=False,
            )
            if acceptance_result is not None:
                ledger.emit_audit(
                    conn, role_slug=role or "human", task_id=wf["task_id"],
                    action="workflow.acceptance",
                    payload=jdumps({
                        "task_id": wf["task_id"],
                        "workflow_id": wid,
                        "execution_no": wf.get("execution_no"),
                        "step_id": step_id,
                        "packet_id": packet.get("id") if packet else None,
                        "actor": role,
                        "actor_type": "human",
                        "authority": authority,
                        "readiness": acceptance_result,
                        "feedback": feedback,
                        "timestamp": now,
                    }),
                    now=now)
            leases.release(conn, step.get("lease_id"), commit=False)
            conn.commit()
            record_slice_completion(conn, wf, step, step.get("role_slug") or role or "system")
            _finalize_if_done(conn, wid, actor=role)
            return get_workflow(conn, wid)  # type: ignore[return-value]

        provided_targets = rework_closure.normalize_targets(rework_targets)
        criteria = (rework_closure.normalize_criteria(acceptance_criteria)
                    or rework_closure.default_acceptance(step))
        default_targets = [str(x) for x in (step.get("on_reject") or [])]
        targets = provided_targets or default_targets
        allowed_targets = _upstream_ids(wf["steps"], step)
        allowed_targets |= set(default_targets)
        for target in targets:
            if target not in allowed_targets:
                raise ConflictError(
                    f"rework target {target} is not an upstream step of "
                    f"decision {step_id}")

        count = int(step.get("rework_count") or 0)
        max_rework = int(step.get("max_rework") or 0)
        # -1 = 不限：一直自动打回返工，不升级人工。
        if max_rework != UNLIMITED_REWORK and count >= max_rework:
            workflow_state.transition_step(
                conn, wid, step_id, "failed",
                from_statuses=("running", "submitted"),
                fields={"feedback": note, "failure_reason": "rework_exhausted",
                        "ended_at": now}, now=now)
            _step_activity(conn, wf["task_id"], step["role_slug"], step,
                           "rework_exhausted", note)
            from . import roles as roles_service
            sender = roles_service.notification_sender(
                conn, wf["task_id"], wf.get("created_by"))
            task_row = conn.execute(
                "SELECT title FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
            task_title = (task_row["title"] if task_row else "") or "当前任务"
            message = (
                f"任务「{task_title}」的决策步骤「{step['title']}」"
                f"已超过最大重做次数（{max_rework} 次），需要你决定："
                "继续返工、调整步骤或终止任务。继续返工会按现有工作流 "
                "再跑一轮；调整步骤需要修改工作流；终止任务会停止后续步骤。"
                f"最近反馈：{note}")
            ledger.emit_activity(
                conn, task_id=wf["task_id"],
                role_slug=sender,
                kind="mention",
                payload=jdumps(payload_with_intent(
                    {
                        "target": "human",
                        "message": message,
                        "event": "rework_exhausted",
                        "workflow_id": wid,
                        "step_id": step_id,
                    },
                    target="human", message=message, event="rework_exhausted")),
                now=now)
            reviews.record_decision(
                conn, wf, step, actor_type="human" if role == "human" else "role",
                actor=role or step["role_slug"], decision="escalate",
                feedback=note, reasons=["rework_exhausted"], packet_id=packet_id,
                commit=False,
            )
            leases.release(conn, step.get("lease_id"), commit=False)
            conn.commit()
            return get_workflow(conn, wid)  # type: ignore[return-value]

        count += 1
        by_id = {s["step_id"]: s for s in wf["steps"]}
        # H9: reset the full affected upstream closure synchronously. The
        # decision step itself is excluded and settled below (pending for the
        # next round, or failed when the escalation threshold is reached).
        reset_ids = _reset_rework_steps(
            conn, wf, by_id, targets, note, now, exclude={step_id})
        for tid in targets:
            target = by_id.get(tid) or {}
            slice_decisions.cancel_for_slice(
                conn, wid, tid, reason="slice_rework")
            leases.release(conn, target.get("lease_id"), commit=False)
            target_role = target.get("role_slug") or ""
            if target_role:
                ledger.emit_activity(
                    conn, task_id=wf["task_id"],
                    role_slug=step["role_slug"],
                    kind="mention",
                    payload=jdumps({
                        "target": target_role,
                        "message": f"决策打回步骤「{target.get('title', tid)}」：{note}",
                    }),
                    now=now)
        escalate = rework_closure.should_escalate(count)
        if escalate:
            # Stop the automatic reject -> rework loop: keep the step failed
            # until a human chooses continue/adjust/terminate.
            workflow_state.transition_step(
                conn, wid, step_id, "failed",
                from_statuses=("running", "submitted"),
                fields={"run_id": None, "started_at": None, "ended_at": now,
                        "summary": None, "feedback": note,
                        "failure_reason": "rework_escalated",
                        "rework_count": count, "lease_id": None,
                        "fence_token": 0}, now=now)
            _step_activity(conn, wf["task_id"], step["role_slug"], step,
                           "rework_escalated", note,
                           extra={"rework_count": count})
        else:
            workflow_state.reset_step(
                conn, wid, step_id, from_statuses=("running", "submitted"),
                fields={"run_id": None, "started_at": None, "ended_at": None,
                        "summary": None, "feedback": note,
                        "rework_count": count, "lease_id": None,
                        "fence_token": 0}, now=now)
            _step_activity(conn, wf["task_id"], step["role_slug"], step,
                           "rework", note, extra={"rework_count": count})
        slice_decisions.cancel_for_slice(
            conn, wid, step_id, reason="slice_rework")
        reviews.record_decision(
            conn, wf, step, actor_type="human" if role == "human" else "role",
            actor=role or step["role_slug"], decision="reject", feedback=note,
            rework_targets=sorted(reset_ids) if reset_ids else targets,
            acceptance_criteria=criteria,
            reasons=reasons, packet_id=packet_id, override_reason=override_reason,
            verdicts=built_verdicts, commit=False,
        )
        if escalate:
            escalated_step = next(
                (s for s in wf["steps"] if s["step_id"] == step_id), step)
            rework_closure.record_step_escalation(
                conn, wf, {**escalated_step, "status": "failed",
                           "failure_reason": "rework_escalated",
                           "rework_count": count},
                count=count, actor=role or step["role_slug"], now=now)
        leases.release(conn, step.get("lease_id"), commit=False)
        conn.commit()
        return get_workflow(conn, wid)  # type: ignore[return-value]
    except BaseException:
        conn.rollback()
        raise


def escalate_step(conn: sqlite3.Connection, wid: str, step_id: str, role: str | None,
                  reason: str, triggers: list[str] | None = None,
                  proposed_decision: str | None = None,
                  proposed_feedback: str | None = None,
                  run_id: str | None = None) -> dict:
    """AI decider escalates to a human; the packet stays open for human decision."""
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        return _escalate_step_locked(
            conn, wid, step_id, role, reason, triggers,
            proposed_decision, proposed_feedback, run_id)


def _escalate_step_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                          role: str | None, reason: str,
                          triggers: list[str] | None = None,
                          proposed_decision: str | None = None,
                          proposed_feedback: str | None = None,
                          run_id: str | None = None) -> dict:
    from . import runs as runs_service

    now = now_iso()
    wf = get_workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    if wf.get("status") != "running":
        raise ConflictError(
            f"workflow {wid} is {wf.get('status')}; cannot escalate a step")
    step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
    if step is None:
        raise LookupError(step_id)
    _assert_current_run(step, run_id)
    if step["status"] == "running":
        leases.assert_step(conn, step, run_id)
    if step.get("kind") != "decision":
        raise ConflictError(f"step {step_id} is not a decision step")
    if role and role != "human" and role != step["role_slug"]:
        raise PermissionError(f"role {role} cannot escalate step {step_id}")
    if step["status"] not in ("running", "submitted"):
        raise ConflictError(f"step {step_id} is {step['status']}, expected running")
    if not (reason or "").strip():
        raise ConflictError("escalation reason is required")
    packet = reviews.ensure_packet(
        conn, wf, step, created_by=role or "system", commit=False)
    triggers = sorted(set(triggers or []) | set(
        reviews.escalation_triggers(
            step, packet, conn=conn, task_id=wf["task_id"],
            run_id=step.get("run_id"))))
    if step["run_id"]:
        runs_service.set_status(
            conn, step["run_id"], "completed", ended_at=now,
            from_statuses=("created", "projecting", "running", "suspended"))
    # CAS：决策步骤只能从 running/submitted 升级为 submitted；已 approve 的步骤
    # 不能被并发的 escalate 覆盖回待审。
    escalated = workflow_state.transition_step(
        conn, wid, step_id, "submitted",
        from_statuses=("running", "submitted"),
        fields={"submitted_at": now, "feedback": reason}, now=now)
    if not escalated:
        raise ConflictError(
            f"step {step_id} state changed while escalating; refresh and retry")
    _step_activity(conn, wf["task_id"], role or step["role_slug"], step,
                   "escalated", reason, extra={"triggers": triggers or []})
    reviews.record_escalation(
        conn, wf, step, actor=role or step["role_slug"], reason=reason,
        triggers=triggers, proposed_decision=proposed_decision,
        proposed_feedback=proposed_feedback, commit=False)
    leases.release(conn, step.get("lease_id"), commit=False)
    conn.commit()
    return get_workflow(conn, wid)  # type: ignore[return-value]


def _upstream_ids(steps: list[dict], step: dict) -> set[str]:
    """Transitive dependencies (ancestors) of a step."""
    by_id = {s["step_id"]: s for s in steps}
    out: set[str] = set()
    stack = [str(x) for x in (step.get("depends_on") or [])]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(
            str(x) for x in (by_id.get(cur, {}).get("depends_on") or []))
    return out


def _reset_rework_steps(conn: sqlite3.Connection, wf: dict, by_id: dict,
                        targets: list[str] | set[str], feedback: str | None,
                        now: str, *, exclude: set[str] | None = None) -> set[str]:
    """复用 reject-to-ancestor 重置：目标与其下游闭包回到 pending。

    replan 与人工驳回共用这套语义，避免出现第二套状态族。``exclude`` 用于
    排除正在做决策、需要由调用方单独收口的步骤（decision 步骤本身）。
    """
    reset_ids = set(targets) | _transitive_downstream(wf["steps"], set(targets))
    reset_ids -= set(exclude or ())
    for sid in reset_ids:
        target_step = by_id.get(sid) or {}
        status = target_step.get("status") or "unknown"
        if status == "running" or (
                status == "pending" and (
                    target_step.get("run_id") or target_step.get("lease_id"))):
            raise ConflictError(
                f"rework target {sid} is running or being dispatched; "
                "wait for it to finish")
        if status not in ("pending", "submitted", "approved", "failed",
                          "rejected"):
            continue
        if status == "pending":
            continue
        workflow_state.reset_step(
            conn, wf["id"], sid,
            from_statuses=("submitted", "approved", "failed", "rejected"),
            allow_terminal_source=True,
            fields={"run_id": None, "started_at": None, "ended_at": None,
                    "summary": None, "failure_reason": None, "recovery_count": 0,
                    "next_retry_at": None, "nudge_count": 0, "last_nudge_at": None,
                    "lease_id": None, "fence_token": 0},
            expressions=(("feedback=COALESCE(?, feedback)", (feedback,)),),
            now=now)
        conn.execute(
            "UPDATE gate_packets SET status='superseded' "
            "WHERE workflow_id=? AND step_id=? "
            "AND status IN ('pending_human','pending_ai')",
            (wf["id"], sid))
        if target_step.get("kind") == "plan_slices":
            # 计划被驳回：清空 plan_json 与 packet 指针，角色可重新提交。
            workflow_state.clear_step_plan(conn, wf["id"], sid)
    return reset_ids


def review_step(conn: sqlite3.Connection, wid: str, step_id: str, approve: bool,
                feedback: str | None = None,
                reasons: list[str] | None = None,
                rework_targets: list[str] | None = None,
                packet_id: str | None = None,
                override_reason: str | None = None,
                acknowledge_stale: bool = False,
                acceptance_criteria: list[str] | None = None) -> dict:
    """人工审核 gate 步骤：通过则解锁下游；驳回则回到 pending 等待角色重做。

    驳回时可指定返工范围（当前步骤或任意上游祖先）；默认只重做当前步骤。
    返工范围会扩展到下游闭包，避免 approved 步骤依赖 pending 步骤。
    """
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    prepared_artifact = None
    if (getattr(config, "WORKFLOW_LOCK_PREPARE_OUTSIDE", True)
            and approve and wf is not None):
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is not None:
            prepared_artifact = _prepare_artifact_verification(conn, wf, step)
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0,
            operation="review_step"):
        return _review_step_locked(
            conn, wid, step_id, approve, feedback, reasons, rework_targets,
            packet_id, override_reason, acknowledge_stale,
            prepared_artifact=prepared_artifact,
            acceptance_criteria=acceptance_criteria)


def _review_step_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                        approve: bool,
                        feedback: str | None = None,
                        reasons: list[str] | None = None,
                        rework_targets: list[str] | None = None,
                        packet_id: str | None = None,
                        override_reason: str | None = None,
                        acknowledge_stale: bool = False,
                        prepared_artifact: dict | None = None,
                        acceptance_criteria: list[str] | None = None) -> dict:
    conn.execute("BEGIN IMMEDIATE")
    try:
        wf = get_workflow(conn, wid)
        if wf is None:
            raise LookupError(wid)
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is None:
            raise LookupError(step_id)
        if step.get("kind") == "decision":
            raise ConflictError(
                "decision steps are decided by their role, not a human gate")
        if step["status"] != "submitted":
            raise ConflictError(
                f"step {step_id} is {step['status']}, expected submitted")
        targets = sorted({step_id, *[str(x) for x in (rework_targets or [])]})
        by_id = {s["step_id"]: s for s in wf["steps"]}
        is_plan_gate = step.get("kind") == "plan_slices"
        if not approve:
            ancestors: set[str] = set()
            stack = [str(x) for x in step.get("depends_on") or []]
            while stack:
                cur = stack.pop()
                if cur in ancestors:
                    continue
                ancestors.add(cur)
                stack.extend(
                    str(x) for x in (by_id.get(cur, {}).get("depends_on") or []))
            allowed = ancestors | {step_id}
            for target in targets:
                if target not in allowed:
                    raise ConflictError(
                        f"rework target {target} is not an ancestor of step {step_id}")
                # 已展开的 plan_slices 步骤不能被更宽范围的返工重置；只有 plan 门
                # 自身（尚未展开）可以在驳回时回到 pending 等待重新提交。
                if ((by_id.get(target) or {}).get("kind") == "plan_slices"
                        and target != step_id):
                    raise ConflictError(
                        f"rework target {target} is a plan_slices step and "
                        "cannot be reset")

        packet = reviews.ensure_packet(
            conn, wf, step, created_by="human", commit=False)
        latest = reviews.latest_packet(conn, wid, step_id)
        if packet_id and (latest is None or latest["id"] != packet_id):
            raise ConflictError("packet_superseded: refresh the review packet")
        if approve:
            # #33 审批时按共享分支复验产物：分支/commit/指纹不匹配则阻止通过，
            # 并把本次复验结果作为证据记录进步骤与评审包。复验通常已在全局
            # 锁外完成，锁内仅在产物 spec 变化时重跑。
            from . import artifact_gate
            artifact_verify = _resolve_artifact_verification(
                conn, wf, step, prepared_artifact)
            if artifact_verify is not None:
                artifact_gate.apply_verification(
                    conn, wid, step_id, artifact_verify)
                if packet:
                    reviews.set_packet_artifact(
                        conn, packet["id"],
                        artifact_gate.bundle(
                            step.get("artifact"), artifact_verify),
                        evidence_entry=artifact_gate.evidence_entry(
                            artifact_verify))
                if not artifact_verify["ok"]:
                    conn.commit()
                    raise ConflictError(
                        artifact_gate.failure_message(artifact_verify))
        if approve and reviews.packet_has_stale_evidence(packet) \
                and not acknowledge_stale and not override_reason:
            raise ConflictError(
                "evidence_stale: acknowledge stale evidence or refresh the packet")
        if approve and is_plan_gate:
            from .workflow_definition import (
                build_cycle_plan_review, build_plan_review)
            plan = jloads(step.get("plan_json") or "{}", {})
            if not isinstance(plan, dict):
                raise ConflictError(
                    "plan_gate_blocked: plan is missing a `slices` or `cycles` list")
            if isinstance(plan.get("slices"), list):
                review = build_plan_review(conn, wf, plan)
            elif isinstance(plan.get("cycles"), list):
                review = build_cycle_plan_review(conn, wf, plan["cycles"])
            else:
                raise ConflictError(
                    "plan_gate_blocked: plan is missing a `slices` or `cycles` list")
            if review["blocking"]:
                raise ConflictError(
                    "plan_gate_blocked: " + "; ".join(review["blocking"]))

        now = now_iso()
        reset_ids: set[str] = set()
        criteria = (rework_closure.normalize_criteria(acceptance_criteria)
                    or rework_closure.default_acceptance(step))
        count = int(step.get("rework_count") or 0)
        escalate = False
        if approve:
            approved = workflow_state.transition_step(
                conn, wid, step_id, "approved", from_statuses=("submitted",),
                # H9: clear the consecutive-reject counter on approval.
                fields={"ended_at": now, "rework_count": 0},
                expressions=(("feedback=COALESCE(?, feedback)", (feedback,)),),
                now=now)
            if not approved:
                raise ConflictError(
                    f"step {step_id} state changed; refresh before reviewing")
            if is_plan_gate:
                # 人工批准后才展开切片并改挂下游依赖。
                from .workflow_definition import expand_approved_plan
                expand_approved_plan(conn, wf, step, now)
            _step_activity(conn, wf["task_id"], "human", step, "approved",
                           feedback or step.get("summary"))
            rework_closure.resolve_step_escalation(
                conn, wid, step_id, by="human",
                note="gate approved", now=now)
        else:
            count += 1
            reset_ids = _reset_rework_steps(
                conn, wf, by_id, targets, feedback, now)
            workflow_state.update_step_fields(
                conn, wid, step_id, {"rework_count": count}, now=now)
            escalate = rework_closure.should_escalate(count)
            if escalate:
                # H9: stop the human reject -> rework loop at the threshold.
                workflow_state.transition_step(
                    conn, wid, step_id, "failed",
                    from_statuses=("pending", "submitted"),
                    fields={"ended_at": now,
                            "failure_reason": "rework_escalated",
                            "feedback": feedback}, now=now)
                _step_activity(
                    conn, wf["task_id"], "human", step, "rework_escalated",
                    feedback or "返工次数达到阈值，升级人工决策",
                    extra={"rework_count": count})
            else:
                _step_activity(conn, wf["task_id"], "human", step, "rejected",
                               feedback or "请按评审意见修改后重新提交")
                rework_closure.resolve_step_escalation(
                    conn, wid, step_id, by="human",
                    note="gate rejected before threshold", now=now)
        reviews.record_decision(
            conn, wf, step, actor_type="human", actor="human",
            decision="approve" if approve else "reject",
            feedback=feedback, reasons=reasons,
            rework_targets=[] if approve else sorted(reset_ids),
            acceptance_criteria=[] if approve else criteria,
            packet_id=packet_id or (packet.get("id") if packet else None),
            override_reason=override_reason, commit=False,
        )
        if escalate:
            rework_closure.record_step_escalation(
                conn, wf, {**step, "status": "failed",
                           "failure_reason": "rework_escalated",
                           "rework_count": count, "feedback": feedback},
                count=count, actor="human", now=now)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    if approve:
        record_slice_completion(conn, wf, step, step.get("role_slug") or "system")
    if not approve:
        for target in targets:
            target_step = by_id.get(target) or {}
            if target != step_id and target_step.get("role_slug"):
                _mention(
                    conn, wf["task_id"], target_step["role_slug"],
                    f"评审驳回，需重做步骤「{target_step.get('title', target)}」："
                    f"{feedback or '请按评审意见修改后重新提交'}。")
        _mention(
            conn, wf["task_id"], step["role_slug"],
            f"步骤「{step['title']}」被驳回：{feedback or '请按评审意见修改后重新提交'}。")
        try:
            from . import experience_capture
            experience_capture.capture_rework(
                conn, wf["task_id"], workflow_id=wid, step_id=step_id,
                feedback=feedback, actor="human")
        except Exception:  # noqa: BLE001 —— 捕获失败不影响评审
            pass
        try:
            from . import rsi as rsi_service
            rsi_service.observe_rework(
                conn, wf["task_id"], role=step.get("role_slug"),
                step_id=step_id, feedback=feedback)
        except Exception:  # noqa: BLE001 —— RSI 观测失败不影响评审
            pass
    _finalize_if_done(conn, wid)
    return get_workflow(conn, wid)  # type: ignore[return-value]


# ---- 显式 replan 与弱化检测（v1.62 #10）------------------------------------

def _step_cycle(step: dict) -> str:
    """步骤所属 cycle：cycle_key 为权威字段，旧定义/旧行回退 slice_key。"""
    return str(step.get("cycle_key") or "").strip()


def _slice_scope_step(wf: dict, step: dict) -> dict:
    """把任意切片步骤解析为该切片的 scope 步骤。"""
    slice_key = _step_cycle(step)
    if not slice_key:
        raise ConflictError("replan requires a slice step")
    scope = next(
        (s for s in wf["steps"]
         if _step_cycle(s) == slice_key
         and str(s.get("step_id") or "").endswith(".scope")), None)
    if scope is None:
        raise ConflictError(f"slice {slice_key} has no scope step")
    return scope


def _replan_record(scope: dict) -> dict:
    record = scope.get("slice_replan")
    return record if isinstance(record, dict) else {}


def _red_evidence_ids(conn: sqlite3.Connection, wf: dict, slice_key: str,
                      red_evidence) -> tuple[list[str], list[str]]:
    """校验新红证据只来自引擎检查作业；返回 (覆盖的检查 id, 作业 id)。"""
    if not red_evidence:
        return [], []
    from . import sandbox as job_service
    if isinstance(red_evidence, str):
        raw_items = [red_evidence]
    elif isinstance(red_evidence, list):
        raw_items = red_evidence
    elif isinstance(red_evidence, dict):
        raw_items = [x for value in red_evidence.values()
                     for x in (value if isinstance(value, list) else [value])
                     if x]
    else:
        raise ConflictError("red_evidence must be a list of check-run ids")
    covered: set[str] = set()
    job_ids: list[str] = []
    for raw in raw_items:
        job_id = str(raw or "").strip()
        if not job_id:
            continue
        job = job_service.get_job(conn, job_id)
        if job is None or job.get("kind") != "check":
            raise ConflictError(
                f"red_evidence_invalid: {job_id} is not an engine check run")
        spec = job.get("spec") or {}
        ref = spec.get("lock_ref") if isinstance(spec, dict) else None
        if not isinstance(ref, dict):
            ref = spec.get("green_ref") if isinstance(spec, dict) else None
        if not isinstance(ref, dict) or str(ref.get("workflow_id")) != str(wf["id"]):
            raise ConflictError(
                f"red_evidence_invalid: {job_id} belongs to another workflow")
        if str(ref.get("slice_key") or slice_key) != str(slice_key):
            raise ConflictError(
                f"red_evidence_invalid: {job_id} belongs to another slice")
        result = job.get("check_result") or {}
        if (str(job.get("status")) in ("queued", "running", "waiting_approval")
                or result.get("classification") not in
                ("valid_red", "trivial_red")):
            raise ConflictError(
                f"red_evidence_invalid: {job_id} is not a valid red run")
        check_id = str(result.get("check_id") or "")
        step_id = str(ref.get("step_id") or ref.get("scope_step_id") or "")
        if step_id and check_id.startswith(step_id + "."):
            covered.add(check_id[len(step_id) + 1:])
        job_ids.append(job_id)
    return sorted(covered), job_ids


def _cancel_slice_check_jobs(conn: sqlite3.Connection, wid: str,
                             scope_step_id: str, slice_key: str,
                             now: str) -> None:
    """作废未完成的红/绿跑，避免 replan 后旧证据被 worker 继续写回。"""
    active = job_status.sql_list(job_status.ACTIVE_JOB_STATUSES)
    rows = conn.execute(
        "SELECT id, spec_json, status, native_job_id FROM sandbox_jobs "
        f"WHERE kind='check' AND status IN ({active})").fetchall()
    for row in rows:
        try:
            spec = jloads(row["spec_json"] or "{}", {})
        except (TypeError, ValueError):
            continue
        ref = spec.get("lock_ref") if isinstance(spec, dict) else None
        if not isinstance(ref, dict):
            ref = spec.get("green_ref") if isinstance(spec, dict) else None
        if not isinstance(ref, dict):
            continue
        if str(ref.get("workflow_id") or "") != str(wid):
            continue
        if (str(ref.get("step_id") or ref.get("scope_step_id") or "")
                != str(scope_step_id)
                and str(ref.get("slice_key") or "") != str(slice_key)):
            continue
        # 仍在跑的作业先杀 runner；DB 归属由本函数在 replan 事务内统一落库。
        if row["status"] == job_status.RUNNING:
            try:
                from . import sandbox as sandbox_service
                sandbox_service.kill_job_runner(dict(row))
            except Exception:  # noqa: BLE001 —— 杀不掉也要落取消状态
                pass
        conn.execute(
            "UPDATE sandbox_jobs SET status=?, failure_reason='replanned', "
            f"finished_at=?, updated_at=? WHERE id=? AND status IN ({active})",
            (job_status.CANCELED, now, now, row["id"]))


def replan_slice(conn: sqlite3.Connection, wid: str, step_id: str,
                 role: str | None, reason: str, *,
                 new_spec: dict | None = None,
                 red_evidence=None,
                 actor_is_human: bool | None = None,
                 approve: bool = False) -> dict:
    """显式 replan：重开切片 scope 与下游，记录原因与新旧 spec 哈希。

    - 复用 reject-to-ancestor 重置，不新增 workflow 状态族；
    - 每片最多 1 次，第二次必须由 human 执行；
    - 删除检查 / 降为 manual / 修改断言但没有新红证据 → 必须由 human 执行；
    - scope 重新提交后引擎会重建锁定集合并重跑红校验。
    """
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        return _replan_slice_locked(
            conn, wid, step_id, role, reason, new_spec=new_spec,
            red_evidence=red_evidence, approve=approve,
            actor_is_human=(role == "human" if actor_is_human is None
                            else actor_is_human))


def _replan_slice_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                         role: str | None, reason: str, *,
                         new_spec: dict | None,
                         red_evidence,
                         actor_is_human: bool,
                         approve: bool = False) -> dict:
    from . import slice_spec as slice_spec_service

    # approve 只能由 human 身份使用：角色不能通过请求体自批弱化或第二次 replan。
    if approve and not actor_is_human:
        raise PermissionError(
            "replan approve requires human identity; roles cannot self-approve "
            "a weakening or repeated replan")
    reason = (reason or "").strip()
    if not reason:
        raise ConflictError("replan_reason_required: a replan must record a reason")
    conn.execute("BEGIN IMMEDIATE")
    try:
        wf = get_workflow(conn, wid)
        if wf is None:
            raise LookupError(wid)
        if wf.get("status") != "running":
            raise ConflictError(
                f"workflow {wid} is {wf.get('status')}; cannot replan")
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is None:
            raise LookupError(step_id)
        participant_roles = {str(s.get("role_slug") or "") for s in wf["steps"]}
        if role and role != "human" and role not in participant_roles:
            raise PermissionError(
                f"role {role} is not a participant of workflow {wid}")
        scope = _slice_scope_step(wf, step)
        old_spec = scope.get("slice_spec") or {}
        if not isinstance(old_spec, dict) or not old_spec:
            raise ConflictError(
                "replan_no_slice_spec: the slice has no locked spec to replan")
        old_hash = slice_spec_service.spec_hash(old_spec)

        parsed_new = None
        if new_spec is not None:
            try:
                parsed_new = slice_spec_service.parse_slice_spec(new_spec)
            except slice_spec_service.SliceSpecError as exc:
                raise ConflictError(f"slice_spec_invalid: {exc}") from exc
            violations = slice_spec_service.lock_violations(parsed_new)
            if violations:
                raise ConflictError(
                    f"slice_spec_unlockable: {violations[0]}")
        baseline_spec = parsed_new if parsed_new is not None else old_spec
        new_hash = slice_spec_service.spec_hash(baseline_spec)

        covered, job_ids = _red_evidence_ids(
            conn, wf, _step_cycle(scope), red_evidence)
        weakening = (slice_spec_service.weakening_diff(
            old_spec, baseline_spec, red_evidence=covered)
            if parsed_new is not None else [])

        record = _replan_record(scope)
        count = int(record.get("count") or 0)
        now = now_iso()
        if not actor_is_human and (weakening or count >= 1):
            code = ("replan_weakening_requires_human" if weakening
                    else "replan_limit_escalated")
            detail = ("; ".join(f"{w['id']}:{w['type']}" for w in weakening)
                      if weakening else f"slice already replanned {count} time(s)")
            # 先咨询打断必要性并 shadow 记录（同事务，不额外 commit）。弱化是
            # 正式人工门禁：hint 标 irreversible 且不提供恢复候选，永不被降级。
            hints: dict = {}
            if weakening:
                hints["irreversible"] = True
            elif "reversible" in scope:
                hints["irreversible"] = not bool(scope.get("reversible"))
            interrupt_request = interrupt_policy.InterruptRequest(
                task_id=wf["task_id"],
                producer="workflow_review.replan_slice",
                kind=interrupt_policy.InterruptKind.REPLAN,
                requested_strength=interrupt_policy.InterruptStrength.ASK,
                workflow_id=wid,
                slice_id=_step_cycle(scope),
                step_id=scope["step_id"],
                message=reason,
                hints=hints,
                recovery_candidates=(
                    () if weakening
                    else (interrupt_policy.RecoveryAction.RETRY,)),
            )
            decision = interrupt_policy.evaluate_interrupt(
                conn, interrupt_request)
            interrupt_policy.record_interrupt_decision(
                conn, interrupt_request, decision)
            if getattr(config, "INTERRUPT_POLICY_REPLAN_ENFORCE", False):
                error = interrupt_policy.local_recovery_error(
                    decision, prefix="replan_local_recovery",
                    suffix=f"{scope['step_id']} instead of a human replan")
                if error is not None:
                    conn.commit()
                    raise error
            # 事件名刻意不含 replan：检查台账只把真正应用的 replan 计入指标，
            # 升级人工的尝试单独审计，不虚增 replan 次数。
            ledger.emit(
                conn, "slice.human_approval_required",
                task_id=wf["task_id"], workflow_id=wid,
                execution_no=wf.get("execution_no"),
                step_id=scope["step_id"], slice_key=_step_cycle(scope),
                actor_type="role", actor=role or "unknown",
                payload={"action": "replan", "reason": reason,
                         "old_spec_hash": old_hash,
                         "new_spec_hash": new_hash, "weakening": weakening,
                         "count": count, "code": code},
                mirror_audit=True, audit_action="slice.human_approval_required")
            conn.commit()
            _mention(
                conn, wf["task_id"], "human",
                f"切片「{scope.get('slice_key')}」请求 replan 但需要人工批准"
                f"（{code}）：{reason}。原因：{detail}。",
                context=MentionContext.REPLAN_APPROVAL)
            raise ConflictError(
                f"{code}: {detail}; a human must approve this replan")

        by_id = {s["step_id"]: s for s in wf["steps"]}
        reset_ids = _reset_rework_steps(
            conn, wf, by_id, {scope["step_id"]}, reason, now)
        # H9 adjust-scope path: the human replanned the affected slices.
        rework_closure.resolve_step_escalations(
            conn, wid, reset_ids, by="human", note="slice_replanned", now=now)
        rework_closure.resolve_task_escalation(
            conn, str(wf["task_id"]), by="human", note="slice_replanned",
            now=now)
        # 旧锁定集合与未完成检查作业全部作废；重新提交 scope 时重建并重跑红校验。
        workflow_state.clear_slice_lock(conn, wid, scope["step_id"])
        _cancel_slice_check_jobs(
            conn, wid, scope["step_id"], _step_cycle(scope), now)

        updated = {
            "count": count + 1,
            "reason": reason,
            "old_spec_hash": old_hash,
            "new_spec_hash": new_hash,
            "weakening": weakening,
            "approved_by": "human" if actor_is_human else (role or "system"),
            "human_approved": bool(actor_is_human),
            "red_evidence": job_ids,
            "red_evidence_checks": covered,
            "baseline_spec": baseline_spec,
            "reset_steps": sorted(reset_ids),
            "replanned_at": now,
        }
        workflow_state.record_slice_replan(
            conn, wid, scope["step_id"], jdumps(updated), reason, now=now)
        _step_activity(
            conn, wf["task_id"], role or scope.get("role_slug"), scope,
            "replanned", reason,
            extra={"old_spec_hash": old_hash, "new_spec_hash": new_hash,
                   "weakening": weakening, "replan_count": count + 1})
        ledger.emit(
            conn, "slice.replanned",
            task_id=wf["task_id"], workflow_id=wid,
            execution_no=wf.get("execution_no"),
            step_id=scope["step_id"], slice_key=_step_cycle(scope),
            actor_type="human" if actor_is_human else "role",
            actor=role or "system",
            payload={"reason": reason, "old_spec_hash": old_hash,
                     "new_spec_hash": new_hash, "weakening": weakening,
                     "count": count + 1, "approved_by": updated["approved_by"],
                     "human_approved": bool(actor_is_human),
                     "red_evidence": job_ids},
            mirror_audit=True, audit_action="slice.replanned")
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    return get_workflow(conn, wid)  # type: ignore[return-value]


# 兼容命名：step 维度的 replan 入口。
replan_step = replan_slice


def gates(conn: sqlite3.Connection) -> list[dict]:
    """待人工审核的 gate 步骤（供收件箱聚合）。

    Detection is centralised in ``services.human_wait`` (#286); the kind scope
    preserves the original inbox/caller behaviour.
    """
    from . import human_wait
    return human_wait.submitted_gate_steps(
        conn, kinds=("task", "plan_slices"))


def task_requires_final_review(conn: sqlite3.Connection, task_id: str) -> bool:
    """唯一判决点：任务是否还需要任务级最终评审。

    仅当最新 workflow 已批准一个 ``accepts_task`` 步骤时返回 False（验收即完成）；
    开关关闭时恒为 True，保持旧行为。
    """
    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        return True
    latest = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if latest is None:
        return True
    wf = get_workflow(conn, latest["id"])
    if wf is None:
        return True
    for step in wf.get("steps") or []:
        if step.get("accepts_task") and step.get("status") == "approved":
            return False
    return True


def _complete_accepted_task(conn: sqlite3.Connection, task_id: str, *,
                            actor: str | None = None) -> bool:
    """验收步骤已批准：就绪则通过共享 side effects 把任务直接置为 done。"""
    from . import tasks as tasks_service
    readiness = evaluate_task_readiness(
        conn, task_id, ReadinessPhase.FINAL_REVIEW)
    if not readiness.ready:
        return False
    now = now_iso()
    moved = tasks_service.transition_task(
        conn, task_id, "done", from_statuses=("in_progress", "todo"),
        fields={"lease_expires_at": None, "review_rejected_at": None}, now=now)
    if not moved:
        return False
    conn.execute(
        "UPDATE task_role_claims SET status='approved', updated_at=? "
        "WHERE task_id=? AND status IN ('pending','working','claimed','submitted')",
        (now, task_id))
    conn.commit()
    tasks_service.complete_task_side_effects(
        conn, task_id, actor=actor, rsi_source="acceptance")
    return True


def _completed_after(value, since) -> bool:
    """``value`` is a valid timestamp strictly later than ``since``."""
    completed = parse_utc(value)
    rejected = parse_utc(since)
    return completed is not None and rejected is not None and completed > rejected


def _rework_completed_after_rejection(
        conn: sqlite3.Connection, task_id: str, rejected_at) -> bool:
    """返工是否在驳回之后再次完成（workflow done 或问题板 completed）。

    只看最新 workflow 的完成时间和问题板的 completed_at。两者都早于驳回时间
    表示返工尚未发生，不能用旧的完成状态把任务立刻弹回评审。
    """
    latest = conn.execute(
        "SELECT status, COALESCE(finished_at, updated_at) AS completed_at "
        "FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if (latest is not None and latest["status"] == "done"
            and _completed_after(latest["completed_at"], rejected_at)):
        return True
    board = conn.execute(
        "SELECT status, completed_at FROM task_finding_boards WHERE task_id=?",
        (task_id,)).fetchone()
    return (board is not None and board["status"] == "completed"
            and _completed_after(board["completed_at"], rejected_at))


def finalize_task_review_if_ready(conn: sqlite3.Connection, task_id: str,
                                  *, actor: str | None = None) -> bool:
    """任务收口：有已批准验收步骤则直接 done，否则推进到最终人工评审。

    幂等：任务已 in_review/done 或最新 workflow 尚未 done 时不做任何事。
    “是否需要任务级评审”只由 ``task_requires_final_review`` 决定，其它状态逻辑
    不重复该分支。
    最终评审驳回后，只有返工在驳回之后再次完成（最新 workflow done 或问题板
    completed）才清除 ``review_rejected_at``，允许任务重新进入评审。
    """
    if not task_requires_final_review(conn, task_id):
        return _complete_accepted_task(conn, task_id, actor=actor)
    if not evaluate_task_readiness(
            conn, task_id, ReadinessPhase.ENTER_REVIEW).ready:
        return False
    task = conn.execute(
        "SELECT title, issue_board_enabled, review_rejected_at FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if task is not None and task["review_rejected_at"]:
        if not _rework_completed_after_rejection(
                conn, task_id, task["review_rejected_at"]):
            return False
    now = now_iso()
    from . import tasks as tasks_service
    moved = tasks_service.transition_task(
        conn, task_id, "in_review",
        from_statuses=("in_progress", "todo"),
        # 返工完成后随状态迁移一起清除驳回标记（单写者：不绕过 transition）。
        fields={"lease_expires_at": None, "review_rejected_at": None}, now=now)
    if not moved:
        # 并发/重复收口：状态已变化，不再重复 @human。
        return False
    conn.commit()
    from . import roles as roles_service
    sender = roles_service.notification_sender(conn, task_id)
    title = (task["title"] if task else "") or "当前任务"
    board_note = ("问题板（安全发现清单）已就绪。"
                  if task and task["issue_board_enabled"] else "")
    _mention(conn, task_id, "human",
             f"任务「{title}」工作流全部步骤完成。{board_note}"
             "请打开任务会话核对最终产出与交付件清单，然后做最终评审：通过或驳回；"
             "驳回时请写明具体原因。",
             sender=sender,
             context=MentionContext.FINAL_REVIEW)
    conn.commit()
    return True


def _finalize_if_done(conn: sqlite3.Connection, wid: str,
                      *, actor: str | None = None) -> None:
    """所有步骤完成 → workflow done；问题板完成后再进入最终人工评审。

    读/写必须在同一把 task 生命周期锁和 BEGIN IMMEDIATE 内完成，并且 UPDATE
    带 status='running' 条件，避免与 external_nodes/restart 的收口竞态。
    """
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    with workflow_lifecycle_lock(conn, task_id, required=False) as acquired:
        if not acquired:
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            wf = get_workflow(conn, wid)
            if wf is None or wf["status"] != "running":
                conn.commit()
                return
            # loop header 由 slice 状态聚合收口，之后才能判定 workflow 全部完成。
            if reconcile_loop_headers(conn, wid):
                wf = get_workflow(conn, wid)
            if not all(s["status"] in STEP_DONE for s in wf["steps"]):
                conn.commit()
                return
            now = now_iso()
            if not workflow_state.transition_workflow(
                    conn, wid, "done", from_statuses=("running",),
                    fields={"finished_at": now}, now=now):
                conn.rollback()
                return
            ledger.emit(
                conn, "execution.finished", task_id=wf["task_id"], workflow_id=wid,
                execution_no=wf.get("execution_no"), actor_type="system",
                actor="workflow",
                payload={"steps": len(wf.get("steps") or [])},
            )
            dossier.persist(conn, wid, commit=False)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        try:
            if not finalize_task_review_if_ready(
                    conn, wf["task_id"], actor=actor):
                readiness = evaluate_task_readiness(
                    conn, wf["task_id"], ReadinessPhase.ENTER_REVIEW)
                blockers = readiness.blockers
                if (blockers
                        and blockers[0].code == "issue_board_not_completed"):
                    # 只有问题板未完成才给 reviewer 创建 findings run；其它原因
                    # （task 已 in_review/done、子任务未完成等）不能误派活。
                    # 用首个 blocker 判断以保留旧谓词的优先级：更高优先级的
                    # 阻塞（如 pending_child）存在时，即便问题板也未完成也不派活。
                    from . import findings as findings_service
                    from . import runs as runs_service
                    from . import tasks as tasks_service
                    reviewers = findings_service.reviewer_roles(conn, wf["task_id"])
                    for role in reviewers:
                        tasks_service.mention(
                            conn, wf["task_id"], "system", role,
                            "工作流已完成，但问题板尚未完成；请补齐 findings 并执行 "
                            "`anvil finding complete --task ... --summary ...`。")
                        runs_service.create_run(
                            conn, role, wf["task_id"],
                            prompt=("[anvil:findings] 工作流已完成，但问题板尚未完成。"
                                    "请补齐/复核 findings，冲突或遗漏要与其他角色确认；"
                                    "完成后执行 `anvil finding complete --task "
                                    "$ANVIL_TASK_ID --summary \"...\"`。"))
                    conn.commit()
        except Exception:  # noqa: BLE001 —— 收口已完成，findings 派发失败不回滚 done
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            logger.exception(
                "finalize findings reviewers failed workflow=%s", wid)
