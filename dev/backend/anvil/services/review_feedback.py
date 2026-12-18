"""Final-review rejection feedback routing into workflow physical slice sessions.

v1.87.7: a final review rejection on a workflow task must not reset workflow
steps or bounce the task back through ``task submit``. The human feedback is
routed to the workflow's last physical analysis slice/step (or an explicitly
selected physical slice/step), whose role session interprets the feedback and
picks the shortest suitable path (supplement by @mention, targeted physical
slice rework, or dispatch/delegation). Workflow definition and steps are never
mutated here.

The routing uses the canonical reply-run seam (:mod:`anvil.services.replies`)
so the target role run inherits the physical slice session when one exists, and
records a task-timeline mention addressed to the physical slice coordinates.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Any

from .. import run_status
from ..util import ConflictError, jloads, parse_utc
from . import mentions, replies

logger = logging.getLogger("anvil.services.review_feedback")

MODE_SLICE = "slice_session"
MODE_FALLBACK = "assignee_fallback"


def latest_workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, status, definition_json, execution_no, created_at, "
        "finished_at, updated_at FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def _physical_rows(conn: sqlite3.Connection, wid: str) -> list[dict]:
    """All physical slice rows of one workflow, in definition order.

    DB column names are normalized to the canonical coordinates
    (``cycle_id``/``loop_item_id``/``logical_step_id``) at this read
    boundary; callers never see the legacy column aliases. Falls back to the
    canonical ``workflow_slices`` projection when a workflow has not been
    mirrored into ``workflow_steps``.
    """
    rows = [dict(r) for r in conn.execute(
        "SELECT step_id, title, role_slug, kind, slice_kind, cycle_key, "
        "loop_id, body_step_id, slice_index, depends_on_json "
        "FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
        (wid,)).fetchall()]
    if rows:
        for row in rows:
            row["cycle_id"] = row.get("cycle_key")
            row["loop_item_id"] = row.get("loop_id")
            row["logical_step_id"] = row.get("body_step_id")
        return rows
    rows = [dict(r) for r in conn.execute(
        "SELECT slice_id AS step_id, title, role_slug, slice_kind, "
        "cycle_key, cycle_id, loop_item_id, logical_step_id, "
        "slice_index, depends_on_json FROM workflow_slices "
        "WHERE workflow_id=? ORDER BY rowid", (wid,)).fetchall()]
    for row in rows:
        row.setdefault("kind", None)
        row["cycle_id"] = row.get("cycle_id") or row.get("cycle_key")
    return rows


def _row_coords(row: dict) -> dict:
    sid = str(row.get("step_id") or "")
    cycle = str(row.get("cycle_id") or row.get("cycle_key") or sid)
    loop_item = str(row.get("loop_item_id") or "") or None
    return {
        "target_slice_id": sid,
        "target_step_id": sid,
        "target_cycle_id": cycle,
        "target_loop_item_id": loop_item,
        "target_role": str(row.get("role_slug") or "").strip() or None,
        "target_title": str(row.get("title") or sid),
        "target_kind": str(row.get("kind") or "").strip() or None,
    }


def _is_executable(row: dict) -> bool:
    """A physical work/Analysis slice; terminal gates/slices are excluded."""
    if str(row.get("slice_kind") or "") == "loop_header":
        return False
    kind = str(row.get("kind") or "").strip()
    if kind in ("decision", "plan_slices"):
        return False
    return bool(str(row.get("role_slug") or "").strip())


def _fallback(wid: str | None, reason: str, **fields: Any) -> dict:
    return {
        "mode": MODE_FALLBACK,
        "selection": "fallback",
        "fallback": True,
        "reason": reason,
        "workflow_id": wid,
        "target_slice_id": None,
        "target_step_id": None,
        "target_cycle_id": None,
        "target_loop_item_id": None,
        "target_role": None,
        "target_title": None,
        **fields,
    }


def _explicit_target(target_slice_id: str | None,
                     target_step_id: str | None) -> str | None:
    a = str(target_slice_id or "").strip() or None
    b = str(target_step_id or "").strip() or None
    if a and b and a != b:
        raise ConflictError(
            f"conflicting feedback targets: target_slice_id={a} and "
            f"target_step_id={b}")
    return a or b


def plan_feedback_route(
    conn: sqlite3.Connection,
    task: dict,
    *,
    target_slice_id: str | None = None,
    target_step_id: str | None = None,
    rework_targets: list[str] | None = None,
) -> dict:
    """Resolve where a workflow rejection's feedback should be routed.

    Read-only. Explicit physical targets must belong to the task's latest
    workflow; without one, the workflow's last executable physical slice is
    used. Tasks without a workflow (or a workflow with no physical slice) fall
    back to the assignee rework notification.
    """
    tid = str(task.get("id") or "")
    explicit = _explicit_target(target_slice_id, target_step_id)
    wf = latest_workflow(conn, tid)
    if wf is None:
        if explicit:
            raise ConflictError(
                f"feedback target {explicit} is invalid: task {tid} has no workflow")
        return _fallback(None, "no_workflow")

    rows = _physical_rows(conn, wf["id"])
    by_step = {str(r.get("step_id") or ""): r for r in rows}
    if explicit is None and rework_targets:
        # Existing ``rework_targets`` remains role-oriented for direct tasks;
        # when a value names an actual physical workflow step/slice it is
        # accepted as an explicit target for workflow feedback routing.
        for raw in rework_targets:
            candidate = str(raw or "").strip()
            if candidate and candidate in by_step:
                explicit = candidate
                break
    if explicit is not None:
        row = by_step.get(explicit)
        if row is None:
            # A logical loop body step id is accepted only when it maps to a
            # single physical slice; multi-cycle loops stay ambiguous and must
            # name a concrete cycle slice.
            matches = [
                r for r in rows
                if _is_executable(r)
                and str(r.get("logical_step_id") or "") == explicit
            ]
            if len(matches) == 1:
                row = matches[0]
            elif len(matches) > 1:
                raise ConflictError(
                    f"feedback target {explicit} is ambiguous in workflow "
                    f"{wf['id']}; specify a physical cycle slice (one of: "
                    + ", ".join(str(r.get('step_id')) for r in matches) + ")")
        if row is None:
            raise ConflictError(
                f"feedback target {explicit} does not belong to latest "
                f"workflow {wf['id']}")
        if not _is_executable(row):
            raise ConflictError(
                f"feedback target {explicit} is not an executable physical "
                f"slice of workflow {wf['id']}; specify a loop cycle slice "
                "(for example <loop>.<cycle>.<step>)")
        return {
            "mode": MODE_SLICE,
            "selection": "explicit",
            "fallback": False,
            "reason": None,
            "workflow_id": wf["id"],
            **_row_coords(row),
        }

    executable = [row for row in rows if _is_executable(row)]
    if not executable:
        return _fallback(wf["id"], "workflow_has_no_physical_slice")
    return {
        "mode": MODE_SLICE,
        "selection": "last_analysis",
        "fallback": False,
        "reason": None,
        "workflow_id": wf["id"],
        **_row_coords(executable[-1]),
    }


def build_feedback_message(task: dict, plan: dict, feedback: str | None,
                           reviewer: str | None) -> str:
    title = str(task.get("title") or task.get("id") or "当前任务")
    tid = str(task.get("id") or "")
    text = (feedback or "").strip() or "人工最终评审驳回，未提供文字反馈。"
    reviewer_text = reviewer or "human"
    target_title = plan.get("target_title") or plan.get("target_slice_id")
    target_slice = plan.get("target_slice_id")
    if plan.get("selection") == "explicit":
        target_line = (
            f"你被路由到指定物理切片「{target_title}」（{target_slice}）的会话。")
    else:
        target_line = (
            f"你被路由到工作流最后一个可执行物理切片"
            f"「{target_title}」（{target_slice}）的会话。")
    return (
        f"[最终评审驳回] 任务「{title}」({tid}) 的最终评审被 {reviewer_text} 驳回，"
        f"反馈如下：\n{text[:2000]}\n\n"
        f"{target_line}请在不修改 workflow 定义/结构、不重新澄清、"
        "不新建主任务、也不绕过步骤状态机改用任务级重交的前提下，"
        "阅读反馈并选择最短可行路径：\n"
        "1) 补充：若只需补充信息/说明，@ 对应可映射物理 step/slice 的角色会话"
        "（携带上下文），完成后 @human 汇总；\n"
        "2) 返工：若需重做，从最终交付件定位覆盖它的最短必要物理 workflow "
        "step/slice 路径（loop 需定位到具体 cycle 的物理 slice），只让必要"
        "执行单元重做，完成后 @human 汇总；\n"
        "3) 无法映射到现有 step：触发 `anvil task dispatch` 或委派子任务携带"
        "上下文执行，结果回流后 @human 汇总。\n"
        "处理完成后请重新汇总交付件/问题并 @human 返回最终评审。"
    )


def deliver_slice_feedback(
    conn: sqlite3.Connection,
    task: dict,
    plan: dict,
    *,
    reviewer: str | None,
    feedback: str | None,
) -> dict:
    """Send the feedback to the target physical slice session.

    Records a mention addressed to the physical slice coordinates and creates a
    slice-scoped reply run (resuming the target role's physical slice session
    when available). On failure returns a fallback plan result so the caller can
    still notify assignees and keep the feedback actionable.
    """
    tid = str(task.get("id") or "")
    role = plan.get("target_role")
    sid = plan.get("target_slice_id")
    wid = plan.get("workflow_id")
    cycle = plan.get("target_cycle_id")
    if not role or not sid or not wid:
        return {**plan, "mode": MODE_FALLBACK, "fallback": True,
                "reason": "incomplete_route_plan"}
    message = build_feedback_message(task, plan, feedback, reviewer)
    sender = reviewer or "human"
    activity_id: int | None = None
    try:
        sent = mentions.send(
            conn, task_id=tid, sender=sender, body=message,
            mentions=[role],
            intent_flags={
                "cycle_id": cycle,
                "step_id": sid,
            },
        )
        activity_id = int(sent["activity_id"])
        target_address = {
            "task_id": tid,
            "workflow_id": wid,
            "slice_id": sid,
            "stage": "work",
        }
        if cycle:
            target_address["cycle_id"] = cycle
        if plan.get("target_loop_item_id"):
            target_address["loop_item_id"] = plan["target_loop_item_id"]
        route = replies.create_reply_run(
            conn, task_id=tid, target_role=role, reply_scope="slice",
            source_address={"task_id": tid},
            target_address=target_address,
            message=message,
            reply_to=str(activity_id),
            sender=sender,
            allow_temporary=True,
            completion_policy="turn",
            reuse_existing=False,
        )
        mentions.mark_activity(conn, activity_id, "woken", by="review_feedback")
        conn.commit()
        run = route.get("run") or {}
        return {
            **plan,
            "fallback": False,
            "reply_run_id": run.get("id"),
            "reply_run_status": run.get("status"),
            "reply_run_kind": run.get("run_kind"),
            "queued": bool(route.get("queued")),
            "temporary": bool(route.get("temporary")),
            "reply_scope": "slice",
            "mention_activity_id": activity_id,
            "target_context_address": route.get("target_context_address"),
        }
    except Exception as exc:  # noqa: BLE001 —— 路由失败回退到负责人通知，不吞掉驳回反馈
        logger.warning(
            "review feedback slice routing failed task=%s workflow=%s slice=%s: %s",
            tid, wid, sid, exc)
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        if activity_id is not None:
            try:
                mentions.mark_activity(
                    conn, activity_id, "suppressed", by="review_feedback")
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
        return {
            **plan,
            "mode": MODE_FALLBACK,
            "selection": "fallback",
            "fallback": True,
            "reason": f"slice_reply_failed: {exc}",
            "reply_run_id": None,
            "reply_run_status": None,
            "queued": False,
            "temporary": False,
            "mention_activity_id": activity_id,
            "error": str(exc),
        }


def audit_payload(plan: dict, result: dict | None = None,
                  *, rejected_at: str | None = None,
                  feedback: str | None = None) -> dict:
    """Stable audit metadata for a rejected workflow review's feedback route."""
    data = dict(plan)
    if result:
        for key in (
            "reply_run_id", "reply_run_status", "reply_run_kind", "queued",
            "temporary", "reply_scope", "mention_activity_id", "error",
            "target_context_address",
        ):
            if key in result:
                data[key] = result[key]
        data["mode"] = result.get("mode", data.get("mode"))
        data["fallback"] = bool(result.get("fallback", data.get("fallback")))
        if result.get("reason"):
            data["reason"] = result.get("reason")
    if rejected_at:
        data["rejected_at"] = rejected_at
    if feedback is not None:
        data["feedback"] = str(feedback)[:2000]
    return data


