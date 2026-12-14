"""Step-level total wake budget (#370).

A stuck Slice used to be woken by three idle/watchdog nudges and then by up to
ten automatic recoveries, each recovery starting the same Native Session again.
This module applies one total budget per step: every nudge costs one wake and
every automatic recovery costs ``STEP_MAX_NUDGES`` wakes (a recovery respawns
a whole attempt). The threshold decision stays in
:func:`anvil.services.context_window_policy.step_wake_exhausted`; this module only
turns an exhausted budget into the user-visible outcome: one non-retryable
``step_wake_budget_exhausted`` failure plus exactly one ``l3_ops`` HumanTodo.

The caller owns the transaction; ``fail_step`` commits after the step reaches
its terminal state.
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..util import now_iso
from . import context_window_policy, human_todos, ledger
from .failure_taxonomy import FAILURE_STEP_WAKE_BUDGET_EXHAUSTED

FAILURE_CLASS = FAILURE_STEP_WAKE_BUDGET_EXHAUSTED
TODO_SOURCE = "step_wake_budget"
TODO_ACTION = "escalate"
AUDIT_ACTION = "step.wake_budget_exhausted"


def units(nudge_count, recovery_count) -> int:
    """Wake units spent so far, using the live ``STEP_MAX_NUDGES`` weight."""
    return context_window_policy.step_wake_units(
        nudge_count, recovery_count,
        nudges_per_recovery=config.STEP_MAX_NUDGES)


def nudge_exhausted(nudge_count, recovery_count) -> bool:
    """Whether one more watchdog nudge would exceed the budget."""
    return context_window_policy.step_wake_exhausted(
        nudge_count, recovery_count,
        budget=config.STEP_WAKE_BUDGET,
        nudges_per_recovery=config.STEP_MAX_NUDGES,
        extra_nudges=1)


def recovery_exhausted(nudge_count, recovery_count) -> bool:
    """Whether one more automatic recovery would exceed the budget."""
    return context_window_policy.step_wake_exhausted(
        nudge_count, recovery_count,
        budget=config.STEP_WAKE_BUDGET,
        nudges_per_recovery=config.STEP_MAX_NUDGES,
        extra_recoveries=1)


def _object_id(workflow_id: str, step_id: str) -> str:
    return f"{workflow_id}:{step_id}"


def _already_audited(conn: sqlite3.Connection, object_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM audit WHERE action=? AND payload_json LIKE ? LIMIT 1",
        (AUDIT_ACTION, f'%"object_id": "{object_id}"%')).fetchone()
    return row is not None


def escalate(conn: sqlite3.Connection, *, workflow_id: str, step_id: str,
             task_id: str | None, role_slug: str | None,
             nudge_count: int, recovery_count: int, used: int,
             budget: int, now: str | None = None) -> None:
    """Raise the single HumanTodo + audit for an exhausted wake budget.

    Idempotent by ``(workflow, step)``: the todo upsert refreshes one row and
    the audit is written at most once, so a repeated watchdog tick cannot
    multiply human escalations.
    """
    stamp = now or now_iso()
    object_id = _object_id(workflow_id, step_id)
    human_todos.upsert(
        conn,
        object_type="workflow_step", object_id=object_id,
        action=TODO_ACTION, kind="l3_ops", source=TODO_SOURCE,
        blocking=False,
        title=f"步骤 {step_id} 唤醒预算耗尽（{used}/{budget}）",
        task_id=task_id,
        context={
            "object_id": object_id,
            "workflow_id": workflow_id,
            "step_id": step_id,
            "role": role_slug,
            "task_id": task_id,
            "nudge_count": nudge_count,
            "recovery_count": recovery_count,
            "used_wakes": used,
            "budget_wakes": budget,
            "failure_class": FAILURE_CLASS,
        },
        expected_action=(
            "检查该步骤为何长期无法推进；调整唤醒预算、拆分步骤或人工推进后"
            "再重试。预算未调整前不要重新自动恢复"),
        provenance=TODO_SOURCE, now=stamp)
    if _already_audited(conn, object_id):
        return
    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id, action=AUDIT_ACTION,
        payload={
            "object_id": object_id,
            "workflow_id": workflow_id,
            "step_id": step_id,
            "role": role_slug,
            "task_id": task_id,
            "nudge_count": nudge_count,
            "recovery_count": recovery_count,
            "used_wakes": used,
            "budget_wakes": budget,
            "failure_class": FAILURE_CLASS,
        },
        now=stamp)
