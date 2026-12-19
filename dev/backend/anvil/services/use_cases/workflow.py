"""Workflow use cases: step lifecycle, revisions, plans and working sets (#486)."""
from __future__ import annotations

from ...public_contract import strip_deprecated_cycle_fields
from ...util import ConflictError
from .. import access_control as access
from .. import board as board_service, cycle_split_plan as split_plan_service
from .. import dossier as dossier_service, leases as lease_service
from .. import evidence as evidence_service
from .. import loop_slices as loop_slices_service
from .. import reviews as review_service
from .. import roles as roles_service
from .. import tasks as tasks_service
from .. import weights as weight_service
from .. import workflow as workflow_service
from .. import workflow_contract as workflow_contract_service
from .. import working_set as working_set_service
from ...sandbox.errors import QuotaExceeded
from . import inputs
from .errors import (
    Conflict, Forbidden, NotFound, RateLimited, ValidationFailed,
)
from .principal import Principal, require_human
from .runtime import RuntimeHooks
from .unit_of_work import UnitOfWork


def _assert_workflow_task(conn, principal: Principal | None, wid: str) -> dict:
    wf = workflow_service.get_workflow(conn, wid)
    if wf is None:
        raise NotFound("workflow not found")
    access.assert_task_read(conn, principal, str(wf["task_id"]))
    return wf


def _assert_revision_actor(conn, wf: dict, principal: Principal | None) -> None:
    """Only the task planner or onboarding assistant (Cindy) may revise."""
    role = principal.role if principal else None
    if role in (None, "human") or (principal and principal.test_bypass):
        return
    task = tasks_service.get(conn, wf["task_id"]) or {}
    planner = str(task.get("planner") or "")
    if role != planner and not roles_service.is_onboarding(conn, role):
        raise Forbidden(
            "only the task planner or onboarding assistant can submit revisions")


def reserve_paths(conn, principal: Principal | None, tid: str, body) -> dict:
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    paths = data.get("paths") or []
    if not isinstance(paths, list) or not paths:
        raise ValidationFailed("paths is required")
    holder = (principal.role if principal else None) or str(
        data.get("holder") or "human")
    if holder == "human" and data.get("holder"):
        holder = str(data["holder"])
    try:
        with UnitOfWork(conn).transaction():
            lease_service.reserve_paths(
                conn, tid, [str(p) for p in paths], holder=holder,
                ttl_seconds=data.get("ttl_seconds"))
            return {"paths": lease_service.for_task(conn, tid)}
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def release_reservations(conn, principal: Principal | None, tid: str,
                         body) -> dict:
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    paths = data.get("paths") or []
    holder = (principal.role if principal else None) or "human"
    if holder == "human" and data.get("holder"):
        holder = str(data["holder"])
    with UnitOfWork(conn).transaction():
        count = lease_service.release_paths(
            conn, tid, [str(p) for p in paths], holder)
    return {"released": count}


def restart_workflow(conn, principal: Principal | None, tid: str, body, *,
                     hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "restarting a workflow")
    data = inputs.payload(body)
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    if row is None:
        raise NotFound("task has no running workflow")
    wf = workflow_service.get_workflow(conn, row["id"])
    definition = (wf or {}).get("definition") or {}
    if not definition:
        raise Conflict("workflow has no definition")
    try:
        with UnitOfWork(conn).transaction():
            new_wf = workflow_service.create_workflow(
                conn, tid, definition, created_by="human",
                enforce_role_coverage=False, restart_running=True,
                allow_equal_decide_verify=True,
                # Restarting a stored (possibly historical) definition uses the
                # explicit legacy/historical compatibility path.
                enforce_evidence_contracts=False,
                restart_reason=data.get("reason") or "人工调整流程强度后重新执行",
                restart_note=data.get("note"))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "workflow_restarted"})
            return new_wf
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def set_workflow_weight(conn, principal: Principal | None, tid: str,
                        body) -> dict:
    require_human(principal, "setting workflow weight")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return weight_service.set_task_weight(
                conn, tid, data.get("weight"), data.get("reason"))
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def clear_workflow_weight(conn, principal: Principal | None, tid: str) -> dict:
    require_human(principal, "clearing workflow weight")
    try:
        with UnitOfWork(conn).transaction():
            return weight_service.set_task_weight(conn, tid, None)
    except LookupError as exc:
        raise NotFound("task not found") from exc