def _routed_payload(
    conn: sqlite3.Connection,
    task_id: str,
    rejected_at: str | None,
) -> dict | None:
    """Latest slice-routed feedback audit payload matching this rejection."""
    if not rejected_at:
        return None
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id=? "
        "AND action='review.feedback_routed' ORDER BY id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if row is None:
        return None
    payload = jloads(row["payload_json"] or "{}", {})
    if not isinstance(payload, dict):
        return None
    if str(payload.get("mode") or "") != MODE_SLICE:
        return None
    routed_rejected_at = str(payload.get("rejected_at") or "")
    if routed_rejected_at and parse_utc(routed_rejected_at) != parse_utc(rejected_at):
        return None
    return payload


@dataclass(frozen=True)
class FeedbackRouteState:
    """Unified state of a rejection's feedback routing (single source).

    ``routed``: the latest rejection audit routed feedback to a slice run.
    ``active``: that routed run or another rework-window run is still active.
    ``completed``: the routed run completed after the rejection and no other
    rework-window run is active.
    """

    routed: bool = False
    active: bool = False
    completed: bool = False


def _completed_after(value, rejected_at) -> bool:
    completed = parse_utc(value)
    rejected = parse_utc(rejected_at)
    return (completed is not None and rejected is not None
            and completed >= rejected)


