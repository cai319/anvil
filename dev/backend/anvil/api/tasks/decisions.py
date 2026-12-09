"""Mentions, wake routing and slice-level human decisions."""
from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Query, Request

from ... import config, services
from ...deps import Auth, get_auth, get_db
from ...schemas import DecisionRequestOut, TaskOut
from ...services import interrupt_policy, ledger, mention_intent, slice_decisions
from ...util import ConflictError, jdumps, now_iso
from .. import access, events
from ..cycle_input import reject_legacy_execution_inputs
from ._core import (
    _assert_session_task, _assignee_slugs, _auth_run_context,
    _clarify_if_needed, _held_response, _start_planner_run,
    _strip_leading_mention, router,
)

logger = logging.getLogger(__name__)


def _mention_interrupt_hints(body: dict) -> dict:
    """Read the optional additive ``interrupt_hints`` body key safely.

    The request body stays an untyped dict (no OpenAPI model): this is an
    additive, undocumented-typed channel. Only the policy's hint keys are
    honoured, and a non-object value is ignored. Hint values are interpreted by
    the policy itself, which fails open on unknown shapes.
    """
    raw = body.get("interrupt_hints")
    if not isinstance(raw, dict):
        return {}
    return {key: value for key, value in raw.items()
            if key in interrupt_policy.HINT_KEYS}


def _consult_interrupt(
        conn, request: interrupt_policy.InterruptRequest,
) -> interrupt_policy.InterruptDecision:
    """Evaluate and shadow-audit an interrupt request (caller owns commit)."""
    decision = interrupt_policy.evaluate_interrupt(conn, request)
    interrupt_policy.record_interrupt_decision(conn, request, decision)
    return decision


