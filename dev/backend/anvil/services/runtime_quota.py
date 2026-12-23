"""Runtime-scoped quota circuit + one escalation per incident (#308).

A provider limit failure (``quota_exhausted``/``rate_limited``) pauses *every*
task on the runtime, not only the task whose run failed. The dispatch decision
itself lives in :mod:`services.dispatch_policy` (it derives the open circuit
from the runtime's run history). This module owns the durable incident record
and the human escalation that go with it:

* exactly one ``runtime_quota_incidents`` row per runtime (the active incident),
* exactly one HumanTodo escalation per incident, created through the #307
  :func:`services.blocker_escalation.escalate` seam (never a bespoke dedupe),
* manual resume / cool-down / a successful run close the incident.

The incident is a read-model fact used by the governance status surface; it is
not consulted by :func:`dispatch_policy.evaluate` to decide whether the circuit
is open (the run history remains authoritative, as in #303).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, diagnostics
from ..util import jdumps, jloads, now_iso, now_utc, parse_utc
from .failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES

INCIDENT_OPEN = "open"
INCIDENT_CLOSED = "closed"

_DEFAULT_QUOTA_COOLDOWN_SECONDS = 1800.0


# ---------------------------------------------------------------------------
# Runtime identity
# ---------------------------------------------------------------------------

def _runtime_from_definition(definition) -> str | None:
    if not isinstance(definition, dict):
        return None
    runtime = definition.get("runtime")
    if isinstance(runtime, dict):
        return runtime.get("id")
    return runtime or None


def runtime_of_role(conn: sqlite3.Connection, role: str | None) -> str | None:
    if not role:
        return None
    row = conn.execute(
        "SELECT definition_json FROM roles WHERE slug=?", (role,)).fetchone()
    if row is None:
        return None
    return _runtime_from_definition(jloads(row["definition_json"], {}))


def roles_for_runtime(conn: sqlite3.Connection,
                      runtime_id: str | None) -> list[str]:
    if not runtime_id:
        return []
    roles: list[str] = []
    for row in conn.execute("SELECT slug, definition_json FROM roles").fetchall():
        if _runtime_from_definition(jloads(row["definition_json"], {})) == runtime_id:
            roles.append(str(row["slug"]))
    return roles


def runtime_exists(conn: sqlite3.Connection, runtime_id: str) -> bool:
    if not runtime_id:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM runtimes WHERE id=?", (runtime_id,)).fetchone()
        if row is not None:
            return True
    except sqlite3.OperationalError:
        pass
    if roles_for_runtime(conn, runtime_id):
        return True
    return get_incident(conn, runtime_id) is not None


def _cooldown_seconds() -> float:
    try:
        return max(0.0, float(getattr(
            config, "DISPATCH_QUOTA_COOLDOWN_SECONDS",
            _DEFAULT_QUOTA_COOLDOWN_SECONDS)))
    except (TypeError, ValueError):
        return _DEFAULT_QUOTA_COOLDOWN_SECONDS


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


# ---------------------------------------------------------------------------
# Incident read model
# ---------------------------------------------------------------------------

def _decode(row) -> dict:
    record = dict(row)
    ref = record.get("failure_log_tail_ref")
    if isinstance(ref, str):
        record["failure_log_tail_ref"] = jloads(ref, None)
    return record


def get_incident(conn: sqlite3.Connection,
                 runtime_id: str | None) -> dict | None:
    if not runtime_id:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM runtime_quota_incidents WHERE runtime_id=?",
            (str(runtime_id),)).fetchone()
    except sqlite3.OperationalError:
        return None
    return _decode(row) if row is not None else None


def list_incidents(conn: sqlite3.Connection) -> dict[str, dict]:
    """All runtime incidents keyed by runtime id (missing table tolerated)."""
    try:
        rows = conn.execute(
            "SELECT * FROM runtime_quota_incidents").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(row["runtime_id"]): _decode(row) for row in rows}


def incident_circuit_fields(incident: dict | None) -> dict:
    """Additive observability fields merged onto the runtime circuit entry."""
    if not incident:
        return {}
    return {
        "incident_started_at": incident.get("incident_started_at"),
        "escalation_todo_id": incident.get("escalation_todo_id"),
        "last_escalation_todo_id": incident.get("escalation_todo_id"),
        "escalation_object_id": incident.get("escalation_object_id"),
    }


# ---------------------------------------------------------------------------
# Incident lifecycle
# ---------------------------------------------------------------------------

def _completed_since(conn: sqlite3.Connection, runtime_id: str,
                     started_at: str | None) -> bool:
    """Whether a run on this runtime completed after the incident opened.

    Mirrors ``dispatch_policy._latest_provider_failure``: a completed run ends
    the provider-failure streak, so a later failure is a new incident.
    """
    if not started_at:
        return False
    roles = roles_for_runtime(conn, runtime_id)
    if not roles:
        return False
    placeholders = ",".join("?" * len(roles))
    try:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE role_slug IN (" + placeholders + ") "
            "AND status='completed' "
            "AND COALESCE(ended_at, started_at) > ? "
            "ORDER BY COALESCE(ended_at, started_at) DESC LIMIT 1",
            (*roles, started_at)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


def incident_is_active(conn: sqlite3.Connection, incident: dict | None,
                       now: datetime) -> bool:
    """A cool-down window is still open and no success ended the incident."""
    if not incident:
        return False
    if str(incident.get("state") or INCIDENT_OPEN) != INCIDENT_OPEN:
        return False
    until = parse_utc(incident.get("open_until"))
    if until is None or until <= now:
        return False
    if _completed_since(
            conn, str(incident.get("runtime_id")),
            incident.get("incident_started_at")):
        return False
    return True


def _write_incident(conn: sqlite3.Connection, *, runtime_id: str,
                    state: str, incident_started_at: str, open_until: str,
                    failure_class: str | None,
                    failure_log_tail_ref: dict | None,
                    run_id: str | None, task_id: str | None,
                    escalation_todo_id: str | None,
                    escalation_object_id: str | None,
                    created_at: str, updated_at: str) -> None:
    ref_json = jdumps(failure_log_tail_ref) if failure_log_tail_ref else None
    conn.execute(
        "INSERT INTO runtime_quota_incidents "
        "(runtime_id, state, incident_started_at, open_until, failure_class, "
        " failure_log_tail_ref, run_id, task_id, escalation_todo_id, "
        " escalation_object_id, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(runtime_id) DO UPDATE SET "
        "state=excluded.state, "
        "incident_started_at=excluded.incident_started_at, "
        "open_until=excluded.open_until, "
        "failure_class=excluded.failure_class, "
        "failure_log_tail_ref=excluded.failure_log_tail_ref, "
        "run_id=excluded.run_id, task_id=excluded.task_id, "
        "escalation_todo_id=excluded.escalation_todo_id, "
        "escalation_object_id=excluded.escalation_object_id, "
        "updated_at=excluded.updated_at",
        (runtime_id, state, incident_started_at, open_until, failure_class,
         ref_json, run_id, task_id, escalation_todo_id, escalation_object_id,
         created_at, updated_at))


def _close_incident(conn: sqlite3.Connection, runtime_id: str, *,
                    now: datetime) -> None:
    stamp = _iso(now) or now_iso()
    try:
        conn.execute(
            "UPDATE runtime_quota_incidents SET state=?, open_until=?, "
            "updated_at=? WHERE runtime_id=?",
            (INCIDENT_CLOSED, stamp, stamp, runtime_id))
    except sqlite3.OperationalError:
        pass


def _task_exists(conn: sqlite3.Connection, task_id: str | None) -> bool:
    if not task_id:
        return False
    row = conn.execute(
        "SELECT 1 FROM tasks WHERE id=?", (str(task_id),)).fetchone()
    return row is not None


def _create_escalation(conn: sqlite3.Connection, *, runtime_id: str,
                       task_id: str, failure_class: str,
                       failure_log_tail_ref: dict | None, run_id: str | None,
                       incident_started_at: str,
                       open_until: str,
                       workflow_id: str | None = None,
                       step_id: str | None = None) -> dict | None:
    """Create the single HumanTodo for this incident through #307's seam."""
    from . import blocker_escalation  # lazy: avoids an import cycle

    reason = f"runtime {runtime_id} paused: provider {failure_class}"
    fingerprint = (
        f"provider_limit:{runtime_id}:{incident_started_at}")
    try:
        return blocker_escalation.escalate(
            conn, str(task_id), sender="system", reason=reason, level="l2",
            failure_class=failure_class,
            failure_log_tail_ref=failure_log_tail_ref,
            run_id=run_id, fingerprint=fingerprint, require_evidence=False,
            extra_context={"runtime_quota_incident": {
                "runtime_id": runtime_id,
                "failure_class": failure_class,
                "run_id": run_id,
                "opened_at": incident_started_at,
                "open_until": open_until,
                "task_id": str(task_id),
                # P3 resume-and-retry: the failing run's workflow/step lets the
                # inbox card resume the runtime and retry the exact step once
                # the provider recovers. Null for plain (non-step) runs.
                "workflow_id": workflow_id,
                "step_id": step_id,
            }})
    except Exception:  # noqa: BLE001 —— escalation must not break run status
        return None


