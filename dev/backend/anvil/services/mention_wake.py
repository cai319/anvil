"""Role wake routing for mentions (extracted from the API layer).

The API used to own ``_wake_mentioned_role`` with a FastAPI ``Request``.  The
scheduler cannot import the API layer, so the routing/wake logic lives here and
both callers pass ``(orchestrator, db_path)`` explicitly.  This function only
routes and pumps; delivery state/backoff stays in :mod:`anvil.services.mentions`.
"""
from __future__ import annotations

import logging
import sqlite3

from .. import config
from ..util import jloads
from . import context_window_policy, context_router, ledger
from . import dispatch as dispatch_service
from . import findings as findings_service
from . import wait_catalog
from . import roles as roles_service
from . import runs as runs_service
from . import step_less_admission

logger = logging.getLogger("anvil.services.mention_wake")


def _record_outcome(sink: dict | None, **fields) -> None:
    if sink is not None:
        sink.clear()
        sink.update(fields)


def _pump_callback(orchestrator, db_path: str):
    if orchestrator is None:
        return None

    def _pump(run: dict, event: str):
        return orchestrator.pump(db_path, run["id"], event, {})

    return _pump


def _audit_route(conn: sqlite3.Connection, *, task_id: str, sender: str,
                 delivery_id: str | None, action: str, payload: dict) -> None:
    """Only repeat a delivery's routing audit if its decision changes."""
    try:
        previous = None
        if delivery_id:
            # 同一发送者的多条消息可能交错重试，按任务索引倒查这条投递的上次决策。
            payload = {**payload, "delivery_id": delivery_id}
            previous = conn.execute(
                "SELECT payload_json FROM audit WHERE task_id=? AND action=? "
                "AND role_slug IS ? AND json_valid(payload_json) "
                "AND json_extract(payload_json, '$.delivery_id')=? "
                "ORDER BY id DESC LIMIT 1",
                (task_id, action, sender, delivery_id)).fetchone()
        if previous is None or jloads(previous["payload_json"], {}) != payload:
            ledger.emit_audit(conn, role_slug=sender, task_id=task_id,
                              action=action, payload=payload)
        conn.commit()
    except Exception:  # noqa: BLE001 —— 审计失败不阻断唤醒
        pass


