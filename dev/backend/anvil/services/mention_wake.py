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
from ..util import jdumps, now_iso
from . import context_window_policy, context_router, ledger
from . import dispatch as dispatch_service
from . import findings as findings_service
from . import governance as governance_service
from . import roles as roles_service
from . import runs as runs_service

logger = logging.getLogger("anvil.services.mention_wake")


def _record_outcome(sink: dict | None, **fields) -> None:
    if sink is not None:
        sink.clear()
        sink.update(fields)


def _admission_blocked(conn: sqlite3.Connection, task: dict, target: str,
                       result) -> None:
    """Persist the explicit blocked reason so outbox/callers can audit it."""
    try:
        conn.commit()
    except sqlite3.Error:
        pass


def _admission_gate(conn: sqlite3.Connection, task: dict, target: str, *,
                    stage: str | None = None,
                    exclude_run_id: str | None = None,
                    surface: str):
    return governance_service.admission_gate(
        conn, task, target, stage=stage, surface=surface,
        exclude_run_id=exclude_run_id, audit=True)


def _run_waiting_for_human(conn: sqlite3.Connection, run: dict) -> bool:
    """True when a suspended run is parked on a human wait anchor.

    New slice-level pending decisions take priority; legacy waits derive from
    the latest unresolved parked @human mention (stable anchor, not started_at).
    """
    try:
        from . import slice_decisions
        if slice_decisions.pending_for_run(conn, run):
            return True
    except Exception:  # noqa: BLE001 —— 判定失败时按普通挂起处理
        pass
    task_id = run.get("task_id")
    role = run.get("role_slug")
    if not task_id or not role:
        return False
    try:
        from . import tasks as tasks_service
        return tasks_service.waiting_for_human(
            conn, task_id, role, run.get("cycle_key"),
            step_id=run.get("step_id"), since=run.get("started_at"))
    except Exception:  # noqa: BLE001 —— 分类失败按普通挂起处理
        return False


