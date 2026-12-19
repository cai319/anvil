"""Read-only retry/resume preflight and auto-remediation triage (#509).

Every human retry or resume-and-retry action runs the read-only Context
Preflight *before* mutating workflow state or cards:

* ``ok`` – safe to requeue the Slice as a normal human retry;
* ``auto_remediation`` – a repairable missing evidence/context gap: trigger or
  join the automatic remediation engine and return its structured state
  (target Slices, strategy, round, next retry time) instead of creating a
  doomed verify run;
* hard errors (invalid address / forbidden block / non-repairable missing) or
  terminated workflow/task targets raise :class:`ConflictError` so the HTTP
  layer returns an explicit 409 without consuming/closing/reopening cards.
"""
from __future__ import annotations

import sqlite3

from ..util import ConflictError
from . import (
    canonical_steps, context_preflight, evidence_remediation, failure_taxonomy,
)

TERMINAL_TASK_STATUSES = frozenset({"done", "closed"})
CONTEXT_MISSING = failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING
CONTEXT_FAILURE_CLASSES = failure_taxonomy.CONTEXT_INPUT_FAILURE_CLASSES

#: Runtime/quota/transient failures keep the existing "resume runtime and
#: retry" semantics. Deterministic context/semantic failures do not.
RUNTIME_RECOVERY_FAILURE_CLASSES = frozenset({
    *failure_taxonomy.PROVIDER_LIMIT_FAILURE_CLASSES,
    failure_taxonomy.FAILURE_NETWORK_OUTAGE,
    "step_stalled", "lease_expired", "system_restart", "restart",
    "runtime_env_error", "spawn_error", "platform_env", "platform_timeout",
    "environment",
})

ACTION_RETRY = "retry"
ACTION_AUTO_REMEDIATION = "auto_remediation"


def workflow_row(conn: sqlite3.Connection, workflow_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, status, execution_no FROM workflows WHERE id=?",
        (str(workflow_id),)).fetchone()
    return dict(row) if row is not None else None


def task_row(conn: sqlite3.Connection, task_id: str | None) -> dict | None:
    if not task_id:
        return None
    row = conn.execute(
        "SELECT id, title, status, archived_at FROM tasks WHERE id=?",
        (str(task_id),)).fetchone()
    return dict(row) if row is not None else None


def step_row(conn: sqlite3.Connection, workflow_id: str,
             step_id: str) -> dict | None:
    return canonical_steps.get_step_row(conn, str(workflow_id), str(step_id))


def validate_retry_target(conn: sqlite3.Connection, workflow_id: str,
                          step_id: str) -> dict:
    """Read-only validation of a retry target's executability.

    Raises ``LookupError`` for unknown workflow/step and ``ConflictError``
    for terminated/archived workflow or task targets.
    """
    wid = str(workflow_id or "")
    sid = str(step_id or "")
    wf = workflow_row(conn, wid)
    if wf is None:
        raise LookupError(f"workflow not found: {wid}")
    step = step_row(conn, wid, sid)
    if step is None:
        raise LookupError(f"step not found: {sid}")
    task = task_row(conn, wf.get("task_id"))
    if task is not None:
        if task.get("archived_at"):
            raise ConflictError(
                f"task {task.get('id')} is archived; cannot retry step {sid}")
        if str(task.get("status") or "") in TERMINAL_TASK_STATUSES:
            raise ConflictError(
                f"task {task.get('id')} is {task.get('status')}; "
                f"cannot retry step {sid}")
    if str(wf.get("status") or "") != "running":
        raise ConflictError(
            f"workflow {wid} is {wf.get('status')}; cannot retry step {sid}")
    return {"workflow": wf, "step": step, "task": task}


def preflight_step(conn: sqlite3.Connection, *, workflow_id: str,
                   step_id: str, task_id: str | None = None,
                   role_slug: str | None = None) -> dict:
    step = step_row(conn, workflow_id, step_id) or {}
    role = role_slug or step.get("role_slug")
    resolved_task = task_id
    if not resolved_task:
        wf = workflow_row(conn, workflow_id) or {}
        resolved_task = wf.get("task_id")
    return context_preflight.preflight_slice(
        conn, workflow_id=str(workflow_id), slice_id=str(step_id),
        task_id=str(resolved_task) if resolved_task else None,
        role_slug=str(role) if role else None, stage="work")


def classify_preflight(result: dict | None) -> str:
    if not isinstance(result, dict):
        return "hard_error"
    status = str(result.get("status") or "")
    if status == context_preflight.STATUS_OK:
        return ACTION_RETRY
    if context_preflight.should_intercept(result):
        return ACTION_AUTO_REMEDIATION
    if status in (
            context_preflight.STATUS_INVALID_ADDRESS,
            context_preflight.STATUS_FORBIDDEN,
            context_preflight.STATUS_ERROR):
        return "hard_error"
    return "blocked_missing"


