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

from . import leases, workflow_state

# Cause constants (all recovery paths clustered by #422). This ticket (#428)
# implements the two release-type causes; T2/T3 register the remaining causes.
DISPATCH_ABORTED = "dispatch_aborted"
ORPHANED_RUN = "orphaned_run"
AUTO_RETRY = "auto_retry"
CONTEXT_REMEDIATION = "context_remediation"
PROVIDER_AUTOHEAL = "provider_autoheal"
HUMAN_RETRY = "human_retry"
REWORK_DECISION = "rework_decision"
REWORK_RESET = "rework_reset"
REWORK_TARGET = "rework_target"
REVISION_RESTART = "revision_restart"

RELEASE = "release"
REQUEUE = "requeue"


@dataclass(frozen=True)
class CausePolicy:
    """Static recovery policy for one cause."""

    kind: str
    from_statuses: tuple[str, ...] | None = None
    status_exclude: tuple[str, ...] | None = None
    allow_any_status: bool = False
    allow_terminal_source: bool = False


# Release-type causes only clear execution binding; failure context stays.
_RELEASE_FIELDS: dict[str, object] = {
    "run_id": None,
    "started_at": None,
    "ended_at": None,
    "next_retry_at": None,
    "lease_id": None,
    "fence_token": 0,
}

CAUSE_POLICIES: dict[str, CausePolicy] = {
    DISPATCH_ABORTED: CausePolicy(kind=RELEASE, from_statuses=("running",)),
    ORPHANED_RUN: CausePolicy(kind=RELEASE, from_statuses=("running",)),
}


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
    details: dict | None = None,
) -> bool:
    """CAS one step back to ``pending`` according to the cause policy.

    Returns ``False`` without side effects when the status guard does not
    match. On success the original lease (if any) is released in the caller's
    transaction. Never commits.
    """
    policy = _policy_for(cause)
    if policy.kind != RELEASE:  # pragma: no cover - T2/T3 register these
        raise ValueError(f"step recovery cause {cause!r} is not implemented yet")
    row = conn.execute(
        "SELECT lease_id FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()
    lease_id = str(row["lease_id"]) if row is not None and row["lease_id"] else None
    changed = workflow_state.transition_step(
        conn, workflow_id, step_id, "pending",
        from_statuses=policy.from_statuses,
        status_exclude=policy.status_exclude,
        allow_any_status=policy.allow_any_status,
        allow_terminal_source=policy.allow_terminal_source,
        fields=dict(_RELEASE_FIELDS), now=now)
    if not changed:
        return False
    if lease_id:
        leases.release(conn, lease_id, commit=False)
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
