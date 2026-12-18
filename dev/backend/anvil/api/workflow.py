"""Workflow 端点：任务工作流查询、角色步骤提交、人工 gate 审核/重试。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from .. import services
from ..deps import Auth, get_auth, get_db, require_human
from ..workflow_payload import normalize_affected_steps
from ..public_contract import strip_deprecated_cycle_fields
from ..schemas import (
    TaskLeasesOut, TaskWeightOut, WeightAuthoritiesOut, WorkflowGraphOut,
    WorkflowHistoryOut, WorkflowMetricsOut, WorkflowOut, WorkflowSlicesOut,
    WorkflowSummaryOut,
)
from ..sandbox.errors import QuotaExceeded
from ..services.tasks import ConflictError
from ..services import check_ledger as check_ledger_service
from ..services import decision_packet as decision_packet_service
from ..services import dossier as dossier_service
from ..services import leases as lease_service
from ..services import metrics as metrics_service
from ..services import replay as replay_service
from ..services import reviews as review_service
from ..services import slices as slices_service
from ..services import weights as weight_service
from ..services import workflow_contract as workflow_contract_service
from ..services import cycle_split_plan as split_plan_service
from ..services import execution_read_model as execution_read_model_service
from ..services import loop_slices as loop_slices_service
from ..services import working_set as working_set_service
from . import access, events
from .cycle_input import reject_legacy_execution_query

from ..api_models import ContractRouter

router = ContractRouter()


def _attach_pending_revision(conn, wf: dict) -> dict:
    drafts = services.board.list_drafts(conn, source_task=wf["task_id"])
    rev = next((d for d in drafts if d.get("kind") == "workflow_revision"
                and d.get("status") == "pending"
                and (d.get("tree") or {}).get("base_workflow_id") == wf["id"]), None)
    if rev:
        impact = dict((rev.get("tree") or {}).get("impact") or {})
        if "affected_steps" in impact:
            impact["affected_steps"] = normalize_affected_steps(
                impact["affected_steps"], context=str(wf.get("id") or ""))
        wf["pending_revision"] = {
            "draft_id": rev["id"],
            "impact": impact,
            "created_by": rev.get("created_by"),
        }
    return strip_deprecated_cycle_fields(wf)


@router.get("/tasks/{tid}/workflow", response_model=WorkflowOut)
def get_task_workflow(tid: str, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    wf = services.workflow.get_for_task(conn, tid)
    if wf is None:
        raise HTTPException(status_code=404, detail="task has no workflow")
    return _attach_pending_revision(conn, wf)


@router.get("/tasks/{tid}/workflow/summary", response_model=WorkflowSummaryOut)
def get_task_workflow_summary(tid: str, conn=Depends(get_db),
                              auth: Auth = Depends(get_auth)):
    """Compact workflow polling payload (#448): no definition or heavy detail."""
    access.assert_task_read(conn, auth, tid)
    summary = services.workflow.get_summary_for_task(conn, tid)
    if summary is None:
        raise HTTPException(status_code=404, detail="task has no workflow")
    return _attach_pending_revision(conn, summary)


@router.get("/workflows/{wid}/summary", response_model=WorkflowSummaryOut)
def get_workflow_summary(wid: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    summary = services.workflow.get_summary(conn, wid)
    if summary is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    access.assert_task_read(conn, auth, str(summary["task_id"]))
    return _attach_pending_revision(conn, summary)


@router.get("/tasks/{tid}/workflows", response_model=list[WorkflowHistoryOut])
def list_task_workflows(tid: str, conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    """任务的执行历史；旧执行保留为 terminated，不覆盖。"""
    access.assert_task_read(conn, auth, tid)
    return services.workflow.list_for_task(conn, tid)


@router.get("/workflows/{wid}", response_model=WorkflowOut)
def get_workflow(wid: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    wf = _assert_workflow_task(conn, wid, auth)
    wf["dispatch"] = services.workflow.explain_dispatch(conn, wf)
    return _attach_pending_revision(conn, wf)


@router.get("/workflows/{wid}/slices", response_model=WorkflowSlicesOut)
def get_slices(wid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Slice/cycle 只读模型：每行 step 一个 slice，cycle_key 分组为 cycle。

    契约保持可扩展；loop、cycle 规格与 pending 决策字段由 read_model 填充。
    """
    _assert_workflow_task(conn, wid, auth)
    payload = slices_service.read_model(conn, wid)
    if payload is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    return payload


@router.get("/workflows/{wid}/cycles", response_model=dict)
def get_execution_cycles(
        wid: str, request: Request,
        loop_item_id: str | None = None,
        cycle_id: str | None = None,
        limit: int | None = Query(None, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Canonical execution Cycles with status aggregated from Slice statuses.

    v1.8x #227: address cycles by ``cycle_id``; ``cycle_key`` is a response
    label only and is rejected as a request filter.
    """
    reject_legacy_execution_query(request)
    _assert_workflow_task(conn, wid, auth)
    return execution_read_model_service.list_cycles(
        conn, wid, loop_item_id=loop_item_id, cycle_id=cycle_id,
        limit=limit, offset=offset)


@router.get("/workflows/{wid}/execution-slices", response_model=dict)
def get_execution_slices(
        wid: str,
        cycle_id: str | None = None,
        slice_id: str | None = None,
        loop_item_id: str | None = None,
        status: str | None = None,
        limit: int | None = Query(None, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Canonical execution Slices; flat Slices have a null Cycle."""
    _assert_workflow_task(conn, wid, auth)
    return execution_read_model_service.list_slices(
        conn, wid, cycle_id=cycle_id, slice_id=slice_id,
        loop_item_id=loop_item_id, status=status, limit=limit, offset=offset)


@router.get("/workflows/{wid}/metrics", response_model=WorkflowMetricsOut)
def get_metrics(wid: str, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    _assert_workflow_task(conn, wid, auth)
    try:
        return metrics_service.compute(conn, wid)
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")


@router.get("/workflows/{wid}/check-ledger")
def get_check_ledger(wid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    """结构化检查台账与 GLOSSARY 指标报告（N_total / 有效红 / 可机械化等）。"""
    _assert_workflow_task(conn, wid, auth)
    try:
        return check_ledger_service.report(conn, wid)
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")


@router.get("/workflows/{wid}/check-ledger/rows")
def get_check_ledger_rows(wid: str, record_type: str | None = None,
                          conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    _assert_workflow_task(conn, wid, auth)
    return check_ledger_service.rows(
        conn, workflow_id=wid, record_type=record_type)


@router.get("/workflows/{wid}/graph", response_model=WorkflowGraphOut)
def get_graph(wid: str, mode: str = "actual", conn=Depends(get_db),
              auth: Auth = Depends(get_auth)):
    _assert_workflow_task(conn, wid, auth)
    try:
        if mode == "planned":
            return metrics_service.planned_graph(conn, wid)
        if mode == "diff":
            return metrics_service.graph_diff(conn, wid)
        return metrics_service.actual_graph(conn, wid)
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")


@router.get("/workflows/{wid}/dossier")
def get_dossier(wid: str, format: str = "json", conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    _assert_workflow_task(conn, wid, auth)
    payload = dossier_service.get(conn, wid)
    if payload is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    if format == "md":
        body = dossier_service.render_md(payload)
        return Response(
            content=body, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="dossier-{wid[:8]}.md"'})
    return payload


@router.post("/workflows/{wid}/dossier/rebuild")
def rebuild_dossier(wid: str, conn=Depends(get_db),
                    auth: Auth = Depends(require_human)):
    payload = dossier_service.persist(conn, wid)
    if payload is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    return payload


@router.get("/tasks/{tid}/dossier")
def get_task_dossier(tid: str, workflow_id: str | None = None,
                     format: str = "json", conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    wid = workflow_id
    if wid is None:
        row = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
        wid = row["id"] if row else None
    else:
        owned = conn.execute(
            "SELECT 1 FROM workflows WHERE id=? AND task_id=?",
            (wid, tid)).fetchone()
        if owned is None:
            raise HTTPException(status_code=404, detail="workflow not found for task")
    if wid is None:
        raise HTTPException(status_code=404, detail="task has no workflow")
    payload = dossier_service.get(conn, wid)
    if payload is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    if format == "md":
        body = dossier_service.render_md(payload)
        return Response(
            content=body, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="dossier-{wid[:8]}.md"'})
    return payload


@router.get("/tasks/{tid}/replay/log")
def download_replay_log(tid: str, conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    """Export the complete task replay (metadata + workflow + event stream) as .log."""
    access.assert_task_read(conn, auth, tid)
    try:
        content = replay_service.render_log(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    filename = replay_service.log_filename(tid)
    return Response(
        content=content, media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/tasks/{tid}/leases", response_model=TaskLeasesOut)
def list_leases(tid: str, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    steps = [dict(r) for r in conn.execute(
        "SELECT s.workflow_id, s.step_id, s.status, s.lease_id, s.fence_token, "
        "l.holder, l.expires_at, l.status AS lease_status "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "LEFT JOIN leases l ON l.id=s.lease_id "
        "WHERE w.task_id=? AND s.lease_id IS NOT NULL "
        "ORDER BY s.updated_at DESC", (tid,)).fetchall()]
    return {"paths": lease_service.for_task(conn, tid), "steps": steps}


@router.post("/tasks/{tid}/reservations")
def reserve_paths(tid: str, body: dict, conn=Depends(get_db),
                  auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    paths = body.get("paths") or []
    if not isinstance(paths, list) or not paths:
        raise HTTPException(status_code=422, detail="paths is required")
    holder = auth.role or str(body.get("holder") or "human")
    if holder == "human" and body.get("holder"):
        holder = str(body["holder"])
    try:
        lease_service.reserve_paths(
            conn, tid, [str(p) for p in paths], holder=holder,
            ttl_seconds=body.get("ttl_seconds"))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"paths": lease_service.for_task(conn, tid)}


@router.delete("/tasks/{tid}/reservations")
def release_reservations(tid: str, body: dict, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    paths = body.get("paths") or []
    holder = auth.role or "human"
    if holder == "human" and body.get("holder"):
        holder = str(body["holder"])
    count = lease_service.release_paths(conn, tid, [str(p) for p in paths], holder)
    return {"released": count}


@router.post("/tasks/{tid}/workflow/restart")
def restart_workflow(tid: str, body: dict, conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """Terminate the current execution and start a new one with the same definition."""
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="task has no running workflow")
    wf = services.workflow.get_workflow(conn, row["id"])
    definition = (wf or {}).get("definition") or {}
    if not definition:
        raise HTTPException(status_code=409, detail="workflow has no definition")
    try:
        new_wf = services.workflow.create_workflow(
            conn, tid, definition, created_by="human",
            enforce_role_coverage=False, restart_running=True,
            # 重新执行的是已有定义：存量 decide==verify 模板必须继续可用，
            # decide 走 stage 槽；新定义仍在校验阶段拒绝相等角色。
            allow_equal_decide_verify=True,
            restart_reason=body.get("reason") or "人工调整流程强度后重新执行",
            restart_note=body.get("note"))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "workflow_restarted"})
    return new_wf


@router.get("/tasks/{tid}/workflow-weight", response_model=WeightAuthoritiesOut)
def get_workflow_weight(tid: str, conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    """Requested (task) vs effective (workflow) weight — one authority each."""
    access.assert_task_read(conn, auth, tid)
    try:
        return weight_service.authorities(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/tasks/{tid}/workflow-weight", response_model=TaskWeightOut)
def set_workflow_weight(tid: str, body: dict, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    try:
        return weight_service.set_task_weight(
            conn, tid, body.get("weight"), body.get("reason"))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.delete("/tasks/{tid}/workflow-weight", response_model=TaskWeightOut)
def clear_workflow_weight(tid: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    try:
        return weight_service.set_task_weight(conn, tid, None)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


def _assert_workflow_task(conn, wid: str, auth: Auth) -> dict:
    wf = services.workflow.get_workflow(conn, wid)
    if wf is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    access.assert_task_read(conn, auth, str(wf["task_id"]))
    return wf


def _assert_revision_actor(conn, wf: dict, auth: Auth) -> None:
    """只有任务 planner / onboarding 助理（Cindy）可提交修订；human 可预览。"""
    if auth.role in (None, "human") or auth.test_bypass:
        return
    task = services.tasks.get(conn, wf["task_id"]) or {}
    planner = str(task.get("planner") or "")
    if auth.role != planner and not services.roles.is_onboarding(conn, auth.role):
        raise HTTPException(
            status_code=403,
            detail="only the task planner or onboarding assistant can submit revisions")


@router.post("/workflows/{wid}/revisions/preview")
def preview_workflow_revision(wid: str, body: dict, conn=Depends(get_db),
                              auth: Auth = Depends(get_auth)):
    wf = _assert_workflow_task(conn, wid, auth)
    _assert_revision_actor(conn, wf, auth)
    intent = body.get("intent") if isinstance(body.get("intent"), dict) else body
    try:
        return services.workflow.preview_revision(conn, wid, intent)
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")


@router.post("/workflows/{wid}/revisions", status_code=201)
def create_workflow_revision(wid: str, body: dict, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    wf = _assert_workflow_task(conn, wid, auth)
    _assert_revision_actor(conn, wf, auth)
    intent = body.get("intent") if isinstance(body.get("intent"), dict) else body
    rationale = str(body.get("rationale") or body.get("goal") or "").strip()
    try:
        draft = services.board.create_revision_draft(
            conn, wid, intent, rationale, auth.role or "human")
    except services.workflow.RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={
            "message": str(exc), "impact": exc.impact})
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": wf["task_id"], "kind": "workflow_revision",
                            "workflow_id": wid, "draft_id": draft.get("id")})
    return draft


@router.get("/workflows/{wid}/steps/{sid}/packet")
def get_packet(wid: str, sid: str, conn=Depends(get_db),
               auth: Auth = Depends(get_auth)):
    """Gate/decision review packet + immutable decisions."""
    wf = _assert_workflow_task(conn, wid, auth)
    step = next((s for s in wf["steps"] if s["step_id"] == sid), None)
    if step is None:
        raise HTTPException(status_code=404, detail="step not found")
    authority = review_service.authority_of(step)
    active = (
        step["status"] in ("running", "submitted")
        and (step.get("gate") or step.get("kind") == "decision")
    )
    # 读接口保持只读：packet 在提交/推进时创建；没有则由人点击「刷新证据」创建。
    packet = review_service.latest_packet(conn, wid, sid) if active else None
    return {
        "step": step,
        "packet": packet,
        "decisions": review_service.decisions_for_step(conn, wid, sid),
        "can_decide": {
            "human": step["status"] == "submitted"
            or (step.get("kind") == "decision" and step["status"] == "running"),
            "role": step.get("kind") == "decision" and step["status"] == "running"
            and authority in ("ai", "joint"),
            "authority": authority,
            "stale_evidence": decision_packet_service.packet_has_stale_evidence(
                packet),
        },
    }


@router.post("/workflows/{wid}/steps/{sid}/packet/refresh")
def refresh_packet(wid: str, sid: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """Rebuild the packet from the latest step evidence (human action)."""
    wf = services.workflow.get_workflow(conn, wid)
    if wf is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    step = next((s for s in wf["steps"] if s["step_id"] == sid), None)
    if step is None:
        raise HTTPException(status_code=404, detail="step not found")
    if step["status"] != "submitted":
        raise HTTPException(status_code=409, detail="step is not awaiting review")
    packet = review_service.ensure_packet(
        conn, wf, step, created_by="human", force=True)
    return {"packet": packet,
            "decisions": review_service.decisions_for_step(conn, wid, sid)}


@router.post("/workflows/{wid}/steps/{sid}/submit")
def submit_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    """角色提交当前步骤（anvil step submit）。"""
    _assert_workflow_task(conn, wid, auth)
    try:
        wf = services.workflow.submit_step(
            conn, wid, sid, auth.role or "", body.get("summary"), auth.run_id,
            body.get("evidence"), body.get("changed_paths"),
            body.get("slice_spec"), body.get("candidate_version_ref"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except review_service.EvidenceError as exc:
        raise HTTPException(status_code=422, detail=f"evidence_invalid: {exc}")
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_submitted", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/decide")
def decide_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    """decision 步骤由决策角色 approve/reject（anvil step decide）。"""
    _assert_workflow_task(conn, wid, auth)
    try:
        wf = services.workflow.decide_step(
            conn, wid, sid, auth.role, bool(body.get("approve")), body.get("feedback"),
            auth.run_id, body.get("packet_id"), body.get("rework_targets"),
            body.get("reasons"), body.get("override_reason"),
            bool(body.get("acknowledge_stale")), body.get("verdicts"),
            body.get("evidence"), body.get("acceptance_criteria"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except services.evidence.EvidenceResolutionError as exc:
        raise HTTPException(status_code=422, detail=exc.as_dict())
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_decision", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/escalate")
def escalate_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
                  auth: Auth = Depends(get_auth)):
    """AI decider escalates a decision to a human with a reason/triggers."""
    _assert_workflow_task(conn, wid, auth)
    try:
        wf = services.workflow.escalate_step(
            conn, wid, sid, auth.role, str(body.get("reason") or ""),
            body.get("triggers"), body.get("proposed_decision"),
            body.get("proposed_feedback"), auth.run_id,
            evidence=body.get("evidence"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except services.evidence.EvidenceResolutionError as exc:
        raise HTTPException(status_code=422, detail=exc.as_dict())
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_escalated", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/replan")
def replan_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    """显式 replan：重开切片 scope，记录原因与新旧 spec 哈希。

    弱化 diff 或第二次 replan 需要由 human 身份批准；旧红/绿证据作废。
    """
    _assert_workflow_task(conn, wid, auth)
    try:
        wf = services.workflow.replan_slice(
            conn, wid, sid, auth.role, str(body.get("reason") or ""),
            new_spec=body.get("slice_spec"),
            red_evidence=body.get("red_evidence"),
            actor_is_human=auth.role == "human",
            approve=bool(body.get("approve")))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_replanned",
                            "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/plan")
def plan_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
              auth: Auth = Depends(get_auth)):
    """plan_slices 步骤由执行角色提交切片计划（anvil step plan）。"""
    _assert_workflow_task(conn, wid, auth)
    try:
        wf = services.workflow.apply_slice_plan(
            conn, wid, sid, auth.role, body, run_id=auth.run_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_planned", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/review")
def review_step(wid: str, sid: str, body: dict, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """人工审核 gate 步骤（通过/驳回）。"""
    try:
        wf = services.workflow.review_step(
            conn, wid, sid, bool(body.get("approve")), body.get("feedback"),
            body.get("reasons"), body.get("rework_targets"), body.get("packet_id"),
            body.get("override_reason"), bool(body.get("acknowledge_stale")),
            body.get("acceptance_criteria"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_review", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.post("/workflows/{wid}/steps/{sid}/retry")
def retry_step(wid: str, sid: str, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    """人工重试失败/驳回的步骤。"""
    try:
        wf = services.workflow.retry_step(conn, wid, sid)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": wf["task_id"], "kind": "step_retry", "slice_id": sid, "workflow_id": wid})
    return strip_deprecated_cycle_fields(wf)


@router.get("/workflows/{wid}/flat-slices", response_model=dict)
def list_flat_slices(wid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    """v1.8x flat execution read model; flat Slices have no cycle."""
    rows = conn.execute(
        "SELECT slice_id, step_id, title, role_slug, status, run_id, lease_id, "
        "fence_token, cycle_id, logical_step_id, is_entry_slice "
        "FROM workflow_slices WHERE workflow_id=? AND slice_kind='flat' "
        "ORDER BY slice_id", (wid,)).fetchall()
    return {"workflow_id": wid, "slices": [dict(row) for row in rows]}


@router.get("/workflows/{wid}/contract", response_model=dict)
def get_workflow_contract(wid: str, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """Contract-layer read model: Logical Step + Role, no cycles."""
    try:
        return workflow_contract_service.contract_read_model(conn, wid)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/workflows/{wid}/bind-roles", response_model=dict)
def bind_workflow_roles(wid: str, body: dict, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    """Write the single canonical Meeple->Role binding for the workflow."""
    if "role_mapping" in body:
        raise HTTPException(
            status_code=422,
            detail="legacy role_mapping input is no longer accepted; send "
                   "meeple_role_binding instead")
    mapping = body.get("meeple_role_binding") or {}
    try:
        return workflow_contract_service.bind_roles(
            conn, wid, mapping, actor="human")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/workflows/{wid}/split-plan-context", response_model=dict)
def get_split_plan_context(wid: str, conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    """Read-only Split Planner context: approved Loop Body Logical Steps."""
    try:
        return split_plan_service.split_plan_context(conn, wid)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/workflows/{wid}/cycle-split-plans", response_model=dict)
def list_cycle_split_plans(wid: str, loop_item_id: str | None = None,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """List Split Plans for a workflow (newest first, with cycles/materials)."""
    try:
        plans = split_plan_service.list_split_plans(
            conn, wid, loop_item_id=loop_item_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"workflow_id": wid, "plans": plans}


def _split_plan_target(conn, wid: str, body: dict) -> tuple[str, str, dict]:
    """Resolve optional target fields from the approved Loop contract."""
    loop_item_id = str(body.get("loop_item_id") or "").strip()
    producer = str(body.get("producer_slice_id") or "").strip()
    raw_plan = body.get("plan")
    if raw_plan is None and isinstance(body.get("cycles"), list):
        raw_plan = {key: value for key, value in body.items()
                    if key not in ("loop_item_id", "producer_slice_id")}
    plan = raw_plan if isinstance(raw_plan, dict) else {}
    if not loop_item_id or not producer:
        ctx = split_plan_service.split_plan_context(conn, wid)
        candidates = [
            loop for loop in ctx["loops"]
            if loop["cycles_source"]["kind"] == "from_step"
        ]
        match = None
        if loop_item_id:
            match = next((
                loop for loop in candidates
                if loop_item_id in (
                    loop["loop_item_id"], loop["step_id"], loop["loop_key"])
            ), None)
        elif len(candidates) == 1:
            match = candidates[0]
        if match is not None:
            loop_item_id = loop_item_id or match["step_id"] or ""
            producer = producer or match["split_plan_producer_step_id"] or ""
    return loop_item_id, producer, plan


@router.post("/workflows/{wid}/cycle-split-plans", status_code=201, response_model=dict)
def submit_cycle_split_plan(wid: str, body: dict, conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    """Producer submits a Cycle Split Plan (validated, not yet published)."""
    try:
        loop_item_id, producer, plan = _split_plan_target(conn, wid, body)
        return split_plan_service.submit_split_plan(
            conn, wid, loop_item_id, producer, plan,
            created_by=auth.role or "role",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/cycle-split-plans/{plan_id}/publish", response_model=dict)
def publish_cycle_split_plan(plan_id: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    """Publish a validated plan; cycles + materials become visible together."""
    try:
        return split_plan_service.publish_split_plan(conn, plan_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/cycle-split-plans/{plan_id}", response_model=dict)
def get_cycle_split_plan(plan_id: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    try:
        return split_plan_service._published(conn, plan_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/cycle-split-plans/{plan_id}/instantiate", response_model=dict)
def instantiate_cycle_slices(plan_id: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    try:
        return {"created": loop_slices_service.instantiate_cycle_slices(
            conn, plan_id)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/workflows/{wid}/cycles/{cid}/slices", response_model=dict)
def get_cycle_slices(wid: str, cid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    return {"workflow_id": wid, "cycle_id": cid,
            "slices": loop_slices_service.cycle_slices(conn, wid, cid)}


# ---- v1.8x #223: entry materials + Cycle Working Set ---------------------

@router.get("/slices/{sid}/entry-materials", response_model=dict)
def get_entry_materials(sid: str, attempt_id: str | None = None,
                        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Entry materials with this Slice/attempt's delivery and read facts."""
    try:
        return {"slice_id": sid,
                "materials": working_set_service.entry_material_state(
                    conn, sid, attempt_id=attempt_id)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/slices/{sid}/entry-material-deliveries", response_model=dict)
def record_entry_material_delivery(sid: str, body: dict,
                                   conn=Depends(get_db),
                                   auth: Auth = Depends(get_auth)):
    """Record the engine's inline/reference delivery of one entry material."""
    try:
        return working_set_service.record_delivery(
            conn,
            material_id=str(body.get("material_id") or ""),
            slice_id=sid,
            attempt_id=body.get("attempt_id") or body.get("run_id"),
            mode=str(body.get("mode") or body.get("delivery_mode") or ""),
            content=body.get("content"),
            ref=body.get("ref"),
            digest=body.get("digest"),
            delivered_by=auth.role or "engine",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/slices/{sid}/entry-material-reads", response_model=dict)
def record_entry_material_read(sid: str, body: dict, conn=Depends(get_db),
                               auth: Auth = Depends(get_auth)):
    """Record an actual read; a listed reference alone is not a read."""
    try:
        return working_set_service.record_read(
            conn,
            material_id=str(body.get("material_id") or ""),
            slice_id=sid,
            attempt_id=body.get("attempt_id") or body.get("run_id"),
            mode=body.get("mode"),
            version=body.get("version"),
            digest=body.get("digest"),
            read_by=auth.role or "agent",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/slices/{sid}/working-set", status_code=201, response_model=dict)
def submit_working_set(sid: str, body: dict, conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    """First-Slice completion gate: reads required, then structural publish."""
    try:
        return working_set_service.submit_working_set(
            conn, sid, body.get("content"),
            attempt_id=body.get("attempt_id") or body.get("run_id"),
            submitter=str(body.get("submitter") or auth.role or "agent"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/slices/{sid}/working-set-binding", status_code=201,
             response_model=dict)
def bind_working_set(sid: str, body: dict, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    """Bind one published Working Set version for a subsequent Slice."""
    version = body.get("version")
    try:
        return working_set_service.bind_working_set(
            conn, sid,
            working_set_id=body.get("working_set_id"),
            version=int(version) if version is not None else None,
            bound_by=auth.role or "engine",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/cycles/{cid}/working-sets", response_model=dict)
def list_cycle_working_sets(cid: str, conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    return {"cycle_id": cid,
            "working_sets": working_set_service.list_working_sets(conn, cid)}


@router.post("/workflows/{wid}/approve", response_model=dict)
def approve_workflow_revision(wid: str, conn=Depends(get_db),
                              auth: Auth = Depends(require_human)):
    """Human-only approval of the latest workflow revision."""
    try:
        return workflow_contract_service.approve_revision(
            conn, wid, actor="human")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        impact = getattr(exc, "impact", None)
        if impact:
            raise HTTPException(status_code=409,
                                detail={"message": str(exc), "impact": impact})
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/workflows/{wid}/reject", response_model=dict)
def reject_workflow_revision(wid: str, body: dict | None = None,
                             conn=Depends(get_db),
                             auth: Auth = Depends(require_human)):
    """Human-only rejection of the latest draft workflow revision."""
    try:
        return workflow_contract_service.reject_revision(
            conn, wid, actor="human",
            reason=(body or {}).get("reason"))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
