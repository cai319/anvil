"""Deep step-less run admission/wake module (AdmitAndWake).

One business entry point :func:`admit_and_wake` owns the transactional
admission of step-less runs: reuse of an existing non-terminal run, governance
gates, run creation, reply slot binding/audit, and blocked-reason persistence.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from .. import run_status
from ..util import jdumps, jloads, now_iso

CREATED = "created"
REUSED = "reused"
COALESCED = "coalesced"
DEFERRED = "deferred"
BLOCKED = "blocked"
ALLOWED = "allowed"


@dataclass(frozen=True)
class ReplySlotRequest:
    """Reply metadata + Task-level reply slot binding for an admission."""

    source_address: Mapping | None = None
    target_address: Mapping | None = None
    handled_address: Mapping | None = None
    reply_scope: str = "task"
    reply_to: str | None = None
    message: str | None = None
    candidate_version_id: str | None = None
    source_slot: Mapping | None = None
    queued: bool = False
    temporary: bool = False
    ignored_cycle_key: str | None = None
    bind_slot: bool = True


ReplySlotBinding = ReplySlotRequest


@dataclass(frozen=True)
class AdmissionRequest:
    """Descriptor of one step-less admission/wake request."""

    task_id: str | None = None
    role_slug: str = ""
    role: str | None = None
    stage: str | None = None
    surface: str = "dispatch"
    origin: str | None = None
    workflow_id: str | None = None
    prompt: str | None = None
    wake_note: str | None = None
    request_id: str | None = None
    step_id: str | None = None
    cycle_key: str | None = None
    slice_key: str | None = None
    completion_policy: str | None = None
    aux_context: bool = False
    task: Any = None
    work_class: str | None = None
    role_definitions: dict | None = None
    any_stage: bool = False
    require_task: bool = False
    reuse_existing: bool = True
    exclude_run_id: str | None = None
    now: str | None = None
    audit: bool = True
    check_runtime_env: bool = True
    commit: bool = True
    create_if_allowed: bool = True
    create_override: Callable[[], dict] | None = None
    on_created: Callable[[dict], None] | None = None
    reply: ReplySlotRequest | None = None
    routing: dict | None = None
    source: dict | None = None
    source_context_address: Mapping | None = None
    target_context_address: Mapping | None = None
    handled_in_context_address: Mapping | None = None
    reply_scope: str | None = None
    reply_to: str | None = None
    message: str | None = None
    candidate_version_id: str | None = None
    source_slot: Mapping | None = None
    reply_queued: bool = False
    temporary: bool = False
    ignored_cycle_key: str | None = None
    metadata: dict = field(default_factory=dict)


AdmitRequest = AdmissionRequest


@dataclass(frozen=True)
class AdmissionOutcome:
    """Structured result of :func:`admit_and_wake`."""

    status: str
    allowed: bool
    reused: bool = False
    run: dict | None = None
    run_id: str | None = None
    reason: str | None = None
    blocked_by: str | None = None
    outcome: str | None = None
    facts: dict | None = None
    decision: dict | None = None
    handled_in_context_address: dict | None = None
    queued: bool = False

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "allowed": self.allowed,
            "reused": self.reused,
            "run_id": self.run_id,
            "reason": self.reason,
            "blocked_by": self.blocked_by,
            "outcome": self.outcome,
            "facts": self.facts,
            "decision": self.decision,
        }

    @classmethod
    def deferred(
        cls,
        reason: str,
        *,
        run: dict | None = None,
        run_id: str | None = None,
        outcome: str | None = None,
    ) -> "AdmissionOutcome":
        return cls(
            status=DEFERRED,
            allowed=False,
            run=run,
            run_id=run_id or ((run or {}).get("id")),
            reason=reason,
            outcome=outcome or DEFERRED,
        )


def deferred_outcome(
    reason: str,
    *,
    run: dict | None = None,
    run_id: str | None = None,
    outcome: str | None = None,
) -> AdmissionOutcome:
    return AdmissionOutcome.deferred(
        reason, run=run, run_id=run_id, outcome=outcome)


def _as_task_dict(task) -> dict:
    if task is None:
        return {}
    if isinstance(task, sqlite3.Row):
        return dict(task)
    if isinstance(task, Mapping):
        return dict(task)
    try:
        return dict(task)
    except Exception:  # noqa: BLE001
        return {}


def _begin_write(conn: sqlite3.Connection) -> bool:
    if conn.in_transaction:
        return False
    conn.execute("BEGIN IMMEDIATE")
    return True


def find_step_less_run(
    conn: sqlite3.Connection,
    task_id: str,
    role: str,
    *,
    stage: str | None = None,
    any_stage: bool = False,
    exclude_run_id: str | None = None,
) -> dict | None:
    """Latest non-terminal step-less run for ``(task, role, stage)``.

    ``created``/``projecting`` (queued) and ``suspended`` runs are all
    included; terminal runs are never reused.
    """
    q = ("SELECT * FROM runs WHERE task_id=? AND role_slug=? "
         "AND status NOT IN "
         f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)}) "
         "AND COALESCE(step_id,'')=''")
    params: list = [task_id, role]
    if not any_stage:
        q += " AND COALESCE(stage,'')=?"
        params.append(str(stage or ""))
    if exclude_run_id:
        q += " AND id<>?"
        params.append(str(exclude_run_id))
    q += " ORDER BY started_at DESC, rowid DESC LIMIT 1"
    row = conn.execute(q, params).fetchone()
    return dict(row) if row is not None else None


def _finish_reuse(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    existing: dict,
    *,
    began: bool,
) -> AdmissionOutcome:
    from . import runs as runs_service

    status = REUSED
    note = request.wake_note
    if note and str(note).strip():
        runs_service.append_wake_note(conn, existing["id"], str(note))
        status = COALESCED
    run = runs_service.get_run(conn, existing["id"]) or existing
    handled = None
    queued = False
    if request.reply is not None:
        handled, queued = _apply_reply(
            conn, request, run, created=False)
    outcome = AdmissionOutcome(
        status=status,
        allowed=True,
        reused=True,
        run=run,
        run_id=run.get("id"),
        outcome=status,
        handled_in_context_address=handled,
        queued=queued,
    )
    if began and request.commit:
        conn.commit()
    return outcome


def _parse_json_dict(value) -> dict | None:
    if isinstance(value, Mapping):
        return dict(value)
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = jloads(value, None)
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, dict) else None


def _bind_reply_slot(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    target_role: str,
    task_id: str | None,
    source_slot: Mapping | None,
) -> None:
    from . import context_window_policy, session_slots

    source_slot = source_slot or {}
    session_slots.bind(
        conn,
        role_slug=target_role,
        task_id=task_id,
        # The reply slot is ``(task_id, stage='reply')``. Slice/Cycle
        # coordinates belong to the recorded reply address, not the slot.
        stage=context_window_policy.REPLY_STAGE,
        reply_run_id=run_id,
        session_id=str(source_slot.get("session_id") or ""),
        runtime_id=source_slot.get("runtime_id"),
        cwd=source_slot.get("cwd"),
        workspace_path=source_slot.get("workspace_path"),
        model_id=source_slot.get("model_id"),
        permissions=source_slot.get("permissions"),
        status="idle",
    )


def _apply_reply(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    run: dict,
    *,
    created: bool,
) -> tuple[dict, bool]:
    """Own reply marking, Task-level slot binding and the one audit row."""
    from . import context_window_policy, ledger, runs as runs_service

    reply = request.reply
    if reply is None:  # pragma: no cover - guarded by caller
        return {}, False
    run_id = str(run.get("id") or "")
    target = dict(reply.target_address or {"task_id": request.task_id})
    queued = bool(reply.queued)
    if not created and str(run.get("status") or "") in (
            "created", "projecting", "running"):
        queued = True
    if reply.handled_address is not None:
        handled = dict(reply.handled_address)
    elif not created and str(run.get("run_kind") or "") == "reply":
        parsed = _parse_json_dict(run.get("handled_in_context_address"))
        handled = parsed if parsed is not None else target
    elif reply.temporary:
        handled = {
            "task_id": request.task_id,
            "stage": context_window_policy.REPLY_STAGE,
            "reply_run_id": run_id,
        }
    else:
        handled = target
    if created:
        runs_service.mark_reply_run(
            conn,
            run_id,
            source_context_address=jdumps(dict(reply.source_address or {})),
            target_context_address=jdumps(target),
            target_role_slug=request.role_slug,
            handled_in_context_address=jdumps(handled),
            reply_scope=reply.reply_scope,
            reply_to=reply.reply_to,
            message=reply.message,
            candidate_version_id=reply.candidate_version_id,
            commit=False,
        )
        if reply.bind_slot and not reply.queued:
            _bind_reply_slot(
                conn, run_id=run_id, target_role=request.role_slug,
                task_id=request.task_id, source_slot=reply.source_slot)
    # #375: one audit per resolved reply slot. The Slot is Task-level; the
    # Cycle coordinate (if any) is only a recorded address, never the identity.
    ledger.emit_audit(
        conn,
        role_slug=request.role_slug,
        task_id=request.task_id,
        action="context.reply_slot_resolved",
        payload=jdumps({
            "run_id": run_id,
            "context_key": context_window_policy.reply_slot(
                str(request.task_id or "")),
            "target_role_slug": request.role_slug,
            "reply_scope": reply.reply_scope,
            "ignored_cycle_key": reply.ignored_cycle_key,
            "queued": queued,
            "temporary": reply.temporary,
        }),
        now=now_iso(),
    )
    return handled, queued


def _create_run(conn: sqlite3.Connection, request: AdmissionRequest) -> dict:
    if request.create_override is not None:
        return request.create_override()
    from . import runs as runs_service
    return runs_service.create_run(
        conn,
        request.role_slug,
        request.task_id,
        prompt=request.prompt,
        step_id=request.step_id,
        workflow_id=request.workflow_id,
        slice_key=(request.cycle_key if request.cycle_key is not None
                   else request.slice_key),
        stage=request.stage,
        origin=request.origin,
        commit=False,
        completion_policy=request.completion_policy,
        aux_context=request.aux_context,
    )


def _resolve_reply(request: AdmissionRequest) -> ReplySlotRequest | None:
    if request.reply is not None:
        return request.reply
    if request.reply_scope is None:
        return None
    return ReplySlotRequest(
        source_address=request.source_context_address,
        target_address=request.target_context_address,
        handled_address=request.handled_in_context_address,
        reply_scope=request.reply_scope,
        reply_to=request.reply_to,
        message=(request.message if request.message is not None
                 else (request.prompt or request.wake_note)),
        candidate_version_id=request.candidate_version_id,
        source_slot=request.source_slot,
        queued=request.reply_queued,
        temporary=request.temporary,
        ignored_cycle_key=request.ignored_cycle_key,
    )


def admit_and_wake(
    conn: sqlite3.Connection,
    request: AdmissionRequest | Mapping | None = None,
    **overrides,
) -> AdmissionOutcome:
    """Admit and wake a step-less run through one transactional entry point."""
    if request is None:
        request = AdmissionRequest(**overrides)
    elif isinstance(request, Mapping):
        request = AdmissionRequest(**{**dict(request), **overrides})
    elif overrides:
        raise TypeError("pass either a request object or keyword fields")

    if isinstance(request.reply, Mapping):
        request = replace(request, reply=ReplySlotRequest(**dict(request.reply)))
    resolved_reply = _resolve_reply(request)
    if resolved_reply is not request.reply:
        request = replace(request, reply=resolved_reply)

    from . import governance

    role = str(request.role_slug or request.role or "")
    task_id = str(request.task_id or "") or None
    if not task_id:
        task_probe = _as_task_dict(request.task)
        task_id = str(task_probe.get("id") or "") or None
    began = _begin_write(conn)
    try:
        if not role or (request.require_task and not task_id):
            outcome = AdmissionOutcome(
                status=BLOCKED, allowed=False,
                reason="task_id and role are required for admission",
                blocked_by="governance", outcome="blocked",
            )
            _audit_blocked(conn, request, outcome, task_id=task_id, role=role)
            if began:
                conn.commit()
            return outcome

        task_dict = _as_task_dict(request.task)
        if task_id and not task_dict:
            from . import tasks as tasks_service
            task_dict = _as_task_dict(tasks_service.get(conn, task_id))
        if task_id and not task_dict:
            outcome = AdmissionOutcome(
                status=BLOCKED, allowed=False,
                reason=f"task {task_id} not found",
                blocked_by="governance", outcome="blocked",
            )
            _audit_blocked(conn, request, outcome, task_id=task_id, role=role)
            if began:
                conn.commit()
            return outcome

        existing = None
        if request.reuse_existing and task_id:
            existing = find_step_less_run(
                conn, task_id, role, stage=request.stage,
                any_stage=request.any_stage,
                exclude_run_id=request.exclude_run_id,
            )
        if existing is not None:
            return _finish_reuse(conn, request, existing, began=began)
        gate = governance.admission_gate(
            conn,
            task_dict if task_id else None,
            role,
            stage=request.stage,
            work_class=request.work_class,
            now=request.now,
            surface=request.surface,
            exclude_run_id=request.exclude_run_id,
            role_definitions=request.role_definitions,
            audit=True,
            check_runtime_env=request.check_runtime_env,
        )
        if not gate.allowed:
            outcome = AdmissionOutcome(
                status=BLOCKED,
                allowed=False,
                reason=gate.reason,
                blocked_by=gate.blocked_by,
                outcome=gate.outcome,
                facts=gate.facts,
                decision=gate.decision,
            )
            if began:
                conn.commit()
            return outcome
        if not request.create_if_allowed:
            if began and request.commit:
                conn.commit()
            return AdmissionOutcome(
                status=ALLOWED, allowed=True, outcome=ALLOWED,
                decision=gate.decision,
            )
        created = _create_run(conn, request)
        if request.on_created is not None:
            request.on_created(created)
        handled = None
        queued = False
        if request.reply is not None:
            handled, queued = _apply_reply(
                conn, request, created, created=True)
        from . import runs as runs_service
        run = runs_service.get_run(conn, created["id"]) or created
        outcome = AdmissionOutcome(
            status=CREATED,
            allowed=True,
            run=run,
            run_id=run.get("id"),
            outcome=ALLOWED,
            decision=gate.decision,
            handled_in_context_address=handled,
            queued=queued,
        )
        if began and request.commit:
            conn.commit()
        return outcome
    except BaseException:
        if began:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise


def _audit_blocked(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    outcome: AdmissionOutcome,
    *,
    task_id: str | None,
    role: str | None,
) -> None:
    from . import governance
    result = governance.AdmissionResult(
        outcome=governance.ADMISSION_BLOCKED,
        allowed=False,
        reason=outcome.reason,
        blocked_by=outcome.blocked_by,
        facts=outcome.facts,
        decision=outcome.decision,
    )
    governance._audit_admission_blocked(
        conn,
        result=result,
        task_id=task_id,
        role=role,
        stage=request.stage,
        surface=request.surface,
        now=request.now,
    )
