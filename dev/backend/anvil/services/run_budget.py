"""Per-Run and aggregate token budgets (#369, #376): shadow, then enforcement.

The pure threshold decision lives in :mod:`context_window_policy`; this module applies
it to a Run's cumulative ``token_usage`` and to the two aggregate levels that a
single-Run cap cannot see:

* per Slice: all Runs sharing ``(task_id, step_id)`` (a loop header is a Slice
  too, so its Runs are included);
* per Logical Step: all Runs whose Slice rows share
  ``(task_id, loop_id, body_step_id)`` across every Cycle.

Shadow mode only records warning/exceeded audits. Enforce mode marks the
current Run failed with a distinct, non-retryable failure class and raises one
``l3_ops`` HumanTodo so a human decides whether to raise the cap or split the
work. It never fakes progress.
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..util import now_iso
from . import context_window_policy, human_todos, ledger
from . import runs as runs_service
from . import tokens as tokens_service

WARNING_ACTION = "run.token_budget_warning"
EXCEEDED_ACTION = "run.token_budget_exceeded"
TODO_SOURCE = "run_budget"
TODO_ACTION = "raise_budget"
FAILURE_CLASS = context_window_policy.RUN_BUDGET_FAILURE_CLASS

SLICE_WARNING_ACTION = "slice.token_budget_warning"
SLICE_EXCEEDED_ACTION = "slice.token_budget_exceeded"
LOGICAL_STEP_WARNING_ACTION = "logical_step.token_budget_warning"
LOGICAL_STEP_EXCEEDED_ACTION = "logical_step.token_budget_exceeded"
SLICE_FAILURE_CLASS = context_window_policy.SLICE_BUDGET_FAILURE_CLASS
LOGICAL_STEP_FAILURE_CLASS = context_window_policy.LOGICAL_STEP_BUDGET_FAILURE_CLASS

#: Cumulative usage is input + output + cache read + cache creation, matching
#: ``tokens._agg``; joins keep the rows attributed to the Run's Slice.
_TOTAL_TOKENS = ("COALESCE(SUM(t.input_tokens + t.output_tokens + "
                 "t.cache_read_tokens + t.cache_creation_tokens), 0)")


def slice_total(conn: sqlite3.Connection, task_id: str | None,
                step_id: str | None) -> int:
    """Tokens a Slice spent across every Run ``(task_id, step_id)``.

    The row is the scheduler's Slice identity, so a loop header is an ordinary
    Slice and its Runs are included (it is a real per-cycle hotspot).
    """
    if not task_id or not step_id:
        return 0
    row = conn.execute(
        f"""SELECT {_TOTAL_TOKENS} AS total
              FROM token_usage t JOIN runs r ON r.id = t.run_id
             WHERE r.task_id=? AND r.step_id=?""",
        (task_id, step_id)).fetchone()
    return int(row["total"] or 0)


def logical_step_total(conn: sqlite3.Connection, task_id: str | None,
                       loop_id: str | None, body_step_id: str | None) -> int:
    """Tokens one Logical Step spent across every Cycle ``(task_id, loop, body)``.

    A Slice row carries the loop coordinates; summing all Runs whose Slice row
    shares them aggregates the same logical step across cycles without reading
    any Cycle-level context.
    """
    if not task_id or not loop_id or not body_step_id:
        return 0
    row = conn.execute(
        f"""SELECT {_TOTAL_TOKENS} AS total
              FROM token_usage t
              JOIN runs r ON r.id = t.run_id
              JOIN workflow_steps ws ON ws.workflow_id = r.workflow_id
                   AND ws.step_id = r.step_id
             WHERE r.task_id=? AND ws.loop_id=? AND ws.body_step_id=?""",
        (task_id, loop_id, body_step_id)).fetchone()
    return int(row["total"] or 0)


def _already_audited(conn: sqlite3.Connection, action: str,
                     run_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM audit WHERE action=? AND payload_json LIKE ? LIMIT 1",
        (action, f'%"run_id": "{run_id}"%')).fetchone()
    return row is not None


def _audit(conn: sqlite3.Connection, action: str, *, task_id: str | None,
           payload: dict, run_id: str, now: str) -> None:
    """Write one audit event per Run and action (repeat turns stay quiet)."""
    if _already_audited(conn, action, run_id):
        return
    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id, action=action,
        payload=payload, now=now)


def _raise_human_todo(conn: sqlite3.Connection, run: dict, *, used: int,
                      budget: int, now: str) -> None:
    run_id = str(run["id"])
    human_todos.upsert(
        conn,
        object_type="run", object_id=run_id, action=TODO_ACTION,
        kind="l3_ops", source=TODO_SOURCE, blocking=False,
        title=f"Run {run_id} 超出 token 预算（{used}/{budget}）",
        task_id=run.get("task_id"),
        context={
            "run_id": run_id,
            "role": run.get("role_slug"),
            "task_id": run.get("task_id"),
            "slice_key": run.get("cycle_key"),
            "stage": run.get("stage"),
            "origin": run.get("origin"),
            "used_tokens": used,
            "budget_tokens": budget,
            "failure_class": FAILURE_CLASS,
        },
        expected_action=(
            "提高该 Run 的 token 预算，或拆分当前 Slice 后重试；"
            "预算未调整前不要重新自动恢复"),
        provenance=TODO_SOURCE,
        now=now)


def evaluate(conn: sqlite3.Connection, run_id: str, *,
             budget: int | None = None,
             mode: str | None = None,
             warn_ratio: float | None = None,
             now: str | None = None) -> dict:
    """Apply the per-Run budget to ``run_id``.

    Returns the pure decision plus the observed usage. ``budget``/``mode``/
    ``warn_ratio`` default to config; a non-positive budget is a no-op.
    """
    budget_tokens = int(config.RUN_TOKEN_BUDGET if budget is None else budget)
    budget_mode = str(
        config.RUN_TOKEN_BUDGET_MODE if mode is None else mode).strip().lower()
    ratio = float(
        config.RUN_TOKEN_BUDGET_WARN_RATIO if warn_ratio is None else warn_ratio)
    stamp = now or now_iso()
    if not run_id or budget_tokens <= 0:
        return {"run_id": run_id, "state": context_window_policy.RUN_BUDGET_DISABLED,
                "used_tokens": 0, "budget_tokens": budget_tokens,
                "mode": budget_mode}

    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return {"run_id": run_id, "state": context_window_policy.RUN_BUDGET_DISABLED,
                "used_tokens": 0, "budget_tokens": budget_tokens,
                "mode": budget_mode}
    run = dict(row)
    usage = tokens_service.run_total(conn, run_id) or {}
    used = max(0, int(usage.get("total_tokens") or 0))
    state = context_window_policy.run_budget_state(
        used, budget_tokens, warn_ratio=ratio)
    result = {
        "run_id": run_id, "state": state, "used_tokens": used,
        "budget_tokens": budget_tokens, "mode": budget_mode,
    }
    if state == context_window_policy.RUN_BUDGET_DISABLED or (
            state == context_window_policy.RUN_BUDGET_OK):
        return result
    payload = {
        "run_id": run_id,
        "role": run.get("role_slug"),
        "task_id": run.get("task_id"),
        "slice_key": run.get("cycle_key"),
        "stage": run.get("stage"),
        "origin": run.get("origin"),
        "used_tokens": used,
        "budget_tokens": budget_tokens,
        "warn_ratio": ratio,
        "mode": budget_mode,
    }
    if state == context_window_policy.RUN_BUDGET_WARNING:
        _audit(conn, WARNING_ACTION, task_id=run.get("task_id"),
               payload=payload, run_id=run_id, now=stamp)
        conn.commit()
        return result

    _audit(conn, EXCEEDED_ACTION, task_id=run.get("task_id"),
           payload=payload, run_id=run_id, now=stamp)
    if budget_mode != "enforce":
        # Shadow: observability only; the Run keeps running unchanged.
        conn.commit()
        return result

    failed = runs_service.set_status(
        conn, run_id, "failed", ended_at=stamp,
        failure_class=FAILURE_CLASS,
        failure_message=(
            f"run token budget exceeded: {used}/{budget_tokens} tokens; "
            "waiting for a human to raise the budget or split the Slice"),
        from_statuses=("running",), commit=False,
        actor_type="system", actor="run_budget")
    if failed:
        _raise_human_todo(conn, run, used=used, budget=budget_tokens, now=stamp)
        result["failed"] = True
    conn.commit()
    return result


# ---------------------------------------------------------------------------
# Aggregate budgets: per Slice (across Runs) and per Logical Step (across Cycles)
# ---------------------------------------------------------------------------


def _already_audited_key(conn: sqlite3.Connection, action: str,
                         key: str) -> bool:
    """One escalation audit per aggregate identity (repeat turns stay quiet)."""
    row = conn.execute(
        "SELECT 1 FROM audit WHERE action=? AND payload_json LIKE ? LIMIT 1",
        (action, f'%"budget_key": "{key}"%')).fetchone()
    return row is not None


def _raise_aggregate_todo(conn: sqlite3.Connection, run: dict, *,
                          object_type: str, object_id: str, used: int,
                          budget: int, failure_class: str, label: str,
                          now: str) -> None:
    human_todos.upsert(
        conn,
        object_type=object_type, object_id=object_id, action=TODO_ACTION,
        kind="l3_ops", source=TODO_SOURCE, blocking=False,
        title=f"{label} {object_id} 超出 token 预算（{used}/{budget}）",
        task_id=run.get("task_id"),
        context={
            "object_type": object_type,
            "object_id": object_id,
            "run_id": run.get("id"),
            "role": run.get("role_slug"),
            "task_id": run.get("task_id"),
            "step_id": run.get("step_id"),
            "used_tokens": used,
            "budget_tokens": budget,
            "failure_class": failure_class,
        },
        expected_action=(
            f"提高该 {label} 的 token 预算，或拆分当前工作后重试；"
            "预算未调整前不要重新自动恢复"),
        provenance=TODO_SOURCE,
        now=now)


def _evaluate_aggregate(conn: sqlite3.Connection, run: dict, *,
                        object_type: str, object_id: str, used: int,
                        budget: int, mode: str, warn_ratio: float,
                        warning_action: str, exceeded_action: str,
                        failure_class: str, label: str,
                        context: dict, now: str) -> dict | None:
    if budget <= 0:
        return None
    state = context_window_policy.run_budget_state(
        used, budget, warn_ratio=warn_ratio)
    result = {
        "object_type": object_type, "object_id": object_id, "state": state,
        "used_tokens": used, "budget_tokens": budget, "mode": mode,
    }
    if state in (context_window_policy.RUN_BUDGET_DISABLED,
                 context_window_policy.RUN_BUDGET_OK):
        return result
    key = f"{object_type}:{object_id}"
    payload = {
        "budget_key": key,
        "object_type": object_type,
        "object_id": object_id,
        "run_id": run.get("id"),
        "role": run.get("role_slug"),
        "task_id": run.get("task_id"),
        "used_tokens": used,
        "budget_tokens": budget,
        "warn_ratio": warn_ratio,
        "mode": mode,
        **context,
    }
    action = (warning_action if state == context_window_policy.RUN_BUDGET_WARNING
              else exceeded_action)
    if not _already_audited_key(conn, action, key):
        ledger.emit_audit(
            conn, role_slug=None, task_id=run.get("task_id"),
            action=action, payload=payload, now=now)
    if state == context_window_policy.RUN_BUDGET_WARNING:
        conn.commit()
        return result
    if mode != "enforce":
        # Shadow: observability only; the Run keeps running unchanged.
        conn.commit()
        return result

    failed = runs_service.set_status(
        conn, run["id"], "failed", ended_at=now,
        failure_class=failure_class,
        failure_message=(
            f"{label.lower()} token budget exceeded: {used}/{budget} tokens; "
            "waiting for a human to raise the budget or split the work"),
        from_statuses=("running",), commit=False,
        actor_type="system", actor="run_budget")
    if failed:
        _raise_aggregate_todo(
            conn, run, object_type=object_type, object_id=object_id,
            used=used, budget=budget, failure_class=failure_class,
            label=label, now=now)
        result["failed"] = True
    conn.commit()
    return result


def _step_coordinates(conn: sqlite3.Connection, run: dict) -> dict | None:
    """Resolve a Run's Slice row to its ``(loop_id, body_step_id)`` coordinates."""
    step_id = str(run.get("step_id") or "").strip()
    if not step_id:
        return None
    workflow_id = str(run.get("workflow_id") or "").strip()
    if workflow_id:
        row = conn.execute(
            "SELECT loop_id, body_step_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?", (workflow_id, step_id)
        ).fetchone()
        if row is not None:
            return dict(row)
    task_id = str(run.get("task_id") or "").strip()
    if not task_id:
        return None
    row = conn.execute(
        """SELECT ws.loop_id, ws.body_step_id
             FROM workflow_steps ws JOIN workflows w ON w.id = ws.workflow_id
            WHERE w.task_id=? AND ws.step_id=?
            ORDER BY w.execution_no DESC LIMIT 1""", (task_id, step_id)
    ).fetchone()
    return dict(row) if row is not None else None