def wake_mentioned_role(conn: sqlite3.Connection, orchestrator, db_path: str,
                        task: dict, target: str, message: str, sender: str,
                        wf: dict | None, *,
                        source_slice_key: str | None = None,
                        source_run_id: str | None = None,
                        source_step_id: str | None = None,
                        request_id: str | None = None,
                        explicit_mode: str | None = None,
                        outcome: dict | None = None) -> bool:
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
        except dispatch_service.DispatchError as exc:
            if str(exc).startswith("dispatch blocked by governance"):
                # frozen/预算/并发/配额熔断：不能退化成 reply run 绕过治理闸门。
                # admission_gate already persisted dispatch.suppressed; commit
                # so the audit survives when the caller treats this as no-op.
                try:
                    conn.commit()
                except Exception:  # noqa: BLE001
                    pass
                _record_outcome(
                    outcome, status="blocked", reason=str(exc),
                    blocked_by="governance")
                return False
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
        step_run = runs_service.find_running_step_run(
            conn, target_task_id, target, slice_key=target_slice)
    active = step_run or runs_service.find_active_run(
        conn, target_task_id, target, slice_key=target_slice)
    using_step_run = active is step_run and step_run is not None
    if active:
        status = str(active.get("status") or "")
        if status == "suspended":
            # 挂起等待下一条消息：resume 现有 run，复用该上下文。
            # 但若该 run 正在等待人工（稳定 @human 锚点 / pending 决策），
            # 非人类 mention 不能借 resume 绕过 HITL：保留 wake_note 并继续等待，
            # 等人工回复后由人工路径唤醒。显式 human 回复/mention 仍可 resume。
            if (sender not in (None, "human")
                    and _run_waiting_for_human(conn, active)):
                try:
                    dispatch_service.append_wake_note(
                        conn, active["id"],
                        f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                        f"{request_note}\n\n"
                        "（该 run 正在等待人工确认，消息已保留；人工处理后继续。）")
                    conn.commit()
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "wake note append failed run=%s role=%s",
                        active["id"], target)
                _record_outcome(
                    outcome, status="deferred", reason="target_waiting_human",
                    run_id=active["id"])
                return True
            gate = _admission_gate(
                conn, task, target, stage=active.get("stage"),
                exclude_run_id=active["id"], surface="mention.resume")
            if not gate.allowed:
                _admission_blocked(conn, task, target, gate)
                _record_outcome(
                    outcome, status="blocked", reason=gate.reason,
                    blocked_by=gate.blocked_by, outcome=gate.outcome,
                    run_id=active["id"])
                return False
            hidden = (
                target_task_id != task["id"]
                or (source_slice_key is not None
                    and source_slice_key != target_slice))
            if hidden:
                # 跨 task/跨切片的 mention 不在目标 run 的 transcript 里；
                # 用一次性 wake_note 把请求本身带过去。
                try:
                    dispatch_service.append_wake_note(
                        conn, active["id"],
                        f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                        f"{request_note}\n\n"
                        "请在本上下文处理该请求；处理完按系统回切提示返回原上下文。")
                except Exception:  # noqa: BLE001
                    pass
            if mode == "switch" and not using_step_run:
                try:
                    dispatch_service.record_context_return(
                        conn, switched_run_id=active["id"],
                        return_context_key=decision.get("current_context_key"),
                        return_run_id=decision.get("current_run_id"))
                except Exception:  # noqa: BLE001
                    pass
            # A new mention message starts a fresh idle-suspension window; the
            # bounded reaper only abandons runs that keep suspending with no
            # new messages.
            try:
                runs_service.reset_idle_suspend_count(conn, active["id"])
                conn.commit()
            except Exception:  # noqa: BLE001 —— counter reset is best effort
                pass
            if orchestrator:
                try:
                    orchestrator.pump(db_path, active["id"], "resume", {})
                    return True
                except Exception:  # noqa: BLE001
                    return False
            return False
        if status in ("submitted", "reviewing"):
            # HITL 评审中的 run 不能被 mention 拉回执行；这是临时等待而非
            # 终态不可达：outbox 据此延后重投，不消耗重试预算/不建 L3 卡。
            _record_outcome(
                outcome, status="deferred", reason="target_in_review",
                run_id=active["id"], target_status=status)
            return False
        if status in ("created", "projecting"):
            # run 还没真正启动：把 mention 作为一次性 wake_note 带过去，由它
            # 自己的 spawn 渲染进提示词，不另建 reply run。
            gate = _admission_gate(
                conn, task, target, stage=active.get("stage"),
                exclude_run_id=active["id"], surface="mention.coalesce")
            if not gate.allowed:
                _admission_blocked(conn, task, target, gate)
                _record_outcome(
                    outcome, status="blocked", reason=gate.reason,
                    blocked_by=gate.blocked_by, outcome=gate.outcome,
                    run_id=active["id"])
                return False
            try:
                dispatch_service.append_wake_note(
                    conn, active["id"],
                    f"来源任务 {task['id']} 的 {sender} @你：\n{message}"
                    f"{request_note}")
                conn.commit()
            except Exception:  # noqa: BLE001
                logger.exception(
                    "wake note append failed run=%s role=%s", active["id"], target)
            if orchestrator:
                try:
                    orchestrator.pump(db_path, active["id"], "wake", {})
                    return True
                except Exception:  # noqa: BLE001
                    return False
            return False
        # running：不能 resume（会重复投递）。若已有排队 run，合并到那一条
        # （跨 task 也合并）；否则才新建一条排队 run，避免连续 @ 生成多个
        # 同任务 run 占满并发额度。
        if status == "running" and using_step_run:
            # A5b: the target already has a running workflow step run. Do not
            # create a second step-less reply run alongside it (two active
            # runs for one role/turn consume concurrency and duplicate the
            # context). Defer this mention until the step run is resumable
            # (suspend) or finishes; the outbox retry will then reuse it.
            _record_outcome(
                outcome, status="deferred", reason="target_step_running",
                run_id=active["id"])
            return False
        if status == "running":
            queued = conn.execute(
                "SELECT * FROM runs WHERE task_id=? AND role_slug=? "
                "AND status IN ('created','projecting') "
                "AND COALESCE(step_id,'')='' "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (target_task_id, target),
            ).fetchone()
            if queued:
                gate = _admission_gate(
                    conn, task, target, stage=queued["stage"],
                    exclude_run_id=queued["id"], surface="mention.coalesce")
                if not gate.allowed:
                    _admission_blocked(conn, task, target, gate)
                    _record_outcome(
                        outcome, status="blocked", reason=gate.reason,
                        blocked_by=gate.blocked_by, outcome=gate.outcome,
                        run_id=queued["id"])
                    return False
                prefix = (f"来源任务 {task['id']} 的 {sender} @你：\n"
                          if target_task_id != task["id"] else
                          f"{sender} @你：\n")
                try:
                    dispatch_service.append_wake_note(
                        conn, queued["id"], f"{prefix}{message}{request_note}")
                    conn.commit()
                except Exception:  # noqa: BLE001
                    pass
                if orchestrator:
                    try:
                        orchestrator.pump(db_path, queued["id"], "wake", {})
                        _record_outcome(
                            outcome, status="reused", run_id=queued["id"],
                            reused=True)
                        return True
                    except Exception:  # noqa: BLE001
                        return False
                return False

    source_note = (
        f"来源任务：{task['id']}"
        + (f" / 切片 {source_slice_key}" if source_slice_key else "")
        + (f"\n请求编号：{request_id}（回复时使用 "
           f"`anvil task mention --request-id {request_id}`）"
           if request_id else "")
        + f"\n路由：{mode}（{', '.join(decision.get('reasons') or [])}）\n\n")
    if findings_mode:
        admission = governance_service.admit_step_less_run(
            conn, task=task, role=target, stage=None,
            surface="mention.findings",
            create=lambda: runs_service.create_run(
                conn, target, target_task_id,
                prompt=("[anvil:findings]你在任务会话中被 "
                        f"{sender} @：\n{message}\n\n"
                        "请复核/更新问题板 findings；完成后执行 "
                        "`anvil finding complete --task $ANVIL_TASK_ID --summary \"...\"`。"),
                # #338: a handoff within a workflow inherits its fixed map.
                workflow_id=(wf.get("id") if wf else None),
                commit=False))
    elif wf is not None or target == roles_service.ONBOARDING_SLUG:
        admission = governance_service.admit_step_less_run(
            conn, task=task, role=target,
            stage=context_window_policy.REPLY_STAGE,
            surface="mention.reply",
            create=lambda: runs_service.create_run(
                conn, target, target_task_id,
                prompt=("[anvil:reply]你在任务会话中被 "
                        f"{sender} @：\n{source_note}{message}\n\n"
                        "请评估该反馈并回复你的判断与依据。"),
                workflow_id=(wf.get("id") if wf else None),
                # #375: no active Slice work Run -> Task-level reply slot. The run
                # must not carry a Cycle key: that would address a Cycle slot and
                # can race/overwrite the Slice work slot.
                slice_key=None, stage=context_window_policy.REPLY_STAGE,
                origin="mention", commit=False))
    else:
        admission = governance_service.admit_step_less_run(
            conn, task=task, role=target,
            stage=context_window_policy.REPLY_STAGE,
            surface="mention.reply",
            create=lambda: runs_service.create_run(
                conn, target, target_task_id,
                workflow_id=(wf.get("id") if wf else None),
                slice_key=None, stage=context_window_policy.REPLY_STAGE,
                origin="mention", commit=False))
    if not admission.allowed:
        conn.commit()
        _record_outcome(
            outcome, status="blocked", reason=admission.reason,
            blocked_by=admission.blocked_by, outcome=admission.outcome)
        return False
    run = admission.run
    if admission.reused and run is not None:
        # Concurrent creator won the race: merge into the existing run.
        try:
            dispatch_service.append_wake_note(
                conn, run["id"], f"来源任务 {task['id']} 的 {sender} @你：\n"
                f"{message}{request_note}")
            conn.commit()
        except Exception:  # noqa: BLE001
            pass
        if orchestrator:
            try:
                event = ("resume" if str(run.get("status")) == "suspended"
                         else "wake")
                orchestrator.pump(db_path, run["id"], event, {})
            except Exception:  # noqa: BLE001
                return False
        _record_outcome(
            outcome, status="reused", run_id=run.get("id"), reused=True)
        return bool(orchestrator)
    if not findings_mode:
        # #375: record the resolved Task-level reply slot. The source Cycle is
        # kept only as an ignored coordinate for audit.
        try:
            ledger.emit_audit(
                conn, role_slug=target, task_id=target_task_id,
                action="context.reply_slot_resolved",
                payload=jdumps({
                    "run_id": run["id"],
                    "context_key": context_window_policy.reply_slot(target_task_id),
                    "target_role_slug": target,
                    "reply_scope": "mention",
                    "ignored_cycle_key": target_slice,
                }),
                now=now_iso())
            conn.commit()
        except Exception:  # noqa: BLE001 —— 审计失败不阻断唤醒
            pass
    # 回复 run 结束后应回到步骤 run：即使 mode=reuse（同 task+slice），只要
    # 已找到 running step 的 run 也要 arm 回切，而不是只写一条 activity。
    return_run_id = step_run["id"] if step_run else decision.get("current_run_id")
    if return_run_id and (step_run or mode == "switch"):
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
    if orchestrator:
        try:
            orchestrator.pump(db_path, run["id"], "wake", {})
            _record_outcome(
                outcome, status="created", run_id=run.get("id"),
                reused=False)
            return True
        except Exception:  # noqa: BLE001
            return False
    return False