def _enrich_escalation_target(conn: sqlite3.Connection, todo_id: str,
                              *, workflow_id: str | None,
                              step_id: str | None, now: str | None) -> None:
    """Teach an existing incident card the latest failing step coordinates."""
    if not todo_id or not (workflow_id or step_id):
        return
    from . import human_todos  # lazy: avoids an import cycle

    try:
        todo = human_todos.get(conn, todo_id)
    except (LookupError, sqlite3.Error):
        return
    if todo is None or todo.state is not human_todos.HumanTodoState.OPEN:
        return
    context = dict(todo.context) if isinstance(todo.context, dict) else {}
    incident = dict(context.get("runtime_quota_incident") or {})
    changed = False
    for key, value in (("workflow_id", workflow_id), ("step_id", step_id)):
        value = str(value or "").strip()
        if value and not incident.get(key):
            incident[key] = value
            changed = True
    if not changed:
        return
    context["runtime_quota_incident"] = incident
    try:
        human_todos.upsert(
            conn, todo.object_type, todo.object_id, todo.action, todo.kind,
            source=todo.source, blocking=todo.blocking, title=todo.title,
            context=context, expected_action=todo.expected_action,
            evidence_refs=list(todo.evidence_refs),
            provenance=todo.provenance, task_id=todo.task_id,
            due_at=todo.due_at, now=now)
    except (LookupError, sqlite3.Error, ValueError):
        pass


