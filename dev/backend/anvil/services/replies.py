"""v1.8x #225: Mention / Reply Run (spec §4.10, Appendix D/E).

A reply run is a first-class run (``run_kind='reply'``) that records where the
mention came from, where it was routed to, where it was actually handled, the
target Role and the declared ``reply_scope``. It never creates a work Attempt,
never reopens a completed Slice and never overwrites the target work slot.
"""
from __future__ import annotations

import json
import sqlite3

from ..util import jdumps, now_iso
from . import context_window_policy, context_router, ledger
from . import runs as runs_service
from . import session_slots

REPLY_SCOPES = ("task", "cycle", "slice")
SCOPE_ALLOWED_COORDS = {
    # Task replies carry no Slice/Cycle coordinates (Appendix D).
    "task": frozenset({"task_id"}),
    # Cycle replies are addressed by workflow + cycle (slice is optional).
    "cycle": frozenset({"task_id", "workflow_id", "loop_item_id", "cycle_id",
                        "slice_id"}),
    "slice": frozenset({"task_id", "workflow_id", "loop_item_id", "cycle_id",
                        "slice_id"}),
}


class ReplyError(Exception):
    """Base class for rejected mention/reply routing."""

    status_code = 409


class UnauthorizedReply(ReplyError):
    """The target Role has no access to the target address; no fallback."""

    status_code = 403


def _slice_ancestors(conn: sqlite3.Connection, workflow_id: str,
                     target_slice: str) -> set[str]:
    """Return target_slice plus every upstream slice it depends on."""
    rows = conn.execute(
        "SELECT slice_id, depends_on_json FROM workflow_slices WHERE workflow_id=?",
        (workflow_id,),
    ).fetchall()
    deps: dict[str, list[str]] = {}
    for row in rows:
        try:
            values = json.loads(row["depends_on_json"] or "[]")
        except (TypeError, ValueError):
            values = []
        deps[str(row["slice_id"])] = [str(v) for v in values] if isinstance(values, list) else []
    seen = {target_slice}
    stack = [target_slice]
    while stack:
        current = stack.pop()
        for parent in deps.get(current, []):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def _blocking_pending_decision(conn: sqlite3.Connection, *,
                               task_id: str, workflow_id: str | None,
                               target_slice: str | None) -> sqlite3.Row | None:
    """Only decisions on the target slice or its upstream slices block a reply."""
    if not target_slice:
        return None
    if workflow_id:
        ancestors = _slice_ancestors(conn, workflow_id, target_slice)
        placeholders = ",".join("?" for _ in ancestors)
        return conn.execute(
            "SELECT id FROM decision_requests WHERE task_id=? AND workflow_id=? "
            f"AND state='pending' AND slice_id IN ({placeholders}) LIMIT 1",
            (task_id, workflow_id, *sorted(ancestors)),
        ).fetchone()
    return conn.execute(
        "SELECT id FROM decision_requests WHERE task_id=? AND slice_id=? "
        "AND state='pending' LIMIT 1",
        (task_id, target_slice),
    ).fetchone()


class ReplyBlocked(ReplyError):
    """The reply cannot be created without violating the contract."""

    status_code = 409


class InvalidAddress(ReplyError):
    status_code = 422


def _canonical_address(address: dict | None, *, task_id: str,
                       default_stage: str | None = None) -> dict | None:
    if address is None:
        return None
    if not isinstance(address, dict):
        raise InvalidAddress("context address must be an object")
    out: dict = {}
    for key in ("task_id", "workflow_id", "loop_item_id", "cycle_id",
                "slice_id", "stage"):
        value = address.get(key)
        if value not in (None, ""):
            out[key] = str(value)
    out.setdefault("task_id", task_id)
    if default_stage and "stage" not in out:
        out["stage"] = default_stage
    if out["task_id"] != task_id:
        raise InvalidAddress("context address belongs to another task")
    return out


def _validate_scope(scope: str, address: dict | None) -> None:
    if scope not in REPLY_SCOPES:
        raise InvalidAddress(f"unknown reply_scope {scope!r}")
    if address is None:
        return
    allowed = SCOPE_ALLOWED_COORDS[scope]
    extra = set(address) - allowed - {"stage"}
    if extra:
        raise InvalidAddress(
            f"{scope}-scoped reply cannot carry coordinates: "
            + ", ".join(sorted(extra)))
    if scope == "slice" and not address.get("slice_id"):
        raise InvalidAddress("slice-scoped reply requires slice_id")
    if scope == "cycle" and not (address.get("cycle_id")
                                 or address.get("loop_item_id")):
        raise InvalidAddress("cycle-scoped reply requires cycle_id")
    if scope == "task" and (address.get("slice_id") or address.get("cycle_id")):
        raise InvalidAddress("task-scoped reply must not carry slice/cycle")


