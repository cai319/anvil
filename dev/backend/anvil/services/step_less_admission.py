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
PUMP_FAILED = "pump_failed"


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
    # Mention routing historically creates ordinary work runs while still
    # resolving the Task-level reply slot for audit; replies.create_reply_run
    # keeps marking the run as ``run_kind='reply'``.
    mark_reply_run: bool = True


@dataclass(frozen=True)
class AdmissionRequest:
    """Descriptor of one step-less admission/wake request."""

    task_id: str | None = None
    role_slug: str = ""
    stage: str | None = None
    surface: str = "dispatch"
    origin: str | None = None
    workflow_id: str | None = None
    prompt: str | None = None
    wake_note: str | None = None
    request_id: str | None = None
    step_id: str | None = None
    cycle_key: str | None = None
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
    # Existing-run admission (mention resume/coalesce, scheduler wake reuse):
    # gate the run explicitly and append the wake note before pumping.
    existing_run: Mapping | None = None
    gate_existing: bool = False
    wake_note_on_create: bool = False
    wake_note_once_marker: str | None = None
    deferred_reason: str | None = None
    pump: Callable[[dict, str], Any] | None = None
    pump_event: str | None = None
    on_admitted: Callable[[dict, "AdmissionOutcome"], None] | None = None
    on_pumped: Callable[[dict, "AdmissionOutcome"], None] | None = None
    on_pump_failed: Callable[
        [dict, "AdmissionOutcome", BaseException], None] | None = None
    outcome_sink: dict | None = None
    outcome_extra: dict = field(default_factory=dict)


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
    pumped: bool = False
    pump_failed: bool = False
    backoff: bool = False
    pump_error: str | None = None

    @property
    def woke(self) -> bool:
        return self.pumped and not self.pump_failed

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
            "pumped": self.pumped,
            "pump_failed": self.pump_failed,
            "backoff": self.backoff,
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


def _legacy_mention(run: dict) -> bool:
    """Pre-upgrade ordinary mentions had no reply envelope at all."""
    return (run.get("stage") == "reply" and run.get("origin") == "mention"
            and run.get("run_kind") == "work" and not run.get("step_id")
            and not any(run.get(k) for k in (
                "message", "reply_scope", "source_context_address",
                "target_context_address", "handled_in_context_address",
                "candidate_version_id", "reply_to")))


def unusable_idle_reply(conn: sqlite3.Connection, run: dict) -> bool:
    """Never attach a new request to an empty historical reply on cold resume."""
    if (run.get("status") != "suspended" or run.get("suspend_kind") != "idle"
            or not _legacy_mention(run)):
        return False
    from . import run_delivery, wait_catalog

    return (not run_delivery.is_queued(conn, run["id"])
            and not wait_catalog.run_wait_fact(conn, run).waiting_for_human)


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
    q += " ORDER BY started_at DESC, rowid DESC"
    reply_only = stage == "reply" and not any_stage
    if not reply_only:
        q += " LIMIT 1"
    # The router and transactional lookup must make the same decision.
    # Keep the old row intact for diagnostics, including its original prompt.
    for row in conn.execute(q, params):
        candidate = dict(row)
        if not reply_only or not unusable_idle_reply(conn, candidate):
            return candidate
    return None


def _append_wake_note(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    run_id: str | None,
) -> bool:
    note = request.wake_note
    if not run_id or not note or not str(note).strip():
        return False
    from . import runs as runs_service

    runs_service.append_wake_note(
        conn, run_id, str(note), once_marker=request.wake_note_once_marker)
    return True


def reserve_resume(conn: sqlite3.Connection, run: dict) -> bool:
    """Count a resume in the same transaction as its capacity check.

    Keep the pre-transition snapshot for the resume event and failure recovery.
    The graph accepts projecting and owns all subsequent transitions.
    """
    from . import runs as runs_service

    return runs_service.set_status(
        conn, run["id"], "projecting", from_statuses=("suspended",), commit=False)


