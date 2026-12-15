"""Terminal step failure escalation (#P3).

A step that stalls past the watchdog's wake cap and is *not* a provider limit
(or an exhausted wake budget, which has its own :mod:`step_wake_budget` card)
would otherwise fail silently: the workflow stays ``running`` but nothing will
dispatch the failed step again. This module raises exactly one non-blocking
``l2_request`` / ``blocker`` HumanTodo so the failure is visible in the inbox
and the human can resume the runtime and retry the step.

Idempotent by ``(workflow_id, step_id)``: the ``HumanTodo`` key encodes both, so
a repeated failure path refreshes the same row instead of multiplying cards.
The caller owns the transaction.
"""
from __future__ import annotations

import sqlite3

from ..util import now_iso
from . import human_todos

TODO_SOURCE = "step_failure"
TODO_ACTION = "escalate"
FAILURE_CLASS = "step_stalled"


def _object_id(workflow_id: str, step_id: str) -> str:
    return f"{workflow_id}:{step_id}"


def escalate(conn: sqlite3.Connection, *, workflow_id: str, step_id: str,
             task_id: str | None, role_slug: str | None,
             reason: str = "", runtime_id: str | None = None,
             failure_class: str | None = None,
             now: str | None = None) -> None:
    """Raise/refresh the single HumanTodo for a terminal failed step."""
    stamp = now or now_iso()
    object_id = _object_id(workflow_id, step_id)
    resolved_class = str(failure_class or FAILURE_CLASS)
    raw_reason = str(reason or "").strip()
    if raw_reason:
        reason_text = (raw_reason if resolved_class in raw_reason
                       else f"{resolved_class}: {raw_reason}")
    else:
        reason_text = resolved_class
    fields = {
        "object_type": "workflow_step", "object_id": object_id,
        "action": TODO_ACTION, "kind": "l2_request", "source": TODO_SOURCE,
        "blocking": False,
        "title": f"步骤 {step_id} 失败：{reason_text[:180]}",
        "task_id": task_id,
        "context": {
            "object_id": object_id,
            "workflow_id": workflow_id,
            "step_id": step_id,
            "role_slug": role_slug,
            "task_id": task_id,
            "runtime_id": runtime_id,
            "failure_class": resolved_class,
            "reason": reason_text,
            "detail": reason_text,
        },
        "expected_action": (
            "检查该步骤为何无法推进；修复后恢复运行时并重试该步骤，"
            "已批准的步骤不会重跑"),
        "provenance": TODO_SOURCE, "now": stamp,
    }
    try:
        human_todos.upsert(conn, reopen=True, **fields)
    except ValueError:
        # expired/superseded rows are terminal; keep the refresh no-op form.
        human_todos.upsert(conn, reopen=False, **fields)


def resolve(conn: sqlite3.Connection, *, workflow_id: str, step_id: str,
            by: str = "human", note: str | None = None,
            now: str | None = None) -> bool:
    """Close the step's failure card after a human retries the step.

    Idempotent: an absent/already-closed card is a no-op. The caller owns the
    transaction.
    """
    from . import human_todo_sources

    return human_todo_sources.close(
        conn, TODO_SOURCE, object_id=_object_id(workflow_id, step_id),
        action=TODO_ACTION, by=by, note=note or "step_retried", now=now)


__all__ = [
    "FAILURE_CLASS", "TODO_ACTION", "TODO_SOURCE", "escalate", "resolve",
]