def _authorized(conn: sqlite3.Connection, task_id: str, role: str,
                target: dict) -> bool:
    """Authorized = the Role may act in the task and the addressed Slice/Cycle.

    Task participation (assignee/planner/claims/workflow role) is the existing
    source of truth. A v1.8x Slice may exist only in ``workflow_slices`` before
    the legacy ``workflow_steps`` projection catches up, so its bound Role is
    also accepted. An unauthorized Role is rejected, never redirected.
    """
    if not role or role in ("human", "workflow", "system"):
        return False
    row = conn.execute(
        "SELECT 1 FROM roles WHERE slug=? AND COALESCE(enabled,1)=1",
        (role,)).fetchone()
    if row is None:
        return False
    slice_id = target.get("slice_id")
    if context_router.is_participant(conn, task_id, role, slice_id):
        return True
    workflow_id = target.get("workflow_id")
    if slice_id:
        sql = ("SELECT 1 FROM workflow_slices WHERE slice_id=? AND role_slug=?")
        params: list = [slice_id, role]
        if workflow_id:
            sql += " AND workflow_id=?"
            params.append(workflow_id)
        if conn.execute(sql + " LIMIT 1", tuple(params)).fetchone():
            return True
    cycle_id = target.get("cycle_id")
    if cycle_id:
        sql = ("SELECT 1 FROM workflow_slices WHERE cycle_id=? AND role_slug=?")
        params = [cycle_id, role]
        if workflow_id:
            sql += " AND workflow_id=?"
            params.append(workflow_id)
        if conn.execute(sql + " LIMIT 1", tuple(params)).fetchone():
            return True
    return False


BUSY_RUN_STATUSES = ("projecting", "running", "submitted", "reviewing")


def _target_busy(conn: sqlite3.Connection, *, task_id: str, target_role: str,
                 target_slice: str | None) -> bool:
    """True when the target Role already executes a run for this task/slice.

    A busy target is queued; the caller must not resume or switch its session.
    """
    sql = ("SELECT 1 FROM runs WHERE task_id=? AND role_slug=? "
           "AND status IN (" + ",".join("?" * len(BUSY_RUN_STATUSES)) + ")")
    params: list = [task_id, target_role, *BUSY_RUN_STATUSES]
    if target_slice:
        sql += " AND (step_id=? OR step_id IS NULL)"
        params.append(target_slice)
    if conn.execute(sql + " LIMIT 1", tuple(params)).fetchone() is not None:
        return True
    slot_sql = ("SELECT 1 FROM context_slots WHERE task_id=? AND role_slug=? "
                "AND status IN ('busy','starting')")
    slot_params: list = [task_id, target_role]
    if target_slice:
        slot_sql += " AND (slice_id=? OR slice_id IS NULL)"
        slot_params.append(target_slice)
    return conn.execute(
        slot_sql + " LIMIT 1", tuple(slot_params)).fetchone() is not None


def _resumable_target(conn: sqlite3.Connection, *, task_id: str,
                      target_role: str, reply_scope: str,
                      target: dict) -> dict | None:
    """Return the target session binding when it can be resumed, else ``None``.

    A reply may only run inside the target's own history when that history is
    available, authorized and recoverable. The lookup never creates or mutates
    a slot.
    """
    if reply_scope == "slice" and target.get("slice_id"):
        decision = session_slots.decide(
            conn, role_slug=target_role, task_id=task_id,
            workflow_id=target.get("workflow_id"),
            slice_id=target["slice_id"], stage="work")
        return decision.get("slot") if decision.get("actual_mode") == "resume" else None
    if reply_scope == "task":
        rows = conn.execute(
            "SELECT * FROM context_slots WHERE role_slug=? AND task_id=? "
            "AND scope='task' AND status<>'reaped' "
            "AND COALESCE(session_id,'')<>'' "
            "ORDER BY COALESCE(last_used_at, updated_at) DESC",
            (target_role, task_id)).fetchall()
        for row in rows:
            slot = dict(row)
            decision = session_slots.decide(
                conn, role_slug=target_role, task_id=task_id,
                stage=slot.get("stage"))
            if decision.get("actual_mode") == "resume":
                return decision.get("slot")
        return None
    if reply_scope == "cycle" and target.get("cycle_id"):
        rows = conn.execute(
            "SELECT * FROM context_slots WHERE role_slug=? AND task_id=? "
            "AND workflow_id=? AND cycle_id=? AND status<>'reaped' "
            "AND COALESCE(session_id,'')<>'' "
            "ORDER BY COALESCE(last_used_at, updated_at) DESC",
            (target_role, task_id, target.get("workflow_id"),
             target["cycle_id"])).fetchall()
        for row in rows:
            slot = dict(row)
            decision = session_slots.decide(
                conn, role_slug=target_role, task_id=task_id,
                workflow_id=slot.get("workflow_id"),
                slice_id=slot.get("slice_id") or None,
                stage=slot.get("stage"))
            if decision.get("actual_mode") == "resume":
                return decision.get("slot")
    return None


