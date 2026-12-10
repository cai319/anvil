"""Task CRUD, roster assignment, lobby status projections."""
from __future__ import annotations

import shlex

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ... import run_status, services
from ...deps import Auth, get_auth, get_db, require_human
from ..access import enforce_task_permission
from ...schemas import (
    TaskIn, TaskOut, TaskRoleStatesBatchOut, TaskRoleStatesOut,
)
from ...services import artifact_sync, delegation_lineage, ledger
from ...services.tasks import ConflictError
from ...util import jdumps, now_iso
from .. import access, events
from ._core import router


def _derive_task_title(body: TaskIn) -> str:
    """没有有效标题时给出可读标题，而不是落成 ``untitled``。

    CLI 的 ``anvil task create`` 在省略标题时会发送 ``untitled``；委派工单
    有描述/原因/目标角色，足以生成一个能在大厅辨认的标题。
    """
    title = (body.title or "").strip()
    if title and title.lower() != "untitled":
        return title
    for source in (body.description, body.reason):
        line = (source or "").strip().splitlines()[0].strip() if source else ""
        if line:
            return line[:80]
    target = (body.assignee or (body.assignees[0] if body.assignees else "") or "").strip()
    if body.parent_step_id and target:
        return f"委派给 {target}"
    return "未命名任务"


def _delegation_create_command(step: dict, body: TaskIn) -> str:
    """给父 step 角色生成一条可直接执行的委派创建命令（谁委派谁创建）。"""
    args = ["anvil", "task", "create", shlex.quote(_derive_task_title(body))]
    args += ["--parent", shlex.quote(body.parent_id or "$ANVIL_TASK_ID")]
    args += ["--parent-step", shlex.quote(step["step_id"])]
    if body.assignee:
        args += ["--assignee", shlex.quote(body.assignee)]
    if body.assignees:
        args += ["--assignees", shlex.quote(",".join(body.assignees))]
    if not body.assignee and not body.assignees:
        args += ["--assignee", shlex.quote("<目标角色>")]
    if body.acceptance:
        args += ["--acceptance", shlex.quote("; ".join(body.acceptance))]
    if body.scope_paths:
        args += ["--scope-paths", shlex.quote(",".join(body.scope_paths))]
    if body.description:
        args += ["--description", shlex.quote(body.description)]
    if body.due_at:
        args += ["--due-at", shlex.quote(body.due_at)]
    # 委派血缘与模板必须随指路命令一起带过去，否则父 step 角色执行后
    # 会创建一个缺少 artifact/blocking/reason/template 的不同委派。
    if body.artifact_step_id:
        args += ["--artifact-step", shlex.quote(body.artifact_step_id)]
    if body.blocking_step_id:
        args += ["--blocking-step", shlex.quote(body.blocking_step_id)]
    if body.reason:
        args += ["--reason", shlex.quote(body.reason)]
    if body.template:
        args += ["--template", shlex.quote(body.template)]
    if body.ttl is not None:
        args += ["--ttl", str(body.ttl)]
    return " ".join(args)


def _record_delegation_block(conn, step, actor: str | None, reason: str,
                             body: TaskIn) -> None:
    """记录一次被拒绝的委派创建尝试，供 #37 create-blocked 指标查询。"""
    try:
        ledger.emit(
            conn, "delegation.create_blocked",
            task_id=body.parent_id, workflow_id=step["workflow_id"],
            step_id=step["step_id"],
            actor_type=("human" if actor == "human"
                        else "role" if actor else "system"),
            actor=actor or "anonymous",
            payload={
                "reason": reason,
                "artifact_step_id": body.artifact_step_id,
                "blocking_step_id": body.blocking_step_id,
                "assignee": body.assignee,
            })
        conn.commit()
    except Exception:  # noqa: BLE001 —— 可观测性失败不能改变原始拒绝结果
        conn.rollback()


