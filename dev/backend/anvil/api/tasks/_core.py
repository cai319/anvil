"""Shared task router instances and helpers used across resource modules."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ... import services
from ...api_models import ContractRouter
from ...deps import Auth
from ...util import ConflictError, now_iso
from .. import access, events
from .. import jobs as jobs_api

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


def _strip_leading_mentions(conn, message: str, targets) -> str:
    """Strip a leading run of @mentions matching any recipient.

    Delegates to :func:`anvil.services.mentions.strip_leading_mentions`, which
    knows both slugs and display names and only consumes a *leading* run (a
    non-recipient token stops the strip).
    """
    names = [str(target) for target in targets if target]
    if not names:
        return message
    return services.mentions.strip_leading_mentions(conn, message, names)


def _strip_leading_mention(conn, message: str, target: str) -> str:
    """Single-target compatibility wrapper around the multi-recipient helper."""
    return _strip_leading_mentions(conn, message, [target])


def _assignee_slugs(conn, tid: str) -> list[str]:
    return [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at", (tid,))]


def _deferred_orchestrator(
    request: Request,
    *,
    auth: Auth | None = None,
    owner_role: str | None = None,
    owner_task_id: str | None = None,
    defer_pump: bool = False,
):
    """Return a background-job pump proxy for dispatch/plan preparation.

    ``defer_pump=False`` preserves the synchronous orchestrator for mention
    paths and tests that assert immediate pump calls.
    """
    real = getattr(request.app.state, "orchestrator", None)
    if not defer_pump or real is None:
        return real
    if getattr(request.app.state, "background_jobs", None) is None:
        return real
    return jobs_api.DeferredPumpOrchestrator(
        request, auth=auth, owner_role=owner_role,
        owner_task_id=owner_task_id, real=real)


def _ensure_task_workspace(conn, tid: str) -> None:
    """Cheap synchronous workspace dir creation kept on dispatch requests.

    The heavy projection/snapshot/spawn preparation still runs in the
    background job; callers historically expect the task workspace directory
    to exist as soon as dispatch returns.
    """
    try:
        from ...services import task_workspace
        task_workspace.ensure(conn, tid, create_dir=True)
    except Exception:  # noqa: BLE001 —— best-effort mirror of projection side effect
        pass


def _clarify_if_needed(conn, request: Request, tid: str, planner: str,
                       assignees: list[str], *, human_message: str | None = None,
                       sender: str = "human", reason: str | None = None,
                       response: Response | None = None,
                       auth: Auth | None = None,
                       defer_pump: bool = False):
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
    orchestrator = _deferred_orchestrator(
        request, auth=auth, owner_role=(auth.role if auth else None),
        owner_task_id=tid, defer_pump=defer_pump)
    if defer_pump:
        _ensure_task_workspace(conn, tid)
    run = services.clarification.start_clarify_run(
        conn, request.app.state.db_path,
        orchestrator,
        tid, planner, assignees=assignees, human_message=human_message,
        replace_active=True, reason=reason)
    jobs_api.set_job_header(response, getattr(orchestrator, "last_job", None))
    state = services.clarification.get_state(conn, tid)
    events.publish_task(
        conn, {"id": tid, "kind": "clarify", "round": state["round"]})
    return {"mode": "clarifying", "planner": planner,
            "clarification": state, "run": run}


def _clarification_planner(conn, task: dict) -> str:
    planner = str(task.get("planner") or "")
    if planner:
        return planner
    planner = services.roles.ensure_onboarding(conn)["slug"]
    services.tasks.update_task_fields(
        conn, task["id"], fields={"planner": planner}, now=now_iso())
    conn.commit()
    return planner


def _start_planner_run(conn, request: Request, tid: str, planner: str,
                       assignees: list[str], extra_constraint: str = "",
                       replace_active: bool = False,
                       response: Response | None = None,
                       auth: Auth | None = None,
                       defer_pump: bool = False):
    """唤醒规划者（onboarding 助理 / 任务 planner）生成草案。"""
    orchestrator = _deferred_orchestrator(
        request, auth=auth, owner_role=(auth.role if auth else None),
        owner_task_id=tid, defer_pump=defer_pump)
    if defer_pump:
        _ensure_task_workspace(conn, tid)
    try:
        run = services.planning.start_planner_run(
            conn,
            request.app.state.db_path,
            orchestrator,
            tid,
            planner,
            assignees=assignees,
            extra_constraint=extra_constraint,
            replace_active=replace_active,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    jobs_api.set_job_header(response, getattr(orchestrator, "last_job", None))
    events.publish_task(conn, {"id": tid, "kind": "plan", "planner": planner})
    return run
