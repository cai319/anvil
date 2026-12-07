"""Task queries and non-status metadata updates (#190).

Read models (``get`` / ``list_all`` / ``list_delegations``) and the metadata
PATCH path (``update``). Status transitions are owned by ``transition.py``.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ... import run_status
from ...util import ConflictError, jdumps, jloads, now_iso
from .. import delegation_lineage, knowledge, knowledge_binding, repo_catalog
from .. import task_workspace
from ._common import (TERMINAL_TASK_STATUSES, _collect_changed_paths, _denied,
                      _git_lines, _ignore_patterns, _in_scope,
                      _validate_task_repo)

def _role_claims(conn: sqlite3.Connection, tid: str) -> list[dict]:
    rows = conn.execute(
        "SELECT role_slug, status, summary, run_id, claimed_at, lease_expires_at, submitted_at, "
        "release_requested_at FROM task_role_claims WHERE task_id=? ORDER BY role_slug", (tid,)
    ).fetchall()
    return [dict(r) for r in rows]

def _role_claim(conn: sqlite3.Connection, tid: str, role: str):
    return conn.execute(
        "SELECT * FROM task_role_claims WHERE task_id=? AND role_slug=?", (tid, role)
    ).fetchone()

def _with_deps(conn: sqlite3.Connection, d: dict) -> dict:
    d["depends_on"] = [x["depends_on"] for x in conn.execute(
        "SELECT depends_on FROM task_deps WHERE task_id=?", (d["id"],))]
    d["assignees"] = [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at", (d["id"],))]
    # Roster is canonical: task_assignees, or a legacy single assignee.
    from .roster import roster_roles
    d["roster"] = roster_roles(conn, d["id"])
    d["role_claims"] = _role_claims(conn, d["id"])
    return d

def _row(r) -> dict:
    d = dict(r)
    d["tags"] = jloads(d.pop("tags_json"), [])
    d["scope_paths"] = jloads(d.pop("scope_paths_json"), [])
    d["acceptance"] = jloads(d.pop("acceptance_json"), [])
    d["plan_seed"] = jloads(d.pop("plan_seed_json", None), None)
    d["intent_brief"] = jloads(d.pop("intent_brief_json", None), None)
    if "issue_board_enabled" in d:
        d["issue_board_enabled"] = bool(d["issue_board_enabled"])
    # v1.8x canonical aliases: the task row is the requested-weight authority.
    d["requested_weight"] = d.get("workflow_weight")
    d["requested_weight_source"] = d.get("workflow_weight_source")
    d["requested_weight_reason"] = d.get("workflow_weight_reason")
    return d

def is_team_task(conn: sqlite3.Connection, tid: str) -> bool:
    row = conn.execute("SELECT 1 FROM task_assignees WHERE task_id=? LIMIT 1", (tid,)).fetchone()
    return row is not None

def is_task_participant(conn: sqlite3.Connection, tid: str, role: str) -> bool:
    """角色是否为任务参与角色：团队 assignee 或单负责人。"""
    row = conn.execute(
        "SELECT 1 FROM task_assignees WHERE task_id=? AND role_slug=? LIMIT 1", (tid, role)
    ).fetchone()
    if row is not None:
        return True
    row = conn.execute(
        "SELECT 1 FROM tasks WHERE id=? AND assignee=? LIMIT 1", (tid, role)
    ).fetchone()
    return row is not None

def _attach_dispatch_status(conn: sqlite3.Connection, tasks: list[dict]) -> None:
    """dispatch_status 是 task_dispatches 的派生视图；tasks.dispatch_status 列仅保留旧数据。"""
    if not tasks:
        return
    ids = [t["id"] for t in tasks]
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT target_task_id, status FROM task_dispatches "
        f"WHERE target_task_id IN ({placeholders}) "
        "ORDER BY updated_at DESC, rowid DESC", ids).fetchall()
    latest: dict[str, str] = {}
    for row in rows:
        latest.setdefault(row["target_task_id"], row["status"])
    for task in tasks:
        task["dispatch_status"] = latest.get(task["id"], "none")

def get(conn: sqlite3.Connection, tid: str) -> dict | None:
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    d = _row(r)
    _attach_dispatch_status(conn, [d])
    d["depends_on"] = [x["depends_on"] for x in conn.execute(
        "SELECT depends_on FROM task_deps WHERE task_id=?", (tid,))]
    d["assignees"] = [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at", (tid,))]
    # Roster is canonical: task_assignees, or a legacy single assignee.
    from .roster import roster_roles
    d["roster"] = roster_roles(conn, tid)
    d["role_claims"] = _role_claims(conn, tid)
    d["reviewer_roles"] = [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_reviewers WHERE task_id=? ORDER BY added_at, role_slug",
        (tid,)).fetchall()]
    d["board_reviewer_roles"] = list(d["reviewer_roles"])
    _attach_workspaces(conn, [d])
    ws = conn.execute(
        "SELECT source_repo, path, kind, status FROM task_workspaces WHERE task_id=?",
        (tid,)).fetchone()
    if ws is None and d.get("type") in ("dispatch", "dispatched") and d.get("parent_id"):
        owner = task_workspace.owner_task_id(conn, tid)
        ws = conn.execute(
            "SELECT source_repo, path, kind, status FROM task_workspaces WHERE task_id=?",
            (owner,)).fetchone()
    d["source_repo"] = ws["source_repo"] if ws is not None else None
    d["task_workspace"] = dict(ws) if ws is not None else None
    knowledge_binding.attach_bindings(conn, [d])
    # Derived, display-only waiting state (shared predicate, #286). Additive
    # fields; ``tasks.status`` semantics stay untouched.
    from .. import human_wait
    d.update(human_wait.task_awaiting_human(conn, d).as_fields())
    return d

def list_delegations(conn: sqlite3.Connection, parent_id: str) -> list[dict]:
    """父任务下的委派工单（含旧子任务），带父 step 与最新 run 的展示信息。

    派遣子任务由 list_dispatches 单独展示，不能混入委派列表。
    """
    if get(conn, parent_id) is None:
        raise LookupError(parent_id)
    rows = conn.execute(
        """SELECT t.*,
                  ws.title AS step_title,
                  aws.title AS artifact_step_title,
                  bws.title AS blocking_step_title,
                  r.id AS run_id, r.status AS run_status,
                  r.failure_class AS run_failure_class,
                  r.failure_message AS run_failure_message,
                  r.suspend_kind AS run_suspend_kind,
                  COALESCE(
                    (SELECT c.summary FROM task_role_claims c
                      WHERE c.task_id=t.id AND c.summary IS NOT NULL
                      ORDER BY c.submitted_at DESC LIMIT 1),
                    (SELECT json_extract(a.payload_json, '$.summary') FROM audit a
                      WHERE a.task_id=t.id AND a.action='submit'
                      ORDER BY a.id DESC LIMIT 1)
                  ) AS submitted_summary
             FROM tasks t
             LEFT JOIN workflow_steps ws
               ON ws.step_id=t.parent_step_id
              AND ws.workflow_id=(
                  SELECT w.id FROM workflows w WHERE w.task_id=t.parent_id
                  ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1)
             LEFT JOIN workflow_steps aws
               ON aws.step_id=t.artifact_step_id
              AND aws.workflow_id=(
                  SELECT w.id FROM workflows w WHERE w.task_id=t.parent_id
                  ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1)
             LEFT JOIN workflow_steps bws
               ON bws.step_id=t.blocking_step_id
              AND bws.workflow_id=(
                  SELECT w.id FROM workflows w WHERE w.task_id=t.parent_id
                  ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1)
             LEFT JOIN runs r
               ON r.id=(SELECT x.id FROM runs x WHERE x.task_id=t.id
                        ORDER BY x.started_at DESC, x.rowid DESC LIMIT 1)
            WHERE t.parent_id=?
              AND COALESCE(t.type,'') NOT IN ('dispatch','dispatched')
              AND t.archived_at IS NULL
            ORDER BY t.created_at, t.id""", (parent_id,)).fetchall()
    out: list[dict] = []
    for row in rows:
        d = dict(row)
        d["tags"] = jloads(d.pop("tags_json", "[]"), [])
        d["scope_paths"] = jloads(d.pop("scope_paths_json", "[]"), [])
        d["acceptance"] = jloads(d.pop("acceptance_json", "[]"), [])
        d["assignees"] = [x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
            (d["id"],))]
        d["lineage"] = delegation_lineage.lineage_label(
            d.get("artifact_step_id"), d.get("blocking_step_id"))
        out.append(d)
    return out

def _attach_workspaces(conn: sqlite3.Connection, tasks: list[dict]) -> list[dict]:
    """给任务附上频道引用（id/name/repo），避免前端只拿到 workspace_id。"""
    ids = {str(t["workspace_id"]) for t in tasks if t.get("workspace_id")}
    refs: dict[str, dict] = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        for row in conn.execute(
            f"SELECT id, name, repo FROM workspaces WHERE id IN ({placeholders})",
            tuple(ids),
        ).fetchall():
            refs[str(row["id"])] = dict(row)
    for t in tasks:
        t["workspace"] = refs.get(str(t.get("workspace_id") or ""))
    return tasks

def planning_conflict(conn: sqlite3.Connection, task: dict | None) -> str | None:
    """计划期锁定：human 直接改 Roster/拉起角色 run 会与 Cindy 的规划竞态。"""
    if task is None:
        return None
    if str(task.get("clarification_status") or "none") in ("in_progress", "stale"):
        return ("task is being clarified; confirm or skip the intent brief before "
                "changing assignees or starting execution")
    running = conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
        (task["id"],)).fetchone()
    if running:
        return ("task has a running workflow; use workflow steps instead of "
                "direct assign/execution")
    draft = conn.execute(
        "SELECT 1 FROM board_drafts WHERE source_task=? AND status='pending' LIMIT 1",
        (task["id"],)).fetchone()
    if draft:
        return ("task has a pending planning draft; approve or reject it "
                "before changing assignees")
    from .. import roles as roles_service

    planner = str(task.get("planner") or "")
    rows = conn.execute(
        "SELECT role_slug FROM runs WHERE task_id=? "
        f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
        (task["id"],)).fetchall()
    for row in rows:
        role = str(row["role_slug"] or "")
        if role and (role == planner or roles_service.is_onboarding(conn, role)):
            return ("task is being planned by the planner; wait for the draft "
                    "or re-dispatch")
    return None

def list_all(conn: sqlite3.Connection, status: str | None = None, assignee: str | None = None,
             workspace_id: str | None = None, type: str | None = None,
             tag: str | None = None, parent_id: str | None = None,
             include_archived: bool = False, archived_only: bool = False) -> list[dict]:
    q = "SELECT * FROM tasks"
    clauses, params = [], []
    if archived_only:
        clauses.append("archived_at IS NOT NULL")
    elif not include_archived:
        clauses.append("archived_at IS NULL")
    if status:
        clauses.append("status=?"); params.append(status)
    if assignee:
        clauses.append("assignee=?"); params.append(assignee)
    if workspace_id:
        clauses.append("workspace_id=?"); params.append(workspace_id)
    if type:
        clauses.append("type=?"); params.append(type)
    if parent_id:
        clauses.append("parent_id=?"); params.append(parent_id)
    if tag:
        # tags_json 是 JSON 数组，这里做精确元素匹配（带引号避免子串误命中）
        clauses.append("tags_json LIKE ?"); params.append(f'%"{tag}"%')
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY created_at DESC"
    tasks = [_with_deps(conn, _row(r)) for r in conn.execute(q, params)]
    _attach_dispatch_status(conn, tasks)
    _attach_workspaces(conn, tasks)
    # Batched so the lobby list path stays O(1) in queries (see human_wait).
    from .. import human_wait
    human_wait.attach_awaiting_human(conn, tasks)
    return knowledge_binding.attach_bindings(conn, tasks)

def update(conn: sqlite3.Connection, tid: str, **fields) -> dict | None:
    task = get(conn, tid)
    if task is None:
        return None
    if "repo" in fields:
        _validate_task_repo(repo=fields.get("repo"))
    if "assignee" in fields and fields.get("assignee"):
        from .create import _assert_assignable
        _assert_assignable(conn, [str(fields["assignee"])])
    if "planner" in fields and fields.get("planner"):
        from .create import _assert_planner
        _assert_planner(conn, str(fields["planner"]))
    if "assignees" in fields and fields.get("assignees"):
        from .create import _assert_assignable
        _assert_assignable(conn, [str(s) for s in fields["assignees"]])
    now = now_iso()
    json_cols = {"tags": "tags_json", "scope_paths": "scope_paths_json", "acceptance": "acceptance_json"}
    if "tags" in fields and fields["tags"] is not None:
        fields["tags"] = knowledge.normalize_tags(fields["tags"])
    board_enabled = None
    if "issue_board_enabled" in fields and fields["issue_board_enabled"] is not None:
        board_enabled = bool(fields["issue_board_enabled"])
        fields["issue_board_enabled"] = int(board_enabled)
        if board_enabled:
            fields["plan_first"] = 1
    if "status" in fields and fields["status"] is not None:
        target = getattr(fields["status"], "value", fields["status"])
        target = str(target)
        current = task["status"]
        if target == current:
            fields.pop("status")
        elif current in TERMINAL_TASK_STATUSES:
            raise ConflictError(
                f"task {tid} is {current}; terminal tasks cannot change status")
        elif target in TERMINAL_TASK_STATUSES:
            raise ConflictError(
                f"task {tid} cannot be set to {target} via PATCH; "
                "use review to complete or the terminate/reopen endpoints")
        else:
            fields["status"] = target
    assign = {}
    for k, v in fields.items():
        if v is None or v == "":
            continue
        col = json_cols.get(k, k)
        assign[col] = jdumps(v) if col in json_cols.values() else v
    new_status = assign.pop("status", None)
    if new_status is not None:
        # 状态仍只经唯一写者；这里不传 from_statuses，保持 PATCH 原有的
        # “非终态之间无 CAS” 语义。
        from .transition import transition_task
        transition_task(conn, tid, str(new_status), fields=assign, now=now)
    else:
        from .transition import update_task_fields
        update_task_fields(conn, tid, fields=assign, now=now)
    conn.commit()
    if any(field in fields for field in (
            "title", "description", "type", "repo", "scope_paths",
            "acceptance", "base_branch")):
        from .. import clarification
        clarification.mark_stale(conn, tid)
    if board_enabled:
        from .. import findings as findings_service
        findings_service.ensure_board(conn, tid)
        conn.commit()
    if "tags" in fields:
        repo_catalog.invalidate_catalog()
        task = get(conn, tid)
        if task is not None and not task.get("knowledge_repos_locked"):
            knowledge_binding.auto_bind(conn, task)
    return get(conn, tid)

def task_diff(conn: sqlite3.Connection, tid: str) -> dict:
    """任务当前改动与越界情况（design §10 tasks/{id}/diff 折叠区）。"""
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    run = conn.execute(
        "SELECT * FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1", (tid,)
    ).fetchone()
    if run is None:
        return {"task_id": tid, "run_id": None, "changed": [], "violations": [], "diff": ""}

    changed = _collect_changed_paths(conn, t, run["role_slug"], None)
    patterns = _ignore_patterns(t)
    violations = [p for p in changed if _denied(p, patterns) or not _in_scope(p, t["scope_paths"])]

    diff_text = ""
    wt = Path(run["worktree_path"]) if run["worktree_path"] else None
    if wt and wt.exists():
        diff_text = "\n".join(_git_lines(wt, ["diff"]))
        diff_text += "\n".join(_git_lines(wt, ["diff", "--cached"]))
        untracked = [p for p in changed if p]
        if untracked:
            diff_text += "\n# changed files:\n" + "\n".join(untracked)
    return {
        "task_id": tid,
        "run_id": run["id"],
        "role": run["role_slug"],
        "worktree": run["worktree_path"],
        "changed": changed,
        "violations": violations,
        "diff": diff_text.strip(),
    }

def task_config_snapshot(conn: sqlite3.Connection, tid: str) -> dict:
    """本任务最近一次 run 的冻结配置（design §10 config-snapshot）。"""
    row = conn.execute(
        "SELECT id FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1", (tid,)
    ).fetchone()
    if row is None:
        return {}
    from .. import runs as runs_service  # 惰性导入
    return {"run_id": row["id"], "snapshot": runs_service.get_snapshot(conn, row["id"])}

def add_dep(conn: sqlite3.Connection, tid: str, depends_on: list[str]) -> dict:
    for d in depends_on:
        conn.execute("INSERT OR IGNORE INTO task_deps (task_id, depends_on) VALUES (?,?)", (tid, d))
    conn.commit()
    return get(conn, tid)