def observe_provider_failure(
        conn: sqlite3.Connection, *, task_id: str | None, role: str | None,
        run_id: str | None, failure_class: str | None,
        failure_log_tail_ref: dict | None = None, ended_at: str | None = None,
        now: datetime | None = None,
        workflow_id: str | None = None,
        step_id: str | None = None) -> dict | None:
    """Open/refresh the runtime incident and create at most one escalation.

    Called from the run status path for ``quota_exhausted``/``rate_limited``
    failures. Repeated failures inside one cool-down window reuse the incident
    and its escalation card. Returns the incident record (or ``None`` when the
    role has no runtime or the class is not a provider limit).
    """
    failure_class = str(failure_class or "").strip()
    if failure_class not in PROVIDER_LIMIT_FAILURE_CLASSES:
        return None
    runtime_id = runtime_of_role(conn, role)
    if not runtime_id:
        return None

    stamp = parse_utc(now) or parse_utc(ended_at) or now_utc()
    cooldown = _cooldown_seconds()
    proposed_until = stamp + timedelta(seconds=cooldown)

    existing = get_incident(conn, runtime_id)
    same_incident = incident_is_active(conn, existing, stamp)
    if same_incident:
        started = parse_utc(existing.get("incident_started_at")) or stamp
        previous_until = parse_utc(existing.get("open_until"))
        open_until = (previous_until
                      if previous_until and previous_until > proposed_until
                      else proposed_until)
        created_at = str(existing.get("created_at") or _iso(stamp))
        escalation_todo_id = existing.get("escalation_todo_id")
        escalation_object_id = existing.get("escalation_object_id")
    else:
        started = stamp
        open_until = proposed_until
        created_at = _iso(stamp) or now_iso()
        escalation_todo_id = None
        escalation_object_id = None

    if isinstance(failure_log_tail_ref, str):
        failure_log_tail_ref = jloads(failure_log_tail_ref, None)

    if escalation_todo_id is None and _task_exists(conn, task_id):
        result = _create_escalation(
            conn, runtime_id=runtime_id, task_id=str(task_id),
            failure_class=failure_class,
            failure_log_tail_ref=(failure_log_tail_ref
                                  if isinstance(failure_log_tail_ref, dict)
                                  else None),
            run_id=run_id, incident_started_at=_iso(started) or now_iso(),
            open_until=_iso(open_until) or now_iso(),
            workflow_id=workflow_id, step_id=step_id)
        if result:
            escalation_todo_id = result.get("todo_id")
            escalation_object_id = result.get("object_id")
            if not same_incident:
                # A fresh incident replaces any older open provider-limit card
                # for this runtime instead of accumulating stale L2 cards.
                from . import blocker_escalation  # lazy: avoids import cycle
                try:
                    blocker_escalation.supersede_runtime_quota_cards(
                        conn, runtime_id, successor_key=result.get("key"),
                        now=_iso(stamp) or now_iso())
                except (sqlite3.Error, ValueError):
                    pass
    elif escalation_todo_id is not None and same_incident:
        _enrich_escalation_target(
            conn, str(escalation_todo_id),
            workflow_id=workflow_id, step_id=step_id,
            now=_iso(stamp) or now_iso())

    _write_incident(
        conn, runtime_id=runtime_id, state=INCIDENT_OPEN,
        incident_started_at=_iso(started) or now_iso(),
        open_until=_iso(open_until) or now_iso(),
        failure_class=failure_class,
        failure_log_tail_ref=(failure_log_tail_ref
                              if isinstance(failure_log_tail_ref, dict) else None),
        run_id=run_id, task_id=(str(task_id) if task_id else None),
        escalation_todo_id=escalation_todo_id,
        escalation_object_id=escalation_object_id,
        created_at=created_at,
        updated_at=_iso(stamp) or now_iso())
    diagnostics.record("WARNING", "runtime", "circuit_open", role=role, step=step_id,
                       runtime=runtime_id, task_id=task_id, run_id=run_id, reason=failure_class)
    return get_incident(conn, runtime_id)