def preview_workflow_revision(conn, principal: Principal | None, wid: str,
                              body) -> dict:
    wf = _assert_workflow_task(conn, principal, wid)
    _assert_revision_actor(conn, wf, principal)
    data = inputs.payload(body)
    intent = data.get("intent") if isinstance(data.get("intent"), dict) else data
    try:
        return workflow_service.preview_revision(conn, wid, intent)
    except LookupError as exc:
        raise NotFound("workflow not found") from exc


def create_workflow_revision(conn, principal: Principal | None, wid: str,
                             body, *,
                             hooks: RuntimeHooks | None = None) -> dict:
    wf = _assert_workflow_task(conn, principal, wid)
    _assert_revision_actor(conn, wf, principal)
    data = inputs.payload(body)
    intent = data.get("intent") if isinstance(data.get("intent"), dict) else data
    rationale = str(data.get("rationale") or data.get("goal") or "").strip()
    try:
        with UnitOfWork(conn).transaction():
            draft = board_service.create_revision_draft(
                conn, wid, intent, rationale,
                (principal.role if principal else None) or "human")
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "workflow_revision",
                    "workflow_id": wid, "draft_id": draft.get("id")})
            return draft
    except workflow_service.RevisionConflict as exc:
        raise Conflict(
            str(exc),
            detail={"message": str(exc), "impact": exc.impact},
            details=exc.impact) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def refresh_packet(conn, principal: Principal | None, wid: str, sid: str) -> dict:
    require_human(principal, "refreshing a review packet")
    wf = workflow_service.get_workflow(conn, wid)
    if wf is None:
        raise NotFound("workflow not found")
    step = next((s for s in wf["steps"] if s["step_id"] == sid), None)
    if step is None:
        raise NotFound("step not found")
    if step["status"] != "submitted":
        raise Conflict("step is not awaiting review")
    with UnitOfWork(conn).transaction():
        packet = review_service.ensure_packet(
            conn, wf, step, created_by="human", force=True)
    return {"packet": packet,
            "decisions": review_service.decisions_for_step(conn, wid, sid)}