def _bind_reply_slot(conn: sqlite3.Connection, *, run_id: str,
                     target_role: str, task_id: str,
                     source_slot: dict | None) -> None:
    """Bind the ephemeral Task-level reply slot, never the target work slot."""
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


def _admission_blocked_reason(reason: str) -> str:
    return str(reason or "reply run blocked by governance")


def _admit_reply_run(conn: sqlite3.Connection, *, target_role: str,
                     task_id: str, workflow_id: str | None, message: str):
    """Admission + transactional create/reuse for the Task-level reply slot."""
    from . import governance
    from . import tasks as tasks_service

    task = tasks_service.get(conn, task_id)
    if task is None:
        raise ReplyBlocked(f"task {task_id} not found")
    admission = governance.admit_step_less_run(
        conn, task=task, role=target_role,
        stage=context_window_policy.REPLY_STAGE,
        surface="reply.create",
        create=lambda: runs_service.create_run(
            conn, target_role, task_id, prompt=message or None,
            workflow_id=workflow_id, step_id=None, slice_key=None,
            stage=context_window_policy.REPLY_STAGE, origin="mention",
            commit=False),
        commit=False)
    if not admission.allowed:
        raise ReplyBlocked(_admission_blocked_reason(admission.reason))
    return admission


def _create_run(conn: sqlite3.Connection, *, target_role: str, task_id: str,
                workflow_id: str | None, message: str) -> dict:
    """Create (or reuse) the reply run in the Task-level reply slot.

    The run deliberately carries ``cycle_key=None``: a reply is addressed by
    ``(task_id, stage='reply')``, so a Cycle key must never become the runtime
    context identity or race the Slice work slot (ADR-0006/0011/0015).
    Admission enforces one non-terminal reply run per (task, role, reply) and
    consults governance, runtime environment and dispatch-policy gates.
    """
    return _admit_reply_run(
        conn, target_role=target_role, task_id=task_id,
        workflow_id=workflow_id, message=message).run


def preflight_reply(conn: sqlite3.Connection, *, task_id: str,
                    target_role: str, reply_scope: str,
                    target_address: dict | None) -> dict:
    """Validate a reply before any message is written.

    The mention path must not post a reply it cannot route: a pending human
    decision, an unauthorized target or an invalid scope is rejected here so the
    caller can return 409/403/422 without leaving a half-conversation behind.
    """
    target = _canonical_address(target_address, task_id=task_id) or {
        "task_id": task_id}
    target.setdefault(
        "stage", "work" if reply_scope == "slice" else context_window_policy.REPLY_STAGE)
    _validate_scope(reply_scope, target)
    if not _authorized(conn, task_id, target_role, target):
        raise UnauthorizedReply(
            f"role {target_role!r} is not authorized for the target address")
    pending = _blocking_pending_decision(
        conn, task_id=task_id, workflow_id=target.get("workflow_id"),
        target_slice=target.get("slice_id"))
    if pending is not None:
        raise ReplyBlocked(
            f"human decision {pending['id']} is pending for this slice; wait "
            "for the human answer before replying to the role")
    return target


