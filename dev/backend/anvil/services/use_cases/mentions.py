"""Mention and slice-decision use cases (#486).

Moved from ``anvil.api.tasks.decisions``; HTTP handlers remain thin adapters.
"""
from __future__ import annotations

import json
import logging

from ... import services
from ...util import ConflictError, now_iso
from .. import access_control as access
from .. import interrupt_policy, mention_intent, slice_decisions
from . import inputs
from .errors import (
    BadRequest, Conflict, Forbidden, NotFound, UseCaseError, ValidationFailed,
)
from .message_guard import reject_placeholder_message
from .planning import clarify_if_needed as _clarify_if_needed
from .principal import Principal
from .runtime import RuntimeHooks
from .task_context import auth_run_context, held_conflict

logger = logging.getLogger(__name__)


def _assert_session_task(conn, principal: Principal | None, tid: str) -> None:
    access.assert_task_read(conn, principal, tid)


def _assignee_slugs(conn, tid: str) -> list[str]:
    return [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
        (tid,))]


def _request_reply_target(request_row, task_id: str) -> tuple[str, dict]:
    """The canonical target address/scope a reply request was asked from."""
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


def _mention_recipients(data: dict, *, default: str = "human") -> list[str]:
    """Resolve the recipient list from ``mentions`` or the legacy ``target``."""
    raw = data.get("mentions")
    if raw is None:
        target = str(data.get("target") or default).strip()
        return [target or default]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise BadRequest("mentions must be a list of role slugs")
    recipients: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise BadRequest("mentions must contain role slugs")
        slug = item.strip()
        if not slug or slug in seen:
            continue
        seen.add(slug)
        recipients.append(slug)
    if not recipients:
        raise BadRequest("at least one mention recipient is required")
    limit = services.mentions.MAX_RECIPIENTS
    if len(recipients) > limit:
        raise BadRequest(f"too many recipients (max {limit})")
    return recipients


def _mention_interrupt_hints(data: dict) -> dict:
    """Read the optional additive ``interrupt_hints`` body key safely."""
    raw = data.get("interrupt_hints")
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


def _wake_mentioned_role(conn, hooks: RuntimeHooks, task: dict, target: str,
                         message: str, sender: str, wf: dict | None,
                         *, source_slice_key: str | None = None,
                         source_run_id: str | None = None,
                         source_step_id: str | None = None,
                         request_id: str | None = None,
                         explicit_mode: str | None = None) -> bool:
    """Delegate routing/wake to the service layer (scheduler shares it)."""
    from .. import mention_wake

    return mention_wake.wake_mentioned_role(
        conn, hooks.orchestrator, hooks.db_path or "",
        task, target, message, sender, wf,
        source_slice_key=source_slice_key,
        source_run_id=source_run_id,
        source_step_id=source_step_id,
        request_id=request_id,
        explicit_mode=explicit_mode)


