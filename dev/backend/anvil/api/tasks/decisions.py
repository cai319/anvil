"""Mentions, wake routing and slice-level human decisions."""
from __future__ import annotations

import json
import logging

from fastapi import Depends, HTTPException, Query, Request

from ... import config, services
from ...deps import Auth, get_auth, get_db
from ...schemas import DecisionRequestOut, TaskOut
from ...services import interrupt_policy, mention_intent, slice_decisions
from ...util import ConflictError
from .. import access, events
from ..cycle_input import reject_legacy_execution_inputs
from ._core import (
    _assert_session_task, _assignee_slugs, _auth_run_context,
    _clarify_if_needed, _held_response, _start_planner_run,
    _strip_leading_mentions, router,
)

logger = logging.getLogger(__name__)


def _request_reply_target(request_row, task_id: str) -> tuple[str, dict]:
    """The canonical target address/scope a reply request was asked from.

    Legacy rows may lack a coordinate for their declared scope; they downgrade
    to task scope instead of becoming unanswerable.
    """
    try:
        address = json.loads(request_row["target_context_address"] or "{}")
    except (TypeError, ValueError):
        address = {}
    if not isinstance(address, dict):
        address = {}
    address = {key: value for key, value in address.items() if value}
    address.setdefault("task_id", task_id)
    scope = str(request_row["reply_scope"] or "task")
    if scope == "slice" and not address.get("slice_id"):
        scope = "task"
    if scope == "cycle" and not address.get("cycle_id"):
        scope = "task"
    if scope == "task":
        address = {"task_id": task_id}
    return scope, address


