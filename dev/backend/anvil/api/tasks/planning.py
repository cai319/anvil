"""Plan-first dispatch and planner wake-up."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response

from ... import config, services
from ...deps import Auth, get_auth, get_db, require_human
from ...util import now_iso
from .. import events
from .. import jobs as jobs_api
from ._core import (
    _assert_session_task, _assignee_slugs, _clarify_if_needed,
    _start_planner_run, router,
)


@router.post("/{tid}/plan", status_code=201)
def plan_task(tid: str, request: Request, response: Response,
              conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    """P1-0 计划先行：唤醒 planner 角色生成工作流草案（只拉起 planner，其余角色等批准后按依赖自动派发）。"""
    _assert_session_task(conn, auth, tid)
    t = services.tasks.get(conn, tid)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    planner = t.get("planner")
    if not planner:
        # plan_first 任务未显式设置 planner：回退到 onboarding 助理（Cindy），
        # 与 /dispatch 的选择逻辑保持一致；回退结果落库，后续按钮不再禁用。
        if config.onboarding_enabled():
            planner = services.roles.ensure_onboarding(conn)["slug"]
            services.tasks.update_task_fields(
                conn, tid, fields={"planner": planner}, now=now_iso())
            conn.commit()
        else:
            raise HTTPException(
                status_code=409,
                detail="task has no planner and onboarding is disabled",
            )
    if services.roles.get(conn, planner) is None:
        raise HTTPException(status_code=409, detail=f"planner {planner} not found")
    assignees = _assignee_slugs(conn, tid)
    # onboarding 助理（Cindy）不是任务参与角色，但可以为任意任务做规划。
    if planner not in assignees and not services.roles.is_onboarding(conn, planner):
        raise HTTPException(status_code=409, detail=f"planner {planner} is not a task assignee")
    clarified = _clarify_if_needed(
        conn, request, tid, planner, assignees, response=response, auth=auth,
        defer_pump=True)
    if clarified:
        return clarified
    return _start_planner_run(
        conn, request, tid, planner, assignees, response=response, auth=auth,
        defer_pump=True)


@router.post("/{tid}/dispatch", status_code=201)
def dispatch_task(tid: str, request: Request, response: Response,
                  conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    """派发任务（owner 2026-10-19 计划先行默认化）。

    - 多角色任务 → 先唤醒 onboarding 助理（Cindy）分析任务并设计工作流；
      草案进入人工审批（收件箱），批准后子任务按依赖自动派发。
    - 单角色 / 关闭 onboarding → 直接唤醒参与角色。
    - 已有待审草案 → 返回 pending_review（不重复规划）。
    """
    import os

    _assert_session_task(conn, auth, tid)
    t = services.tasks.get(conn, tid)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    assignees = _assignee_slugs(conn, tid)
    for role in assignees:
        role_row = services.roles.get(conn, role)
        if role_row is None:
            if services.roles.is_deleted(conn, role):
                raise HTTPException(
                    status_code=409, detail=f"role {role} has been deleted")
            # 兼容历史/测试中的未建角色引用；已删除角色由快照明确拦截。
            continue
        if not role_row.get("enabled", True):
            raise HTTPException(
                status_code=409, detail=f"role {role} is disabled")
    pending = conn.execute(
        "SELECT id, kind FROM board_drafts WHERE source_task=? AND status='pending'", (tid,)
    ).fetchone()
    if pending:
        return {"mode": "pending_review", "draft_id": pending["id"],
                "draft_kind": pending["kind"] or "tasks"}

    onboarding_enabled = config.onboarding_enabled()
    running_workflow = conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1", (tid,)
    ).fetchone()
    force_board_plan = bool(t.get("issue_board_enabled")) and running_workflow is None
    planner = None
    if force_board_plan:
        # 问题板必须有 reviewer 与人审环节，单角色任务也必须先由 planner 指定。
        planner = t.get("planner") or (
            services.roles.ensure_onboarding(conn)["slug"] if onboarding_enabled else None)
        if not planner:
            raise HTTPException(
                status_code=409,
                detail="issue board requires onboarding/planner; enable onboarding or set a planner",
            )
        if services.roles.get(conn, planner) is None:
            raise HTTPException(status_code=409, detail=f"planner {planner} not found")
    elif t.get("plan_first"):
        # plan_first 是硬语义：无论单角色/多角色，都先由 planner（缺省 Cindy）规划，
        # 不允许因为知识绑定状态而退化成直接派发。
        planner = t.get("planner") or (
            services.roles.ensure_onboarding(conn)["slug"] if onboarding_enabled else None)
        if not planner:
            raise HTTPException(
                status_code=409,
                detail="plan_first requires onboarding/planner; enable onboarding or set a planner",
            )
        if services.roles.get(conn, planner) is None:
            raise HTTPException(status_code=409, detail=f"planner {planner} not found")
        if not t.get("planner"):
            services.tasks.update_task_fields(
                conn, tid, fields={"planner": planner}, now=now_iso())
            conn.commit()
    elif not assignees and onboarding_enabled:
        # 没有绑定角色：Cindy 先评估并给出角色建议。
        planner = services.roles.ensure_onboarding(conn)["slug"]
    elif len(assignees) >= 2 and onboarding_enabled:
        planner = services.roles.ensure_onboarding(conn)["slug"]
    else:
        # 无 tags（含单角色直派）或确定性匹配只是弱建议：让 Cindy 做一次
        # 轻量知识路由，生成 tags + knowledge_repos；草案仍由人工批准。
        cindy_mode = str(getattr(config, "KNOWLEDGE_CINDY_MODE", "tagless")).lower()
        tagless = not (t.get("tags") or [])
        weak = t.get("knowledge_binding_state") in (
            "suggested", "needs_cindy", "fallback")
        if (onboarding_enabled and cindy_mode != "off"
                and getattr(config, "KNOWLEDGE_REPOS_ENABLED", True)
                and str(getattr(config, "KNOWLEDGE_BINDING_MODE", "auto")).lower() != "off"
                and (cindy_mode == "always" or tagless or weak)):
            planner = services.roles.ensure_onboarding(conn)["slug"]

    if not assignees and planner is None:
        raise HTTPException(
            status_code=409,
            detail="task has no assignees and onboarding is disabled; bind at least one role",
        )

    if planner:
        if planner not in assignees and not services.roles.is_onboarding(conn, planner):
            raise HTTPException(status_code=409, detail=f"planner {planner} is not a task assignee")
        clarified = _clarify_if_needed(
            conn, request, tid, planner, assignees, response=response,
            auth=auth, defer_pump=True)
        if clarified:
            return clarified
        run = _start_planner_run(
            conn, request, tid, planner, assignees, response=response,
            auth=auth, defer_pump=True)
        return {"mode": "planning", "planner": planner, "run": run}

    runs = []
    orch = getattr(request.app.state, "orchestrator", None)
    if orch:
        from ._core import _ensure_task_workspace
        _ensure_task_workspace(conn, tid)
    for role in assignees:
        existing = services.runs.find_active_run(conn, tid, role, slice_key=None)
        run = existing or services.runs.create_run(conn, role, tid)
        if not existing and orch:
            job = jobs_api.dispatch_pump_job(
                request, run_id=run["id"], event="wake", auth=auth,
                owner_task_id=tid)
            if job is not None:
                jobs_api.set_job_header(response, job)
            else:
                try:
                    orch.pump(request.app.state.db_path, run["id"], "wake", {})
                except Exception:  # noqa: BLE001
                    pass
        runs.append(run)
    return {"mode": "direct", "runs": runs}
