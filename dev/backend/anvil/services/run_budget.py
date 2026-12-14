"""Per-Run token budget (#369): shadow observation, then enforcement.

The pure threshold decision lives in :mod:`context_policy`; this module applies
it to a Run's cumulative ``token_usage``. Shadow mode only records
``run.token_budget_warning``/``run.token_budget_exceeded`` audits. Enforce mode
marks the Run failed with :data:`context_policy.RUN_BUDGET_FAILURE_CLASS`, which
automatic recovery treats as non-retryable, and raises one ``l3_ops`` HumanTodo
so a human decides whether to raise the cap or split the Slice. It never fakes
progress for the Run.
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..util import now_iso
from . import context_policy, human_todos, ledger
from . import runs as runs_service
from . import tokens as tokens_service

WARNING_ACTION = "run.token_budget_warning"
EXCEEDED_ACTION = "run.token_budget_exceeded"
TODO_SOURCE = "run_budget"
TODO_ACTION = "raise_budget"
FAILURE_CLASS = context_policy.RUN_BUDGET_FAILURE_CLASS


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
        return {"run_id": run_id, "state": context_policy.RUN_BUDGET_DISABLED,
                "used_tokens": 0, "budget_tokens": budget_tokens,
                "mode": budget_mode}

    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return {"run_id": run_id, "state": context_policy.RUN_BUDGET_DISABLED,
                "used_tokens": 0, "budget_tokens": budget_tokens,
                "mode": budget_mode}
    run = dict(row)
    usage = tokens_service.run_total(conn, run_id) or {}
    used = max(0, int(usage.get("total_tokens") or 0))
    state = context_policy.run_budget_state(
        used, budget_tokens, warn_ratio=ratio)
    result = {
        "run_id": run_id, "state": state, "used_tokens": used,
        "budget_tokens": budget_tokens, "mode": budget_mode,
    }
    if state == context_policy.RUN_BUDGET_DISABLED or (
            state == context_policy.RUN_BUDGET_OK):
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
    if state == context_policy.RUN_BUDGET_WARNING:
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


__all__ = [
    "EXCEEDED_ACTION",
    "FAILURE_CLASS",
    "TODO_ACTION",
    "TODO_SOURCE",
    "WARNING_ACTION",
    "evaluate",
]