def _mention_recipients(body: dict, *, default: str = "human") -> list[str]:
    """Resolve the recipient list from ``mentions`` or the legacy ``target``.

    Accepts a structured list (or a single string) and normalises it: entries
    are stripped, empty values are dropped, duplicates collapse in order, and
    the count is capped.  A missing ``mentions``/``target`` falls back to
    ``default`` (``human`` for a new message, the parent sender for a reply).
    """
    raw = body.get("mentions")
    if raw is None:
        target = str(body.get("target") or default).strip()
        return [target or default]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise HTTPException(
            status_code=400, detail="mentions must be a list of role slugs")
    recipients: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise HTTPException(
                status_code=400, detail="mentions must contain role slugs")
        slug = item.strip()
        if not slug or slug in seen:
            continue
        seen.add(slug)
        recipients.append(slug)
    if not recipients:
        raise HTTPException(
            status_code=400, detail="at least one mention recipient is required")
    limit = services.mentions.MAX_RECIPIENTS
    if len(recipients) > limit:
        raise HTTPException(
            status_code=400, detail=f"too many recipients (max {limit})")
    return recipients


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
                         request_id: str | None = None,
                         explicit_mode: str | None = None) -> bool:
    """Delegate routing/wake to the service layer (scheduler shares it)."""
    from ...services import mention_wake

    return mention_wake.wake_mentioned_role(
        conn, getattr(request.app.state, "orchestrator", None),
        request.app.state.db_path, task, target, message, sender, wf,
        source_slice_key=source_slice_key,
        source_run_id=source_run_id,
        source_step_id=source_step_id,
        request_id=request_id,
        explicit_mode=explicit_mode)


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
            workflow_id=decision.get("workflow_id"),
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
    reply_to = str(body.get("reply_to") or "").strip() or None
    # v1.86.1: ``request_id`` names the exact reply request (a delivery id) this
    # message answers. A reply without one falls back to the single latest open
    # request and never broadcasts across siblings.
    request_id = str(body.get("request_id") or "").strip() or None
    request_row = None
    if request_id is not None:
        request_row = services.mentions.request_row(conn, request_id)
        if (request_row is None
                or str(request_row["task_id"] or "") != str(tid)
                or not int(request_row["reply_required"] or 0)):
            raise HTTPException(status_code=404, detail="reply request not found")
        if str(request_row["state"]) not in services.mentions.OPEN_REQUEST_STATES:
            raise HTTPException(
                status_code=409, detail="reply request is already settled")
    # ``reply_to`` names a thread parent only when it is a mention activity in
    # this task; any other value keeps the legacy slice-decision answer path.
    thread_parent = (
        services.mentions.thread_parent(conn, task_id=tid, activity_id=reply_to)
        if reply_to else None)
    if request_id is not None and thread_parent is None:
        # A request-bound reply is a thread reply to the request message.
        thread_parent = services.mentions.thread_parent(
            conn, task_id=tid, activity_id=request_row["activity_id"])
        if thread_parent is not None:
            reply_to = str(thread_parent["id"])
    thread_reply = thread_parent is not None
    explicit_address = (
        body.get("mentions") is not None or body.get("target") is not None)
    default_recipient = "human"
    if thread_reply and not explicit_address:
        default_recipient = str(thread_parent["role_slug"] or "human")
        if default_recipient in ("human", "system", "workflow"):
            default_recipient = "human"
    recipients = _mention_recipients(body, default=default_recipient)
    multi = len(recipients) > 1
    # Legacy single-value key: human wins when mixed in, otherwise the first
    # recipient is the message address (``mentions.send`` uses the same rule).
    target = "human" if "human" in recipients else recipients[0]
    message = _strip_leading_mentions(
        conn, str(body.get("message") or ""), recipients)
    source_ctx = _auth_run_context(conn, auth, tid)
    # v1.8x #227：公开输入是 cycle_id / slice_id（legacy 输入已在上方 422 拒绝）。
    explicit_slice = str(body.get("cycle_id") or "").strip() or None
    if explicit_slice:
        source_ctx = {**source_ctx, "slice_key": explicit_slice}
    explicit_step = str(body.get("slice_id") or "").strip() or None
    if explicit_step:
        source_ctx = {**source_ctx, "step_id": explicit_step}
    sender = auth.role or "human"
    if request_id is not None:
        parent = conn.execute(
            "SELECT role_slug FROM activities WHERE id=?",
            (int(request_row["activity_id"]),)).fetchone()
        if parent is None or str(parent["role_slug"] or "human") != str(target):
            raise HTTPException(
                status_code=400,
                detail="request reply must address the request's author")
        if str(request_row["role_slug"]) != str(sender):
            raise HTTPException(
                status_code=403,
                detail="only the request's recipient may answer it")
        if multi:
            raise HTTPException(
                status_code=400,
                detail="request_id requires a single recipient")
        # A reply that returns to a role is a reply run in the context the
        # request was asked from. Fail before writing the message if that
        # route is blocked (pending decision) or unauthorized.
        if parent["role_slug"] not in (
                None, "human", "system", "workflow",
                services.roles.ONBOARDING_SLUG):
            scope, address = _request_reply_target(request_row, tid)
            try:
                services.replies.preflight_reply(
                    conn, task_id=tid, target_role=str(parent["role_slug"]),
                    reply_scope=scope, target_address=address)
            except services.replies.ReplyError as exc:
                raise HTTPException(
                    status_code=getattr(exc, "status_code", 409),
                    detail=str(exc)) from exc
    # #307: a structured blocker escalation is keyed by the blocker, not this
    # mention activity.  The adapter validates the payload and delegates the
    # dedupe/evidence/routing to the blockage escalation seam.
    raw_blocker = body.get("blocker")
    if raw_blocker is None:
        raw_blocker = body.get("blocker_escalation")
    if raw_blocker is None:
        raw_blocker = body.get("escalation")
    if raw_blocker is not None:
        from ...services import blocker_escalation

        if not isinstance(raw_blocker, dict):
            raise HTTPException(
                status_code=400, detail="blocker must be an object")
        reason = str(
            raw_blocker.get("reason") or body.get("message") or "").strip()
        if not reason:
            raise HTTPException(
                status_code=400, detail="blocker.reason is required")
        evidence = raw_blocker.get("evidence")
        if evidence is None:
            evidence = body.get("evidence")
        if evidence is not None and not isinstance(evidence, list):
            raise HTTPException(
                status_code=400, detail="blocker.evidence must be a list")
        log_ref = raw_blocker.get("log_tail_ref")
        if log_ref is None:
            log_ref = raw_blocker.get("failure_log_tail_ref")
        try:
            blocker_escalation.escalate(
                conn, tid, sender=sender, reason=reason,
                level=raw_blocker.get("level"),
                parent_step_id=(
                    raw_blocker.get("parent_step_id")
                    or task.get("parent_step_id")
                    or source_ctx.get("step_id")),
                failure_class=raw_blocker.get("failure_class"),
                failure_log_tail_ref=log_ref,
                evidence_refs=evidence,
                run_id=raw_blocker.get("run_id") or source_ctx.get("run_id"))
        except blocker_escalation.BlockerEscalationError as exc:
            raise HTTPException(
                status_code=422, detail=exc.as_dict()) from exc
        conn.commit()
        return services.tasks.get(conn, tid)
    clarify = (
        not thread_reply
        and target == "human" and sender != "human"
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
    # #349: 可选的逐题结构化回答；纯文本回答仍走 message。未知题号由后端
    # 标 unlinked，不在这里猜测。
    raw_answers = body.get("answers")
    if raw_answers is not None:
        if not isinstance(raw_answers, list) or not all(
                isinstance(item, dict) for item in raw_answers):
            raise HTTPException(
                status_code=400,
                detail="answers must be a list of objects")
    answers = raw_answers
    free_text = body.get("free_text")
    if free_text is not None and not isinstance(free_text, str):
        raise HTTPException(status_code=400, detail="free_text must be a string")
    if notify_only and (need_reply or decision):
        raise HTTPException(
            status_code=400,
            detail="--notify cannot be combined with --need-reply/--decision")
    # Single-recipient semantics must not fan out: a decision, a decision
    # answer, or a clarification round only makes sense for one human.
    if multi and decision:
        raise HTTPException(
            status_code=400,
            detail="decision requires a single human recipient")
    if multi and reply_to and not thread_reply:
        raise HTTPException(
            status_code=400, detail="reply_to requires a single recipient")
    if multi and clarify:
        raise HTTPException(
            status_code=400,
            detail="clarification requires a single human recipient")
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
        # H12: HumanTodo is now the only human inbox, so the policy switch is
        # sufficient; there is no adapter/write prerequisite to satisfy.
        mention_enforce = bool(config.INTERRUPT_POLICY_MENTION_ENFORCE)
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
    # A fan-out message has no single decision to answer implicitly, and a
    # thread reply's ``reply_to`` names the parent message, not a decision.
    if not decision and not multi and not thread_reply:
        try:
            answered = _route_decision_answer(
                conn, task_id=tid, sender=sender, target=target,
                reply_to=reply_to,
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
    intent_flags = {
        "slice_key": (
            answered.get("cycle_key") if answered
            else source_ctx["slice_key"]),
        "decision_id": decision_id,
        "reply_to": answered["id"] if answered else None,
        "step_id": mention_step_id,
        "run_id": source_ctx["run_id"],
        "clarify": clarify,
        "need_reply": need_reply,
        "notify": notify_only,
        "park": park,
        "decision": decision,
        "question_block": question_block,
        "answers": answers,
        "free_text": free_text,
    }
    try:
        if thread_reply:
            sent = services.mentions.reply(
                conn, activity_id=int(thread_parent["id"]),
                sender=auth.role or "human", body=message,
                mentions=recipients, intent_flags=intent_flags)
        else:
            sent = services.mentions.send(
                conn, task_id=tid, sender=auth.role or "human", body=message,
                mentions=recipients, thread_id=body.get("thread_id"),
                intent_flags=intent_flags)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result = sent["task"]
    activity_id = sent["activity_id"]
    # One delivery per recipient; a recipient is marked woken only when this
    # request actually woke it.  Everything else stays pending for the
    # scheduler outbox.
    delivery_ids = {
        row["role_slug"]: row["id"] for row in conn.execute(
            "SELECT id, role_slug FROM mention_deliveries WHERE activity_id=?",
            (activity_id,)).fetchall()}
    woken: set[str] = set()
    # 澄清轮次与问题批次由 tasks.mention 在同一个事务内记录（#348），这里
    # 不再重复调用，避免 malformed 诊断重复写入。
    # workflow/system 是系统伪发送者，不是真实角色；即使历史数据里有同名 role 行，
    # 也不允许通过 @ 唤醒它。
    pseudo_targets = {"workflow", "system"}
    role_recipients = [r for r in recipients if r != "human"]
    # v1.86.1: a reply settles exactly one request. With an explicit request id
    # that request is settled even if siblings are open; without one, only a
    # unique open request is settled — ambiguity leaves every request open and
    # is audited instead of silently answering the wrong one.
    settled = None
    if request_id is not None:
        settled = services.mentions.request_row(conn, request_id)
    elif (not multi and answered is None and not decision
          and not decision_id):
        candidates = services.mentions.open_requests(
            conn, task_id=tid, recipient=sender, author=target)
        if len(candidates) == 1:
            settled = candidates[0]
        elif len(candidates) > 1:
            services.ledger.emit_audit(
                conn, role_slug=sender, task_id=tid,
                action="mention.reply.ambiguous",
                payload={"activity_id": activity_id,
                         "open_requests": [row["id"] for row in candidates],
                         "note": "no request_id; requests left open"})
            conn.commit()
    request_author = None
    if settled is not None:
        parent = conn.execute(
            "SELECT role_slug, payload_json FROM activities WHERE id=?",
            (int(settled["activity_id"]),)).fetchone()
        request_author = (str(parent["role_slug"] or "human")
                          if parent is not None else None)
    routed_recipient = None
    handled_in = None
    if (settled is not None and request_author not in
            (None, "human", "system", "workflow",
             services.roles.ONBOARDING_SLUG)):
        # The reply returns to the context the request was asked from, through
        # the reply-run seam (authorization / busy queue / pending decision).
        scope, address = _request_reply_target(settled, tid)
        source_address = {"task_id": tid}
        if source_ctx.get("step_id"):
            source_address["slice_id"] = source_ctx["step_id"]
        if source_ctx.get("slice_key"):
            source_address["cycle_id"] = source_ctx["slice_key"]
        original = ""
        if parent is not None:
            try:
                original = str(json.loads(
                    parent["payload_json"] or "{}").get("message") or "")
            except (TypeError, ValueError):
                original = ""
        prompt = (f"[回复请求 #{settled['id']}] {sender} 回复：\n{message}\n\n"
                  f"原请求：{original[:600]}")
        try:
            route = services.replies.create_reply_run(
                conn, task_id=tid, target_role=request_author,
                reply_scope=scope, source_address=source_address,
                target_address=address, message=prompt,
                reply_to=str(settled["activity_id"]), sender=sender,
                allow_temporary=True)
        except services.replies.ReplyError as exc:
            services.ledger.emit_audit(
                conn, role_slug=sender, task_id=tid,
                action="mention.reply.blocked",
                payload={"activity_id": activity_id,
                         "request_id": settled["id"], "error": str(exc)})
            conn.commit()
            raise HTTPException(
                status_code=getattr(exc, "status_code", 409),
                detail=str(exc)) from exc
        handled_in = route.get("handled_in_context_address")
        routed_recipient = request_author
        delivery_id = delivery_ids.get(request_author)
        if delivery_id is not None:
            services.mentions.mark(conn, delivery_id, "woken", by="api")
            woken.add(request_author)
        orchestrator = getattr(request.app.state, "orchestrator", None)
        run = route.get("run")
        if orchestrator is not None and run and not route.get("queued"):
            try:
                event = ("resume" if str(run.get("status")) == "suspended"
                         else "wake")
                orchestrator.pump(
                    request.app.state.db_path, run["id"], event, {})
            except Exception:  # noqa: BLE001 —— 回复已落库，pump 失败由调度重试
                logger.exception("reply run pump failed run=%s", run["id"])
    if settled is not None:
        # Record which request this message answered on the reply itself.
        reply_row = conn.execute(
            "SELECT payload_json FROM activities WHERE id=?",
            (activity_id,)).fetchone()
        if reply_row is not None:
            try:
                reply_payload = json.loads(reply_row["payload_json"] or "{}")
            except (TypeError, ValueError):
                reply_payload = {}
            reply_payload["request_id"] = str(settled["id"])
            conn.execute(
                "UPDATE activities SET payload_json=? WHERE id=?",
                (json.dumps(reply_payload, ensure_ascii=False), activity_id))
        services.mentions.settle_request(
            conn, str(settled["id"]), by=sender,
            reply_activity_id=activity_id,
            handled_in=handled_in or {"task_id": tid})
        conn.commit()
    if role_recipients:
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
        sender = auth.role or "human"
        for recipient in role_recipients:
            if recipient == routed_recipient:
                continue  # the request-bound reply run already handles it
            target_role = services.roles.get(conn, recipient)
            is_planner = (
                recipient == services.roles.ONBOARDING_SLUG
                or (bool(task.get("planner"))
                    and recipient == task.get("planner")))
            # Cindy（内置 onboarding 助理）即使没有 roles 行也应可被 @ 触发重规划；
            # workflow/system 永远不作为可唤醒目标。
            target_exists = (
                recipient not in pseudo_targets
                and (recipient == services.roles.ONBOARDING_SLUG
                     or (target_role is not None
                         and bool(target_role.get("enabled", True))))
            )
            if not target_exists:
                continue  # 角色不存在/已禁用：只记录 mention，不唤醒
            if is_planner and task.get("status") not in ("done", "closed"):
                # 自然人或其它角色 @planner/Cindy：首次规划阶段先澄清；已有
                # workflow 的任务仍走原来的规划/修订判断。
                clarified = _clarify_if_needed(
                    conn, request, tid, recipient, _assignee_slugs(conn, tid),
                    human_message=f"{sender} 通过 @{recipient} 指示：\n{message}",
                    sender=sender)
                if clarified is None:
                    # 由 planner 自己判断如何处理，不是系统替人决策。
                    try:
                        services.planning.start_planner_run(
                            conn,
                            request.app.state.db_path,
                            getattr(request.app.state, "orchestrator", None),
                            tid,
                            recipient,
                            assignees=_assignee_slugs(conn, tid),
                            extra_constraint=(
                                f"{sender} 通过 @{recipient} 指示：\n{message}\n\n"
                                "请按你的规划职责判断下一步：能用增量修订表达时先用 "
                                "`anvil workflow revise --preview` 判断并提交修订草案；"
                                "否则提交/修订完整 workflow 草案；不需要时直接回复并说明理由。"
                                "角色分配只能由 planner 在 workflow/loop 模板中定义。"),
                            replace_active=True,
                        )
                        woken.add(recipient)
                        events.publish_task(
                            conn,
                            {"id": tid, "kind": "plan", "planner": recipient})
                    except Exception:  # noqa: BLE001 —— 规划失败不阻断 mention
                        pass
                else:
                    woken.add(recipient)
            elif answered is None:
                try:
                    woke = _wake_mentioned_role(
                        conn, request, task, recipient, message, sender, wf,
                        source_slice_key=source_ctx["slice_key"],
                        source_run_id=source_ctx["run_id"],
                        source_step_id=source_ctx["step_id"],
                        request_id=delivery_ids.get(recipient),
                        explicit_mode=body.get("context_mode"))
                except Exception as exc:  # one recipient must not fail the batch
                    logger.warning(
                        "mention wake failed for %s on %s: %s",
                        recipient, tid, exc)
                    woke = False
                if woke:
                    woken.add(recipient)
    if answered is not None:
        # 精确唤醒该决策所在 slice 的 run；不经过上下文路由，避免唤醒别的 slice。
        _wake_answered_decision(conn, request, answered, message)
        woken.update(recipient for recipient in recipients
                     if recipient != "human")
    if woken:
        for recipient in woken:
            delivery_id = delivery_ids.get(recipient)
            if delivery_id is None:
                continue
            services.mentions.mark(conn, delivery_id, "woken", by="api")
        conn.commit()
    for recipient in recipients:
        events.publish_task(
            conn, {"id": tid, "kind": "mention", "target": recipient})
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
    """作者编辑自己仍 live 的整条提及消息（保留 activity id，多收件人一起更新）。"""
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
    events.publish_task(conn, {"id": tid, "kind": "mention", "action": "edit"})
    return services.tasks.get(conn, tid)


@router.post("/{tid}/mentions/{mention_id}/withdraw", response_model=TaskOut)
def withdraw_task_mention(tid: str, mention_id: str,
                          conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """作者撤回自己仍 live 的整条提及消息；抑制所有未响应投递并解除待办。"""
    _assert_session_task(conn, auth, tid)
    _mention_in_task(conn, tid, mention_id)
    try:
        services.tasks.withdraw_mention(
            conn, int(mention_id), actor=auth.role or "human")
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _mention_mutation_error(exc)
    events.publish_task(conn, {"id": tid, "kind": "mention", "action": "withdraw"})
    return services.tasks.get(conn, tid)


@router.get("/{tid}/decisions", response_model=list[DecisionRequestOut])
def list_decisions(tid: str, state: str | None = Query(default=None),
                   conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Slice 级决策请求：pending / answered / superseded / cancelled。"""
    access.assert_task_read(conn, auth, tid)
    if state is not None and state not in slice_decisions.STATES:
        raise HTTPException(status_code=400, detail="invalid decision state")
    return slice_decisions.list_for_task(conn, tid, state=state)