def feedback_route_state(
    conn: sqlite3.Connection,
    task_id: str,
    rejected_at: str | None,
) -> FeedbackRouteState:
    """Derive whether routed feedback is active or has converged."""
    # #481: workflow rework creates a fresh work Attempt on the affected Slice
    # instead of a reply run; it is active until targets + new Acceptance
    # Evidence are verified.
    try:
        from . import rework
        packet = rework.latest_packet(
            conn, task_id=task_id, ignore_superseded=True)
    except Exception:  # noqa: BLE001 —— legacy fixtures without rework tables
        packet = None
    if packet is not None and packet.get("target_slices"):
        if packet.get("status") == "resolved":
            return FeedbackRouteState(routed=True, completed=True)
        verified = bool(rework.verification_state(conn, packet)["verified"])
        return FeedbackRouteState(
            routed=True, active=not verified, completed=verified)
    payload = _routed_payload(conn, task_id, rejected_at)
    if payload is None:
        return FeedbackRouteState()
    run_id = str(payload.get("reply_run_id") or "")
    if not run_id:
        return FeedbackRouteState(routed=True)
    run = conn.execute(
        "SELECT status, ended_at FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        return FeedbackRouteState(routed=True)
    status = str(run["status"])
    placeholders = ",".join("?" for _ in run_status.TERMINAL_RUN_STATUSES)
    other_active = conn.execute(
        f"SELECT 1 FROM runs WHERE task_id=? AND id<>? "
        f"AND status NOT IN ({placeholders}) "
        "AND COALESCE(started_at, '') >= ? LIMIT 1",
        (task_id, run_id, *run_status.TERMINAL_RUN_STATUSES, rejected_at),
    ).fetchone()
    if status not in run_status.TERMINAL_RUN_STATUSES:
        return FeedbackRouteState(routed=True, active=True)
    if other_active is not None:
        return FeedbackRouteState(routed=True, active=True)
    completed = status == "completed" and _completed_after(
        run["ended_at"], rejected_at)
    return FeedbackRouteState(routed=True, completed=completed)


def feedback_route_active(
    conn: sqlite3.Connection,
    task_id: str,
    rejected_at: str | None,
) -> bool:
    """True only while the routed feedback run/processing is still active."""
    return feedback_route_state(conn, task_id, rejected_at).active


def rework_completed_after_rejection(
    conn: sqlite3.Connection,
    task_id: str,
    rejected_at: str | None,
) -> bool:
    """Unified rework-convergence predicate shared by closeout and migration.

    #481: when a structured ReworkPacket targets physical Slices, convergence is
    owned by target-Slice completion plus new verified Acceptance Evidence. When
    this rejection routed legacy reply-run feedback, convergence is owned by
    that routed run's completion. For non-routed legacy flows the board (when
    enabled) or latest workflow must complete after rejection.
    """
    try:
        from . import rework
        packet_result = rework.rework_completed_after_rejection(
            conn, task_id, rejected_at)
    except Exception:  # noqa: BLE001 —— legacy fixtures without rework tables
        packet_result = None
    if packet_result is not None:
        return bool(packet_result)
    state = feedback_route_state(conn, task_id, rejected_at)
    if state.routed:
        return state.completed
    task = conn.execute(
        "SELECT issue_board_enabled FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task is not None and bool(task["issue_board_enabled"]):
        board = conn.execute(
            "SELECT status, completed_at FROM task_finding_boards "
            "WHERE task_id=?", (task_id,)).fetchone()
        return bool(
            board is not None and board["status"] == "completed"
            and _completed_after(board["completed_at"], rejected_at))
    latest = conn.execute(
        "SELECT status, COALESCE(finished_at, updated_at) AS completed_at "
        "FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    return bool(
        latest is not None and latest["status"] == "done"
        and _completed_after(latest["completed_at"], rejected_at))