def observe_run_success(conn: sqlite3.Connection, role: str | None, *,
                        now: datetime | None = None) -> dict | None:
    """A successful run on the runtime closes its open incident."""
    runtime_id = runtime_of_role(conn, role)
    if not runtime_id:
        return None
    incident = get_incident(conn, runtime_id)
    if incident is None:
        return None
    stamp = parse_utc(now) or now_utc()
    _close_incident(conn, runtime_id, now=stamp)
    from . import blocker_escalation  # lazy: avoids an import cycle
    try:
        blocker_escalation.resolve_runtime_quota_cards(
            conn, runtime_id, by="system", note="runtime_recovered",
            now=_iso(stamp))
    except (sqlite3.Error, ValueError):
        pass
    return get_incident(conn, runtime_id)


def _wake_provider_paused_steps(conn: sqlite3.Connection, runtime_id: str, *,
                                actor: str | None, reason: str,
                                now: str) -> dict:
    """A3/A6: after runtime resume, let quota-paused steps retry promptly.

    Clears ``next_retry_at`` on pending provider-failed steps of this runtime's
    roles and clears their (task, role) transient circuits so a plain
    "resume runtime" click (without a specific retry target) actually revives
    the tasks paused by the provider incident.
    """
    from . import step_recovery
    roles = roles_for_runtime(conn, runtime_id)
    if not roles:
        return {"pending_cleared": 0, "circuits_cleared": 0}
    placeholders = ",".join("?" * len(roles))
    classes = sorted(PROVIDER_LIMIT_FAILURE_CLASSES)
    class_ph = ",".join("?" * len(classes))
    rows = conn.execute(
        "SELECT s.workflow_id, s.step_id, s.role_slug, s.status, "
        "s.next_retry_at, w.task_id "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "JOIN tasks t ON t.id=w.task_id "
        "WHERE s.role_slug IN (" + placeholders + ") "
        "AND s.failure_reason IN (" + class_ph + ") "
        "AND s.status IN ('pending','failed') "
        "AND w.status='running' "
        "AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL",
        (*roles, *classes)).fetchall()
    pending_cleared = 0
    pairs: set[tuple[str, str]] = set()
    for row in rows:
        if row["task_id"] and row["role_slug"]:
            pairs.add((str(row["task_id"]), str(row["role_slug"])))
        if row["status"] == "pending" and row["next_retry_at"]:
            changed = step_recovery.wake_paused_step(
                conn, row["workflow_id"], row["step_id"])
            pending_cleared += int(changed or 0)
    circuits = 0
    for task_id, role in sorted(pairs):
        step_recovery.clear_dispatch_circuit(
            conn, task_id=task_id, role=role,
            actor=actor, reason=reason, now=now)
        circuits += 1
    return {"pending_cleared": pending_cleared, "circuits_cleared": circuits}