def _decision_coordinates(conn, tid: str, principal: Principal | None) -> dict:
    """Derive decision coordinates from the caller's slice run."""
    run_id = principal.run_id if principal else None
    if not run_id:
        raise BadRequest(
            "decision requires a slice run context (run has no step)")
    run = conn.execute(
        "SELECT task_id, workflow_id, step_id, role_slug FROM runs WHERE id=?",
        (run_id,)).fetchone()
    if run is None or run["task_id"] != tid:
        raise BadRequest("decision run does not match task")
    actor = str(principal.role or "") if principal is not None else ""
    if actor and str(run["role_slug"] or "") != actor:
        raise Forbidden("decision requires the slice's executing role")
    workflow_id = str(run["workflow_id"] or "").strip()
    slice_id = str(run["step_id"] or "").strip()
    if not workflow_id or not slice_id:
        raise BadRequest(
            "decision requires a workflow slice run (missing workflow/step)")
    wf = conn.execute(
        "SELECT task_id, execution_no FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if wf is None or wf["task_id"] != tid:
        raise BadRequest("decision workflow not found")
    step = conn.execute(
        "SELECT s.loop_item_id, COALESCE(c.cycle_key, s.cycle_key) AS cycle_key "
        "FROM workflow_slices s LEFT JOIN cycles c ON c.cycle_id=s.cycle_id "
        "WHERE s.workflow_id=? AND s.slice_id=?",
        (workflow_id, slice_id)).fetchone()
    if step is None:
        raise BadRequest("decision slice not found")
    return {
        "workflow_id": workflow_id,
        "execution_no": int(wf["execution_no"] or 1),
        "slice_id": slice_id,
        "parent_slice_id": None,
        "cycle_key": str(step["cycle_key"] or slice_id),
        "loop_item_id": step["loop_item_id"],
        "run_id": run_id,
    }


def _answer_payload(answer, message: str):
    if answer is not None:
        return answer
    return {"text": message}


def _route_decision_answer(conn, *, task_id: str, sender: str, target: str,
                           reply_to: str | None, message: str,
                           answer, evidence=None) -> dict | None:
    """Route a human's reply to a pending slice decision."""
    if sender != "human" or target in ("human", "workflow", "system"):
        return None
    payload = _answer_payload(answer, message)
    if reply_to:
        decision = slice_decisions.get(conn, reply_to)
        if decision is None or decision["task_id"] != task_id:
            raise NotFound("decision not found")
        if decision["state"] != "pending":
            raise Conflict(
                f"decision {reply_to} is {decision['state']}, not pending")
        return slice_decisions.answer(
            conn, reply_to, answered_by="human", answer_data=payload,
            evidence=evidence)
    pending = slice_decisions.pending_for_role(conn, task_id, target)
    if len(pending) == 1:
        return slice_decisions.answer(
            conn, pending[0]["id"], answered_by="human", answer_data=payload,
            evidence=evidence)
    return None


def _wake_answered_decision(conn, hooks: RuntimeHooks, decision: dict,
                            message: str) -> None:
    """Wake the exact slice run whose decision was answered."""
    from .. import dispatch as dispatch_service
    from .. import runs as runs_service

    orch = hooks.orchestrator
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
        except Exception:  # noqa: BLE001
            pass
        conn.commit()
        if orch:
            try:
                orch.pump(hooks.db_path or "", run["id"],
                          "resume" if status == "suspended" else "wake", {})
            except Exception:  # noqa: BLE001
                pass
    elif status == "running":
        try:
            dispatch_service.append_wake_note(
                conn, run["id"], note,
                once_marker=f"decision-answer {decision['id']}")
            conn.commit()
        except Exception:  # noqa: BLE001
            pass


def mention_task(conn, principal: Principal | None, tid: str, body, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    """@mention a role; route context and wake when needed."""
    runtime = hooks or RuntimeHooks()
    data = inputs.payload(body)
    inputs.reject_legacy_execution_inputs(data)
    _assert_session_task(conn, principal, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    conflict = held_conflict(conn, tid, principal, data)
    if conflict is not None:
        raise conflict
    reply_to = str(data.get("reply_to") or "").strip() or None
    # v1.86.1: ``request_id`` names the exact reply request (a delivery id) this
    # message answers. A reply without one falls back to the single latest open
    # request and never broadcasts across siblings.
    request_id = str(data.get("request_id") or "").strip() or None
    request_row = None
    if request_id is not None:
        request_row = services.mentions.request_row(conn, request_id)
        if (request_row is None
                or str(request_row["task_id"] or "") != str(tid)
                or not int(request_row["reply_required"] or 0)):
            raise NotFound("reply request not found")
        if str(request_row["state"]) not in services.mentions.OPEN_REQUEST_STATES:
            raise Conflict("reply request is already settled")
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
        data.get("mentions") is not None or data.get("target") is not None)
    default_recipient = "human"
    if thread_reply and not explicit_address:
        default_recipient = str(thread_parent["role_slug"] or "human")
        if default_recipient in ("human", "system", "workflow"):
            default_recipient = "human"
    recipients = _mention_recipients(data, default=default_recipient)
    multi = len(recipients) > 1
    # Legacy single-value key: human wins when mixed in, otherwise the first
    # recipient is the message address (``mentions.send`` uses the same rule).
    target = "human" if "human" in recipients else recipients[0]
    message = services.mentions.strip_leading_mentions(
        conn, str(data.get("message") or ""), recipients)
    has_blocker = any(
        data.get(key) is not None
        for key in ("blocker", "blocker_escalation", "escalation"))
    if not has_blocker:
        # Structured blocker escalations may omit a chat body; only plain
        # agent mentions must carry substantive text.
        reject_placeholder_message(
            (principal.role if principal else None) or "human", message,
            channel="mention")
    source_ctx = auth_run_context(conn, principal, tid)
    # v1.8x #227：公开输入是 cycle_id / slice_id（legacy 输入已在上方 422 拒绝）。
    explicit_slice = str(data.get("cycle_id") or "").strip() or None
    if explicit_slice:
        source_ctx = {**source_ctx, "slice_key": explicit_slice}
    explicit_step = str(data.get("slice_id") or "").strip() or None
    if explicit_step:
        source_ctx = {**source_ctx, "step_id": explicit_step}
    sender = (principal.role if principal else None) or "human"
    if request_id is not None:
        parent = conn.execute(
            "SELECT role_slug FROM activities WHERE id=?",
            (int(request_row["activity_id"]),)).fetchone()
        if parent is None or str(parent["role_slug"] or "human") != str(target):
            raise BadRequest("request reply must address the request's author")
        if str(request_row["role_slug"]) != str(sender):
            raise Forbidden("only the request's recipient may answer it")
        if multi:
            raise BadRequest("request_id requires a single recipient")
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
                status = int(getattr(exc, "status_code", 409))
                cls = {403: Forbidden, 409: Conflict, 422: ValidationFailed}.get(
                    status, Conflict)
                raise cls(str(exc)) from exc
    # #307: a structured blocker escalation is keyed by the blocker, not this
    # mention activity.  The adapter validates the payload and delegates the
    # dedupe/evidence/routing to the blockage escalation seam.
    raw_blocker = data.get("blocker")
    if raw_blocker is None:
        raw_blocker = data.get("blocker_escalation")
    if raw_blocker is None:
        raw_blocker = data.get("escalation")
    if raw_blocker is not None:
        from ...services import blocker_escalation

        if not isinstance(raw_blocker, dict):
            raise BadRequest("blocker must be an object")
        reason = str(
            raw_blocker.get("reason") or data.get("message") or "").strip()
        if not reason:
            raise BadRequest("blocker.reason is required")
        evidence = raw_blocker.get("evidence")
        if evidence is None:
            evidence = data.get("evidence")
        if evidence is not None and not isinstance(evidence, list):
            raise BadRequest("blocker.evidence must be a list")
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
            raise ValidationFailed(
                str(exc), detail=exc.as_dict(), details=exc.as_dict()) from exc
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
    need_reply = bool(data.get("need_reply") or data.get("reply_required"))
    notify_only = bool(data.get("notify"))
    decision = bool(data.get("decision"))
    # #349: 可选的逐题结构化回答；纯文本回答仍走 message。未知题号由后端
    # 标 unlinked，不在这里猜测。
    raw_answers = data.get("answers")
    if raw_answers is not None:
        if not isinstance(raw_answers, list) or not all(
                isinstance(item, dict) for item in raw_answers):
            raise BadRequest("answers must be a list of objects")
    answers = raw_answers
    free_text = data.get("free_text")
    if free_text is not None and not isinstance(free_text, str):
        raise BadRequest("free_text must be a string")
    if notify_only and (need_reply or decision):
        raise BadRequest("--notify cannot be combined with --need-reply/--decision")
    # Single-recipient semantics must not fan out: a decision, a decision
    # answer, or a clarification round only makes sense for one human.
    if multi and decision:
        raise BadRequest("decision requires a single human recipient")
    if multi and reply_to and not thread_reply:
        raise BadRequest("reply_to requires a single recipient")
    if multi and clarify:
        raise BadRequest("clarification requires a single human recipient")
    park = bool(data.get("park"))
    # #479: execution-period autonomy applies to execution runs only.
    # Clarification and planning are pre-execution L1 interaction (brief
    # confirmation / draft approval): questions and blockers stay human-visible
    # and are never downgraded or turned into local recovery.
    run_stage = str(source_ctx.get("stage") or "")
    run_origin = str(source_ctx.get("origin") or "")
    pre_execution = (
        clarify
        or run_stage in ("clarify", "planning")
        or run_origin == "clarify"
    )
    in_execution_run = bool(
        source_ctx.get("run_id") or source_ctx.get("step_id")
        or source_ctx.get("workflow_id"))
    policy_downgraded = False
    # v1.82 P3a / v1.88.0: 真正创建 human mention 之前咨询打断必要性。
    # decision 分支由正式 L1 门禁接管；非 human 目标与 pre-execution L1 不经过
    # 策略。审计与 mention 写在同一事务里（record 不自提交，mention 末尾统一
    # commit）。
    if target == "human" and not decision and not pre_execution:
        requested_need_reply = need_reply
        # Local retry is only a candidate for a reply-required mention with a
        # concrete run/step context; negotiation is available whenever a
        # responsible peer role exists. A plain notification never recovers.
        can_recover = (
            need_reply
            and bool(source_ctx.get("run_id") or source_ctx.get("step_id")))
        candidates: tuple = ()
        if need_reply:
            # Prefer a cheap local retry in an execution run; when the budget
            # is spent (or there is no run/step context) negotiate with the
            # responsible peer before any human interruption.
            candidates = (
                (interrupt_policy.RecoveryAction.RETRY,
                 interrupt_policy.RecoveryAction.NEGOTIATE)
                if can_recover
                else (interrupt_policy.RecoveryAction.NEGOTIATE,))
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
            hints=_mention_interrupt_hints(data),
            recovery_candidates=candidates,
            actor_role=sender,
        )
        interrupt_decision = _consult_interrupt(conn, interrupt_request)
        # v1.88.0: L2 interrupt governance is always on. Non-gating help is
        # routed to peer negotiation / local recovery / notification; only
        # substantive gating facts keep (or upgrade to) a reply-required
        # mention. L1 gates are untouched.
        error = interrupt_policy.local_recovery_error(
            interrupt_decision, prefix="mention_local_recovery",
            suffix="instead of a human mention")
        if error is not None:
            # Commit the audit before handing back an actionable error;
            # no mention activity is created.
            conn.commit()
            raise error
        error = interrupt_policy.peer_negotiation_error(
            interrupt_decision, prefix="mention_peer_negotiation",
            suffix="instead of a human mention")
        if error is not None:
            conn.commit()
            raise error
        if (interrupt_decision.disposition
                is interrupt_policy.InterruptDisposition.ASK):
            # Gating/fail-open upgrades a default notification to a
            # reply-required mention.
            need_reply = True
        elif (interrupt_decision.disposition
                is interrupt_policy.InterruptDisposition.NOTIFY):
            # The message becomes a notification; the caller's park intent is
            # preserved for the downstream mention write.
            need_reply = False
            if requested_need_reply or in_execution_run:
                policy_downgraded = True
    answered = None
    # A fan-out message has no single decision to answer implicitly, and a
    # thread reply's ``reply_to`` names the parent message, not a decision.
    if not decision and not multi and not thread_reply:
        try:
            answered = _route_decision_answer(
                conn, task_id=tid, sender=sender, target=target,
                reply_to=reply_to,
                message=message, answer=data.get("answer"),
                evidence=data.get("evidence"))
        except services.evidence.EvidenceResolutionError as exc:
            raise ValidationFailed(str(exc), detail=exc.as_dict(), details=exc.as_dict())
    decision_id: str | None = None
    question_block = None
    if decision:
        # 契约：decision 只能由非 human 角色发给 human；问题块非法直接 400。
        sender = (principal.role if principal else None) or "human"
        if sender == "human":
            raise BadRequest("only a role run can request a human decision")
        if target != "human":
            raise BadRequest("decision target must be human")
        coordinates = _decision_coordinates(conn, tid, principal)
        # 严格解析一次：--decision 的非法块在持久化前 400。
        question_block = mention_intent.parse_question_block(message, strict=True)
        if question_block.status is mention_intent.QuestionBlockStatus.INVALID:
            raise BadRequest(
                question_block.diagnostic or "invalid anvil-questions block")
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
            run_id=(principal.run_id if principal else None),
            message=message,
            hints=_mention_interrupt_hints(data),
            actor_role=sender,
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
        "question_block": (
            mention_intent.QuestionBlock() if policy_downgraded
            else question_block),
        "answers": answers,
        "free_text": free_text,
    }
    # Resolve legacy replies before inserting the new message. A rejected
    # reply must never be visible to the outbox as a generic mention.
    settled = request_row
    ambiguous = []
    if (settled is None and not multi and answered is None
            and not decision and not decision_id):
        candidates = services.mentions.open_requests(
            conn, task_id=tid, recipient=sender, author=target)
        if len(candidates) == 1:
            settled = candidates[0]
        elif len(candidates) > 1:
            ambiguous = [row["id"] for row in candidates]
    request_author = None
    if settled is not None:
        parent = conn.execute(
            "SELECT role_slug, payload_json FROM activities WHERE id=?",
            (int(settled["activity_id"]),)).fetchone()
        request_author = (str(parent["role_slug"] or "human")
                          if parent is not None else None)
    route = None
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
                allow_temporary=True, commit=False)
        except services.replies.ReplyError as exc:
            services.ledger.emit_audit(
                conn, role_slug=sender, task_id=tid,
                action="mention.reply.blocked",
                payload={"request_activity_id": settled["activity_id"],
                         "request_id": settled["id"], "error": str(exc)})
            conn.commit()
            status = int(getattr(exc, "status_code", 409))
            cls = {403: Forbidden, 409: Conflict, 422: ValidationFailed}.get(
                status, Conflict)
            raise cls(str(exc)) from exc
        handled_in = route.get("handled_in_context_address")
        routed_recipient = request_author

    # Admission has not committed the new run or its wake note. Bind the
    # activity to its request and commit everything before any external pump.
    with conn:
        try:
            if thread_reply:
                sent = services.mentions.reply(
                    conn, activity_id=int(thread_parent["id"]),
                    sender=sender, body=message,
                    mentions=recipients, intent_flags=intent_flags, commit=False)
            else:
                sent = services.mentions.send(
                    conn, task_id=tid, sender=sender, body=message,
                    mentions=recipients, thread_id=data.get("thread_id"),
                    intent_flags=intent_flags, commit=False)
        except ValueError as exc:
            raise BadRequest(str(exc))
        result = sent["task"]
        activity_id = sent["activity_id"]
        # One delivery per recipient; a recipient is marked woken only when this
        # request actually woke it.  Everything else stays pending for the
        # scheduler outbox.
        delivery_ids = {
            row["role_slug"]: row["id"] for row in conn.execute(
                "SELECT id, role_slug FROM mention_deliveries WHERE activity_id=?",
                (activity_id,)).fetchall()}
        leases = {}
        stamp = now_iso()
        for recipient, delivery_id in delivery_ids.items():
            if recipient not in ("human", "system", "workflow", routed_recipient):
                lease = services.mentions.claim_wake(conn, delivery_id, stamp)
                if lease:
                    leases[recipient] = lease
        if ambiguous:
            services.ledger.emit_audit(
                conn, role_slug=sender, task_id=tid,
                action="mention.reply.ambiguous",
                payload={"activity_id": activity_id, "open_requests": ambiguous,
                         "note": "no request_id; requests left open"})
        if routed_recipient is not None:
            run = route.get("run")
            if (runtime.orchestrator is not None and run and not route.get("queued")
                    and run.get("status") == "suspended"):
                from .. import step_less_admission

                if not step_less_admission.reserve_resume(conn, run):
                    raise Conflict("reply target changed during admission")
            services.mentions.mark(
                conn, delivery_ids[routed_recipient], "woken", by="api")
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
            answered_request = services.mentions.settle_request(
                conn, str(settled["id"]), by=sender,
                reply_activity_id=activity_id,
                handled_in=handled_in or {"task_id": tid})
            if answered_request is None:
                raise Conflict("reply request is already settled")

    if route is not None:
        orchestrator = runtime.orchestrator
        run = route.get("run")
        if orchestrator is not None and run and not route.get("queued"):
            try:
                event = ("resume" if str(run.get("status")) == "suspended"
                         else "wake")
                orchestrator.pump(runtime.db_path or "", run["id"], event, {})
            except Exception:  # noqa: BLE001 —— 回复已落库，pump 失败由调度重试
                logger.exception("reply run pump failed run=%s", run["id"])
    woken: set[str] = set()
    # 澄清轮次与问题批次由 tasks.mention 在同一个事务内记录（#348），这里
    # 不再重复调用，避免 malformed 诊断重复写入。
    # workflow/system 是系统伪发送者，不是真实角色；即使历史数据里有同名 role 行，
    # 也不允许通过 @ 唤醒它。
    pseudo_targets = {"workflow", "system"}
    role_recipients = [r for r in recipients if r in leases]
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
        sender = (principal.role if principal else None) or "human"
        for recipient in role_recipients:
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
                    conn, tid, recipient, _assignee_slugs(conn, tid), runtime,
                    human_message=f"{sender} 通过 @{recipient} 指示：\n{message}",
                    sender=sender)
                if clarified is None:
                    # 由 planner 自己判断如何处理，不是系统替人决策。
                    try:
                        services.planning.start_planner_run(
                            conn,
                            runtime.db_path or "",
                            runtime.orchestrator,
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
                        runtime.publish(
                            conn,
                            {"id": tid, "kind": "plan", "planner": recipient})
                    except Exception:  # noqa: BLE001 —— 规划失败不阻断 mention
                        pass
                else:
                    woken.add(recipient)
            elif answered is None:
                try:
                    woke = _wake_mentioned_role(
                        conn, runtime, task, recipient, message, sender, wf,
                        source_slice_key=source_ctx["slice_key"],
                        source_run_id=source_ctx["run_id"],
                        source_step_id=source_ctx["step_id"],
                        request_id=delivery_ids.get(recipient),
                        explicit_mode=data.get("context_mode"))
                except Exception as exc:  # one recipient must not fail the batch
                    logger.warning(
                        "mention wake failed for %s on %s: %s",
                        recipient, tid, exc)
                    woke = False
                if woke:
                    woken.add(recipient)
    if answered is not None:
        # 精确唤醒该决策所在 slice 的 run；不经过上下文路由，避免唤醒别的 slice。
        _wake_answered_decision(conn, runtime, answered, message)
        woken.update(recipient for recipient in recipients
                     if recipient != "human")
    with conn:
        for recipient, lease in leases.items():
            delivery_id = delivery_ids[recipient]
            if (services.mentions.release_wake(conn, delivery_id, lease)
                    and recipient in woken):
                services.mentions.mark(conn, delivery_id, "woken", by="api")
    for recipient in recipients:
        runtime.publish(
            conn, {"id": tid, "kind": "mention", "target": recipient})
    return result


def _mention_in_task(conn, tid: str, mention_id: str):
    row = conn.execute(
        "SELECT id, task_id FROM activities WHERE id=? AND kind='mention'",
        (str(mention_id),)).fetchone()
    if row is None or row["task_id"] != tid:
        raise NotFound("mention not found")
    return row


def _mention_mutation_error(exc: Exception) -> UseCaseError:
    if isinstance(exc, PermissionError):
        return Forbidden(str(exc))
    if isinstance(exc, LookupError):
        return NotFound(str(exc))
    if isinstance(exc, ConflictError):
        return Conflict(str(exc))
    return BadRequest(str(exc))


def edit_task_mention(conn, principal: Principal | None, tid: str,
                      mention_id: str, body, *,
                      hooks: RuntimeHooks | None = None) -> dict:
    """Author edits their still-live mention (keeps activity id)."""
    _assert_session_task(conn, principal, tid)
    _mention_in_task(conn, tid, mention_id)
    data = inputs.payload(body)
    message = str(data.get("message") or "")
    if not message.strip():
        raise ValidationFailed("mention message is required")
    try:
        services.tasks.edit_mention(
            conn, int(mention_id),
            actor=(principal.role if principal else None) or "human",
            message=message)
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _mention_mutation_error(exc) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "mention", "action": "edit"})
    return services.tasks.get(conn, tid)


def withdraw_task_mention(conn, principal: Principal | None, tid: str,
                          mention_id: str, *,
                          hooks: RuntimeHooks | None = None) -> dict:
    """Author withdraws their still-live mention."""
    _assert_session_task(conn, principal, tid)
    _mention_in_task(conn, tid, mention_id)
    try:
        services.tasks.withdraw_mention(
            conn, int(mention_id),
            actor=(principal.role if principal else None) or "human")
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _mention_mutation_error(exc) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "mention", "action": "withdraw"})
    return services.tasks.get(conn, tid)


def list_decisions(conn, principal: Principal | None, tid: str,
                   state: str | None = None) -> list[dict]:
    access.assert_task_read(conn, principal, tid)
    if state is not None and state not in slice_decisions.STATES:
        raise BadRequest("invalid decision state")
    return slice_decisions.list_for_task(conn, tid, state=state)