def _wake_mentioned_role(conn, request: Request, task: dict, target: str,
                         message: str, sender: str, wf: dict | None,
                         *, source_slice_key: str | None = None,
                         source_run_id: str | None = None,
                         source_step_id: str | None = None,
                         explicit_mode: str | None = None) -> None:
    """按上下文路由唤醒被 @ 的角色：复用当前 / 切换切片 / 新建派遣子任务。

    - 同 task 同 slice：复用现有上下文；
    - 同 task 已知 slice：切回该 slice 槽；
    - 无关/无归属：创建派遣子任务（人类/显式模式始终允许；Agent 自动路由受开关控制），否则退化为本任务新回复 run。
    """
    orch = getattr(request.app.state, "orchestrator", None)
    findings_mode = (
        bool(task.get("issue_board_enabled"))
        and target in services.findings.reviewer_roles(conn, task["id"])
        and services.findings.board_status(conn, task["id"]) == "in_progress")
    if findings_mode:
        from ...services import daemon as daemon_service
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
        decision = services.context_router.route(
            conn, target_role=target, source_task_id=task["id"],
            source_slice_key=source_slice_key,
            source_step_id=source_step_id, source_run_id=source_run_id,
            action_kind="mention", message=message,
            explicit_mode=explicit_mode)
    try:
        ledger.emit_audit(
            conn, role_slug=sender,
            task_id=task["id"],
            action="context.routing",
            payload=jdumps({
                 "target": target, "message": message[:200],
                 "source_slice_key": source_slice_key,
                 "source_run_id": source_run_id,
                 **decision,
             }),
            now=now_iso())
        conn.commit()
    except Exception:  # noqa: BLE001 —— 审计失败不阻断唤醒
        pass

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
            result = services.dispatch.create_dispatch(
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
            if orch and run and not result.get("reused"):
                try:
                    orch.pump(request.app.state.db_path, run["id"], "wake", {})
                except Exception:  # noqa: BLE001
                    pass
            return
        except services.dispatch.DispatchError as exc:
            if str(exc).startswith("dispatch blocked by governance"):
                # frozen/预算/并发达限：不能再退化成 reply run 绕过治理闸门。
                try:
                    ledger.emit_audit(
                        conn, role_slug=sender,
                        task_id=task["id"],
                        action="dispatch.suppressed",
                        payload=jdumps({"target": target, "message": message[:200],
                                 "reason": str(exc)}),
                        now=now_iso())
                    conn.commit()
                except Exception:  # noqa: BLE001
                    pass
                return
            # 其他派遣失败（深度/权限/去重冲突）退化为本任务内的回复 run。
            mode = "new_slice"
            downgrade_reason = f"dispatch_failed: {exc}"
    if mode == "dispatch":
        mode = "new_slice"
        downgrade_reason = downgrade_reason or "dispatch_disabled_by_config"
    if downgrade_reason:
        # 首条 context.routing 审计记录的是路由决策；补一条最终生效模式，避免审计
        # 一直停留在未执行的 "dispatch"。
        try:
            ledger.emit_audit(
                conn, role_slug=sender,
                task_id=task["id"],
                action="context.routing.downgraded",
                payload=jdumps({"target": target, "original_mode": "dispatch",
                         "final_mode": mode, "reason": downgrade_reason,
                         "source_slice_key": source_slice_key,
                         "source_run_id": source_run_id}),
                now=now_iso())
            conn.commit()
        except Exception:  # noqa: BLE001 —— 审计失败不阻断唤醒
            pass

    target_task_id = decision.get("target_task_id") or task["id"]
    target_slice = decision.get("target_slice_key")
    # 同 task 的 mention 优先落在当前 running step 的 run 上：否则一旦创建过
    # reply run，find_active_run 会持续选中最新的 reply run，步骤 run 永久 suspended。
    step_run = None
    if target_task_id == task["id"]:
        step_run = services.runs.find_running_step_run(
            conn, target_task_id, target, slice_key=target_slice)
    active = step_run or services.runs.find_active_run(
        conn, target_task_id, target, slice_key=target_slice)
    using_step_run = active is step_run and step_run is not None
    if active:
        status = str(active.get("status") or "")
        if status == "suspended":
            # 挂起等待下一条消息：resume 现有 run，复用该上下文。
            hidden = (
                target_task_id != task["id"]
                or (source_slice_key is not None
                    and source_slice_key != target_slice))
            if hidden:
                # 跨 task/跨切片的 mention 不在目标 run 的 transcript 里；
                # 用一次性 wake_note 把请求本身带过去。
                try:
                    services.dispatch.append_wake_note(
                        conn, active["id"],
                        f"来源任务 {task['id']} 的 {sender} @你：\n{message}\n\n"
                        "请在本上下文处理该请求；处理完按系统回切提示返回原上下文。")
                except Exception:  # noqa: BLE001
                    pass
            if mode == "switch" and not using_step_run:
                try:
                    services.dispatch.record_context_return(
                        conn, switched_run_id=active["id"],
                        return_context_key=decision.get("current_context_key"),
                        return_run_id=decision.get("current_run_id"))
                except Exception:  # noqa: BLE001
                    pass
            if orch:
                try:
                    orch.pump(request.app.state.db_path, active["id"], "resume", {})
                except Exception:  # noqa: BLE001
                    pass
            return
        if status in ("submitted", "reviewing"):
            # HITL 评审中的 run 不能被 mention 拉回执行。
            return
        if status in ("created", "projecting"):
            # run 还没真正启动：把 mention 作为一次性 wake_note 带过去，由它
            # 自己的 spawn 渲染进提示词，不另建 reply run。
            try:
                services.dispatch.append_wake_note(
                    conn, active["id"],
                    f"来源任务 {task['id']} 的 {sender} @你：\n{message}")
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
            if orch:
                try:
                    orch.pump(request.app.state.db_path, active["id"], "wake", {})
                except Exception:  # noqa: BLE001
                    pass
            return
        # running：不能 resume（会重复投递）。若已有排队 run，合并到那一条；
        # 否则才新建一条排队 run，避免连续 @ 生成多个同任务 run 占满并发额度。
        if status == "running" and target_task_id == task["id"]:
            queued = conn.execute(
                "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
                "AND status IN ('created','projecting') "
                "ORDER BY started_at DESC LIMIT 1",
                (target_task_id, target),
            ).fetchone()
            if queued:
                try:
                    services.dispatch.append_wake_note(
                        conn, queued["id"],
                        f"来源任务 {task['id']} 的 {sender} @你：\n{message}")
                    conn.commit()
                except Exception:  # noqa: BLE001
                    pass
                if orch:
                    try:
                        orch.pump(request.app.state.db_path, queued["id"], "wake", {})
                    except Exception:  # noqa: BLE001
                        pass
                return

    source_note = (
        f"来源任务：{task['id']}"
        + (f" / 切片 {source_slice_key}" if source_slice_key else "")
        + f"\n路由：{mode}（{', '.join(decision.get('reasons') or [])}）\n\n")
    if findings_mode:
        run = services.runs.create_run(
            conn, target, target_task_id,
            prompt=("[anvil:findings]你在任务会话中被 "
                    f"{sender} @：\n{message}\n\n"
                    "请复核/更新问题板 findings；完成后执行 "
                    "`anvil finding complete --task $ANVIL_TASK_ID --summary \"...\"`。"))
    elif wf is not None or target == services.roles.ONBOARDING_SLUG:
        run = services.runs.create_run(
            conn, target, target_task_id,
            prompt=("[anvil:reply]你在任务会话中被 "
                    f"{sender} @：\n{source_note}{message}\n\n"
                    "请评估该反馈并回复你的判断与依据。"),
            slice_key=target_slice, origin="mention")
    else:
        run = services.runs.create_run(
            conn, target, target_task_id, slice_key=target_slice, origin="mention")
    # 回复 run 结束后应回到步骤 run：即使 mode=reuse（同 task+slice），只要
    # 已找到 running step 的 run 也要 arm 回切，而不是只写一条 activity。
    return_run_id = step_run["id"] if step_run else decision.get("current_run_id")
    if return_run_id and (step_run or mode == "switch"):
        return_key = decision.get("current_context_key")
        if step_run:
            from ...services import daemon as daemon_service
            return_key = daemon_service.context_key(
                target_task_id, target_slice,
                slice_id=str(step_run.get("step_id") or "").strip() or None)
        try:
            services.dispatch.record_context_return(
                conn, switched_run_id=run["id"],
                return_context_key=return_key, return_run_id=return_run_id)
        except Exception:  # noqa: BLE001
            pass
    if orch:
        try:
            orch.pump(request.app.state.db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001
            pass


def _decision_coordinates(conn, tid: str, auth: Auth) -> dict:
    """从调用者的 slice run 推导决策坐标；没有 slice 上下文时拒绝。

    ``--decision`` 只能由 slice run 里的非 human 角色发起：workflow_id / step_id
    取自 run，execution_no 取自 workflow，cycle_key / loop_item_id 取自
    canonical ``workflow_slices`` 行。
    """
    if not auth.run_id:
        raise HTTPException(
            status_code=400,
            detail="decision requires a slice run context (run has no step)")
    run = conn.execute(
        "SELECT task_id, workflow_id, step_id FROM runs WHERE id=?",
        (auth.run_id,)).fetchone()
    if run is None or run["task_id"] != tid:
        raise HTTPException(status_code=400, detail="decision run does not match task")
    workflow_id = str(run["workflow_id"] or "").strip()
    slice_id = str(run["step_id"] or "").strip()
    if not workflow_id or not slice_id:
        raise HTTPException(
            status_code=400,
            detail="decision requires a workflow slice run (missing workflow/step)")
    wf = conn.execute(
        "SELECT task_id, execution_no FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if wf is None or wf["task_id"] != tid:
        raise HTTPException(status_code=400, detail="decision workflow not found")
    step = conn.execute(
        "SELECT s.loop_item_id, COALESCE(c.cycle_key, s.cycle_key) AS cycle_key "
        "FROM workflow_slices s LEFT JOIN cycles c ON c.cycle_id=s.cycle_id "
        "WHERE s.workflow_id=? AND s.slice_id=?",
        (workflow_id, slice_id)).fetchone()
    if step is None:
        raise HTTPException(status_code=400, detail="decision slice not found")
    return {
        "workflow_id": workflow_id,
        "execution_no": int(wf["execution_no"] or 1),
        "slice_id": slice_id,
        # parent_slice_id is a definition-tree edge; the decision read model
        # resolves it from the canonical loop/slice projection when needed.
        "parent_slice_id": None,
        "cycle_key": str(step["cycle_key"] or slice_id),
        "loop_item_id": step["loop_item_id"],
        "run_id": auth.run_id,
    }


def _answer_payload(answer, message: str):
    """答复内容：显式 ``answer`` 优先，否则把自由文本作为答复记录。"""
    if answer is not None:
        return answer
    return {"text": message}


def _route_decision_answer(conn, *, task_id: str, sender: str, target: str,
                           reply_to: str | None, message: str,
                           answer, evidence=None) -> dict | None:
    """human 的回复落到 slice 级 pending 决策；非 human 永不清除。

    - 带 ``reply_to``：精确答复该决策（必须属于本任务且仍 pending）。
    - 自由文本 @角色：仅当该角色在本任务恰好只有一条 pending 时自动匹配；
      多条时必须点卡答复，避免误答。
    """
    if sender != "human" or target in ("human", "workflow", "system"):
        return None
    payload = _answer_payload(answer, message)
    if reply_to:
        decision = slice_decisions.get(conn, reply_to)
        if decision is None or decision["task_id"] != task_id:
            raise HTTPException(status_code=404, detail="decision not found")
        if decision["state"] != "pending":
            raise HTTPException(
                status_code=409,
                detail=f"decision {reply_to} is {decision['state']}, not pending")
        return slice_decisions.answer(
            conn, reply_to, answered_by="human", answer_data=payload,
            evidence=evidence)
    pending = slice_decisions.pending_for_role(conn, task_id, target)
    if len(pending) == 1:
        return slice_decisions.answer(
            conn, pending[0]["id"], answered_by="human", answer_data=payload,
            evidence=evidence)
    return None


def _wake_answered_decision(conn, request: Request, decision: dict,
                            message: str) -> None:
    """答复后精确唤醒该决策 slice 的 run，不经过上下文路由。"""
    from ...services import dispatch as dispatch_service
    from ...services import runs as runs_service

    orch = getattr(request.app.state, "orchestrator", None)
    run = None
    if decision.get("run_id"):
        run = conn.execute(
            "SELECT * FROM runs WHERE id=?", (decision["run_id"],)).fetchone()
    if run is None:
        run = conn.execute(
            "SELECT * FROM runs WHERE workflow_id=? AND step_id=? "
            "ORDER BY started_at DESC LIMIT 1",
            (decision.get("workflow_id"), decision.get("slice_id"))).fetchone()
    role = decision.get("role_slug")
    if run is None and role:
        created = runs_service.create_run(
            conn, role, decision["task_id"],
            slice_key=decision.get("cycle_key"), origin="mention")
        run = conn.execute(
            "SELECT * FROM runs WHERE id=?", (created["id"],)).fetchone()
    if run is None:
        return
    note = f"人工答复决策 {decision['id']}：\n{message}"
    status = str(run["status"] or "")
    if status in ("suspended", "created", "projecting"):
        try:
            dispatch_service.append_wake_note(
                conn, run["id"], note,
                once_marker=f"decision-answer {decision['id']}")
        except Exception:  # noqa: BLE001 —— 投递失败不阻断答复落库
            pass
        conn.commit()
        if orch:
            try:
                orch.pump(request.app.state.db_path, run["id"],
                          "resume" if status == "suspended" else "wake", {})
            except Exception:  # noqa: BLE001
                pass
    elif status == "running":
        # 仍在运行：作为一次性消息送达，避免重复 resume。
        try:
            dispatch_service.append_wake_note(
                conn, run["id"], note,
                once_marker=f"decision-answer {decision['id']}")
            conn.commit()
        except Exception:  # noqa: BLE001
            pass


@router.post("/{tid}/mention", response_model=TaskOut)
def mention_task(tid: str, body: dict, request: Request, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """@提及某角色，注入注意事项/上下文；@的是角色时唤醒该角色（raft inbox：@ 即拉入）。"""
    reject_legacy_execution_inputs(body)
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    held = _held_response(conn, tid, auth, body)
    if held is not None:
        return held
    target = str(body.get("target") or "human")
    message = _strip_leading_mention(conn, str(body.get("message") or ""), target)
    source_ctx = _auth_run_context(conn, auth, tid)
    # v1.8x #227：公开输入是 cycle_id / slice_id（legacy 输入已在上方 422 拒绝）。
    explicit_slice = str(body.get("cycle_id") or "").strip() or None
    if explicit_slice:
        source_ctx = {**source_ctx, "slice_key": explicit_slice}
    explicit_step = str(body.get("slice_id") or "").strip() or None
    if explicit_step:
        source_ctx = {**source_ctx, "step_id": explicit_step}
    sender = auth.role or "human"
    clarify = (
        target == "human" and sender != "human"
        and str(task.get("clarification_status") or "none")
        in services.clarification.ACTIVE_STATUSES
    )
    # v1.82: @human 默认仅通知。需要人类回复/决策时显式标记：
    #   --need-reply（普通问答）或 --decision（正式拍板）。
    # ``reply_required`` 是请求体里的旧别名。``clarify`` 只作为 payload/UI
    # 上下文，不参与分类；结构化问题块由分类器决定是否需要回复。
    need_reply = bool(body.get("need_reply") or body.get("reply_required"))
    notify_only = bool(body.get("notify"))
    decision = bool(body.get("decision"))
    if notify_only and (need_reply or decision):
        raise HTTPException(
            status_code=400,
            detail="--notify cannot be combined with --need-reply/--decision")
    park = bool(body.get("park"))
    # v1.82 P3a：真正创建 human mention 之前咨询打断必要性。decision 分支
    # 由正式 L1 门禁接管；非 human 目标不经过策略。审计与 mention 写在同一
    # 事务里（record 不自提交，mention 末尾统一 commit）。flag 关闭、或
    # HumanTodo adapter 未启用（H12）时只 shadow。
    if target == "human" and not decision:
        # Local retry is only a candidate for a reply-required mention with a
        # concrete run/step context; a plain notification never recovers.
        can_recover = (
            need_reply
            and bool(source_ctx.get("run_id") or source_ctx.get("step_id")))
        interrupt_request = interrupt_policy.InterruptRequest(
            task_id=tid,
            producer="api.tasks.decisions.mention_task",
            kind=interrupt_policy.InterruptKind.MENTION,
            requested_strength=(
                interrupt_policy.InterruptStrength.ASK if need_reply
                else interrupt_policy.InterruptStrength.NOTIFY),
            step_id=source_ctx.get("step_id"),
            run_id=source_ctx.get("run_id"),
            message=message,
            hints=_mention_interrupt_hints(body),
            recovery_candidates=(
                (interrupt_policy.RecoveryAction.RETRY,) if can_recover else ()),
        )
        interrupt_decision = _consult_interrupt(conn, interrupt_request)
        # H12: MENTION enforcement is only meaningful once the HumanTodo
        # adapter is the human inbox (H4) AND todos are actually persisted:
        # with the inbox switch on but writes off the adapter has nothing to
        # read, so enforcement would only move noise between views.
        mention_enforce = bool(config.INTERRUPT_POLICY_MENTION_ENFORCE)
        adapter_active = bool(config.HUMAN_TODO_INBOX) and bool(
            config.HUMAN_TODO_WRITE)
        if mention_enforce and not adapter_active:
            logger.warning(
                "INTERRUPT_POLICY_MENTION_ENFORCE ignored: HUMAN_TODO_INBOX "
                "and HUMAN_TODO_WRITE are both required; interrupt policy "
                "stays shadow")
            mention_enforce = False
        if mention_enforce:
            error = interrupt_policy.local_recovery_error(
                interrupt_decision, prefix="mention_local_recovery",
                suffix="instead of a human mention")
            if error is not None:
                # Commit the audit before handing back an actionable error;
                # no mention activity is created.
                conn.commit()
                raise error
            if (interrupt_decision.disposition
                    is interrupt_policy.InterruptDisposition.ASK):
                # Gating/fail-open upgrades a default notification to a
                # reply-required mention.
                need_reply = True
            elif (interrupt_decision.disposition
                    is interrupt_policy.InterruptDisposition.NOTIFY):
                # The message becomes a notification; the caller's park
                # intent is preserved for the downstream mention write.
                need_reply = False
    answered = None
    if not decision:
        try:
            answered = _route_decision_answer(
                conn, task_id=tid, sender=sender, target=target,
                reply_to=str(body.get("reply_to") or "").strip() or None,
                message=message, answer=body.get("answer"),
                evidence=body.get("evidence"))
        except services.evidence.EvidenceResolutionError as exc:
            raise HTTPException(status_code=422, detail=exc.as_dict())
    decision_id: str | None = None
    question_block = None
    if decision:
        # 契约：decision 只能由非 human 角色发给 human；问题块非法直接 400。
        sender = auth.role or "human"
        if sender == "human":
            raise HTTPException(
                status_code=400,
                detail="only a role run can request a human decision")
        if target != "human":
            raise HTTPException(
                status_code=400, detail="decision target must be human")
        coordinates = _decision_coordinates(conn, tid, auth)
        # 严格解析一次：--decision 的非法块在持久化前 400。
        question_block = mention_intent.parse_question_block(message, strict=True)
        if question_block.status is mention_intent.QuestionBlockStatus.INVALID:
            raise HTTPException(
                status_code=400,
                detail=question_block.diagnostic or "invalid anvil-questions block")
        # H12: ``--decision`` is a formal L1 gate. It always creates the
        # decision request once validations pass. The interrupt policy is
        # evaluated only for shadow audit/metrics and never downgrades the
        # gate to ask/local-recovery/notify. ``INTERRUPT_POLICY_SLICE_DECISION_
        # ENFORCE`` is deprecated and intentionally ignored.
        interrupt_request = interrupt_policy.InterruptRequest(
            task_id=tid,
            producer="api.tasks.decisions.mention_task",
            kind=interrupt_policy.InterruptKind.SLICE_DECISION,
            requested_strength=interrupt_policy.InterruptStrength.DECIDE,
            workflow_id=coordinates["workflow_id"],
            slice_id=coordinates["slice_id"],
            step_id=coordinates["slice_id"],
            run_id=auth.run_id,
            message=message,
            hints=_mention_interrupt_hints(body),
            # Still reported to the shadow evaluation so budgets/metrics stay
            # observable, but the disposition cannot change the gate.
            recovery_candidates=(interrupt_policy.RecoveryAction.RETRY,),
        )
        _consult_interrupt(conn, interrupt_request)
        if decision:
            created = slice_decisions.create(
                conn, task_id=tid, actor=sender,
                questions=list(question_block.questions), **coordinates)
            decision_id = created["id"]
    # 时间线带上发送方 slice 坐标，旧 role+cycle 等待据此收窄到当前 slice。
    if answered is not None:
        mention_step_id = answered.get("slice_id")
    elif decision_id is not None:
        mention_step_id = created["slice_id"]
    else:
        mention_step_id = source_ctx.get("step_id")
    result = services.tasks.mention(
        conn, tid, auth.role or "human", target, message,
        slice_key=(answered.get("cycle_key") if answered else source_ctx["slice_key"]),
        decision_id=decision_id,
        reply_to=answered["id"] if answered else None,
        step_id=mention_step_id,
        run_id=source_ctx["run_id"],
        clarify=clarify,
        need_reply=need_reply,
        notify=notify_only,
        park=park,
        decision=decision,
        question_block=question_block)
    # 澄清 in_progress 期间，默认只有附带合法 anvil-questions 块的问题批次
    # 消耗一轮；回滚开关 CLARIFY_ROUNDS_ANY_MENTION 打开时，任意
    # planner/onboarding→human mention 都消耗一轮。同一回合多条按 run_id
    # 去重。human 的追问/补充/修正不计数。
    if target == "human" and auth.role and auth.role != "human":
        services.clarification.record_question_round(
            conn, tid, actor=auth.role, message=message)
    # workflow/system 是系统伪发送者，不是真实角色；即使历史数据里有同名 role 行，
    # 也不允许通过 @ 唤醒它。
    pseudo_targets = {"workflow", "system"}
    if target != "human":
        target_role = services.roles.get(conn, target)
        wf = services.workflow.get_for_task(conn, tid)
        # 唤醒范围不只 task_assignees：单负责人 assignee、workflow 步骤角色、
        # 以及被明确 @ 的现有角色都算“可拉入”，否则子任务/工作流角色会漏唤醒。
        bound = {x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?", (tid,))}
        if task.get("assignee"):
            bound.add(task["assignee"])
        if task.get("planner"):
            bound.add(task["planner"])
        if wf is not None:
            bound.update(str(s.get("role_slug")) for s in (wf.get("steps") or [])
                         if s.get("role_slug"))
        is_planner = (
            target == services.roles.ONBOARDING_SLUG
            or (bool(task.get("planner")) and target == task.get("planner")))
        # Cindy（内置 onboarding 助理）即使没有 roles 行也应可被 @ 触发重规划；
        # workflow/system 永远不作为可唤醒目标。
        target_exists = (
            target not in pseudo_targets
            and (target == services.roles.ONBOARDING_SLUG
                 or (target_role is not None
                     and bool(target_role.get("enabled", True))))
        )
        sender = auth.role or "human"
        if not target_exists:
            pass  # 角色不存在/已禁用：只记录 mention，不唤醒
        elif is_planner and task.get("status") not in ("done", "closed"):
            # 自然人或其它角色 @planner/Cindy：首次规划阶段先澄清；已有 workflow 的
            # 任务仍走原来的规划/修订判断。
            clarified = _clarify_if_needed(
                conn, request, tid, target, _assignee_slugs(conn, tid),
                human_message=f"{sender} 通过 @{target} 指示：\n{message}",
                sender=sender)
            if clarified is None:
                # 由 planner 自己判断如何处理，不是系统替人决策。
                try:
                    services.planning.start_planner_run(
                        conn,
                        request.app.state.db_path,
                        getattr(request.app.state, "orchestrator", None),
                        tid,
                        target,
                        assignees=_assignee_slugs(conn, tid),
                        extra_constraint=(
                            f"{sender} 通过 @{target} 指示：\n{message}\n\n"
                            "请按你的规划职责判断下一步：能用增量修订表达时先用 "
                            "`anvil workflow revise --preview` 判断并提交修订草案；"
                            "否则提交/修订完整 workflow 草案；不需要时直接回复并说明理由。"
                            "角色分配只能由 planner 在 workflow/loop 模板中定义。"),
                        replace_active=True,
                    )
                    events.publish(
                        "task", {"id": tid, "kind": "plan", "planner": target})
                except Exception:  # noqa: BLE001 —— 规划失败不阻断已记录的 mention
                    pass
        elif answered is None:
            _wake_mentioned_role(
                conn, request, task, target, message,
                auth.role or "human", wf,
                source_slice_key=source_ctx["slice_key"],
                source_run_id=source_ctx["run_id"],
                source_step_id=source_ctx["step_id"],
                explicit_mode=body.get("context_mode"))
    if answered is not None:
        # 精确唤醒该决策所在 slice 的 run；不经过上下文路由，避免唤醒别的 slice。
        _wake_answered_decision(conn, request, answered, message)
    events.publish("task", {"id": tid, "kind": "mention", "target": target})
    return result


def _mention_in_task(conn, tid: str, mention_id: str):
    """Resolve a mention activity only when it belongs to the URL task."""
    row = conn.execute(
        "SELECT id, task_id FROM activities WHERE id=? AND kind='mention'",
        (str(mention_id),)).fetchone()
    if row is None or row["task_id"] != tid:
        raise HTTPException(status_code=404, detail="mention not found")
    return row


def _mention_mutation_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.patch("/{tid}/mentions/{mention_id}", response_model=TaskOut)
def edit_task_mention(tid: str, mention_id: str, body: dict,
                      conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """作者编辑自己仍 live 的 @human 提及（保留 activity id）。"""
    _assert_session_task(conn, auth, tid)
    _mention_in_task(conn, tid, mention_id)
    message = str(body.get("message") or "")
    if not message.strip():
        raise HTTPException(status_code=422, detail="mention message is required")
    try:
        services.tasks.edit_mention(
            conn, int(mention_id), actor=auth.role or "human", message=message)
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _mention_mutation_error(exc)
    events.publish("task", {"id": tid, "kind": "mention", "action": "edit"})
    return services.tasks.get(conn, tid)


@router.post("/{tid}/mentions/{mention_id}/withdraw", response_model=TaskOut)
def withdraw_task_mention(tid: str, mention_id: str,
                          conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """作者撤回自己仍 live 的 @human 提及；相关待办随之解除。"""
    _assert_session_task(conn, auth, tid)
    _mention_in_task(conn, tid, mention_id)
    try:
        services.tasks.withdraw_mention(
            conn, int(mention_id), actor=auth.role or "human")
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _mention_mutation_error(exc)
    events.publish("task", {"id": tid, "kind": "mention", "action": "withdraw"})
    return services.tasks.get(conn, tid)


@router.get("/{tid}/decisions", response_model=list[DecisionRequestOut])
def list_decisions(tid: str, state: str | None = Query(default=None),
                   conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Slice 级决策请求：pending / answered / superseded / cancelled。"""
    access.assert_task_read(conn, auth, tid)
    if state is not None and state not in slice_decisions.STATES:
        raise HTTPException(status_code=400, detail="invalid decision state")
    return slice_decisions.list_for_task(conn, tid, state=state)