def submit_step(conn, principal: Principal | None, wid: str, sid: str,
                body, *, hooks: RuntimeHooks | None = None) -> dict:
    _assert_workflow_task(conn, principal, wid)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.submit_step(
                conn, wid, sid,
                (principal.role if principal else None) or "",
                data.get("summary"),
                principal.run_id if principal else None,
                data.get("evidence"), data.get("changed_paths"),
                data.get("slice_spec"), data.get("candidate_version_ref"))
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_submitted",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except QuotaExceeded as exc:
        raise RateLimited(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except review_service.EvidenceError as exc:
        raise ValidationFailed(
            f"evidence_invalid: {exc}",
            detail=f"evidence_invalid: {exc}") from exc


def decide_step(conn, principal: Principal | None, wid: str, sid: str,
                body, *, hooks: RuntimeHooks | None = None) -> dict:
    _assert_workflow_task(conn, principal, wid)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.decide_step(
                conn, wid, sid,
                principal.role if principal else None,
                bool(data.get("approve")), data.get("feedback"),
                principal.run_id if principal else None,
                data.get("packet_id"), data.get("rework_targets"),
                data.get("reasons"), data.get("override_reason"),
                bool(data.get("acknowledge_stale")), data.get("verdicts"),
                data.get("evidence"), data.get("acceptance_criteria"))
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_decision",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except evidence_service.EvidenceResolutionError as exc:
        payload = exc.as_dict()
        raise ValidationFailed(
            payload.get("message") or str(exc),
            detail=payload, details=payload) from exc


def escalate_step(conn, principal: Principal | None, wid: str, sid: str,
                  body, *, hooks: RuntimeHooks | None = None) -> dict:
    _assert_workflow_task(conn, principal, wid)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.escalate_step(
                conn, wid, sid,
                principal.role if principal else None,
                str(data.get("reason") or ""), data.get("triggers"),
                data.get("proposed_decision"), data.get("proposed_feedback"),
                principal.run_id if principal else None,
                evidence=data.get("evidence"))
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_escalated",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except evidence_service.EvidenceResolutionError as exc:
        payload = exc.as_dict()
        raise ValidationFailed(
            payload.get("message") or str(exc),
            detail=payload, details=payload) from exc


def replan_step(conn, principal: Principal | None, wid: str, sid: str,
                body, *, hooks: RuntimeHooks | None = None) -> dict:
    _assert_workflow_task(conn, principal, wid)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.replan_slice(
                conn, wid, sid,
                principal.role if principal else None,
                str(data.get("reason") or ""),
                new_spec=data.get("slice_spec"),
                red_evidence=data.get("red_evidence"),
                actor_is_human=bool(principal and principal.role == "human"),
                approve=bool(data.get("approve")))
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_replanned",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def plan_step(conn, principal: Principal | None, wid: str, sid: str,
              body, *, hooks: RuntimeHooks | None = None) -> dict:
    _assert_workflow_task(conn, principal, wid)
    data = body.model_dump(exclude_unset=True) if hasattr(body, "model_dump") \
        else inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.apply_slice_plan(
                conn, wid, sid,
                principal.role if principal else None, data,
                run_id=principal.run_id if principal else None)
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_planned",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def review_step(conn, principal: Principal | None, wid: str, sid: str,
                body, *, hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "reviewing a workflow gate")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.review_step(
                conn, wid, sid, bool(data.get("approve")),
                data.get("feedback"), data.get("reasons"),
                data.get("rework_targets"), data.get("packet_id"),
                data.get("override_reason"),
                bool(data.get("acknowledge_stale")),
                data.get("acceptance_criteria"))
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_review",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def retry_step(conn, principal: Principal | None, wid: str, sid: str, *,
               hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "retrying a workflow step")
    try:
        with UnitOfWork(conn).transaction():
            wf = workflow_service.retry_step(conn, wid, sid)
            if hooks is not None:
                hooks.publish(conn, {
                    "id": wf["task_id"], "kind": "step_retry",
                    "slice_id": sid, "workflow_id": wid})
            return strip_deprecated_cycle_fields(wf)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def bind_workflow_roles(conn, principal: Principal | None, wid: str,
                        body) -> dict:
    require_human(principal, "binding workflow roles")
    if "role_mapping" in inputs.payload(body):
        raise ValidationFailed(
            "legacy role_mapping input is no longer accepted; send "
            "meeple_role_binding instead")
    data = inputs.payload(body)
    mapping = data.get("meeple_role_binding") or {}
    try:
        with UnitOfWork(conn).transaction():
            return workflow_contract_service.bind_roles(
                conn, wid, mapping, actor="human")
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def _split_plan_target(conn, wid: str,
                       data: dict) -> tuple[str, str, dict]:
    """Resolve optional target fields from the approved Loop contract."""
    loop_item_id = str(data.get("loop_item_id") or "").strip()
    producer = str(data.get("producer_slice_id") or "").strip()
    raw_plan = data.get("plan")
    if raw_plan is None and isinstance(data.get("cycles"), list):
        raw_plan = {key: value for key, value in data.items()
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


def split_plan_context(conn, principal: Principal | None, wid: str) -> dict:
    """Read-only Split Planner context: approved Loop Body Logical Steps."""
    try:
        return split_plan_service.split_plan_context(conn, wid)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc


def list_cycle_split_plans(conn, principal: Principal | None, wid: str,
                           loop_item_id: str | None = None) -> dict:
    """List Split Plans for a workflow (newest first, with cycles/materials)."""
    try:
        plans = split_plan_service.list_split_plans(
            conn, wid, loop_item_id=loop_item_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    return {"workflow_id": wid, "plans": plans}


def submit_cycle_split_plan(conn, principal: Principal | None, wid: str,
                            body) -> dict:
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            loop_item_id, producer, plan = _split_plan_target(conn, wid, data)
            return split_plan_service.submit_split_plan(
                conn, wid, loop_item_id, producer, plan,
                created_by=(principal.role if principal else None) or "role")
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def publish_cycle_split_plan(conn, principal: Principal | None,
                             plan_id: str) -> dict:
    try:
        with UnitOfWork(conn).transaction():
            return split_plan_service.publish_split_plan(conn, plan_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def get_cycle_split_plan(conn, principal: Principal | None, plan_id: str) -> dict:
    try:
        return split_plan_service._published(conn, plan_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc


def instantiate_cycle_slices(conn, principal: Principal | None,
                             plan_id: str) -> dict:
    try:
        with UnitOfWork(conn).transaction():
            return {"created": loop_slices_service.instantiate_cycle_slices(
                conn, plan_id)}
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def record_entry_material_delivery(conn, principal: Principal | None, sid: str,
                                   body) -> dict:
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return working_set_service.record_delivery(
                conn,
                material_id=str(data.get("material_id") or ""),
                slice_id=sid,
                attempt_id=data.get("attempt_id") or data.get("run_id"),
                mode=str(data.get("mode") or data.get("delivery_mode") or ""),
                content=data.get("content"),
                ref=data.get("ref"),
                digest=data.get("digest"),
                delivered_by=(principal.role if principal else None) or "engine")
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def record_entry_material_read(conn, principal: Principal | None, sid: str,
                               body) -> dict:
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return working_set_service.record_read(
                conn,
                material_id=str(data.get("material_id") or ""),
                slice_id=sid,
                attempt_id=data.get("attempt_id") or data.get("run_id"),
                mode=data.get("mode"),
                version=data.get("version"),
                digest=data.get("digest"),
                read_by=(principal.role if principal else None) or "agent")
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def submit_working_set(conn, principal: Principal | None, sid: str,
                       body) -> dict:
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return working_set_service.submit_working_set(
                conn, sid, data.get("content"),
                attempt_id=data.get("attempt_id") or data.get("run_id"),
                submitter=str(data.get("submitter")
                              or (principal.role if principal else None)
                              or "agent"))
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def bind_working_set(conn, principal: Principal | None, sid: str, body) -> dict:
    data = inputs.payload(body)
    version = data.get("version")
    try:
        with UnitOfWork(conn).transaction():
            return working_set_service.bind_working_set(
                conn, sid,
                working_set_id=data.get("working_set_id"),
                version=int(version) if version is not None else None,
                bound_by=(principal.role if principal else None) or "engine")
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def approve_workflow_revision(conn, principal: Principal | None,
                              wid: str) -> dict:
    require_human(principal, "approving a workflow revision")
    try:
        with UnitOfWork(conn).transaction():
            return workflow_contract_service.approve_revision(
                conn, wid, actor="human")
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        impact = getattr(exc, "impact", None)
        if impact:
            raise Conflict(
                str(exc),
                detail={"message": str(exc), "impact": impact},
                details=impact) from exc
        raise Conflict(str(exc)) from exc


def reject_workflow_revision(conn, principal: Principal | None, wid: str,
                             body=None) -> dict:
    require_human(principal, "rejecting a workflow revision")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return workflow_contract_service.reject_revision(
                conn, wid, actor="human", reason=data.get("reason"))
    except PermissionError as exc:
        raise Forbidden(str(exc)) from exc
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def rebuild_dossier(conn, principal: Principal | None, wid: str) -> dict:
    require_human(principal, "rebuilding a dossier")
    with UnitOfWork(conn).transaction():
        payload = dossier_service.persist(conn, wid)
    if payload is None:
        raise NotFound("workflow not found")
    return payload