def _preflight_targets(result: dict | None) -> list[str]:
    if not isinstance(result, dict):
        return []
    targets: list[str] = []
    repair = result.get("repair")
    if isinstance(repair, dict):
        for action in repair.get("actions") or []:
            if not isinstance(action, dict):
                continue
            for sid in action.get("target_slice_ids") or []:
                sid = str(sid or "")
                if sid and sid not in targets:
                    targets.append(sid)
        if not targets:
            for target in repair.get("targets") or []:
                if not isinstance(target, dict):
                    continue
                sid = str(target.get("slice_id") or "")
                if sid and sid not in targets:
                    targets.append(sid)
    if not targets:
        for entry in result.get("missing_requirements") or []:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("source_slice_id") or "")
            if sid and sid not in targets:
                targets.append(sid)
    return targets


def _preflight_strategy(result: dict | None) -> str | None:
    if not isinstance(result, dict):
        return None
    strategy = result.get("strategy")
    if strategy:
        return str(strategy)
    repair = result.get("repair")
    if isinstance(repair, dict) and repair.get("strategy"):
        return str(repair.get("strategy"))
    return None


def preflight_retry_action(conn: sqlite3.Connection, workflow_id: str,
                           step_id: str) -> dict:
    """Read-only retry triage: validate target + run Context Preflight."""
    target = validate_retry_target(conn, workflow_id, step_id)
    wf = target["workflow"]
    step = target["step"]
    # Legacy rows may exist only in the compatibility ``workflow_steps``
    # table; without a canonical Slice there is no Context Address to
    # preflight, so keep the legacy human-retry path.
    try:
        has_slice = conn.execute(
            "SELECT 1 FROM workflow_slices WHERE workflow_id=? AND "
            "slice_id=? LIMIT 1",
            (wf["id"], step["step_id"])).fetchone()
    except sqlite3.OperationalError:
        has_slice = None
    if has_slice is None:
        return {
            "action": ACTION_RETRY,
            "workflow": wf,
            "step": step,
            "task": target.get("task"),
            "preflight": {"status": "legacy_step_only", "ok": True},
        }
    result = preflight_step(
        conn, workflow_id=wf["id"], step_id=step["step_id"],
        task_id=wf.get("task_id"), role_slug=step.get("role_slug"))
    action = classify_preflight(result)
    if action == "hard_error":
        errors = (result.get("errors") or result.get("forbidden")
                  or [result.get("status") or "preflight_error"])
        raise ConflictError(
            f"context preflight failed ({result.get('status')}): {errors}; "
            f"cannot retry step {step['step_id']}")
    if action == "blocked_missing":
        missing = (result.get("missing_blocks") or [])
        for item in result.get("missing_requirements") or []:
            rid = item.get("requirement_id") if isinstance(item, dict) else None
            if rid and rid not in missing:
                missing.append(rid)
        raise ConflictError(
            f"context preflight missing required inputs: {missing}; "
            f"cannot retry step {step['step_id']}")
    return {
        "action": action,
        "workflow": wf,
        "step": step,
        "task": target.get("task"),
        "preflight": result,
    }


def normalize_remediation_result(result: dict | None, preflight: dict | None,
                                 *, enabled: bool | None = None) -> dict:
    """Fold a remediation engine result into the structured retry state."""
    data = dict(result or {})
    status = str(data.get("status") or "noop")
    targets = [str(sid) for sid in (data.get("target_slice_ids") or [])
               if sid]
    if not targets:
        targets = _preflight_targets(preflight)
    strategy = data.get("strategy") or _preflight_strategy(preflight)
    try:
        level = int(data.get("strategy_level") or 0)
    except (TypeError, ValueError):
        level = 0
    if not level and strategy:
        level = evidence_remediation.strategy_level(strategy)
    round_no = int(data.get("round") or 0)
    next_at = data.get("next_at")
    scheduled = bool(
        data.get("scheduled")
        or (status in evidence_remediation.SCHEDULED_STATUSES and next_at))
    in_progress = bool(
        status in (
            evidence_remediation.STATUS_ATTEMPT_STARTED,
            evidence_remediation.STATUS_STARTED, "in_progress",
        ) and not scheduled)
    disabled = status == "disabled" or (
        enabled is False and status not in ("completed",))
    payload = {
        "status": status,
        "handled": bool(data.get("handled")),
        "remediation_id": data.get("remediation_id"),
        "target_slice_ids": targets,
        "target_slice": targets[0] if targets else None,
        "strategy": strategy,
        "strategy_level": level or None,
        "round": round_no,
        "next_at": next_at,
        "in_progress": in_progress,
        "scheduled": scheduled,
        "disabled": bool(disabled),
        "enabled": (evidence_remediation.enabled()
                    if enabled is None else bool(enabled)),
        "rebuilt": bool(data.get("rebuilt")),
        "reason": data.get("reason"),
    }
    return payload


def run_auto_remediation(conn: sqlite3.Connection, *, workflow_id: str,
                         step_id: str, preflight_result: dict | None = None,
                         trigger: str = "retry") -> dict:
    """Trigger or join automatic remediation for a retry target."""
    result = evidence_remediation.try_remediate(
        conn, workflow_id=str(workflow_id), slice_id=str(step_id),
        preflight_result=preflight_result, trigger=trigger,
        start_attempts=True)
    return normalize_remediation_result(result, preflight_result)


