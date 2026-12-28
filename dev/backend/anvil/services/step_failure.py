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
from . import attempt_cleanup, human_todos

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
    if resolved_class == attempt_cleanup.UNCONFIRMED:
        fields["expected_action"] = attempt_cleanup.REVIEW
    try:
        human_todos.upsert(conn, reopen=True, **fields)
    except ValueError:
        # expired/superseded rows are terminal; keep the refresh no-op form.
        human_todos.upsert(conn, reopen=False, **fields)


def escalate_group(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    object_id: str,
    task_id: str | None,
    step_id: str,
    role_slug: str | None,
    reason: str = "",
    failure_class: str | None = None,
    title: str | None = None,
    expected_action: str | None = None,
    context: dict | None = None,
    now: str | None = None,
) -> None:
    """Raise/refresh the single HumanTodo for a failed Slice or Cycle/Loop group.

    ``escalate`` is the flat-step entry point; durable recovery passes a
    Cycle/Loop aggregate ``object_id`` so multiple failed Slices in the same
    Cycle/Loop update one actionable card instead of multiplying notifications.
    Existing open-card context (e.g. ``runtime_id`` from the provider-limit
    card) is merged, never dropped.
    """
    stamp = now or now_iso()
    resolved_class = str(failure_class or FAILURE_CLASS)
    raw_reason = str(reason or "").strip()
    if raw_reason:
        reason_text = (raw_reason if resolved_class in raw_reason
                       else f"{resolved_class}: {raw_reason}")
    else:
        reason_text = resolved_class
    existing = human_todos.get(
        conn, ("workflow_step", str(object_id), TODO_ACTION))
    base_context = (
        dict(existing.context) if existing is not None
        and isinstance(existing.context, dict) else {})
    base_context.update({
        "object_id": object_id,
        "workflow_id": workflow_id,
        "step_id": step_id,
        "role_slug": role_slug,
        "task_id": task_id,
        "failure_class": resolved_class,
        "reason": reason_text,
        "detail": reason_text,
    })
    if context:
        base_context.update(context)
    fields = {
        "object_type": "workflow_step", "object_id": object_id,
        "action": TODO_ACTION, "kind": "l2_request", "source": TODO_SOURCE,
        "blocking": False,
        "title": title or f"步骤 {step_id} 失败：{reason_text[:180]}",
        "task_id": task_id,
        "context": base_context,
        "expected_action": expected_action or (
            "检查该步骤为何无法推进；修复后恢复运行时并重试该步骤，"
            "已批准的步骤不会重跑"),
        "provenance": TODO_SOURCE, "now": stamp,
    }
    try:
        human_todos.upsert(conn, reopen=True, **fields)
    except ValueError:
        # expired/superseded rows are terminal; keep the refresh no-op form.
        human_todos.upsert(conn, reopen=False, **fields)


def resolve_object(conn: sqlite3.Connection, *, object_id: str,
                   by: str = "human", note: str | None = None,
                   now: str | None = None) -> bool:
    """Close the failure card identified by its raw ``object_id``."""
    # Flat steps share their escalation key with other producers. Aggregate
    # cleanup and automatic dispatch only own step_failure cards.
    todo = human_todos.get(conn, ("workflow_step", str(object_id), TODO_ACTION))
    if todo is None or todo.source != TODO_SOURCE:
        return False
    return _close_escalation(conn, str(object_id), by, note, now)


def _close_escalation(conn: sqlite3.Connection, object_id: str, by: str,
                      note: str | None, now: str | None) -> bool:
    """Use the persisted source contract, leaving invalid legacy rows untouched."""
    from . import human_todo_sources

    return bool(human_todo_sources.close_open(
        conn, object_type="workflow_step", object_id=object_id,
        actions=(TODO_ACTION,), by=by, note=note or "step_retried", now=now))


def resolve(conn: sqlite3.Connection, *, workflow_id: str, step_id: str,
            by: str = "human", note: str | None = None,
            now: str | None = None) -> bool:
    """Close the step's failure card after a human retries the step.

    Idempotent: an absent/already-closed card is a no-op. The caller owns the
    transaction.
    """
    object_id = _object_id(workflow_id, step_id)
    if by == "human":
        # Manual retry also completes wake-budget and context-fit escalations.
        return _close_escalation(conn, object_id, by, note, now)
    return resolve_object(conn, object_id=object_id, by=by, note=note, now=now)


def resolve_context_missing_cards(
    conn: sqlite3.Connection, *, workflow_id: str,
    slice_id: str | None = None, by: str = "system",
    note: str = "auto_remediation_completed",
    now: str | None = None,
) -> list[str]:
    """Auto-close historical deterministic-missing cards (#509).

    Matches open ``step_failure`` cards whose persisted context carries
    ``failure_class == context_input_missing`` for the workflow (and optional
    consuming Slice / aggregate failed-Slice group). Idempotent; caller owns
    the transaction.
    """
    from ..util import jloads
    from . import failure_taxonomy, human_todo_sources

    rows = conn.execute(
        "SELECT id, object_id, action, context FROM human_todos "
        "WHERE state='open' AND source=?",
        (TODO_SOURCE,)).fetchall()
    closed: list[str] = []
    wanted_slice = str(slice_id or "")
    for row in rows:
        context = jloads(row["context"], {}) or {}
        if not isinstance(context, dict):
            continue
        if str(context.get("workflow_id") or "") != str(workflow_id):
            continue
        failure_class = str(context.get("failure_class") or "")
        if failure_class != failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING:
            continue
        if wanted_slice:
            ids = {str(context.get(key) or "")
                   for key in ("step_id", "slice_id", "object_id")}
            ids.update(str(item) for item in (
                context.get("failed_slice_ids") or []) if item)
            for item in context.get("failed_slices") or []:
                if isinstance(item, dict):
                    ids.add(str(item.get("step_id")
                               or item.get("slice_id") or ""))
            if wanted_slice not in ids:
                continue
        if human_todo_sources.close(
                conn, TODO_SOURCE, object_id=row["object_id"],
                action=row["action"], by=by, note=note, now=now):
            closed.append(str(row["id"]))
    return closed


__all__ = [
    "FAILURE_CLASS", "TODO_ACTION", "TODO_SOURCE", "escalate", "escalate_group",
    "resolve", "resolve_context_missing_cards", "resolve_object",
]