def create_reply_run(conn: sqlite3.Connection, *,
                     task_id: str,
                     target_role: str,
                     reply_scope: str,
                     source_address: dict | None = None,
                     target_address: dict | None = None,
                     handled_address: dict | None = None,
                     message: str = "",
                     reply_to: str | None = None,
                     sender: str = "human",
                     allow_temporary: bool = False,
                     candidate_version_id: str | None = None,
                     workflow_id: str | None = None,
                     cycle_id: str | None = None,
                     loop_item_id: str | None = None,
                     slice_id: str | None = None) -> dict:
    """Create a reply run for an explicit mention; return run + routing flags.

    Raises ``UnauthorizedReply`` when the target Role may not act on the target
    address and ``ReplyBlocked`` when the contract does not allow the reply.
    """
    source = _canonical_address(
        source_address, task_id=task_id,
        default_stage=context_window_policy.REPLY_STAGE) or {
        "task_id": task_id, "stage": context_window_policy.REPLY_STAGE}
    target = _canonical_address(target_address, task_id=task_id) or {
        "task_id": task_id}
    for key, value in (("workflow_id", workflow_id), ("cycle_id", cycle_id),
                       ("loop_item_id", loop_item_id), ("slice_id", slice_id)):
        if value:
            target[key] = str(value)
    target.setdefault(
        "stage", "work" if reply_scope == "slice" else context_window_policy.REPLY_STAGE)
    _validate_scope(reply_scope, target)

    target_slice = target.get("slice_id")
    if not _authorized(conn, task_id, target_role, target):
        raise UnauthorizedReply(
            f"role {target_role!r} is not authorized for the target address")
    # A pending human decision blocks replies to its slice and downstream
    # slices only; unrelated slices must remain able to reply.
    pending = _blocking_pending_decision(
        conn, task_id=task_id, workflow_id=target.get("workflow_id"),
        target_slice=target_slice)
    if pending is not None:
        raise ReplyBlocked(
            f"human decision {pending['id']} is pending for this slice; wait "
            "for the human answer before replying to the role")

    queued = _target_busy(
        conn, task_id=task_id, target_role=target_role,
        target_slice=target_slice)
    source_slot = None if queued else _resumable_target(
        conn, task_id=task_id, target_role=target_role,
        reply_scope=reply_scope, target=target)
    temporary = bool(not queued and source_slot is None)
    # A reply that cannot run in the target's own history needs an explicit
    # contract permission for an independent (temporary) reply.
    if temporary and not allow_temporary:
        raise ReplyBlocked(
            "target history is unavailable; temporary reply requires "
            "explicit contract permission")

    admission = _admit_reply_run(
        conn, target_role=target_role, task_id=task_id,
        workflow_id=target.get("workflow_id"), message=message)
    run = admission.run
    reused = bool(admission.reused)
    if reused:
        # One non-terminal reply run per (task, role, reply): merge the new
        # message into the existing run instead of creating a duplicate.
        if message:
            runs_service.append_wake_note(conn, run["id"], message)
        queued = bool(
            queued or str(run.get("status") or "") in
            ("created", "projecting", "running"))
        if handled_address is not None:
            handled = _canonical_address(handled_address, task_id=task_id)
        elif str(run.get("run_kind") or "") == "reply":
            try:
                handled = (json.loads(run.get("handled_in_context_address") or "{}")
                           if run.get("handled_in_context_address") else target)
            except (TypeError, ValueError):
                handled = target
        elif temporary:
            handled = {"task_id": task_id,
                       "stage": context_window_policy.REPLY_STAGE,
                       "reply_run_id": run["id"]}
        else:
            handled = target
    else:
        if handled_address is not None:
            handled = _canonical_address(handled_address, task_id=task_id)
        elif temporary:
            # Ephemeral reply: its own address, never the target work address.
            handled = {"task_id": task_id,
                       "stage": context_window_policy.REPLY_STAGE,
                       "reply_run_id": run["id"]}
        else:
            handled = target
        runs_service.mark_reply_run(
            conn, run["id"],
            source_context_address=jdumps(source),
            target_context_address=jdumps(target),
            target_role_slug=target_role,
            handled_in_context_address=jdumps(handled),
            reply_scope=reply_scope, reply_to=reply_to,
            message=message or None,
            candidate_version_id=candidate_version_id, commit=False)
        if not queued:
            _bind_reply_slot(
                conn, run_id=run["id"], target_role=target_role, task_id=task_id,
                source_slot=source_slot)
    # #375: one audit per resolved reply slot. The Slot is Task-level; the
    # Cycle coordinate (if any) is only a recorded address, never the identity.
    ledger.emit_audit(
        conn, role_slug=target_role, task_id=task_id,
        action="context.reply_slot_resolved",
        payload=jdumps({
            "run_id": run["id"],
            "context_key": context_window_policy.reply_slot(task_id),
            "target_role_slug": target_role,
            "reply_scope": reply_scope,
            "ignored_cycle_key": target.get("cycle_id"),
            "queued": queued,
            "temporary": temporary,
        }),
        now=now_iso())
    conn.commit()
    return {
        "run": runs_service.get_run(conn, run["id"]),
        "queued": queued,
        "reused": reused,
        "temporary": temporary,
        "source_context_address": source,
        "target_context_address": target,
        "handled_in_context_address": handled,
    }
