"""Delegation accept/reject handling and review rework notifications (#449).

``transition.py`` re-exports these public entry points so the task service
surface and the single-writer rule for ``tasks.status`` stay unchanged.  The
delegation review body lives here to keep the transition module below the
split-size budget; status changes still flow through ``transition.review`` and
``transition.transition_task``.
"""
from __future__ import annotations

import sqlite3

from ...util import ConflictError
from .. import wake as wake_service
from ..mention_intent import MentionContext
from ._common import _audit
from .query import get
from .timeline import mention


def _notify_task_rework(conn: sqlite3.Connection, task: dict, reviewer: str | None,
                        feedback: str | None) -> None:
    """最终评审驳回：唤醒 assignees/负责人返工；review_rejected_at 阻止调度器回弹。"""
    message = (feedback or "").strip() or "人工最终评审驳回，请按评审意见返工后重新提交。"
    targets = list(dict.fromkeys(
        [r for r in (task.get("assignees") or []) if r]
        + ([task["assignee"]] if task.get("assignee") else [])))
    for target in targets:
        mention(conn, task["id"], reviewer or "human", target,
                f"最终评审驳回：{message[:1000]}")
        wake_service.enqueue(
            conn, task_id=task["id"], role_slug=target,
            reason="task.review_rejected",
            note=(f"[最终评审驳回] 任务 {task['id']} 已回到 in_progress。"
                  f"评审意见：{message[:1000]}。请按意见返工后重新 "
                  "`anvil task submit`；不要重复 claim。"))
    if not targets:
        mention(conn, task["id"], reviewer or "human", "human",
                f"最终评审驳回，但任务没有 assignee；请指定返工角色。{message[:800]}",
                context=MentionContext.REWORK_UNASSIGNED)
    conn.commit()


def _wake_parent_after_delegation(conn: sqlite3.Connection, task: dict,
                                  actor: str | None) -> None:
    if not task.get("parent_step_id"):
        return
    from .. import child_handoff
    child_handoff.notify(conn, task, "accepted", actor=actor)
    conn.commit()


def _require_delegation(t: dict) -> None:
    if not t.get("parent_step_id"):
        raise ConflictError(f"task {t['id']} is not a delegation task")
    if t["status"] != "in_review":
        raise ConflictError(f"task {t['id']} is {t['status']}, expected in_review")


def accept_delegation(conn: sqlite3.Connection, tid: str, actor: str | None) -> dict:
    """派发者验收委派工单：子任务 done，父 step 的委派门释放。"""
    from .transition import review

    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _require_delegation(t)
    review(conn, tid, True, actor, notify_parent=False)
    from .. import child_handoff
    child_handoff.notify(conn, t, "accepted", actor=actor)
    _audit(conn, actor, tid, "delegation.accept", {
        "delegator": t.get("created_by"), "owner": t.get("assignee"),
    })
    conn.commit()
    return get(conn, tid)


def reject_delegation(conn: sqlite3.Connection, tid: str, actor: str | None,
                      feedback: str) -> dict:
    """派发者打回委派工单：子任务回到 in_progress，并 @ 负责人返工。"""
    from .transition import review

    feedback = (feedback or "").strip()
    if not feedback:
        raise ConflictError("feedback is required when rejecting a delegation")
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _require_delegation(t)
    review(conn, tid, False, actor, feedback=feedback, notify_rework=False)
    if t.get("assignee"):
        mention(conn, tid, actor or "system", t["assignee"],
                f"委派打回：{feedback}")
        wake_service.enqueue(
            conn, task_id=tid, role_slug=t["assignee"],
            reason="delegation.rejected",
            note=(f"[委派打回] 子任务 {tid} 被派发者打回：{feedback[:500]}。"
                  "该任务仍由你认领（不要重复 claim）：按反馈返工后重新 "
                  "`anvil task submit`；父步骤会继续等待。"))
    _audit(conn, actor, tid, "delegation.reject", {
        "delegator": t.get("created_by"), "owner": t.get("assignee"),
        "feedback": feedback,
    })
    conn.commit()
    return get(conn, tid)


def withdraw_delegation(conn: sqlite3.Connection, tid: str, actor: str | None,
                        *, reason: str | None = None) -> dict:
    """发布者在负责人提交前撤回委派：子任务 closed，父步骤委派门释放。"""
    from .delegation_lifecycle import closeout
    return closeout(conn, tid, actor, action="withdraw", reason=reason)


def accept_covered_delegation(conn: sqlite3.Connection, tid: str,
                              actor: str | None, *,
                              reason: str | None = None) -> dict:
    """发布者将尚未提交的委派按「已被覆盖」验收：子任务 done，父步骤继续。"""
    from .delegation_lifecycle import closeout
    return closeout(conn, tid, actor, action="accept_covered", reason=reason)
