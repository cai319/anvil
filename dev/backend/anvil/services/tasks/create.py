"""Task creation and roster assignment (#190).

``create`` writes the initial ``tasks`` row; roster edits (``assign_roles`` /
``add_assignees``) keep the claim rows in sync. Status changes stay in
``transition.py``.
"""
from __future__ import annotations

import sqlite3

from ... import run_status
from ...util import ConflictError, jdumps, new_id, now_iso, validate_component_id
from .. import (delegation_lineage, knowledge, knowledge_binding, ledger,
                repo_catalog, task_workspace)
from ._common import _audit, _init_role_claims, _validate_task_repo
from .query import get

def _assert_assignable(conn: sqlite3.Connection, roles: list[str]) -> None:
    """任务参与角色必须是真实、启用、非保留的 Role；Cindy 不能加入 Roster。"""
    from .. import roles as roles_service

    for raw in roles:
        slug = str(raw or "").strip()
        if not slug:
            continue
        # 保留字是自然人/系统身份，不是 Role；即使有人手工写了 roles 行也不能绑定。
        if slug in roles_service.RESERVED_SLUGS:
            raise ConflictError(roles_service.RESERVED_SLUG_HINT)
        role = roles_service.get(conn, slug)
        if role is None:
            if roles_service.is_deleted(conn, slug):
                raise ConflictError(f"role {slug} has been deleted")
            raise ConflictError(f"unknown role {slug}; create the role before assigning it")
        if not role.get("enabled", True):
            raise ConflictError(f"role {slug} is disabled")
        if roles_service.is_onboarding(conn, slug):
            raise ConflictError(f"{slug} is the built-in onboarding assistant and cannot join tasks")


def _assert_planner(conn: sqlite3.Connection, planner: str | None) -> None:
    """planner 必须是可用的真实 Role；Cindy 是唯一允许的 onboarding planner。"""
    from .. import roles as roles_service

    slug = str(planner or "").strip()
    if not slug:
        return
    if slug in roles_service.RESERVED_SLUGS:
        raise ConflictError(roles_service.RESERVED_SLUG_HINT)
    # Cindy is the built-in planner and may be materialized lazily on first run.
    if slug == roles_service.ONBOARDING_SLUG:
        return
    role = roles_service.get(conn, slug)
    if role is None:
        if roles_service.is_deleted(conn, slug):
            raise ConflictError(f"planner role {slug} has been deleted")
        raise ConflictError(f"unknown planner role {slug}")
    if not role.get("enabled", True):
        raise ConflictError(f"planner role {slug} is disabled")

def audit_create(conn: sqlite3.Connection, tid: str, actor: str | None, *,
                 parent_id: str | None = None, parent_step_id: str | None = None,
                 workspace_id: str | None = None,
                 repo: str | None = None, commit: bool = True) -> None:
    """记录任务创建审计，尤其是角色运行时创建的子任务。"""
    _audit(conn, actor, tid, "create", {
        "parent_id": parent_id,
        "parent_step_id": parent_step_id,
        "workspace_id": workspace_id,
        "repo": repo,
    })
    if commit:
        conn.commit()

