"""Shared task router instances and helpers used across resource modules."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ... import services
from ...api_models import ContractRouter
from ...deps import Auth
from ...util import now_iso
from .. import access, events

router = ContractRouter()
# 请求消费端点挂在 /api/v1 下，父 step 角色只需请求 id 即可一条命令创建委派。
delegation_request_router = APIRouter()


def _assert_session_task(conn, auth: Auth, tid: str) -> None:
    """运行级会话只能操作自己绑定/参与的任务。"""
    access.assert_task_read(conn, auth, tid)


def _auth_run_context(conn, auth: Auth, tid: str) -> dict:
    """当前运行级会话的 run/slice/step；人类/测试旁路/跨任务会话返回空。"""
    empty = {"run_id": None, "slice_key": None, "step_id": None}
    if auth.test_bypass or not auth.run_id:
        return empty
    row = conn.execute(
        "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
        (auth.run_id,)).fetchone()
    if row is None or row["task_id"] != tid:
        return empty
    return {"run_id": auth.run_id,
            "slice_key": row["cycle_key"],
            "step_id": row["step_id"]}


def _held_response(conn, tid: str, auth: Auth, body: dict):
    """Held Draft（简化版）：Agent 发送时若基于旧版本，返回 409 + 期间新内容。

    人类消息不参与；`force=true` 表示知情越过。
    """
    if not auth.role or auth.role == "human" or body.get("force"):
        return None
    expect = body.get("expect_activity_id")
    if expect is None:
        return None
    try:
        expect = int(expect)
    except (TypeError, ValueError):
        return None
    latest = conn.execute(
        "SELECT COALESCE(MAX(id),0) AS m FROM activities WHERE task_id=?", (tid,)
    ).fetchone()["m"]
    if latest <= expect:
        return None
    from ...services import agent_inbox
    rows = conn.execute(
        "SELECT id, role_slug, kind, payload_json, created_at FROM activities "
        "WHERE task_id=? AND id>? ORDER BY id LIMIT 3", (tid, expect)
    ).fetchall()
    return JSONResponse(status_code=409, content={
        "detail": "held",
        "latest_activity_id": latest,
        "items": [{"id": r["id"], "role": r["role_slug"] or "system", "kind": r["kind"],
                   "text": agent_inbox._text(r)} for r in rows],
    })


def _strip_leading_mention(conn, message: str, target: str) -> str:
    """消息开头的 @target / @显示名 去掉（时间线用独立标签展示，避免重复）。

    显示名通常比 slug 长（如 slug=qa1、显示名=QA1 审核角色），必须先匹配更长的
    名字，否则 slug 会截断显示名。名字后必须是边界（结尾/空白/标点），
    避免 ``@human`` 误吃 ``@humanity`` 的前缀。
    """
    row = conn.execute("SELECT display_name FROM roles WHERE slug=?", (target,)).fetchone()
    names = [target]
    if row and row["display_name"]:
        names.append(str(row["display_name"]))
    # 去重、按长度降序：最长匹配优先。
    ordered = sorted({name for name in names if name}, key=len, reverse=True)
    for name in ordered:
        pattern = (
            rf"^@\s*{re.escape(name)}"
            rf"(?=$|[\s，,。；;：:、!！?？）)\]】])"
            rf"\s*(?:[，,。；;：:、!！?？]\s*)?")
        match = re.match(pattern, message, flags=re.IGNORECASE)
        if match:
            return message[match.end():]
    return message


def _assignee_slugs(conn, tid: str) -> list[str]:
    return [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at", (tid,))]


def _clarify_if_needed(conn, request: Request, tid: str, planner: str,
                       assignees: list[str], *, human_message: str | None = None,
                       sender: str = "human", reason: str | None = None):
    """首次规划阶段优先进入澄清；返回响应 dict，或 None 表示继续规划。"""
    task = services.tasks.get(conn, tid)
    if task is None or not services.clarification.can_clarify(
            conn, tid, planner=planner):
        return None
    status = str(task.get("clarification_status") or "none")
    if status in ("none", "stale"):
        services.clarification.start(
            conn, tid, planner=planner, actor=sender, reason=reason)
    elif status == "in_progress":
        if human_message is None:
            return {
                "mode": "clarifying",
                "planner": planner,
                "clarification": services.clarification.get_state(conn, tid),
            }
    else:
        return None
    run = services.clarification.start_clarify_run(
        conn, request.app.state.db_path,
        getattr(request.app.state, "orchestrator", None),
        tid, planner, assignees=assignees, human_message=human_message,
        replace_active=True, reason=reason)
    state = services.clarification.get_state(conn, tid)
    events.publish(
        "task", {"id": tid, "kind": "clarify", "round": state["round"]})
    return {"mode": "clarifying", "planner": planner,
            "clarification": state, "run": run}


def _clarification_planner(conn, task: dict) -> str:
    planner = str(task.get("planner") or "")
    if planner:
        return planner
    planner = services.roles.ensure_onboarding(conn)["slug"]
    conn.execute(
        "UPDATE tasks SET planner=?, updated_at=? WHERE id=?",
        (planner, now_iso(), task["id"]))
    conn.commit()
    return planner


def _start_planner_run(conn, request: Request, tid: str, planner: str,
                       assignees: list[str], extra_constraint: str = "",
                       replace_active: bool = False):
    """唤醒规划者（onboarding 助理 / 任务 planner）生成草案。"""
    run = services.planning.start_planner_run(
        conn,
        request.app.state.db_path,
        getattr(request.app.state, "orchestrator", None),
        tid,
        planner,
        assignees=assignees,
        extra_constraint=extra_constraint,
        replace_active=replace_active,
    )
    events.publish("task", {"id": tid, "kind": "plan", "planner": planner})
    return run