def _finish_reuse(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    existing: dict,
    *,
    decision: dict | None = None,
) -> AdmissionOutcome:
    from . import runs as runs_service

    # A legacy run already in flight must settle before the outbox retries.
    # Never mark a new delivery woken by appending to a doomed packet.
    if _legacy_mention(existing):
        from . import run_delivery

        if (request.reply or request.surface == "mention.coalesce"
                or (request.surface == "mention.resume"
                    and run_delivery.is_queued(conn, existing["id"]))):
            return AdmissionOutcome.deferred("target_reply_incomplete", run=existing)
    resuming = (existing.get("status") == "suspended" and request.pump is not None
                and request.pump_event in (None, "resume")
                and request.surface.startswith("mention."))
    if resuming and not reserve_resume(conn, existing):
        return AdmissionOutcome.deferred("target_changed", run=existing)
    status = REUSED
    if _append_wake_note(conn, request, existing.get("id")):
        status = COALESCED
    # A resume callback needs the original wait kind if the pump refuses it.
    run = existing if resuming else runs_service.get_run(conn, existing["id"]) or existing
    handled = None
    queued = False
    if request.reply is not None:
        handled, queued = _apply_reply(
            conn, request, run, created=False)
    return AdmissionOutcome(
        status=status,
        allowed=True,
        reused=True,
        run=run,
        run_id=run.get("id"),
        outcome=status,
        decision=decision,
        handled_in_context_address=handled,
        queued=queued,
    )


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
            ordinary_mention=not reply.mark_reply_run,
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
    if created and reply.bind_slot and not reply.queued:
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
        slice_key=request.cycle_key,
        stage=request.stage,
        origin=request.origin,
        commit=False,
        completion_policy=request.completion_policy,
        aux_context=request.aux_context,
    )


def _deferred_admission(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    existing: dict | None,
    *,
    reason: str,
) -> AdmissionOutcome:
    from . import runs as runs_service

    if existing is not None and _append_wake_note(
            conn, request, existing.get("id")):
        existing = runs_service.get_run(conn, existing["id"]) or existing
    return AdmissionOutcome.deferred(
        reason, run=existing,
        run_id=(existing or {}).get("id"), outcome=DEFERRED)


def _outcome_fields(outcome: AdmissionOutcome) -> dict:
    if outcome.status == BLOCKED:
        fields = {
            "status": BLOCKED,
            "reason": outcome.reason,
            "blocked_by": outcome.blocked_by,
            "outcome": outcome.outcome,
            "facts": outcome.facts,
        }
        if outcome.run_id:
            fields["run_id"] = outcome.run_id
        return fields
    if outcome.status == DEFERRED:
        fields = {"status": DEFERRED, "reason": outcome.reason}
        if outcome.run_id:
            fields["run_id"] = outcome.run_id
        return fields
    if outcome.status == ALLOWED:
        return {"status": ALLOWED}
    if outcome.pump_failed:
        return {
            "status": PUMP_FAILED,
            "reason": "pump failed",
            "run_id": outcome.run_id,
            "reused": bool(outcome.reused),
            "backoff": True,
        }
    return {
        "status": REUSED if outcome.reused else CREATED,
        "run_id": outcome.run_id,
        "reused": bool(outcome.reused),
    }


def _record_outcome_sink(
    request: AdmissionRequest,
    outcome: AdmissionOutcome,
) -> None:
    sink = request.outcome_sink
    if sink is None:
        return
    fields = _outcome_fields(outcome)
    if request.outcome_extra:
        fields.update(request.outcome_extra)
    sink.clear()
    sink.update(fields)