def create(conn: sqlite3.Connection, *, id: str | None = None, title: str,
           type: str | None = None, priority=None, tags: list[str] | None = None,
           repo: str | None = None, source_repo: str | None = None,
           workspace_id: str | None = None, base_branch: str | None = None,
           scope_paths: list[str] | None = None, description: str | None = None,
           acceptance: list[str] | None = None, assignee: str | None = None,
           assignees: list[str] | None = None,
           plan_first: bool = False, planner: str | None = None,
           plan_seed: dict | None = None,
           created_by: str | None = None, parent_id: str | None = None,
           parent_step_id: str | None = None, due_at: str | None = None,
           artifact_step_id: str | None = None,
           blocking_step_id: str | None = None,
           reason: str | None = None,
           depends_on: list[str] | None = None,
           knowledge_repos: list | None = None,
           knowledge_repos_source: str = "human",
           issue_board_enabled: bool = False,
           commit: bool = True) -> dict:
    tid = id or new_id()
    try:
        tid = validate_component_id(tid, label="task id")
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc
    _validate_task_repo(repo=repo, source_repo=source_repo)
    if str(tid).startswith("__") or any(
            sep in str(tid) for sep in ("::slice::", "::stage::")):
        # `__global__` 是角色上下文槽保留 key；`::slice::` / `::stage::`
        # 是 context key 分隔符。
        raise ConflictError(f"task id {tid!r} is reserved")
    now = now_iso()
    tags = knowledge.normalize_tags(tags or [])
    _assert_assignable(
        conn, ([assignee] if assignee else []) + list(assignees or []))
    _assert_planner(conn, planner)
    if parent_id:
        # 子任务从属于父任务：继承 workspace/repo/base_branch，禁止覆盖结构标记。
        parent = get(conn, parent_id)
        if parent is None:
            raise LookupError(parent_id)
        for field_name, supplied in (
            ("workspace_id", workspace_id),
            ("repo", repo),
            ("base_branch", base_branch),
        ):
            inherited = parent.get(field_name)
            if supplied is not None and supplied != inherited:
                raise ConflictError(
                    f"subtask {field_name} must inherit parent {parent_id}: "
                    f"expected {inherited!r}, got {supplied!r}"
                )
        repo = parent.get("repo")
        workspace_id = parent.get("workspace_id")
        base_branch = parent.get("base_branch")
        parent_ws = conn.execute(
            "SELECT source_repo FROM task_workspaces WHERE task_id=?",
            (parent_id,)).fetchone()
        parent_source = parent_ws["source_repo"] if parent_ws is not None else None
        if source_repo is not None and parent_source is not None \
                and source_repo != parent_source:
            raise ConflictError(
                f"subtask source_repo must inherit parent {parent_id}: "
                f"expected {parent_source!r}, got {source_repo!r}")
        effective_source_repo = parent_source or source_repo or repo
    else:
        # `repo` 是知识主题；`source_repo` 是可选的 Git 数据来源（不再叫执行 repo）。
        effective_source_repo = source_repo if source_repo is not None else repo
    # 委派工单绑定创建时正在运行的 workflow/execution；旧 execution 的委派
    # 不应阻塞重试后的新 step。
    parent_wf_id = None
    parent_exec_no = None
    if parent_id and parent_step_id:
        wf_row = conn.execute(
            "SELECT id, execution_no FROM workflows "
            "WHERE task_id=? AND status='running' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (parent_id,)).fetchone()
        if wf_row is not None:
            parent_wf_id = wf_row["id"]
            parent_exec_no = int(wf_row["execution_no"] or 1)
    board_enabled = bool(issue_board_enabled)
    conn.execute(
        """INSERT INTO tasks (id, title, type, status, priority, tags_json, repo, workspace_id,
                              base_branch, scope_paths_json, description, acceptance_json,
                              assignee, plan_first, planner, plan_seed_json, created_by, parent_id,
                              parent_step_id, parent_workflow_id, parent_execution_no, due_at,
                              artifact_step_id, blocking_step_id, reason,
                              created_at, updated_at, issue_board_enabled)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (tid, title, type, "todo", priority, jdumps(tags), repo, workspace_id, base_branch,
         jdumps(scope_paths or []), description, jdumps(acceptance or []),
         assignee, int(plan_first or board_enabled), planner,
         jdumps(plan_seed) if plan_seed else None,
         created_by, parent_id, parent_step_id, parent_wf_id, parent_exec_no, due_at,
         artifact_step_id, blocking_step_id, reason,
         now, now, int(board_enabled)),
    )
    if board_enabled:
        from .. import findings as findings_service
        findings_service.ensure_board(conn, tid)
    for d in (depends_on or []):
        conn.execute("INSERT OR IGNORE INTO task_deps (task_id, depends_on) VALUES (?,?)", (tid, d))
    for a in (assignees or []):
        conn.execute("INSERT OR IGNORE INTO task_assignees (task_id, role_slug, joined_at) VALUES (?,?,?)", (tid, a, now))
    _init_role_claims(conn, tid, list(assignees or []), now)
    # 任务数据存储（与知识库完全分开）：先登记 workspace，目录在首次执行时创建。
    # 派遣子任务共享来源 task 的 workspace，不创建独立目录。
    ws_task_id = tid
    if type in task_workspace.DISPATCH_TASK_TYPES and parent_id:
        ws_task_id = task_workspace.owner_task_id(conn, parent_id)
    ws = task_workspace.ensure(
        conn, ws_task_id, source_repo=effective_source_repo, base_branch=base_branch,
        create_dir=False, commit=False)
    # 显式指定是人工决策：落库并加锁，后续 auto/Cindy 不再覆盖。
    if knowledge_repos:
        knowledge_binding.set_manual(
            conn, tid, knowledge_repos, source=knowledge_repos_source or "human",
            lock=True, commit=False)
    else:
        knowledge_binding.auto_bind(conn, {
            "id": tid, "title": title, "description": description, "tags": tags,
            "repo": repo, "source_repo": effective_source_repo,
            "workspace_id": workspace_id, "parent_id": parent_id,
            "workspace_path": ws.get("path") or "",
        }, commit=False)
    # #37 可观测性：委派创建写入父任务时间线，带 artifact/blocking 血缘与原因。
    if type == "delegation" or artifact_step_id or blocking_step_id:
        actor = str(created_by or "")
        actor_role = actor[len("agent:"):] if actor.startswith("agent:") else ""
        ledger.emit(
            conn, "delegation.created", task_id=parent_id or tid,
            workflow_id=parent_wf_id, step_id=parent_step_id,
            actor_type="role" if actor_role else "system",
            actor=actor_role or "human",
            payload={
                "delegation_id": tid,
                "title": title,
                "assignee": assignee,
                "artifact_step_id": artifact_step_id,
                "blocking_step_id": blocking_step_id,
                "lineage": delegation_lineage.lineage_label(
                    artifact_step_id, blocking_step_id),
                "reason": reason,
                "created_by": created_by,
            },
            mirror_activity=True, activity_kind="delegation",
            activity_role=actor_role or ledger.ACTIVITY_ROLE_NULL,
        )
    if commit:
        conn.commit()
    repo_catalog.invalidate_catalog()
    return get(conn, tid)

def _executing_claimed_roles(conn: sqlite3.Connection, tid: str) -> set[str]:
    """仍在执行、且持有有效 claim 的角色；重新绑定 Roster 会删除这些 claim。"""
    rows = conn.execute(
        "SELECT DISTINCT c.role_slug FROM task_role_claims c "
        "JOIN runs r ON r.task_id=c.task_id AND r.role_slug=c.role_slug "
        "WHERE c.task_id=? AND c.status IN ('working','submitted','approved') "
        f"AND r.status IN ({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)})",
        (tid, *run_status.EXECUTING_RUN_STATUSES),
    ).fetchall()
    return {r["role_slug"] for r in rows if r["role_slug"]}

def assign_roles(conn: sqlite3.Connection, tid: str, roles: list[str]) -> dict:
    """绑定任务的参与角色（团队）。全量替换 task_assignees + 重置角色工作状态。"""
    task = get(conn, tid)
    if task is None:
        raise LookupError(tid)
    executing = _executing_claimed_roles(conn, tid)
    if executing:
        raise ConflictError(
            f"task {tid} still has executing role(s) with active claims: "
            f"{', '.join(sorted(executing))}; stop their runs before reassigning roles")
    _assert_assignable(conn, roles)
    removed = set(task.get("assignees") or []) - set(roles)
    if removed:
        rows = conn.execute(
            "SELECT DISTINCT ws.role_slug FROM workflow_steps ws "
            "JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND w.status='running' "
            "AND ws.role_slug IS NOT NULL",
            (tid,)).fetchall()
        referenced = sorted(removed & {row["role_slug"] for row in rows})
        if referenced:
            raise ConflictError(
                "cannot remove roles still referenced by the running workflow: "
                + ", ".join(referenced)
                + "; revise the workflow or remove the corresponding steps first")
    if task.get("issue_board_enabled"):
        reviewers = set(task.get("reviewer_roles") or [])
        dropped = reviewers - set(roles)
        if dropped:
            raise ConflictError(
                "issue board reviewers must remain task assignees; remove them via "
                "the reviewers endpoint first: " + ", ".join(sorted(dropped)))
    now = now_iso()
    conn.execute("DELETE FROM task_assignees WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_role_claims WHERE task_id=?", (tid,))
    for a in roles:
        conn.execute("INSERT INTO task_assignees (task_id, role_slug, joined_at) VALUES (?,?,?)", (tid, a, now))
    _init_role_claims(conn, tid, roles, now)
    # 重新绑定团队时，todo 任务清空 assignee（lead），让派发的 agent 能 claim
    from .transition import update_task_fields
    update_task_fields(
        conn, tid, fields={"assignee": None}, extra_where="status='todo'",
        touch_updated_at=False)
    conn.commit()
    return get(conn, tid)

def add_assignees(conn: sqlite3.Connection, tid: str, roles: list[str]) -> dict:
    """追加任务参与角色（非破坏性，保留已有 assignees/claims）。"""
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _assert_assignable(conn, roles)
    now = now_iso()
    existing = set(t["assignees"])
    added = [r for r in dict.fromkeys(roles) if r not in existing]
    for r in added:
        conn.execute(
            "INSERT OR IGNORE INTO task_assignees (task_id, role_slug, joined_at) VALUES (?,?,?)",
            (tid, r, now),
        )
    _init_role_claims(conn, tid, added, now)
    if t.get("workspace_id"):
        from .. import workspace as workspace_service
        for r in added:
            workspace_service.add_participant(conn, t["workspace_id"], r)
    conn.commit()
    return get(conn, tid)