def runtime_recovery_meta(conn: sqlite3.Connection, context: dict) -> dict:
    """Read-only metadata deciding whether a card keeps resume-and-retry."""
    failure_class = str(
        context.get("failure_class")
        or (context.get("runtime_quota_incident") or {}).get("failure_class")
        or "")
    if failure_class not in RUNTIME_RECOVERY_FAILURE_CLASSES:
        return {}
    incident = context.get("runtime_quota_incident")
    incident = incident if isinstance(incident, dict) else {}
    runtime_id = str(
        incident.get("runtime_id") or context.get("runtime_id") or "").strip()
    if not runtime_id:
        return {}
    workflow_id = str(
        incident.get("workflow_id") or context.get("workflow_id") or "")
    step_id = str(
        incident.get("step_id") or context.get("step_id")
        or context.get("slice_id") or "")
    active = False
    try:
        from . import runtime_quota
        current = runtime_quota.get_incident(conn, runtime_id)
        if current is not None and str(current.get("state") or "open") == "open":
            active = True
    except (sqlite3.Error, AttributeError):
        active = False
    if not active:
        try:
            from . import dispatch_policy
            circuits = dispatch_policy.runtime_circuits(conn).get(
                "circuits") or []
            entry = next((item for item in circuits
                          if str(item.get("scope_key") or "") == runtime_id),
                         None)
            active = bool(entry and str(entry.get("state") or "") == "open")
        except (sqlite3.Error, AttributeError):
            active = False
    return {
        "available": bool(active and workflow_id and step_id),
        "runtime_id": runtime_id,
        "workflow_id": workflow_id or None,
        "step_id": step_id or None,
        "failure_class": failure_class,
        "circuit_active": bool(active),
    }


def auto_remediation_meta(conn: sqlite3.Connection, context: dict) -> dict:
    """Read-only auto-remediation progress for a historical failure card."""
    failure_class = str(context.get("failure_class") or "")
    if failure_class not in CONTEXT_FAILURE_CLASSES:
        return {}
    workflow_id = str(context.get("workflow_id") or "")
    step_id = str(context.get("step_id") or context.get("slice_id") or "")
    if not workflow_id:
        return {}
    from . import remediation_read_model

    rows = remediation_read_model.load_rows(conn, workflow_id=workflow_id)
    matched = []
    for row in rows:
        ids = {str(row.get("slice_id") or "")}
        ids.update(str(sid) for sid in row.get("target_slice_ids") or [])
        ids.update(str(sid) for sid in row.get("closure_slice_ids") or [])
        if step_id and step_id in ids:
            matched.append(row)
    latest = None
    if matched:
        active = [row for row in matched
                  if str(row.get("status") or "") in (
                      remediation_read_model.ACTIVE_STATUSES)]
        pool = active or matched
        latest = sorted(
            pool,
            key=lambda row: (
                str(row.get("updated_at") or row.get("created_at") or ""),
                int(row.get("round") or 0)))[-1]
    if latest is None:
        if failure_class != CONTEXT_MISSING:
            return {}
        return {
            "read_only": True,
            "status": "pending",
            "in_progress": False,
            "scheduled": False,
            "round": 0,
            "strategy": None,
            "strategy_level": None,
            "next_at": None,
            "target_slice_ids": [],
            "target_slice": None,
            "remediation_id": None,
            "kind": "evidence",
            "enabled": evidence_remediation.enabled(),
        }
    status = str(latest.get("status") or "")
    next_at = latest.get("next_at")
    scheduled = bool(
        status in remediation_read_model.WAIT_STATUSES and next_at)
    in_progress = bool(
        status in remediation_read_model.ACTIVE_STATUSES and not scheduled)
    targets = [str(sid) for sid in latest.get("target_slice_ids") or []
               if sid]
    strategy = latest.get("strategy")
    name = str(strategy or "")
    if name.startswith("mixed"):
        kind = "mixed"
    elif name.startswith("context"):
        kind = "context"
    else:
        kind = "evidence"
    return {
        "read_only": failure_class == CONTEXT_MISSING,
        "status": status,
        "in_progress": in_progress,
        "scheduled": scheduled,
        "round": int(latest.get("round") or 0),
        "strategy": strategy,
        "strategy_level": int(latest.get("strategy_level") or 0) or None,
        "next_at": next_at,
        "target_slice_ids": targets,
        "target_slice": targets[0] if targets else None,
        "remediation_id": latest.get("remediation_id"),
        "kind": kind,
        "enabled": evidence_remediation.enabled(),
    }


__all__ = [
    "ACTION_AUTO_REMEDIATION",
    "ACTION_RETRY",
    "CONTEXT_FAILURE_CLASSES",
    "CONTEXT_MISSING",
    "RUNTIME_RECOVERY_FAILURE_CLASSES",
    "TERMINAL_TASK_STATUSES",
    "auto_remediation_meta",
    "classify_preflight",
    "normalize_remediation_result",
    "preflight_retry_action",
    "preflight_step",
    "run_auto_remediation",
    "runtime_recovery_meta",
    "step_row",
    "task_row",
    "validate_retry_target",
    "workflow_row",
]