def resume_runtime(conn: sqlite3.Connection, runtime_id: str, *,
                   actor: str | None = None, reason: str | None = None,
                   now: datetime | None = None,
                   retry: dict | None = None) -> dict:
    """Manual resume: clear this runtime's circuit and its escalation.

    When ``retry`` names a workflow/step, also clear the target step's
    ``(task, role)`` transient circuit so a resume-and-retry click can actually
    dispatch the requeued step. Other task/role circuits and other runtimes are
    untouched. The reset marker is persisted through
    :func:`dispatch_policy.clear` (audited as ``dispatch.circuit_cleared``); the
    incident row is closed and its open HumanTodo resolved.
    """
    from . import dispatch_policy, step_recovery  # lazy: avoids an import cycle

    runtime_id = str(runtime_id or "").strip()
    if not runtime_id:
        raise LookupError("runtime_id is required")
    if not runtime_exists(conn, runtime_id):
        raise LookupError(runtime_id)
    # #509: validate a resume-and-retry target with the read-only Context
    # Preflight BEFORE clearing circuits or closing/consuming cards so a
    # terminated workflow/task returns 409 with no state change.
    if isinstance(retry, dict):
        workflow_id = str(retry.get("workflow_id") or "").strip()
        step_id = str(retry.get("step_id") or "").strip()
        if workflow_id and step_id:
            from . import retry_gate
            retry_gate.preflight_retry_action(conn, workflow_id, step_id)
    stamp = parse_utc(now) or now_utc()
    result = dispatch_policy.clear(
        conn, runtime_id=runtime_id, scope=dispatch_policy.SCOPE_RUNTIME,
        actor=actor, reason=reason or "manual runtime resume", now=stamp)
    clear_reason = reason or "manual runtime resume retry"
    if isinstance(retry, dict):
        workflow_id = str(retry.get("workflow_id") or "").strip()
        step_id = str(retry.get("step_id") or "").strip()
        if workflow_id and step_id:
            try:
                row = conn.execute(
                    "SELECT w.task_id, s.role_slug FROM workflows w "
                    "JOIN workflow_steps s ON s.workflow_id=w.id "
                    "WHERE w.id=? AND s.step_id=?",
                    (workflow_id, step_id)).fetchone()
            except sqlite3.Error:
                row = None
            if row is not None and row["task_id"] and row["role_slug"]:
                step_recovery.clear_dispatch_circuit(
                    conn, task_id=str(row["task_id"]),
                    role=str(row["role_slug"]),
                    actor=actor, reason=clear_reason, now=stamp)

    incident = get_incident(conn, runtime_id)
    woken = _wake_provider_paused_steps(
        conn, runtime_id, actor=actor,
        reason="runtime_resume", now=_iso(stamp) or now_iso())
    resolved_todo_id = None
    if incident is not None:
        todo_id = incident.get("escalation_todo_id")
        if todo_id:
            try:
                from . import human_todos  # lazy: avoids an import cycle
                todo = human_todos.get(conn, todo_id)
                if (todo is not None
                        and todo.state is human_todos.HumanTodoState.OPEN):
                    human_todos.resolve(
                        conn, todo_id, by=actor or "human",
                        note="runtime_circuit_resumed", now=_iso(stamp))
                    resolved_todo_id = todo_id
            except (LookupError, sqlite3.Error):
                pass
        _close_incident(conn, runtime_id, now=stamp)

    # Older incidents of the same runtime may have left open L2 cards behind
    # (their incident rows were replaced by newer observations, so the current
    # escalation_todo_id never points at them anymore). Runtime quota is
    # runtime-scoped: resuming clears every open provider-limit card for it.
    from . import blocker_escalation  # lazy: avoids an import cycle
    try:
        stale_ids = blocker_escalation.resolve_runtime_quota_cards(
            conn, runtime_id, by=actor or "human",
            note="runtime_circuit_resumed", now=_iso(stamp))
    except (sqlite3.Error, ValueError):
        stale_ids = []
    if resolved_todo_id is None and stale_ids:
        resolved_todo_id = stale_ids[0]
    if incident is not None or stale_ids or woken["pending_cleared"] or woken["circuits_cleared"]:
        conn.commit()

    result.update({
        "runtime_id": runtime_id,
        "state": INCIDENT_CLOSED,
        "resumed": True,
        "incident_cleared": incident is not None,
        "resolved_escalation_todo_id": resolved_todo_id,
    })
    return result


