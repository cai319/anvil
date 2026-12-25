"""Workflow endpoints: read models and thin mutation adapters (#486)."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from .. import services
from ..services import workflow_waits
from ..api_models import ContractRouter
from ..api_models.workflow import (
    CycleSlicesOut, CycleSplitPlanOut, CycleSplitPlansOut, DispatchPlanOut,
    InstantiateCycleSlicesOut, ReworkPacketsOut, SplitPlanContextOut,
)
from ..deps import Auth, get_auth, get_db, require_human
from ..public_contract import strip_deprecated_cycle_fields
from ..schemas import (
    BindRolesIn, CycleSplitPlanIn, EntryMaterialDeliveryIn,
    EntryMaterialReadIn, StepDecideIn, StepEscalateIn, StepPlanIn,
    StepReplanIn, StepReviewIn, StepSubmitIn, TaskLeasesOut, TaskWeightOut,
    WeightAuthoritiesOut, WorkflowGraphOut, WorkflowHistoryOut,
    WorkflowMetricsOut, WorkflowOut, WorkflowRejectIn, WorkflowReservationsIn,
    WorkflowRestartIn, WorkflowRevisionIn, WorkflowSlicesOut,
    WorkflowSummaryOut, WorkflowWeightIn, WorkingSetBindingIn,
    WorkingSetSubmitIn,
)
from ..services import check_ledger as check_ledger_service
from ..services import decision_packet as decision_packet_service
from ..services import dossier as dossier_service
from ..services import execution_read_model as execution_read_model_service
from ..services import leases as lease_service
from ..services import loop_slices as loop_slices_service
from ..services import metrics as metrics_service
from ..services import replay as replay_service
from ..services import reviews as review_service
from ..services import slices as slices_service
from ..services import workflow as workflow_service
from ..services import workflow_contract as workflow_contract_service
from ..services import working_set as working_set_service
from ..services.use_cases import workflow as workflow_use_cases
from ..workflow_payload import normalize_affected_steps
from . import access
from .cycle_input import reject_legacy_execution_query
from .use_case_adapter import principal_of, runtime_hooks

router = ContractRouter()


def _assert_workflow_task(conn, wid: str, auth: Auth) -> dict:
    wf = workflow_service.get_workflow(conn, wid)
    if wf is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    access.assert_task_read(conn, auth, str(wf["task_id"]))
    return wf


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
    access.assert_task_read(conn, auth, tid)
    summary = services.workflow.get_summary_for_task(conn, tid)
    if summary is None:
        raise HTTPException(status_code=404, detail="task has no workflow")
    if not access.is_agent(auth):
        summary["run_waits"] = workflow_waits.run_waits(conn, summary)
    return _attach_pending_revision(conn, summary)


@router.get("/workflows/{wid}/summary", response_model=WorkflowSummaryOut)
def get_workflow_summary(wid: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    summary = services.workflow.get_summary(conn, wid)
    if summary is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    access.assert_task_read(conn, auth, str(summary["task_id"]))
    if not access.is_agent(auth):
        summary["run_waits"] = workflow_waits.run_waits(conn, summary)
    return _attach_pending_revision(conn, summary)


@router.get("/tasks/{tid}/workflows", response_model=list[WorkflowHistoryOut])
def list_task_workflows(tid: str, conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    return services.workflow.list_for_task(conn, tid)


@router.get("/workflows/{wid}", response_model=WorkflowOut)
def get_workflow(wid: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    wf = _assert_workflow_task(conn, wid, auth)
    wf["dispatch"] = services.workflow.explain_dispatch(conn, wf)
    return _attach_pending_revision(conn, wf)


@router.get("/workflows/{wid}/dispatch-plan", response_model=DispatchPlanOut)
@router.get("/workflows/{wid}/explain", response_model=DispatchPlanOut)
def get_dispatch_plan(wid: str, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    """Read-only plan→commit explanation for every pending Slice (#478)."""
    _assert_workflow_task(conn, wid, auth)
    from ..services import dispatch_plan
    return dispatch_plan.explain(conn, wid)


@router.get("/workflows/{wid}/slices", response_model=WorkflowSlicesOut)
def get_slices(wid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_workflow_task(conn, wid, auth)
    payload = slices_service.read_model(conn, wid)
    if payload is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    return payload


@router.get("/workflows/{wid}/rework-packets", response_model=ReworkPacketsOut)
def get_rework_packets(wid: str, conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    """#481: structured ReworkPackets targeting physical Slices of this workflow."""
    _assert_workflow_task(conn, wid, auth)
    from ..services import rework
    return {"workflow_id": wid,
            "packets": rework.list_packets(conn, workflow_id=wid)}


@router.get("/workflows/{wid}/cycles", response_model=dict)
def get_execution_cycles(
        wid: str, request: Request,
        loop_item_id: str | None = None,
        cycle_id: str | None = None,
        limit: int | None = Query(None, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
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
    return workflow_use_cases.rebuild_dossier(
        conn, principal_of(auth), wid)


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
def reserve_paths(tid: str, body: WorkflowReservationsIn,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.reserve_paths(
        conn, principal_of(auth), tid, body)


@router.delete("/tasks/{tid}/reservations")
def release_reservations(tid: str, body: WorkflowReservationsIn,
                         conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.release_reservations(
        conn, principal_of(auth), tid, body)


@router.post("/tasks/{tid}/workflow/restart")
def restart_workflow(tid: str, body: WorkflowRestartIn, request: Request,
                     conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return workflow_use_cases.restart_workflow(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/tasks/{tid}/workflow-weight", response_model=WeightAuthoritiesOut)
def get_workflow_weight(tid: str, conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    from ..services import weights as weight_service
    try:
        return weight_service.authorities(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/tasks/{tid}/workflow-weight", response_model=TaskWeightOut)
def set_workflow_weight(tid: str, body: WorkflowWeightIn,
                        conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    return workflow_use_cases.set_workflow_weight(
        conn, principal_of(auth), tid, body)


@router.delete("/tasks/{tid}/workflow-weight", response_model=TaskWeightOut)
def clear_workflow_weight(tid: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    return workflow_use_cases.clear_workflow_weight(
        conn, principal_of(auth), tid)


@router.post("/workflows/{wid}/revisions/preview")
def preview_workflow_revision(wid: str, body: WorkflowRevisionIn,
                              conn=Depends(get_db),
                              auth: Auth = Depends(get_auth)):
    return workflow_use_cases.preview_workflow_revision(
        conn, principal_of(auth), wid, body)


@router.post("/workflows/{wid}/revisions", status_code=201)
def create_workflow_revision(wid: str, body: WorkflowRevisionIn,
                             request: Request, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return workflow_use_cases.create_workflow_revision(
        conn, principal_of(auth), wid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/workflows/{wid}/steps/{sid}/packet")
def get_packet(wid: str, sid: str, conn=Depends(get_db),
               auth: Auth = Depends(get_auth)):
    wf = _assert_workflow_task(conn, wid, auth)
    step = next((s for s in wf["steps"] if s["step_id"] == sid), None)
    if step is None:
        raise HTTPException(status_code=404, detail="step not found")
    authority = review_service.authority_of(step)
    active = (
        step["status"] in ("running", "submitted")
        and (step.get("gate") or step.get("kind") == "decision")
    )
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
    return workflow_use_cases.refresh_packet(
        conn, principal_of(auth), wid, sid)


@router.post("/workflows/{wid}/steps/{sid}/submit")
def submit_step(wid: str, sid: str, body: StepSubmitIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.submit_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/decide")
def decide_step(wid: str, sid: str, body: StepDecideIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.decide_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/escalate")
def escalate_step(wid: str, sid: str, body: StepEscalateIn, request: Request,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.escalate_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/replan")
def replan_step(wid: str, sid: str, body: StepReplanIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.replan_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/plan")
def plan_step(wid: str, sid: str, body: StepPlanIn, request: Request,
              conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return workflow_use_cases.plan_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/review")
def review_step(wid: str, sid: str, body: StepReviewIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return workflow_use_cases.review_step(
        conn, principal_of(auth), wid, sid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/workflows/{wid}/steps/{sid}/retry")
def retry_step(wid: str, sid: str, request: Request, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    return workflow_use_cases.retry_step(
        conn, principal_of(auth), wid, sid,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/workflows/{wid}/flat-slices", response_model=dict)
def list_flat_slices(wid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    rows = [dict(row) for row in conn.execute(
        "SELECT slice_id, step_id, title, role_slug, status, run_id, lease_id, "
        "fence_token, cycle_id, logical_step_id, is_entry_slice, slice_kind, "
        "kind, gate, decision_authority, recovery_count, failure_reason, "
        "next_retry_at, depends_on_json, updated_at "
        "FROM workflow_slices WHERE workflow_id=? AND cycle_id IS NULL "
        "AND COALESCE(slice_kind,'')!='loop_header' ORDER BY slice_id",
        (wid,)).fetchall()]
    from ..services import readiness
    readiness.annotate_steps(
        rows, readiness.workflow_slice_readiness(conn, wid, rows))
    for row in rows:
        row["depends_on"] = json.loads(row.pop("depends_on_json", None) or "[]")
    return {"workflow_id": wid, "slices": rows}


@router.get("/workflows/{wid}/contract", response_model=dict)
def get_workflow_contract(wid: str, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    from ..services.tasks import ConflictError
    try:
        return workflow_contract_service.contract_read_model(conn, wid)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/workflows/{wid}/bind-roles", response_model=dict)
def bind_workflow_roles(wid: str, body: BindRolesIn, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    return workflow_use_cases.bind_workflow_roles(
        conn, principal_of(auth), wid, body)


@router.get("/workflows/{wid}/split-plan-context", response_model=SplitPlanContextOut)
def get_split_plan_context(wid: str, conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    """Read-only Split Planner context: approved Loop Body Logical Steps."""
    return workflow_use_cases.split_plan_context(
        conn, principal_of(auth), wid)


@router.get("/workflows/{wid}/cycle-split-plans", response_model=CycleSplitPlansOut)
def list_cycle_split_plans(wid: str, loop_item_id: str | None = None,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """List Split Plans for a workflow (newest first, with cycles/materials)."""
    return workflow_use_cases.list_cycle_split_plans(
        conn, principal_of(auth), wid, loop_item_id=loop_item_id)


@router.post("/workflows/{wid}/cycle-split-plans", status_code=201,
             response_model=CycleSplitPlanOut)
def submit_cycle_split_plan(wid: str, body: CycleSplitPlanIn,
                            conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    return workflow_use_cases.submit_cycle_split_plan(
        conn, principal_of(auth), wid, body)


@router.post("/cycle-split-plans/{plan_id}/publish", response_model=CycleSplitPlanOut)
def publish_cycle_split_plan(plan_id: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return workflow_use_cases.publish_cycle_split_plan(
        conn, principal_of(auth), plan_id)


@router.get("/cycle-split-plans/{plan_id}", response_model=CycleSplitPlanOut)
def get_cycle_split_plan(plan_id: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    return workflow_use_cases.get_cycle_split_plan(
        conn, principal_of(auth), plan_id)


@router.post("/cycle-split-plans/{plan_id}/instantiate", response_model=InstantiateCycleSlicesOut)
def instantiate_cycle_slices(plan_id: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return workflow_use_cases.instantiate_cycle_slices(
        conn, principal_of(auth), plan_id)


@router.get("/workflows/{wid}/cycles/{cid}/slices", response_model=CycleSlicesOut)
def get_cycle_slices(wid: str, cid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    return {"workflow_id": wid, "cycle_id": cid,
            "slices": loop_slices_service.cycle_slices(conn, wid, cid)}


@router.get("/slices/{sid}/entry-materials", response_model=dict)
def get_entry_materials(sid: str, attempt_id: str | None = None,
                        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    try:
        return {"slice_id": sid,
                "materials": working_set_service.entry_material_state(
                    conn, sid, attempt_id=attempt_id)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/slices/{sid}/entry-material-deliveries", response_model=dict)
def record_entry_material_delivery(sid: str, body: EntryMaterialDeliveryIn,
                                   conn=Depends(get_db),
                                   auth: Auth = Depends(get_auth)):
    return workflow_use_cases.record_entry_material_delivery(
        conn, principal_of(auth), sid, body)


@router.post("/slices/{sid}/entry-material-reads", response_model=dict)
def record_entry_material_read(sid: str, body: EntryMaterialReadIn,
                               conn=Depends(get_db),
                               auth: Auth = Depends(get_auth)):
    return workflow_use_cases.record_entry_material_read(
        conn, principal_of(auth), sid, body)


@router.post("/slices/{sid}/working-set", status_code=201, response_model=dict)
def submit_working_set(sid: str, body: WorkingSetSubmitIn,
                       conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    return workflow_use_cases.submit_working_set(
        conn, principal_of(auth), sid, body)


@router.post("/slices/{sid}/working-set-binding", status_code=201,
             response_model=dict)
def bind_working_set(sid: str, body: WorkingSetBindingIn,
                     conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    return workflow_use_cases.bind_working_set(
        conn, principal_of(auth), sid, body)


@router.get("/cycles/{cid}/working-sets", response_model=dict)
def list_cycle_working_sets(cid: str, conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    return {"cycle_id": cid,
            "working_sets": working_set_service.list_working_sets(conn, cid)}


@router.post("/workflows/{wid}/approve", response_model=dict)
def approve_workflow_revision(wid: str, conn=Depends(get_db),
                              auth: Auth = Depends(require_human)):
    return workflow_use_cases.approve_workflow_revision(
        conn, principal_of(auth), wid)


@router.post("/workflows/{wid}/reject", response_model=dict)
def reject_workflow_revision(wid: str, body: WorkflowRejectIn | None = None,
                             conn=Depends(get_db),
                             auth: Auth = Depends(require_human)):
    return workflow_use_cases.reject_workflow_revision(
        conn, principal_of(auth), wid, body)
