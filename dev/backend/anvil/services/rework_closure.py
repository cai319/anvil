"""H9: rework closure.

One place owns the structured side of a reject:

* normalize the explicit rework targets and acceptance criteria recorded on the
  decision (instead of leaving only free-text feedback);
* count consecutive rejects per decision point and, once
  ``HITL_REWORK_ESCALATE_AFTER`` is reached, materialise exactly one
  ``l1_gate`` HumanTodo with the recent rejections, the current state and one
  recommended next action (continue rework / adjust scope / terminate);
* resolve or expire that todo through the existing business actions (retry,
  approve, replan, terminate).

The module never commits: callers own the transaction.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Iterable

from .. import config
from ..util import ConflictError, jloads
from . import human_todos

ESCALATION_ACTION = "rework_escalation"
MAX_RECENT_REJECTIONS = 5
MAX_CRITERION_LENGTH = 500
RECOMMENDED_ACTIONS = ("continue_rework", "adjust_scope", "terminate")


# --- config / threshold -----------------------------------------------------


def escalate_after() -> int:
    """Configured consecutive-reject threshold (0 disables)."""
    try:
        value = int(getattr(config, "HITL_REWORK_ESCALATE_AFTER", 3))
    except (TypeError, ValueError):
        value = 3
    return max(0, value)


def should_escalate(next_count: int) -> bool:
    threshold = escalate_after()
    return threshold > 0 and int(next_count) >= threshold


# --- structured reject payload ---------------------------------------------


def normalize_criteria(criteria: Any) -> list[str]:
    """Coerce caller/step acceptance criteria into a clean string list."""
    if criteria is None:
        return []
    if isinstance(criteria, str):
        items: Iterable[Any] = [criteria]
    elif isinstance(criteria, dict):
        items = [criteria]
    elif isinstance(criteria, (list, tuple, set)):
        items = list(criteria)
    else:
        raise ConflictError(
            "acceptance_criteria must be a string or a list of strings")
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            text = (item.get("criterion") or item.get("text")
                    or item.get("label") or "")
        else:
            text = item
        text = str(text or "").strip()
        if not text:
            continue
        text = text[:MAX_CRITERION_LENGTH]
        if text not in out:
            out.append(text)
    return out


def normalize_targets(targets: Any) -> list[str]:
    """Coerce explicit rework targets into a deduplicated id list."""
    if targets is None:
        return []
    if isinstance(targets, str):
        items: Iterable[Any] = [targets]
    elif isinstance(targets, (list, tuple, set)):
        items = list(targets)
    else:
        raise ConflictError("rework_targets must be a string or a list of strings")
    out: list[str] = []
    for item in items:
        value = str(item or "").strip()
        if value and value not in out:
            out.append(value)
    return out


def default_acceptance(step_or_task: dict) -> list[str]:
    return normalize_criteria(step_or_task.get("acceptance") or [])


def step_object_id(workflow_id: str, step_id: str) -> str:
    return f"{workflow_id}:{step_id}"


# --- recent rejections / recommendation ------------------------------------


def recent_step_rejections(conn: sqlite3.Connection, workflow_id: str,
                           step_id: str,
                           limit: int = MAX_RECENT_REJECTIONS) -> list[dict]:
    rows = conn.execute(
        "SELECT decider_type, decider, feedback, reasons_json, "
        "rework_targets_json, acceptance_criteria_json, created_at "
        "FROM decisions WHERE workflow_id=? AND step_id=? AND decision='reject' "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (str(workflow_id), str(step_id), int(limit))).fetchall()
    items = [{
        "at": row["created_at"],
        "actor_type": row["decider_type"],
        "actor": row["decider"],
        "feedback": row["feedback"] or "",
        "reasons": jloads(row["reasons_json"] or "[]", []),
        "rework_targets": jloads(row["rework_targets_json"] or "[]", []),
        "acceptance_criteria": jloads(
            row["acceptance_criteria_json"] or "[]", []),
    } for row in rows]
    items.reverse()  # oldest -> newest, easier to read in the todo
    return items


def recent_task_rejections(conn: sqlite3.Connection, task_id: str,
                           limit: int = MAX_RECENT_REJECTIONS) -> list[dict]:
    rows = conn.execute(
        "SELECT role_slug, payload_json, created_at FROM audit "
        "WHERE task_id=? AND action='review' ORDER BY id DESC LIMIT ?",
        (str(task_id), int(limit) * 3)).fetchall()
    items: list[dict] = []
    for row in rows:
        payload = jloads(row["payload_json"] or "{}", {})
        if payload.get("approve") is not False:
            continue
        items.append({
            "at": row["created_at"],
            "actor_type": "human",
            "actor": row["role_slug"] or "human",
            "feedback": str(payload.get("feedback") or ""),
            "reasons": [],
            "rework_targets": list(payload.get("rework_targets") or []),
            "acceptance_criteria": list(
                payload.get("acceptance_criteria") or []),
        })
        if len(items) >= limit:
            break
    items.reverse()
    return items


def recommend(rejections: list[dict], *, replanned: bool = False) -> dict:
    """One recommended next action, with a short justification."""
    feedbacks = [str(item.get("feedback") or "").strip().lower()
                 for item in rejections if item.get("feedback")]
    unique = {text for text in feedbacks if text}
    if replanned:
        return {
            "action": "adjust_scope",
            "reason": "该范围已经调整过，建议先重新界定范围/验收口径再返工",
        }
    if len(unique) == 1 and len(feedbacks) >= 2:
        return {
            "action": "adjust_scope",
            "reason": "连续多次评审给出相同意见，继续原样返工难以收敛，建议调整范围",
        }
    return {
        "action": "continue_rework",
        "reason": "评审意见在变化，建议按最新验收口径继续返工",
    }


def _recommendation_payload(rejections: list[dict], *,
                            replanned: bool = False) -> dict:
    choice = recommend(rejections, replanned=replanned)
    return {
        **choice,
        "options": list(RECOMMENDED_ACTIONS),
    }


def _recent_reasons(rejections: list[dict]) -> list[str]:
    out: list[str] = []
    for item in rejections:
        for text in ([item.get("feedback")] + list(item.get("reasons") or [])):
            value = str(text or "").strip()
            if value and value not in out:
                out.append(value)
    return out


# --- step escalation --------------------------------------------------------


def _step_state(step: dict) -> dict:
    return {
        "status": step.get("status"),
        "summary": step.get("summary"),
        "failure_reason": step.get("failure_reason"),
        "rework_count": int(step.get("rework_count") or 0),
        "diff_stats": step.get("diff_stats") or {},
        "acceptance": step.get("acceptance") or [],
        "packet_id": step.get("packet_id"),
    }


def _escalation_enabled() -> bool:
    """Escalation todos exist only when the HumanTodo store is writable.

    With ``HUMAN_TODO_WRITE`` off the decision point stays failed/blocked and
    the escalation is recorded as a shadow audit row, never as a todo.
    """
    return bool(getattr(config, "HUMAN_TODO_WRITE", False))


def _shadow_escalation(conn: sqlite3.Connection, *, object_type: str,
                       object_id: str, task_id: str | None, count: int,
                       now: str | None) -> None:
    from . import ledger

    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id,
        action="hitl.rework_escalation_shadow",
        payload={"object_type": object_type, "object_id": object_id,
                 "rework_count": int(count)},
        now=now)


def record_step_escalation(conn: sqlite3.Connection, wf: dict, step: dict, *,
                           count: int, actor: str | None = None,
                           now: str | None = None) -> human_todos.HumanTodo | None:
    """Create/refresh the single escalation todo for a stopped step loop."""
    wid = str(wf["id"])
    sid = str(step["step_id"])
    if not _escalation_enabled():
        _shadow_escalation(conn, object_type="workflow_step",
                           object_id=step_object_id(wid, sid),
                           task_id=wf.get("task_id"), count=count, now=now)
        return None
    rejections = recent_step_rejections(conn, wid, sid)
    replan = step.get("slice_replan") or {}
    recommendation = _recommendation_payload(
        rejections, replanned=bool(replan.get("count")))
    context = {
        "source": "rework_escalation",
        "workflow_id": wid,
        "step_id": sid,
        "task_id": wf.get("task_id"),
        "role_slug": step.get("role_slug"),
        "rework_count": int(count),
        "recent_rejections": rejections,
        "recent_reject_reasons": _recent_reasons(rejections),
        "current_state": _step_state(step),
        "current_diff": step.get("diff_stats") or {},
        "recommended_action": recommendation["action"],
        "recommendation": recommendation,
        "options": list(RECOMMENDED_ACTIONS),
    }
    key = ("workflow_step", step_object_id(wid, sid), ESCALATION_ACTION)
    existing = human_todos.get(conn, key)
    reopen = (existing is not None
              and existing.state is human_todos.HumanTodoState.RESOLVED)
    return human_todos.upsert(
        conn, key[0], key[1], key[2], "l1_gate", blocking=True,
        title=f"返工升级：{step.get('title') or sid}",
        context=context,
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:step", task_id=wf.get("task_id"),
        reopen=reopen, now=now)


def resolve_step_escalation(conn: sqlite3.Connection, workflow_id: str,
                            step_id: str, *, by: str,
                            note: str | None = None,
                            now: str | None = None):
    return _resolve(conn, "workflow_step", step_object_id(workflow_id, step_id),
                    by=by, note=note, now=now)


def resolve_step_escalations(conn: sqlite3.Connection, workflow_id: str,
                             step_ids: Iterable[str], *, by: str,
                             note: str | None = None,
                             now: str | None = None) -> int:
    changed = 0
    for sid in step_ids:
        if resolve_step_escalation(
                conn, workflow_id, sid, by=by, note=note, now=now) is not None:
            changed += 1
    return changed


def expire_step_escalation(conn: sqlite3.Connection, workflow_id: str,
                           step_id: str, *, by: str | None = None,
                           note: str | None = None,
                           now: str | None = None) -> int:
    return _expire(conn, "workflow_step", step_object_id(workflow_id, step_id),
                   by=by, note=note, now=now)


# --- task final-review escalation ------------------------------------------


def _task_state(conn: sqlite3.Connection, task: dict) -> dict:
    workflow = conn.execute(
        "SELECT id, status, finished_at FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (str(task["id"]),)).fetchone()
    return {
        "status": task.get("status"),
        "review_rejected_at": task.get("review_rejected_at"),
        "review_rework_count": int(task.get("review_rework_count") or 0),
        "acceptance": jloads(task.get("acceptance_json") or "[]", []),
        "latest_workflow": (dict(workflow) if workflow is not None else None),
    }


def record_task_escalation(conn: sqlite3.Connection, task: dict, *,
                           count: int, actor: str | None = None,
                           now: str | None = None) -> human_todos.HumanTodo | None:
    """Create/refresh the single escalation todo for final-review rejections."""
    tid = str(task["id"])
    if not _escalation_enabled():
        _shadow_escalation(conn, object_type="task", object_id=tid,
                           task_id=tid, count=count, now=now)
        return None
    rejections = recent_task_rejections(conn, tid)
    recommendation = _recommendation_payload(rejections)
    context = {
        "source": "rework_escalation",
        "object": "task",
        "task_id": tid,
        "rework_count": int(count),
        "recent_rejections": rejections,
        "recent_reject_reasons": _recent_reasons(rejections),
        "current_state": _task_state(conn, task),
        # Tasks have no single step diff; expose the rejection reference
        # instead of inventing a diff.
        "current_diff": {},
        "recommended_action": recommendation["action"],
        "recommendation": recommendation,
        "options": list(RECOMMENDED_ACTIONS),
    }
    key = ("task", tid, ESCALATION_ACTION)
    existing = human_todos.get(conn, key)
    reopen = (existing is not None
              and existing.state is human_todos.HumanTodoState.RESOLVED)
    return human_todos.upsert(
        conn, key[0], key[1], key[2], "l1_gate", blocking=True,
        title=f"返工升级：{task.get('title') or tid}",
        context=context,
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:task", task_id=tid,
        reopen=reopen, now=now)


def resolve_task_escalation(conn: sqlite3.Connection, task_id: str, *,
                            by: str, note: str | None = None,
                            now: str | None = None):
    return _resolve(conn, "task", str(task_id), by=by, note=note, now=now)


def expire_task_escalation(conn: sqlite3.Connection, task_id: str, *,
                           by: str | None = None, note: str | None = None,
                           now: str | None = None) -> int:
    return _expire(conn, "task", str(task_id), by=by, note=note, now=now)


# --- lifecycle plumbing -----------------------------------------------------


def _resolve(conn: sqlite3.Connection, object_type: str, object_id: str, *,
             by: str, note: str | None = None, now: str | None = None):
    todo = human_todos.get(conn, (object_type, object_id, ESCALATION_ACTION))
    if todo is None:
        return None
    if todo.state is not human_todos.HumanTodoState.OPEN:
        return todo
    return human_todos.resolve(conn, todo.id, by=by, note=note, now=now)


def _expire(conn: sqlite3.Connection, object_type: str, object_id: str, *,
            by: str | None = None, note: str | None = None,
            now: str | None = None) -> int:
    todo = human_todos.get(conn, (object_type, object_id, ESCALATION_ACTION))
    if todo is None or todo.state is not human_todos.HumanTodoState.OPEN:
        return 0
    return human_todos.expire(conn, todo.id, by=by, note=note, now=now)