def stale_provider_escalations(conn: sqlite3.Connection, *,
                               now: datetime | None = None,
                               limit: int | None = None) -> list[dict]:
    """Open provider-limit cards that no active incident supports anymore."""
    from . import blocker_escalation  # lazy: avoids an import cycle

    stamp = parse_utc(now) or now_utc()
    out: list[dict] = []
    for todo in blocker_escalation.runtime_quota_cards(conn):
        context = todo.context if isinstance(todo.context, dict) else {}
        incident_ctx = context.get("runtime_quota_incident") or {}
        if not isinstance(incident_ctx, dict):
            continue
        runtime_id = str(incident_ctx.get("runtime_id") or "").strip()
        if not runtime_id:
            continue
        opened_at = parse_utc(incident_ctx.get("opened_at"))
        current = get_incident(conn, runtime_id)
        stale_reason = None
        if current is None:
            # No incident row at all: only treat as stale after one cool-down
            # window so a freshly-written card can never be closed early.
            if (opened_at is not None
                    and (stamp - opened_at).total_seconds() >= _cooldown_seconds()):
                stale_reason = "incident_missing"
        else:
            state = str(current.get("state") or INCIDENT_OPEN)
            until = parse_utc(current.get("open_until"))
            started = parse_utc(current.get("incident_started_at"))
            if state != INCIDENT_OPEN:
                stale_reason = "incident_closed"
            elif until is not None and until <= stamp:
                stale_reason = "incident_expired"
            elif (opened_at is not None and started is not None
                  and opened_at < started):
                stale_reason = "superseded_incident"
            elif str(current.get("escalation_todo_id") or "") != todo.id:
                stale_reason = "not_current_card"
        if stale_reason is None:
            continue
        out.append({
            "todo_id": todo.id,
            "object_id": todo.object_id,
            "task_id": todo.task_id,
            "title": todo.title,
            "runtime_id": runtime_id,
            "reason": stale_reason,
        })
        if limit is not None and len(out) >= max(0, int(limit)):
            break
    return out


def reap_stale_escalations(conn: sqlite3.Connection, *,
                           now: datetime | None = None,
                           dry_run: bool = False,
                           limit: int | None = None) -> dict:
    """Resolve open provider-limit cards left behind by older incidents (A3)."""
    from . import blocker_escalation  # lazy: avoids an import cycle

    stamp = parse_utc(now) or now_utc()
    candidates = stale_provider_escalations(conn, now=stamp, limit=limit)
    resolved: list[str] = []
    if not dry_run:
        for item in candidates:
            try:
                if blocker_escalation.resolve_escalation_todo(
                        conn, item["todo_id"], by="system",
                        note="stale_provider_incident", now=_iso(stamp)):
                    resolved.append(item["todo_id"])
            except (LookupError, ValueError, sqlite3.Error):
                continue
    return {
        "dry_run": bool(dry_run),
        "candidates": candidates,
        "resolved": resolved,
    }


__all__ = [
    "INCIDENT_CLOSED",
    "INCIDENT_OPEN",
    "get_incident",
    "incident_circuit_fields",
    "incident_is_active",
    "list_incidents",
    "observe_provider_failure",
    "observe_run_success",
    "reap_stale_escalations",
    "resume_runtime",
    "roles_for_runtime",
    "stale_provider_escalations",
    "runtime_exists",
    "runtime_of_role",
]