def wake_mentioned_role(conn: sqlite3.Connection, orchestrator, db_path: str,
                        task: dict, target: str, message: str, sender: str,
                        wf: dict | None, *,
                        source_slice_key: str | None = None,
                        source_run_id: str | None = None,
                        source_step_id: str | None = None,
                        request_id: str | None = None,
                        delivery_id: str | None = None,
                        explicit_mode: str | None = None,
                        outcome: dict | None = None,
                        source_context_address: dict | None = None,
                        target_context_address: dict | None = None,
                        reply_scope: str | None = None) -> bool:
    """Route and wake an @-mentioned role.

    Returns ``True`` when a run was woken/created (the outbox marks the
    delivery ``woken``) and ``False`` when nothing was woken (blocked target,
    review in progress, missing orchestrator) so the outbox can retry.
    """
    request_note = (
        f"\n\n请求编号：{request_id}；回复时使用 "
        f"`anvil task mention --request-id {request_id}`"
        if request_id else "")
    findings_mode = (
        bool(task.get("issue_board_enabled"))
        and target in findings_service.reviewer_roles(conn, task["id"])
        and findings_service.board_status(conn, task["id"]) == "in_progress")
    if findings_mode:
        from . import daemon as daemon_service
        decision = {
            "mode": "switch",
            "target_task_id": task["id"],
            "target_slice_key": None,
            "context_key": daemon_service.context_key(task["id"]),
            "current_context_key": None,
            "current_run_id": None,
            "reasons": ["findings_task_level"],
            "score": None,
            "confidence": "hard",
        }
    else:
        decision = context_router.route(
            conn, target_role=target, source_task_id=task["id"],
            source_slice_key=source_slice_key,
            source_step_id=source_step_id, source_run_id=source_run_id,
            action_kind="mention", message=message,
            explicit_mode=explicit_mode)
    # The synchronous API passes the delivery ID as its reply request ID.
    delivery_id = delivery_id or request_id
    _audit_route(
        conn, task_id=task["id"], sender=sender, delivery_id=delivery_id,
        action="context.routing",
        payload={"target": target, "message": message[:200],
                 "source_slice_key": source_slice_key,
                 "source_run_id": source_run_id, **decision})

    mode = decision.get("mode")
    # 人类/显式 dispatch 是明确意图，不受 Agent 自动路由开关限制；
    # 开关只控制 Agent 之间的自动升级。
    allow_dispatch = (
        config.DISPATCH_AUTO_FROM_MENTION
        or sender in (None, "human")
        or explicit_mode == "dispatch"
    )
    downgrade_reason = None
    if mode == "dispatch" and allow_dispatch:
        try:
            result = dispatch_service.create_dispatch(
                conn, source_task_id=task["id"], target_role=target,
                message=message, requester=sender,
                source_slice_key=source_slice_key,
                source_step_id=source_step_id,
                source_run_id=source_run_id,
                reason_code="auto_route",
                reason_json={"score": decision.get("score"),
                             "reasons": decision.get("reasons")},
            )
            run = result.get("run")
            if orchestrator and run and not result.get("reused"):
                try:
                    orchestrator.pump(db_path, run["id"], "wake", {})
                except Exception:  # noqa: BLE001
                    pass
            if run:
                _record_outcome(
                    outcome, status=("reused" if result.get("reused")
                                     else "created"),
                    run_id=run.get("id"), reused=bool(result.get("reused")))
            return bool(run or result.get("reused"))
        except dispatch_service.DispatchAdmissionDenied as exc:
            # Retain dispatch.suppressed and never bypass the gate via a reply run.
            try:
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
            _record_outcome(
                outcome, status="blocked", reason=str(exc),
                blocked_by=exc.admission.blocked_by, facts=exc.admission.facts)
            return False
        except dispatch_service.DispatchError as exc:
            # 其他派遣失败（深度/权限/去重冲突）退化为本任务内的回复 run。
            mode = "new_slice"
            downgrade_reason = f"dispatch_failed: {exc}"
    if mode == "dispatch":
        mode = "new_slice"
        downgrade_reason = downgrade_reason or "dispatch_disabled_by_config"
    if downgrade_reason:
        # 首条 context.routing 审计记录的是路由决策；补一条最终生效模式，避免审计
        # 一直停留在未执行的 "dispatch"。
        _audit_route(
            conn, task_id=task["id"], sender=sender, delivery_id=delivery_id,
            action="context.routing.downgraded",
            payload={"target": target, "original_mode": "dispatch",
                     "final_mode": mode, "reason": downgrade_reason,
                     "source_slice_key": source_slice_key,
                     "source_run_id": source_run_id})

    target_task_id = decision.get("target_task_id") or task["id"]
    target_slice = decision.get("target_slice_key")
    # 同 task 的 mention 优先落在当前 running step 的 run 上：否则一旦创建过
    # reply run，find_active_run 会持续选中最新的 reply run，步骤 run 永久 suspended。
    step_run = None
    if target_task_id == task["id"]:
        step_run = runs_service.find_running_step_run(
            conn, target_task_id, target, slice_key=target_slice)
    active = step_run or runs_service.find_active_run(
        conn, target_task_id, target, slice_key=target_slice)
    if active and step_less_admission.unusable_idle_reply(conn, active):
        active = None
    using_step_run = active is step_run and step_run is not None
    pump = _pump_callback(orchestrator, db_path)
    if active:
        status = str(active.get("status") or "")
        active_id = active["id"]
        if status == "suspended":
            # 挂起等待下一条消息：resume 现有 run，复用该上下文。
            # 但若该 run 正在等待人工（稳定 @human 锚点 / pending 决策），
            # 非人类 mention 不能借 resume 绕过 HITL：保留 wake_note 并继续等待，
            # 等人工回复后由人工路径唤醒。显式 human 回复/mention 仍可 resume。
            if (sender not in (None, "human")
                    and wait_catalog.run_wait_fact(conn, active).waiting_for_human):
                waiting_note = (
                    f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                    f"{request_note}\n\n"
                    "（该 run 正在等待人工确认，消息已保留；人工处理后继续。）")
                step_less_admission.admit_and_wake(
                    conn,
                    step_less_admission.AdmissionRequest(
                        task_id=target_task_id, role_slug=target, task=task,
                        stage=active.get("stage"),
                        surface="mention.waiting_human",
                        existing_run=active,
                        deferred_reason="target_waiting_human",
                        wake_note=waiting_note,
                        outcome_sink=outcome,
                    ),
                )
                return True
            hidden = (
                target_task_id != task["id"]
                or (source_slice_key is not None
                    and source_slice_key != target_slice))
            hidden_note = None
            if hidden:
                # 跨 task/跨切片的 mention 不在目标 run 的 transcript 里；
                # 用一次性 wake_note 把请求本身带过去。
                hidden_note = (
                    f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                    f"{request_note}\n\n"
                    "请在本上下文处理该请求；处理完按系统回切提示返回原上下文。")
            elif active.get("stage") == context_window_policy.REPLY_STAGE:
                # Cold delivery renders the original envelope, not the queued
                # transcript. Carry the new turn separately on warm wakes too.
                hidden_note = f"来源任务 {task['id']} 的 {sender} @你：\n{message}{request_note}"

            def _resume_ready(run, admitted):
                if mode == "switch" and not using_step_run:
                    try:
                        dispatch_service.record_context_return(
                            conn, switched_run_id=run["id"],
                            return_context_key=decision.get("current_context_key"),
                            return_run_id=decision.get("current_run_id"))
                    except Exception:  # noqa: BLE001
                        pass
                # A new mention message starts a fresh idle-suspension window;
                # the bounded reaper only abandons runs that keep suspending
                # with no new messages.
                try:
                    runs_service.reset_idle_suspend_count(conn, run["id"])
                    conn.commit()
                except Exception:  # noqa: BLE001 —— counter reset is best effort
                    pass

            resumed = step_less_admission.admit_and_wake(
                conn,
                step_less_admission.AdmissionRequest(
                    task_id=target_task_id, role_slug=target, task=task,
                    stage=active.get("stage"), surface="mention.resume",
                    existing_run=active, gate_existing=True,
                    exclude_run_id=active_id, wake_note=hidden_note,
                    wake_note_once_marker=request_note or None,
                    pump=pump, pump_event="resume",
                    on_admitted=_resume_ready,
                    outcome_sink=outcome,
                ),
            )
            return (bool(orchestrator) and resumed.allowed
                    and not resumed.pump_failed)
        if status in ("submitted", "reviewing"):
            # HITL 评审中的 run 不能被 mention 拉回执行；这是临时等待而非
            # 终态不可达：outbox 据此延后重投，不消耗重试预算/不建 L3 卡。
            step_less_admission.admit_and_wake(
                conn,
                step_less_admission.AdmissionRequest(
                    task_id=target_task_id, role_slug=target, task=task,
                    stage=active.get("stage"), surface="mention.review",
                    existing_run=active,
                    deferred_reason="target_in_review",
                    outcome_sink=outcome,
                    outcome_extra={"target_status": status},
                ),
            )
            return False
        if status in ("created", "projecting"):
            # run 还没真正启动：把 mention 作为一次性 wake_note 带过去，由它
            # 自己的 spawn 渲染进提示词，不另建 reply run。
            coalesce_note = (
                f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                f"{request_note}")
            coalesced = step_less_admission.admit_and_wake(
                conn,
                step_less_admission.AdmissionRequest(
                    task_id=target_task_id, role_slug=target, task=task,
                    stage=active.get("stage"), surface="mention.coalesce",
                    existing_run=active, gate_existing=True,
                    exclude_run_id=active_id, wake_note=coalesce_note,
                    pump=pump, pump_event="wake",
                    outcome_sink=outcome,
                ),
            )
            return (bool(orchestrator) and coalesced.allowed
                    and not coalesced.pump_failed)
        # running：不能 resume（会重复投递）。若已有排队 run，合并到那一条
        # （跨 task 也合并）；否则才新建一条排队 run，避免连续 @ 生成多个
        # 同任务 run 占满并发额度。
        if status == "running" and using_step_run:
            # A5b: the target already has a running workflow step run. Do not
            # create a second step-less reply run alongside it (two active
            # runs for one role/turn consume concurrency and duplicate the
            # context). Defer this mention until the step run is resumable
            # (suspend) or finishes; the outbox retry will then reuse it.
            step_less_admission.admit_and_wake(
                conn,
                step_less_admission.AdmissionRequest(
                    task_id=target_task_id, role_slug=target, task=task,
                    stage=active.get("stage"),
                    surface="mention.deferred",
                    existing_run=active,
                    deferred_reason="target_step_running",
                    outcome_sink=outcome,
                ),
            )
            return False
        if status == "running":
            queued_row = conn.execute(
                "SELECT * FROM runs WHERE task_id=? AND role_slug=? "
                "AND status IN ('created','projecting') "
                "AND COALESCE(step_id,'')='' "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (target_task_id, target),
            ).fetchone()
            if queued_row:
                queued = dict(queued_row)
                prefix = (f"来源任务 {task['id']} 的 {sender} @你：\n"
                          if target_task_id != task["id"] else
                          f"{sender} @你：\n")
                reused = step_less_admission.admit_and_wake(
                    conn,
                    step_less_admission.AdmissionRequest(
                        task_id=target_task_id, role_slug=target, task=task,
                        stage=queued.get("stage"),
                        surface="mention.coalesce",
                        existing_run=queued, gate_existing=True,
                        exclude_run_id=queued["id"],
                        wake_note=f"{prefix}{message}{request_note}",
                        pump=pump, pump_event="wake",
                        outcome_sink=outcome,
                    ),
                )
                return (bool(orchestrator) and reused.allowed
                        and not reused.pump_failed)

    source_note = (
        f"来源任务：{task['id']}"
        + (f" / 切片 {source_slice_key}" if source_slice_key else "")
        + (f"\n请求编号：{request_id}（回复时使用 "
           f"`anvil task mention --request-id {request_id}`）"
           if request_id else "")
        + f"\n路由：{mode}（{', '.join(decision.get('reasons') or [])}）\n\n")
    reuse_note = (
        f"来源任务 {task['id']} 的 {sender} @你：\n{message}{request_note}")

    def _arm_return(run, admitted):
        if admitted.status != step_less_admission.CREATED:
            return
        # 回复 run 结束后应回到步骤 run：即使 mode=reuse（同 task+slice），
        # 只要已找到 running step 的 run 也要 arm 回切。
        return_run_id = (step_run["id"] if step_run
                         else decision.get("current_run_id"))
        if not return_run_id or not (step_run or mode == "switch"):
            return
        return_key = decision.get("current_context_key")
        if step_run:
            from . import daemon as daemon_service
            return_key = daemon_service.context_key(
                target_task_id, target_slice,
                slice_id=str(step_run.get("step_id") or "").strip() or None)
        try:
            dispatch_service.record_context_return(
                conn, switched_run_id=run["id"],
                return_context_key=return_key, return_run_id=return_run_id)
        except Exception:  # noqa: BLE001
            pass

    explicit_envelope = any(
        value is not None
        for value in (source_context_address, target_context_address,
                      reply_scope))
    reply_request = None
    if not findings_mode:
        # All reply-stage deliveries need durable inputs, even when the
        # ordinary mention deliberately does not take over a session slot.
        source = {"task_id": task["id"], "role_slug": sender}
        if source_step_id:
            source["slice_id"] = source_step_id
        if source_slice_key:
            source["cycle_key"] = source_slice_key
        if source_run_id:
            source["run_id"] = source_run_id
        source = dict(source_context_address or source)
        if request_id:
            source["request_id"] = request_id
        reply_request = step_less_admission.ReplySlotRequest(
            source_address=source,
            target_address=(target_context_address
                            or {"task_id": target_task_id}),
            handled_address=None,
            reply_scope=reply_scope or "mention",
            reply_to=None,
            message=message,
            candidate_version_id=None,
            source_slot=None,
            queued=False,
            temporary=False,
            ignored_cycle_key=target_slice,
            bind_slot=bool(explicit_envelope),
            mark_reply_run=bool(explicit_envelope),
        )

    if findings_mode:
        prompt = (
            "[anvil:findings]你在任务会话中被 "
            f"{sender} @：\n{message}\n\n"
            "请复核/更新问题板 findings；完成后执行 "
            "`anvil finding complete --task $ANVIL_TASK_ID --summary \"...\"`。")
        request = step_less_admission.AdmissionRequest(
            task_id=target_task_id, role_slug=target, task=task,
            stage=None, surface="mention.findings", origin="findings",
            # #338: a handoff within a workflow inherits its fixed map.
            workflow_id=(wf.get("id") if wf else None),
            prompt=prompt, wake_note=reuse_note,
            pump=pump, on_admitted=_arm_return,
            outcome_sink=outcome,
        )
    elif wf is not None or target == roles_service.ONBOARDING_SLUG:
        request = step_less_admission.AdmissionRequest(
            task_id=target_task_id, role_slug=target, task=task,
            stage=context_window_policy.REPLY_STAGE,
            surface="mention.reply",
            workflow_id=(wf.get("id") if wf else None),
            origin="mention",
            prompt=("[anvil:reply]你在任务会话中被 "
                    f"{sender} @：\n{source_note}{message}\n\n"
                    "请评估该反馈并回复你的判断与依据。"),
            wake_note=reuse_note,
            reply=reply_request,
            pump=pump, on_admitted=_arm_return,
            outcome_sink=outcome,
        )
    else:
        request = step_less_admission.AdmissionRequest(
            task_id=target_task_id, role_slug=target, task=task,
            stage=context_window_policy.REPLY_STAGE,
            surface="mention.reply",
            workflow_id=(wf.get("id") if wf else None),
            origin="mention",
            wake_note=reuse_note,
            reply=reply_request,
            pump=pump, on_admitted=_arm_return,
            outcome_sink=outcome,
        )
    admission = step_less_admission.admit_and_wake(conn, request)
    if not admission.allowed:
        return False
    if admission.reused:
        return bool(orchestrator) and not admission.pump_failed
    if admission.pump_failed:
        return False
    return bool(orchestrator)