def _finish_admission(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    outcome: AdmissionOutcome,
    *,
    began: bool,
) -> AdmissionOutcome:
    """Run post-commit hooks/pump and record the structured outcome."""
    run = outcome.run
    if outcome.status in (BLOCKED, DEFERRED, ALLOWED) or run is None:
        _record_outcome_sink(request, outcome)
        return outcome

    if request.on_admitted is not None:
        request.on_admitted(run, outcome)
        if began and request.commit and conn.in_transaction:
            conn.commit()

    if request.pump is None:
        _record_outcome_sink(request, outcome)
        return outcome

    event = request.pump_event
    if event is None:
        event = ("resume" if str(run.get("status") or "") == "suspended"
                 else "wake")
    error: BaseException | None = None
    try:
        result = request.pump(run, event)
        if result is False:
            raise RuntimeError("pump returned False")
    except Exception as exc:  # noqa: BLE001 —— pump failure is an outcome
        error = exc
    if (event == "resume" and run.get("status") == "suspended"
            and request.surface.startswith("mention.")):
        from . import run_delivery, runs as runs_service

        # The synchronous pump hands the slot to a queued delivery or moves
        # the run beyond projection. Release a provisional slot on a no-op
        # or error, without racing a queue writer or rewinding a running run.
        _begin_write(conn)
        if not run_delivery.is_queued(conn, run["id"]):
            runs_service.set_status(
                conn, run["id"], "suspended", from_statuses=("projecting",),
                suspend_kind=run.get("suspend_kind"), commit=False)
    if error is not None:
        outcome = replace(
            outcome, outcome=PUMP_FAILED, pumped=False,
            pump_failed=True, backoff=True, pump_error=str(error))
    else:
        outcome = replace(
            outcome, pumped=True, pump_failed=False, backoff=False)
    _record_outcome_sink(request, outcome)
    if error is None:
        if request.on_pumped is not None:
            request.on_pumped(run, outcome)
    elif request.on_pump_failed is not None:
        request.on_pump_failed(run, outcome, error)
    if began and request.commit and conn.in_transaction:
        conn.commit()
    return outcome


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

    from . import governance

    existing_input = (
        _as_task_dict(request.existing_run)
        if request.existing_run is not None else None)
    role = str(
        request.role_slug
        or (existing_input or {}).get("role_slug") or "")
    task_id = str(request.task_id or "") or None
    if not task_id:
        task_probe = _as_task_dict(request.task)
        task_id = (str(task_probe.get("id") or "")
                   or str((existing_input or {}).get("task_id") or "")
                   or None)
    began = _begin_write(conn)
    try:
        if not role or (request.require_task and not task_id):
            outcome = AdmissionOutcome(
                status=BLOCKED, allowed=False,
                reason="task_id and role are required for admission",
                blocked_by="governance", outcome="blocked",
            )
            _audit_blocked(conn, request, outcome, task_id=task_id, role=role)
        elif request.deferred_reason:
            outcome = _deferred_admission(
                conn, request, existing_input,
                reason=request.deferred_reason)
        else:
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
                _audit_blocked(
                    conn, request, outcome, task_id=task_id, role=role)
            else:
                outcome = None
                existing = existing_input
                if existing is None and request.reuse_existing and task_id:
                    existing = find_step_less_run(
                        conn, task_id, role, stage=request.stage,
                        any_stage=request.any_stage,
                        exclude_run_id=request.exclude_run_id,
                    )
                decision = None
                gate_allowed = True
                if existing is not None:
                    if request.gate_existing or (
                            existing.get("status") == "suspended"
                            and (request.reply or request.surface.startswith("mention."))):
                        gate = governance.admission_gate(
                            conn,
                            task_dict if task_id else None,
                            role,
                            stage=(request.stage if request.stage is not None
                                   else existing.get("stage")),
                            work_class=request.work_class,
                            now=request.now,
                            surface=request.surface,
                            communication=governance.is_communication_run(existing),
                            exclude_run_id=(request.exclude_run_id
                                            or existing.get("id")),
                            role_definitions=request.role_definitions,
                            audit=request.audit,
                            check_runtime_env=request.check_runtime_env,
                        )
                        decision = gate.decision
                        gate_allowed = gate.allowed
                        if not gate_allowed:
                            outcome = AdmissionOutcome(
                                status=BLOCKED,
                                allowed=False,
                                reason=gate.reason,
                                blocked_by=gate.blocked_by,
                                outcome=gate.outcome,
                                facts=gate.facts,
                                decision=gate.decision,
                                run_id=existing.get("id"),
                            )
                    if outcome is None:
                        outcome = _finish_reuse(
                            conn, request, existing, decision=decision)
                if outcome is None:
                    gate = governance.admission_gate(
                        conn,
                        task_dict if task_id else None,
                        role,
                        stage=request.stage,
                        work_class=request.work_class,
                        now=request.now,
                        surface=request.surface,
                        communication=governance.is_communication_run({
                            "stage": request.stage, "origin": request.origin,
                            "step_id": request.step_id}),
                        exclude_run_id=request.exclude_run_id,
                        role_definitions=request.role_definitions,
                        audit=request.audit,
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
                    elif not request.create_if_allowed:
                        outcome = AdmissionOutcome(
                            status=ALLOWED, allowed=True, outcome=ALLOWED,
                            decision=gate.decision,
                        )
                    else:
                        created = _create_run(conn, request)
                        if request.on_created is not None:
                            request.on_created(created)
                        if request.wake_note_on_create:
                            _append_wake_note(conn, request, created["id"])
                        handled = None
                        queued = False
                        if request.reply is not None:
                            handled, queued = _apply_reply(
                                conn, request, created, created=True)
                        from . import runs as runs_service
                        run = runs_service.get_run(
                            conn, created["id"]) or created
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
    except BaseException:
        if began:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    return _finish_admission(conn, request, outcome, began=began)


def _audit_blocked(
    conn: sqlite3.Connection,
    request: AdmissionRequest,
    outcome: AdmissionOutcome,
    *,
    task_id: str | None,
    role: str | None,
) -> None:
    if not request.audit:
        return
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