@router.post("", status_code=201, response_model=TaskOut)
def create_task(body: TaskIn, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    is_real_agent = bool(auth.role and auth.role != "human" and not auth.test_bypass)
    # v1.8x canonical input: ``roster`` is merged into task_assignees; the
    # legacy ``assignees``/``assignee`` fields keep working unchanged.
    if body.roster:
        body.assignees = list(dict.fromkeys(
            [*(body.assignees or []), *body.roster]))
    if auth.task_id and body.parent_id and body.parent_id != auth.task_id:
        raise HTTPException(
            status_code=403, detail="session is bound to another task")
    if is_real_agent:
        if body.issue_board_enabled:
            raise HTTPException(
                status_code=403,
                detail="issue board must be enabled by a human",
            )
        # 主任务保持 human 创建；角色运行时只能在“自己参与的任务”下创建子任务。
        if not body.parent_id:
            raise HTTPException(
                status_code=403,
                detail="agents may only create subtasks under a parent task",
            )
        parent = services.tasks.get(conn, body.parent_id)
        if parent is None:
            raise HTTPException(status_code=404, detail="parent task not found")
        if not services.tasks.is_task_participant(conn, body.parent_id, auth.role):
            raise HTTPException(
                status_code=403,
                detail="agent is not a participant of the parent task",
            )
    if (body.artifact_step_id or body.blocking_step_id) and not body.parent_step_id:
        raise HTTPException(
            status_code=422,
            detail="artifact_step_id/blocking_step_id require parent_step_id")
    if body.parent_step_id:
        if not body.parent_id:
            raise HTTPException(
                status_code=422, detail="parent_step_id requires parent_id")
        step = conn.execute(
            "SELECT ws.workflow_id, ws.step_id, ws.role_slug, ws.status "
            "FROM workflow_steps ws JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND ws.step_id=? "
            "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
            (body.parent_id, body.parent_step_id)).fetchone()
        if step is None:
            raise HTTPException(status_code=404, detail="parent step not found")
        # 谁委派谁创建：只有父 step 角色能建委派，PM/planner/human 不能代建。
        # 非委派者必须拿到父 step 角色 + 可直接执行的命令，而不是泛泛的拒绝。
        if auth.role != step["role_slug"]:
            _record_delegation_block(conn, step, auth.role, "not_parent_role", body)
            raise HTTPException(
                status_code=403,
                detail=(
                    f"only the parent step role '{step['role_slug']}' can create "
                    f"a delegation for step {step['step_id']}; ask "
                    f"agent:{step['role_slug']} to run: "
                    f"{_delegation_create_command(step, body)}"),
            )
        # 创建窗口：父 step 仍 pending/running 时可建；submitted/approved 已收口。
        if step["status"] not in ("pending", "running"):
            _record_delegation_block(
                conn, step, auth.role, "window_closed", body)
            if step["status"] in ("submitted", "approved"):
                detail = (
                    f"parent step {step['step_id']} is {step['status']}: the "
                    "delegation creation window has closed (已过创建窗口); "
                    "reopen the step or use the artifact-sync path to land "
                    "the artifact")
            else:
                detail = (
                    f"parent step {step['step_id']} is {step['status']}: a "
                    "delegation can only be created while the step is "
                    "pending or running")
            raise HTTPException(status_code=409, detail=detail)
        # created_by 固定为父 step 角色，不随请求体或调用身份漂移。
        body.created_by = f"agent:{step['role_slug']}"
        target_roles = ([body.assignee] if body.assignee else []) + list(
            body.assignees or [])
        if step["role_slug"] in target_roles:
            raise HTTPException(
                status_code=409,
                detail=("cannot delegate to the current step's own role: "
                        "the parent step would wait on itself; do the work in "
                        "the current step or ask cindy to add a step"),
            )
        for slug in ([body.assignee] if body.assignee else []) + list(body.assignees or []):
            role_row = services.roles.get(conn, slug)
            if role_row is None or not role_row.get("enabled", True):
                raise HTTPException(
                    status_code=404, detail=f"delegate role not found or disabled: {slug}")
        if body.template == artifact_sync.TEMPLATE_NAME:
            if not body.artifact_step_id:
                raise HTTPException(
                    status_code=422,
                    detail="artifact-sync template requires artifact_step_id")
            if not body.assignee:
                raise HTTPException(
                    status_code=422,
                    detail="artifact-sync template requires a single assignee")
            try:
                resolved = artifact_sync.resolve(
                    scope_paths=body.scope_paths,
                    acceptance=body.acceptance,
                    ttl=body.ttl, due_at=body.due_at)
            except ConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            body.scope_paths = resolved["scope_paths"]
            body.acceptance = resolved["acceptance"]
            body.due_at = resolved["due_at"]
        try:
            lineage = delegation_lineage.validate_lineage(
                conn, task_id=body.parent_id, parent_step_id=body.parent_step_id,
                artifact_step_id=body.artifact_step_id,
                blocking_step_id=body.blocking_step_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        body.blocking_step_id = lineage["blocking_step_id"]
        if not body.type:
            body.type = "delegation"
    body.title = _derive_task_title(body)
    if body.parent_step_id and body.assignee and not body.assignees:
        # 同一父 step 对同一角色重复提交同名委派：多半是 agent 重试创建。
        # 返回已有任务而不是再落一条孤儿工单（两个 untitled/S2 修订即由此产生）。
        existing = conn.execute(
            "SELECT id FROM tasks WHERE parent_id=? AND parent_step_id=? "
            "AND COALESCE(type,'')='delegation' AND COALESCE(assignee,'')=? "
            "AND title=? AND COALESCE(artifact_step_id,'')=? "
            "AND COALESCE(blocking_step_id,'')=? "
            "AND status NOT IN ('done','closed') AND archived_at IS NULL "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (body.parent_id, body.parent_step_id, body.assignee, body.title,
             body.artifact_step_id or "", body.blocking_step_id or ""),
        ).fetchone()
        if existing is not None:
            ledger.emit(
                conn, "delegation.create_deduped", task_id=body.parent_id,
                step_id=body.parent_step_id,
                payload={"existing_task_id": str(existing["id"]),
                         "assignee": body.assignee, "title": body.title},
            )
            conn.commit()
            return services.tasks.get(conn, str(existing["id"]))
    if auth.role and not body.parent_step_id:
        body.created_by = ("human" if auth.role == "human" else f"agent:{auth.role}")
    repos = [r.model_dump() if hasattr(r, "model_dump") else r
             for r in (body.knowledge_repos or [])]
    try:
        task = services.tasks.create(
        conn, id=body.id, title=body.title, type=body.type, priority=body.priority,
        tags=body.tags, repo=body.repo, source_repo=body.source_repo,
        workspace_id=body.workspace_id, base_branch=body.base_branch,
        scope_paths=body.scope_paths, description=body.description,
        acceptance=body.acceptance, assignee=body.assignee, assignees=body.assignees,
        plan_first=body.plan_first, planner=body.planner, plan_seed=body.plan_seed,
        created_by=body.created_by,
        parent_id=body.parent_id, parent_step_id=body.parent_step_id,
        artifact_step_id=body.artifact_step_id,
        blocking_step_id=body.blocking_step_id, reason=body.reason,
        due_at=body.due_at,
        depends_on=body.depends_on,
        knowledge_repos=repos or None,
        knowledge_repos_source="human" if auth.role in (None, "human") else "agent",
        issue_board_enabled=body.issue_board_enabled,
        )
        if is_real_agent:
            services.tasks.audit_create(
                conn, task["id"], auth.role,
                parent_id=body.parent_id,
                parent_step_id=body.parent_step_id,
                workspace_id=task.get("workspace_id"),
                repo=task.get("repo"),
            )
        return task
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="task not found") from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{tid}/assign", response_model=TaskOut)
def assign_roles(tid: str, body: dict, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    """绑定任务参与角色（团队协作，多角色）。body: {roles: [slug, ...]}"""
    enforce_task_permission(conn, tid, "task.reassign")
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    conflict = services.tasks.planning_conflict(conn, task)
    if conflict:
        raise HTTPException(status_code=409, detail=conflict)
    roles = [str(r) for r in (body.get("roles") or [])]
    try:
        result = services.tasks.assign_roles(conn, tid, roles)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish("task", {"id": tid, "kind": "assign"})
    return result


@router.post("/{tid}/assign-existing")
def assign_existing_roles(tid: str, body: dict, request: Request,
                          conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """规划者追加**现有角色**；已有 Roster 时先提交角色追加提案给 human。

    - 空 Roster：planner/onboarding 可直接绑定，不需要 HITL。
    - 已有 Roster：只追加新角色（不替换、不移除）；新增项必须来自 human 已批准的
      `role_suggestion`（apply_mode=authorize）提案。没有批准时自动创建/更新提案并
      @human，返回 202；human 反馈/批准后 planner 重试本接口即可。
    """
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    agent = auth.role
    if not agent or agent == "human":
        raise HTTPException(
            status_code=403, detail="agent planner session required; human uses /assign")
    if auth.task_id and auth.task_id != tid:
        raise HTTPException(status_code=403, detail="session is bound to another task")
    planner = task.get("planner") or ""
    if agent != planner and not services.roles.is_onboarding(conn, agent):
        raise HTTPException(
            status_code=403,
            detail="only the task planner or onboarding assistant can bind a roster")
    roles = [str(r).strip() for r in (body.get("roles") or []) if str(r).strip()]
    if not roles:
        raise HTTPException(status_code=422, detail="roles is required")
    for slug in roles:
        if slug in services.roles.RESERVED_SLUGS:
            raise HTTPException(
                status_code=409, detail=services.roles.RESERVED_SLUG_HINT)
        role = services.roles.get(conn, slug)
        if role is None:
            raise HTTPException(status_code=409, detail=f"role {slug} does not exist")
        if not role.get("enabled", True):
            raise HTTPException(status_code=409, detail=f"role {slug} is disabled")
        if services.roles.is_onboarding(conn, slug):
            raise HTTPException(
                status_code=409, detail=f"onboarding assistant {slug} cannot join tasks")

    existing = list(task.get("assignees") or [])
    existing_set = set(existing)
    added = [r for r in roles if r not in existing_set]
    if existing and added:
        authorized = services.board.authorized_assignee_additions(conn, tid)
        missing = [r for r in added if r not in authorized]
        if missing:
            draft = services.board.propose_assignee_additions(
                conn, tid, agent, missing,
                reason=str(body.get("reason") or "").strip() or None)
            events.publish("task", {"id": tid, "kind": "assign_proposed", "by": agent})
            return JSONResponse(status_code=202, content={
                "status": "pending_review",
                "task_id": tid,
                "draft_id": draft.get("id"),
                "requested_assignees": missing,
                "message": "任务已有 assignees；角色追加提案已提交给 human。"
                           "human 反馈/批准后，重新执行 anvil task assign。",
            })

    if added:
        running_id, running_roles = services.board.running_workflow_roles(conn, tid)
        uncovered = [slug for slug in added if slug not in running_roles]
        if running_id and uncovered:
            raise HTTPException(
                status_code=409,
                detail=(f"task has a running workflow ({running_id}) that does not "
                        f"assign roles: {', '.join(uncovered)}. Submit a workflow "
                        "revision that includes them and get it approved before binding; "
                        "binding now would create participants with no steps."))
    try:
        result = (services.tasks.add_assignees(conn, tid, roles) if existing
                  else services.tasks.assign_roles(conn, tid, roles))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    summary = "、".join(roles)
    from ...util import jdumps, now_iso
    ledger.emit_activity(
        conn, task_id=tid,
        role_slug=agent,
        kind="comment",
        payload=jdumps({"body": (f"在现有 Roster 上追加角色：{summary}。" if existing
                          else f"基于现有角色库绑定任务 Roster：{summary}。")}),
        now=now_iso())
    ledger.emit_audit(
        conn, role_slug=agent,
        task_id=tid,
        action="task.assign_existing",
        payload=jdumps({"roles": roles, "added": added, "existing": existing,
                 "planner": planner}),
        now=now_iso())
    conn.commit()
    events.publish("task", {"id": tid, "kind": "assign", "by": agent})
    return result


@router.get("", response_model=list[TaskOut])
def list_tasks(status: str | None = Query(default=None), assignee: str | None = Query(default=None),
               workspace_id: str | None = Query(default=None), type: str | None = Query(default=None),
               tag: str | None = Query(default=None),
               parent_id: str | None = Query(default=None),
               include_archived: bool = Query(default=False),
               archived_only: bool = Query(default=False),
               conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    tasks = services.tasks.list_all(conn, status=status, assignee=assignee,
                                    workspace_id=workspace_id, type=type, tag=tag,
                                    parent_id=parent_id,
                                    include_archived=include_archived,
                                    archived_only=archived_only)
    if access.is_agent(auth):
        if auth.task_id:
            tasks = [t for t in tasks if t["id"] == auth.task_id]
        else:
            tasks = [t for t in tasks
                     if access.can_task_read(conn, auth, t["id"])]
    if tasks:
        # One batch for the lobby: a task is "planning" while the planner has a
        # non-terminal run or a pending draft. The start button is meaningless
        # then and clicking it used to surface a 409.
        ids = [t["id"] for t in tasks]
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"""SELECT DISTINCT r.task_id FROM runs r
                JOIN tasks t ON t.id = r.task_id
                WHERE r.task_id IN ({placeholders})
                  AND r.status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})
                  AND (r.role_slug = t.planner OR r.role_slug = ?)""",
            (*ids, services.roles.ONBOARDING_SLUG),
        ).fetchall()
        planning = {str(r["task_id"]) for r in rows}
        rows = conn.execute(
            f"""SELECT DISTINCT source_task FROM board_drafts
                WHERE source_task IN ({placeholders}) AND status='pending'""",
            ids,
        ).fetchall()
        planning.update(str(r["source_task"]) for r in rows)
        for t in tasks:
            t["planning_active"] = str(t["id"]) in planning
    return tasks


@router.get("/status-summary")
def task_status_summary(task_ids: str = Query(default=""), conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    """大厅/任务卡用的批量角色状态源：当前 workflow + 每角色最近一次 run。

    只返回展示所需字段；前端 taskRoleState 需要 workflow（失败/返工/等待人工）和
    最近 run（包括 completed/failed 等终态），不能只依赖 active runs。
    """
    ids = [x.strip() for x in task_ids.split(",") if x.strip()][:200]
    if access.is_agent(auth):
        ids = [tid for tid in ids if access.can_task_read(conn, auth, tid)]
    if not ids:
        return []
    # 大厅一次性取所有任务的状态：原来逐任务调用 workflow.get_for_task()
    # 再逐任务查 runs，任务多时是 O(N) 次查询。这里收敛为 3 条批量查询。
    placeholders = ",".join("?" for _ in ids)
    workflow_rows = conn.execute(
        f"""SELECT id, task_id, status FROM (
                SELECT id, task_id, status,
                       ROW_NUMBER() OVER (
                           PARTITION BY task_id
                           ORDER BY created_at DESC, rowid DESC) AS rn
                FROM workflows
                WHERE task_id IN ({placeholders})
            ) WHERE rn=1""", ids,
    ).fetchall()
    workflow_by_task = {row["task_id"]: row for row in workflow_rows}
    workflow_ids = [row["id"] for row in workflow_rows]
    steps_by_workflow: dict[str, list[dict]] = {wid: [] for wid in workflow_ids}
    if workflow_ids:
        wf_placeholders = ",".join("?" for _ in workflow_ids)
        for row in conn.execute(
                f"SELECT workflow_id, step_id, role_slug, status, "
                f"cycle_key, slice_kind, "
                f"recovery_count, next_retry_at FROM workflow_steps "
                f"WHERE workflow_id IN ({wf_placeholders}) ORDER BY rowid",
                workflow_ids,
        ).fetchall():
            steps_by_workflow[row["workflow_id"]].append({
                key: row[key] for key in (
                    "step_id", "role_slug", "status", "cycle_key",
                    "slice_kind", "recovery_count", "next_retry_at")
            })
    run_rows = conn.execute(
        f"""SELECT task_id, role_slug, status, started_at FROM (
                SELECT task_id, role_slug, status, started_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY task_id, role_slug
                           ORDER BY COALESCE(started_at,'') DESC, rowid DESC) AS rn
                FROM runs
                WHERE task_id IN ({placeholders}) AND role_slug IS NOT NULL
            ) WHERE rn=1""", ids,
    ).fetchall()
    statuses_by_task: dict[str, dict[str, dict]] = {tid: {} for tid in ids}
    for row in run_rows:
        statuses_by_task[row["task_id"]][row["role_slug"]] = {
            "status": row["status"],
            "started_at": row["started_at"],
        }
    out = []
    from ...services import slice_state
    progress_by_workflow = slice_state.summaries(conn, workflow_ids)
    for tid in ids:
        wf = workflow_by_task.get(tid)
        wf_summary = None
        if wf is not None:
            steps = steps_by_workflow.get(wf["id"], [])
            step_statuses = [
                step["status"] for step in steps
                if str(step.get("slice_kind") or "") != "loop_header"
            ]
            progress = progress_by_workflow.get(wf["id"]) or {
                "done_count": 0, "total_count": 0,
                "aggregate_status": "pending",
            }
            if progress["total_count"] == 0 and step_statuses:
                progress = slice_state.progress(step_statuses)
            wf_summary = {
                "id": wf["id"],
                "status": wf["status"],
                "steps": steps,
                **progress,
            }
        out.append({
            "task_id": tid,
            "workflow": wf_summary,
            "run_statuses": statuses_by_task.get(tid, {}),
        })
    return out


@router.get("/role-states", response_model=TaskRoleStatesBatchOut)
def task_role_states_batch(task_ids: str = Query(...), conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    """批量角色状态（Lobby/列表页）；按任务读取权限过滤。"""
    ids = [tid.strip() for tid in task_ids.split(",") if tid.strip()]
    if len(ids) > 200:
        raise HTTPException(status_code=422, detail="too many task_ids (max 200)")
    from ...services import daemon as daemon_service
    from ...services import role_state as role_state_service

    mgr = daemon_service.get_manager()
    # 同一批任务共享角色运行时与上下文槽快照：原来每个 task×role 都会
    # manager.status() + 查一次 role_task_sessions，任务多时是 O(N×R)。
    runtime_cache: dict[str, dict] = {}
    contexts_cache = role_state_service.preload_contexts(conn)
    tasks: dict[str, list[dict]] = {}
    for tid in ids:
        if not access.can_task_read(conn, auth, tid):
            continue
        tasks[tid] = role_state_service.task_role_states(
            conn, tid, mgr,
            runtime_cache=runtime_cache,
            contexts_cache=contexts_cache)
    return {"tasks": tasks}


@router.get("/{tid}/role-states", response_model=TaskRoleStatesOut)
def task_role_states(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务内角色状态（服务端单一推导）；前端只做标签/颜色映射。"""
    access.assert_task_read(conn, auth, tid)
    from ...services import daemon as daemon_service
    from ...services import role_state as role_state_service

    mgr = daemon_service.get_manager()
    return {
        "task_id": tid,
        "roles": role_state_service.task_role_states(conn, tid, mgr),
    }


@router.get("/{tid}", response_model=TaskOut)
def get_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    t = services.tasks.get(conn, tid)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return t
