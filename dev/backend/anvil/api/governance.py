"""治理端点（M2）：租约回收 tick / 全场冻结 / Token 用量与预算 / 审计。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .. import services
from ..services import tokens as tokens_service
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import TaskOut
from ..util import ConflictError
from . import events

from ..api_models import ContractRouter

router = ContractRouter()


def _actor(auth: Auth) -> str:
    """Audit actor for human-triggered state changes (test bypass is human)."""
    if auth.test_bypass or auth.role in (None, "", "human"):
        return "human"
    return str(auth.role)


def _retry_failed_step(conn, retry) -> dict:
    """Retry a failed workflow step after a manual runtime resume (P3).

    ``retry`` is ``{"workflow_id": ..., "step_id": ...}``. The target is
    validated with the read-only Context Preflight first (#509): terminated
    workflow/task targets raise 409, repairable deterministic context gaps
    trigger/join automatic remediation with structured state (no doomed verify
    run), and runtime/quota/transient failures keep the existing retry path.
    """
    retry = retry if isinstance(retry, dict) else {}
    workflow_id = str(retry.get("workflow_id") or "").strip()
    step_id = str(retry.get("step_id") or "").strip()
    if not workflow_id or not step_id:
        raise HTTPException(
            status_code=400,
            detail="retry requires workflow_id and step_id")
    from ..services import retry_gate
    try:
        triage = retry_gate.preflight_retry_action(
            conn, workflow_id, step_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    wf = triage["workflow"]
    step = triage["step"]
    from ..services.failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES
    pending_scheduled = (
        step.get("status") == "pending"
        and (bool(step.get("next_retry_at"))
             or str(step.get("failure_reason") or "")
             in PROVIDER_LIMIT_FAILURE_CLASSES))
    failure_class = str(step.get("failure_reason") or "")
    runtime_failure = (
        failure_class in retry_gate.RUNTIME_RECOVERY_FAILURE_CLASSES)
    # Failed/rejected AND pending steps (e.g. a second resume-and-retry while
    # automatic remediation already requeued the verify) join the structured
    # remediation state instead of returning a no-op "step is pending".
    if step.get("status") in ("failed", "rejected", "pending"):
        if (triage["action"] == retry_gate.ACTION_AUTO_REMEDIATION
                and not runtime_failure):
            auto = retry_gate.run_auto_remediation(
                conn, workflow_id=workflow_id, step_id=step_id,
                preflight_result=triage["preflight"], trigger="resume_retry")
            try:
                conn.commit()
            except Exception:  # noqa: BLE001 - remediation owns its commit
                pass
            # Leave a historical failure card open (read-only auto-remediation
            # progress); it auto-closes when remediation completes.
            return {"requested": True, "retried": False,
                    "status": "auto_remediation",
                    "workflow_id": workflow_id, "step_id": step_id,
                    "auto_remediation": auto}
    if step.get("status") not in ("failed", "rejected") and not pending_scheduled:
        return {"requested": True, "retried": False,
                "workflow_id": workflow_id, "step_id": step_id,
                "reason": f"step is {step.get('status')}"}
    try:
        result = services.workflow.retry_step(conn, workflow_id, step_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    auto = result.get("auto_remediation") if isinstance(result, dict) else None
    retried = bool(result.get("retried", True)) if isinstance(result, dict) else True
    if auto is not None:
        return {"requested": True, "retried": False,
                "status": "auto_remediation",
                "workflow_id": workflow_id, "step_id": step_id,
                "auto_remediation": auto}
    if retried:
        # The human acted on the step_failure card; close it so it does not
        # linger after the step is queued again (no-op when absent).
        from ..services import step_failure
        try:
            step_failure.resolve(conn, workflow_id=workflow_id, step_id=step_id)
            conn.commit()
        except (ValueError, LookupError):
            pass
    return {"requested": True, "retried": retried,
            "workflow_id": workflow_id, "step_id": step_id}


@router.post("/control/tick")
def control_tick(request: Request, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    """编排器 tick：回收 lease 过期的认领，并处理已登记的 claim 延迟释放。"""
    force = bool(getattr(request.app.state, "test_auth", False))
    result = services.governance.tick(conn, force=force)
    result["released_claims"] = services.tasks.process_release_requests(conn)
    return result


@router.get("/control/freeze")
def get_freeze(conn=Depends(get_db)):
    return {"frozen": services.governance.is_frozen(conn)}


@router.post("/control/freeze")
def set_freeze(body: dict, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    return services.governance.set_freeze(conn, bool(body.get("frozen", False)))


@router.post("/control/freeze-all")
def freeze_all(conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return services.governance.set_freeze(conn, True)


@router.post("/control/resume-all")
def resume_all(conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return services.governance.set_freeze(conn, False)


@router.get("/budget")
def get_budget(conn=Depends(get_db)):
    """今日 Token 用量 + 四层闸门上限（前端只读，与 get_freeze/list_audit 一致无 token）。"""
    return services.governance.budget_status(conn)


@router.put("/budget")
def update_budget(body: dict, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """设置系统级/运行时级并发上限与每日 Token 预算（design §5.6 / §6.5）。

    只更新请求里出现的字段；`daily_token_budget: ""` 表示清除预算（不限）。
    """
    kwargs = {k: body[k] for k in (
        "max_parallel_system", "max_parallel_runtime", "communication_reserve",
        "daily_token_budget"
    ) if k in body}
    try:
        return services.governance.update_limits(conn, **kwargs)
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/control/dispatch-decision")
def get_dispatch_decision(task_id: str, role: str, now: str | None = None,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    """#303: current dispatch decision + circuit state for a (task, role).

    Read-only: it evaluates the same seam the scheduler and manual claim use
    and never changes dispatch state. ``now`` may be supplied to inspect a
    decision at a specific instant.
    """
    task = services.tasks.get(conn, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    decision = services.dispatch_policy.evaluate(
        conn, task, role, now=now, audit=False)
    return decision.as_dict()


@router.get("/control/runtime-circuits")
def list_runtime_circuits(now: str | None = None, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    """#308: runtime-scoped provider circuits (scope key, window, escalation)."""
    return services.dispatch_policy.runtime_circuits(conn, now=now)


@router.post("/control/runtime-circuits/{runtime_id}/resume")
def resume_runtime_circuit(runtime_id: str, body: dict | None = None,
                           conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    """#308: manual resume clears only this runtime's quota circuit.

    Persists an audited reset marker through ``dispatch_policy.clear`` and
    resolves the incident's escalation card. Task/role circuits and other
    runtimes are untouched.
    """
    reason = body.get("reason") if isinstance(body, dict) else None
    retry = body.get("retry") if isinstance(body, dict) else None
    try:
        result = services.runtime_quota.resume_runtime(
            conn, runtime_id, actor=_actor(auth), reason=reason, retry=retry)
    except LookupError:
        raise HTTPException(status_code=404, detail="runtime not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    # P3: optional resume-and-retry. Backward compatible: without ``retry``
    # the response is exactly the #308 resume result.
    if retry is not None:
        try:
            result["retry"] = _retry_failed_step(conn, retry)
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
    return result


@router.get("/tokens")
def token_summary(scope: str | None = None,
                  date_from: str | None = Query(default=None, alias="from"),
                  date_to: str | None = Query(default=None, alias="to"),
                  breakdown: Literal["origin", "status", "role", "stage", "day"]
                  | None = None,
                  top_runs: int | None = Query(default=None, ge=1, le=200),
                  metrics: bool = False,
                  conn=Depends(get_db)):
    """Token totals plus optional additive attribution views (#360).

    Default response is unchanged; ``breakdown``, ``top_runs`` and ``metrics``
    are only added when explicitly requested.
    """
    since_reset = scope is None
    result = tokens_service.summary(
        conn, scope=scope, date_from=date_from, date_to=date_to,
        since_reset=since_reset)
    if breakdown:
        result["breakdown"] = tokens_service.breakdown(
            conn, breakdown, scope=scope, date_from=date_from, date_to=date_to,
            since_reset=since_reset)
    if top_runs:
        result["top_runs"] = tokens_service.top_runs(
            conn, limit=top_runs, since=date_from, scope=scope,
            date_to=date_to, since_reset=since_reset)
    if metrics:
        result["metrics"] = tokens_service.observability(
            conn, scope=scope, date_from=date_from, date_to=date_to,
            since_reset=since_reset)
    return result


@router.post("/tokens/reset")
def reset_tokens(conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """Reset the global token counter; history remains in token_usage."""
    return tokens_service.reset(conn)


@router.get("/work-items")
def list_work_items(kind: str | None = None, pending: bool = True,
                    role: str | None = None, task_id: str | None = None,
                    limit: int = 200, conn=Depends(get_db),
                    auth: Auth = Depends(require_human)):
    """四类 durable work item 的统一只读清单（wake/reminder/action_card/draft）。"""
    return services.work_items.list_items(
        conn, kinds=[kind] if kind else None, pending_only=pending,
        role=role, task_id=task_id, limit=limit)


@router.get("/hitl/metrics")
def get_hitl_metrics(now: str | None = None, since: str | None = None,
                     until: str | None = None, task_id: str | None = None,
                     conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """HITL health: SLA/noise/autonomy metrics + open L3 ops (H11)."""
    metrics = services.hitl_metrics.snapshot(
        conn, now=now, since=since, until=until, task_id=task_id)
    noise = services.hitl_metrics.noise_report(
        conn, now=now, since=since, until=until, task_id=task_id)
    ops = services.hitl_metrics.open_ops(conn, task_id=task_id)
    return {"metrics": metrics, "noise": noise, "l3_ops": ops}


@router.get("/audit")
def list_audit(task_id: str | None = None, role: str | None = None,
               action: str | None = None,
               date_from: str | None = Query(default=None, alias="from"),
               date_to: str | None = Query(default=None, alias="to"),
               limit: int = 100, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    return services.governance.list_audit(
        conn, task_id=task_id, limit=limit, role=role, action=action,
        date_from=date_from, date_to=date_to,
    )