def evaluate_aggregates(conn: sqlite3.Connection, run_id: str, *,
                        slice_budget: int | None = None,
                        logical_step_budget: int | None = None,
                        mode: str | None = None,
                        warn_ratio: float | None = None,
                        now: str | None = None) -> dict:
    """Apply the Slice and Logical Step budgets to the Run that just spent.

    The per-Run check stays in :func:`evaluate`; this function only adds the two
    aggregate levels, reusing the same threshold and escalation machinery. A
    non-positive budget disables that level. Runs without a Slice (or without a
    loop coordinate for the Logical Step level) are a no-op there.
    """
    slice_budget_tokens = int(
        config.STEP_TOKEN_BUDGET if slice_budget is None else slice_budget)
    logical_budget_tokens = int(
        config.LOGICAL_STEP_TOKEN_BUDGET if logical_step_budget is None
        else logical_step_budget)
    budget_mode = str(
        config.STEP_TOKEN_BUDGET_MODE if mode is None else mode).strip().lower()
    ratio = float(
        config.STEP_TOKEN_BUDGET_WARN_RATIO if warn_ratio is None
        else warn_ratio)
    stamp = now or now_iso()
    result = {"run_id": run_id, "slice": None, "logical_step": None}
    if not run_id or (slice_budget_tokens <= 0 and logical_budget_tokens <= 0):
        return result
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return result
    run = dict(row)
    task_id = str(run.get("task_id") or "").strip()
    step_id = str(run.get("step_id") or "").strip()
    if not task_id or not step_id:
        return result

    if slice_budget_tokens > 0:
        used = slice_total(conn, task_id, step_id)
        result["slice"] = _evaluate_aggregate(
            conn, run, object_type="slice",
            object_id=f"{task_id}:{step_id}", used=used,
            budget=slice_budget_tokens, mode=budget_mode, warn_ratio=ratio,
            warning_action=SLICE_WARNING_ACTION,
            exceeded_action=SLICE_EXCEEDED_ACTION,
            failure_class=SLICE_FAILURE_CLASS, label="Slice",
            context={"step_id": step_id}, now=stamp)

    if logical_budget_tokens > 0:
        coordinates = _step_coordinates(conn, run)
        loop_id = str((coordinates or {}).get("loop_id") or "").strip()
        body_step_id = str(
            (coordinates or {}).get("body_step_id") or "").strip()
        if loop_id and body_step_id:
            used = logical_step_total(
                conn, task_id, loop_id, body_step_id)
            result["logical_step"] = _evaluate_aggregate(
                conn, run, object_type="logical_step",
                object_id=f"{task_id}:{loop_id}:{body_step_id}", used=used,
                budget=logical_budget_tokens, mode=budget_mode,
                warn_ratio=ratio,
                warning_action=LOGICAL_STEP_WARNING_ACTION,
                exceeded_action=LOGICAL_STEP_EXCEEDED_ACTION,
                failure_class=LOGICAL_STEP_FAILURE_CLASS,
                label="Logical Step",
                context={"loop_id": loop_id, "body_step_id": body_step_id},
                now=stamp)
    return result


__all__ = [
    "EXCEEDED_ACTION",
    "FAILURE_CLASS",
    "LOGICAL_STEP_EXCEEDED_ACTION",
    "LOGICAL_STEP_FAILURE_CLASS",
    "LOGICAL_STEP_WARNING_ACTION",
    "SLICE_EXCEEDED_ACTION",
    "SLICE_FAILURE_CLASS",
    "SLICE_WARNING_ACTION",
    "TODO_ACTION",
    "TODO_SOURCE",
    "WARNING_ACTION",
    "evaluate",
    "evaluate_aggregates",
    "logical_step_total",
    "slice_total",
]
