"""Unified step recovery transitions (#422).

Every path that makes a workflow step runnable again (``pending``) goes
through this module. Callers name the recovery ``cause``; this module owns the
source-status CAS guard, the field-clearing policy, lease release and the
cause-specific side effects.

Transaction boundary: :func:`requeue_step` and :func:`wake_paused_step` never
commit — the caller owns the transaction. :func:`clear_dispatch_circuit`
explicitly delegates to :func:`services.dispatch_policy.clear`, keeping that
seam's persistence and commit semantics.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .. import slo_metrics
from ..util import ConflictError
from . import attempt_cleanup, canonical_steps, leases, workflow_state
from .rework_observability import (
    REWORK_DECISION_CAUSE, REWORK_RESET_CAUSE, REWORK_TARGET_CAUSE,
)

# Cause constants (all recovery paths clustered by #422).
DISPATCH_ABORTED = "dispatch_aborted"
ORPHANED_RUN = "orphaned_run"
AUTO_RETRY = "auto_retry"
FAILED_AUTO_RETRY = "failed_auto_retry"
CONTEXT_REMEDIATION = "context_remediation"
PROVIDER_AUTOHEAL = "provider_autoheal"
HUMAN_RETRY = "human_retry"
REWORK_DECISION = REWORK_DECISION_CAUSE
REWORK_RESET = REWORK_RESET_CAUSE
REWORK_TARGET = REWORK_TARGET_CAUSE
# Human adjust-scope replan: resets the closure without entering rework round.
REPLAN_RESET = "replan_reset"
REVISION_RESTART = "revision_restart"
# Non-rework: reopening skipped failure-closure Slices after a manual retry.
CLOSURE_REOPEN = "closure_reopen"
# #505: runtime automatic evidence remediation (same-Slice new Attempt).
# Not a rework cause: never increments rework_round / rework_count.
EVIDENCE_REMEDIATION = "evidence_remediation"
# #507: runtime automatic non-evidence Context self-heal (split_plan /
# working_set / entry_materials / derived blocks). Also not a rework cause.
CONTEXT_INPUT_REMEDIATION = "context_input_remediation"

RELEASE = "release"
REQUEUE = "requeue"


@dataclass(frozen=True)
class RetrySchedule:
    """Automatic retry result fields written by schedule-based causes."""

    summary: str | None
    failure_reason: str | None
    recovery_count: int
    next_retry_at: str | None
    failure_note: str | None = None


@dataclass(frozen=True)
class CausePolicy:
    """Static recovery policy for one cause."""

    kind: str
    from_statuses: tuple[str, ...] | None = None
    status_exclude: tuple[str, ...] | None = None
    allow_any_status: bool = False
    allow_terminal_source: bool = False
    requires_retry: bool = False


# Release-type causes only clear execution binding; failure context stays.
_RELEASE_FIELDS: dict[str, object] = {
    "run_id": None,
    "started_at": None,
    "ended_at": None,
    "next_retry_at": None,
    "lease_id": None,
    "fence_token": 0,
}

# Requeue-type causes clear prior attempt context; failure_reason, feedback and
# rework_count are preserved unless the cause overrides them.
_REQUEUE_FIELDS: dict[str, object] = {
    "run_id": None,
    "started_at": None,
    "ended_at": None,
    "summary": None,
    "recovery_count": 0,
    "next_retry_at": None,
    "nudge_count": 0,
    "last_nudge_at": None,
    "lease_id": None,
    "fence_token": 0,
    "failure_note": None,
}

CAUSE_POLICIES: dict[str, CausePolicy] = {
    DISPATCH_ABORTED: CausePolicy(kind=RELEASE, from_statuses=("running",)),
    ORPHANED_RUN: CausePolicy(kind=RELEASE, from_statuses=("running",)),
    AUTO_RETRY: CausePolicy(
        kind=REQUEUE, from_statuses=("running",), requires_retry=True),
    # #469: a failed Slice picked up by durable recovery (e.g. after restart)
    # schedules the same backoff retry without a live running Attempt.
    FAILED_AUTO_RETRY: CausePolicy(
        kind=REQUEUE, from_statuses=("failed",), requires_retry=True),
    CONTEXT_REMEDIATION: CausePolicy(
        kind=REQUEUE, from_statuses=("running",), requires_retry=True),
    PROVIDER_AUTOHEAL: CausePolicy(kind=REQUEUE, from_statuses=("failed",)),
    HUMAN_RETRY: CausePolicy(
        kind=REQUEUE, from_statuses=("failed", "rejected", "pending")),
    REWORK_DECISION: CausePolicy(
        kind=REQUEUE, from_statuses=("running", "submitted")),
    REWORK_RESET: CausePolicy(
        kind=REQUEUE,
        from_statuses=("submitted", "approved", "failed", "rejected"),
        allow_terminal_source=True),
    REPLAN_RESET: CausePolicy(
        kind=REQUEUE,
        from_statuses=("submitted", "approved", "failed", "rejected"),
        allow_terminal_source=True),
    REWORK_TARGET: CausePolicy(
        kind=REQUEUE, status_exclude=("running",),
        allow_terminal_source=True),
    CLOSURE_REOPEN: CausePolicy(
        kind=REQUEUE, status_exclude=("running",),
        allow_terminal_source=True),
    EVIDENCE_REMEDIATION: CausePolicy(
        kind=REQUEUE,
        from_statuses=("pending", "running", "submitted", "approved",
                       "failed", "rejected", "skipped"),
        allow_terminal_source=True),
    CONTEXT_INPUT_REMEDIATION: CausePolicy(
        kind=REQUEUE,
        from_statuses=("pending", "running", "submitted", "approved",
                       "failed", "rejected", "skipped"),
        allow_terminal_source=True),
    REVISION_RESTART: CausePolicy(
        kind=REQUEUE, allow_any_status=True, allow_terminal_source=True),
}


def _fields_for_cause(
    cause: str,
    policy: CausePolicy,
    *,
    retry: object | None,
    feedback: str | None,
    rework_count: int | None,
    rework_round: int | None = None,
) -> dict[str, object]:
    if policy.kind == RELEASE:
        fields = dict(_RELEASE_FIELDS)
        fields["last_cause"] = cause
        return fields
    fields = dict(_REQUEUE_FIELDS)
    fields["last_cause"] = cause
    if cause in (REWORK_DECISION, REWORK_RESET, REWORK_TARGET) \
            and rework_round is not None:
        fields["rework_round"] = max(0, int(rework_round))
    if policy.requires_retry:
        if not isinstance(retry, RetrySchedule):
            raise ValueError(
                f"step recovery cause {cause!r} requires a RetrySchedule")
        fields.update({
            "summary": retry.summary,
            "failure_reason": retry.failure_reason,
            "recovery_count": retry.recovery_count,
            "next_retry_at": retry.next_retry_at,
            "failure_note": retry.failure_note,
        })
    elif cause == HUMAN_RETRY:
        fields["rework_count"] = 0
    elif cause == REWORK_DECISION:
        fields["failure_reason"] = None
        fields["feedback"] = feedback
        if rework_count is not None:
            fields["rework_count"] = rework_count
    elif cause in (REWORK_RESET, REWORK_TARGET, REPLAN_RESET):
        fields["failure_reason"] = None
    elif cause in (EVIDENCE_REMEDIATION, CONTEXT_INPUT_REMEDIATION):
        fields["failure_reason"] = None
        fields["feedback"] = feedback
    elif cause == REVISION_RESTART:
        # Revision restart historically preserved the diagnostic failure note.
        fields.pop("failure_note", None)
    return fields


def pending_reset_fields(
    cause: str,
    *,
    feedback: str | None = None,
    rework_round: int | None = None,
) -> dict[str, object]:
    """Fields for resetting a Slice that is already ``pending``.

    No status transition happens, so ``requeue_step`` cannot be used; reuse the
    same field-clearing policy so stale retry/backoff state is always removed
    and ``last_cause``/``rework_round`` stay consistent with CAS requeues.
    """
    policy = _policy_for(cause)
    if policy.kind != REQUEUE:
        raise ValueError(f"pending reset requires a requeue cause: {cause!r}")
    fields = _fields_for_cause(
        cause, policy, retry=None, feedback=feedback,
        rework_count=None, rework_round=rework_round)
    fields["failure_reason"] = None
    if feedback:
        fields["feedback"] = feedback
    return fields


def _apply_side_effects(
    conn: sqlite3.Connection,
    cause: str,
    *,
    workflow_id: str,
    step_id: str,
    row,
    now: str | None,
    details: dict | None,
) -> None:
    """Cause-specific events/cards; invoked only after a successful CAS."""
    if cause == HUMAN_RETRY:
        from . import (
            ledger, rework_closure, slice_decisions, step_failure,
        )

        slice_decisions.cancel_for_slice(
            conn, workflow_id, step_id, reason="slice_rework")
        rework_closure.resolve_step_escalation(
            conn, workflow_id, step_id, by="human", note="step_retried",
            now=now)
        step_failure.resolve(
            conn, workflow_id=workflow_id, step_id=step_id, by="human",
            note="step_retried", now=now)
        ledger.emit(
            conn, "step.retried", task_id=row["task_id"],
            workflow_id=workflow_id, execution_no=row["execution_no"],
            step_id=step_id, slice_key=row["cycle_key"],
            actor_type="human", actor="human",
            payload={"prev_status": row["prev_status"],
                     "failure_reason": row["failure_reason"]},
        )
    elif cause == PROVIDER_AUTOHEAL:
        from . import ledger, step_failure

        try:
            step_failure.resolve(
                conn, workflow_id=workflow_id, step_id=step_id,
                by="system", note="provider_recovered_auto_retry", now=now)
        except Exception:  # noqa: BLE001 — card close must not block requeue
            pass
        failure_reason = row["failure_reason"]
        ledger.emit(
            conn, "step.retried", task_id=row["task_id"],
            workflow_id=workflow_id, step_id=step_id,
            actor_type="system", actor="autoheal",
            payload={"prev_status": "failed",
                     "failure_reason": failure_reason,
                     "reason": "provider_recovered_auto_retry"})
        payload = {
            "workflow_id": workflow_id,
            "step_id": step_id,
            "role_slug": row["role_slug"],
            "failure_reason": failure_reason,
        }
        for key in ("detected_from", "evidence_class"):
            value = (details or {}).get(key)
            if value:
                payload[key] = value
        ledger.emit_audit(
            conn, role_slug="autoheal", task_id=row["task_id"],
            action="autoheal.provider_step_requeued",
            payload=payload, now=now)
    elif cause == REWORK_DECISION:
        from . import slice_decisions

        slice_decisions.cancel_for_slice(
            conn, workflow_id, step_id, reason="slice_rework")
    elif cause in (REWORK_RESET, REPLAN_RESET):
        from . import reviews

        reviews.supersede_step_packets(conn, workflow_id, step_id)
        if row["kind"] == "plan_slices":
            workflow_state.clear_step_plan(conn, workflow_id, step_id)
    elif cause == REWORK_TARGET:
        from . import reviews, slice_decisions

        slice_decisions.cancel_for_slice(
            conn, workflow_id, step_id, reason="slice_rework")
        reviews.supersede_step_packets(conn, workflow_id, step_id)
    elif cause == REVISION_RESTART:
        from . import reviews

        reviews.supersede_step_packets(conn, workflow_id, step_id)


def _policy_for(cause: str) -> CausePolicy:
    policy = CAUSE_POLICIES.get(cause)
    if policy is None:
        raise ValueError(f"unknown step recovery cause: {cause!r}")
    return policy


def requeue_step(
    conn: sqlite3.Connection,
    workflow_id: str,
    step_id: str,
    *,
    cause: str,
    now: str | None = None,
    retry: object | None = None,
    feedback: str | None = None,
    rework_count: int | None = None,
    rework_round: int | None = None,
    details: dict | None = None,
    expected_run_id: str | None = None,
) -> bool:
    """CAS one step back to ``pending`` according to the cause policy.

    Returns ``False`` without side effects when the status guard does not
    match. On success the original lease (if any) is released in the caller's
    transaction. Never commits.
    """
    policy = _policy_for(cause)
    fields = _fields_for_cause(
        cause, policy, retry=retry, feedback=feedback,
        rework_count=rework_count, rework_round=rework_round)
    step_row = canonical_steps.get_step_row(conn, workflow_id, step_id)
    current_run = str((step_row or {}).get("run_id") or "")
    if expected_run_id is not None and current_run != expected_run_id:
        return False
    if cause == HUMAN_RETRY:
        attempt_cleanup.require_stopped(conn, current_run)
    elif attempt_cleanup.unresolved(conn, current_run):
        return False
    row = None
    if step_row is not None:
        wf = conn.execute(
            "SELECT task_id, execution_no FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
        row = {
            "prev_status": step_row.get("status"),
            "failure_reason": step_row.get("failure_reason"),
            "cycle_key": step_row.get("cycle_key"),
            "role_slug": step_row.get("role_slug"),
            "kind": step_row.get("kind"),
            "lease_id": step_row.get("lease_id"),
            "fence_token": step_row.get("fence_token"),
            "run_id": step_row.get("run_id"),
            "task_id": wf["task_id"] if wf is not None else None,
            "execution_no": wf["execution_no"] if wf is not None else None,
        }
    lease_id = str(row["lease_id"]) if row is not None and row["lease_id"] else None
    expressions = None
    if cause in (REWORK_RESET, REPLAN_RESET):
        expressions = (("feedback=COALESCE(?, feedback)", (feedback,)),)
    elif cause == REVISION_RESTART:
        expressions = (
            ("rework_count=CASE WHEN kind='decision' THEN 0 "
             "ELSE rework_count END", ()),
        )
    changed = workflow_state.transition_step(
        conn, workflow_id, step_id, "pending",
        from_statuses=policy.from_statuses, expected_run_id=current_run,
        status_exclude=policy.status_exclude,
        allow_any_status=policy.allow_any_status,
        allow_terminal_source=policy.allow_terminal_source,
        fields=fields, expressions=expressions, now=now)
    if not changed:
        return False
    if lease_id:
        leases.release(
            conn, lease_id, commit=False, ignore_inactive=True,
            owner=row.get("role_slug") or None,
            fence=row.get("fence_token"),
            run_id=row.get("run_id") or None)
    if row is not None:
        _apply_side_effects(
            conn, cause, workflow_id=workflow_id, step_id=step_id, row=row,
            now=now, details=details)
    try:
        slo_metrics.note_recovery_attempt(
            kind="step", cause=cause, key=f"{workflow_id}:{step_id}")
        next_retry_at = getattr(retry, "next_retry_at", None) if retry else None
        if next_retry_at:
            from ..util import parse_utc, now_utc
            base = parse_utc(now) if now is not None else now_utc()
            target = parse_utc(next_retry_at)
            if base is None:
                base = now_utc()
            delay = (max(0.0, (target - base).total_seconds())
                     if target is not None else None)
            slo_metrics.note_retry(
                cause, backoff_seconds=delay, workflow_id=workflow_id,
                step_id=step_id)
    except Exception:  # noqa: BLE001 —— telemetry must not break recovery
        pass
    return True


def wake_paused_step(
    conn: sqlite3.Connection,
    workflow_id: str,
    step_id: str,
    *,
    now: str | None = None,
) -> bool:
    """Clear the ``next_retry_at`` backoff gate on a pending step.

    CAS-guarded on ``pending``; returns whether one row matched. Never commits.
    """
    return workflow_state.update_step_fields(
        conn, workflow_id, step_id, {"next_retry_at": None},
        from_statuses=("pending",), now=now) == 1


def clear_dispatch_circuit(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    role: str,
    actor: str | None,
    reason: str | None,
    now: object | None = None,
) -> dict:
    """Clear the ``(task, role)`` transient dispatch circuit.

    Delegates to :func:`services.dispatch_policy.clear`: persists the reset
    marker, audits ``dispatch.circuit_cleared`` and **commits** the connection.
    """
    from . import dispatch_policy

    return dispatch_policy.clear(
        conn, task_id=task_id, role=role,
        scope=dispatch_policy.SCOPE_TASK_ROLE,
        actor=actor, reason=reason, now=now)
