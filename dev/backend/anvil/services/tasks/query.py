"""Task queries and non-status metadata updates (#190).

Read models (``get`` / ``list_all`` / ``list_delegations``) and the metadata
PATCH path (``update``). Status transitions are owned by ``transition.py``.
"""
from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path

from ... import run_status
from ...util import ConflictError, jdumps, jloads, now_iso
from .. import delegation_lineage, knowledge, knowledge_binding, repo_catalog
from .. import remediation_read_model, task_workspace
from ._common import (NON_TERMINAL_TASK_STATUSES, TERMINAL_TASK_STATUSES,
                      _collect_changed_paths, _denied, _git_lines,
                      _ignore_patterns, _in_scope, _validate_task_repo)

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

def _chunks(values: list[str], size: int = 400):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _group_rows(conn: sqlite3.Connection, sql_prefix: str, ids: list[str], *,
                order_by: str) -> dict[str, list[sqlite3.Row]]:
    rows: dict[str, list[sqlite3.Row]] = {tid: [] for tid in ids}
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"{sql_prefix} WHERE task_id IN ({marks}) ORDER BY {order_by}",
                chunk).fetchall():
            rows.setdefault(str(row["task_id"]), []).append(row)
    return rows


def attach_list_relations(conn: sqlite3.Connection, tasks: list[dict]) -> list[dict]:
    """Attach deps / assignees / roster / claims for many tasks in batches.

    The legacy per-task ``_with_deps`` issued four statements per task; the
    lobby read model must stay O(1) in SQL as the task count grows.
    """
    if not tasks:
        return tasks
    ids = [str(t["id"]) for t in tasks]
    deps = _group_rows(
        conn, "SELECT task_id, depends_on FROM task_deps", ids,
        order_by="task_id, depends_on")
    assignees = _group_rows(
        conn, "SELECT task_id, role_slug FROM task_assignees", ids,
        order_by="task_id, joined_at, role_slug")
    claims = _group_rows(
        conn,
        "SELECT task_id, role_slug, status, summary, run_id, claimed_at, "
        "lease_expires_at, submitted_at, release_requested_at "
        "FROM task_role_claims",
        ids, order_by="task_id, role_slug")
    for task in tasks:
        tid = str(task["id"])
        task["depends_on"] = [str(r["depends_on"]) for r in deps.get(tid, [])]
        task_assignees = [str(r["role_slug"]) for r in assignees.get(tid, [])]
        task["assignees"] = task_assignees
        # Roster is canonical: task_assignees, or a legacy single assignee.
        task["roster"] = task_assignees or (
            [str(task["assignee"])] if task.get("assignee") else [])
        task["role_claims"] = [
            {key: row[key] for key in (
                "role_slug", "status", "summary", "run_id", "claimed_at",
                "lease_expires_at", "submitted_at", "release_requested_at")}
            for row in claims.get(tid, [])
        ]
    return tasks


def attach_planning_active(conn: sqlite3.Connection, tasks: list[dict]) -> list[dict]:
    """Batch ``planning_active`` flags (active planner run or pending draft)."""
    if not tasks:
        return tasks
    ids = [str(t["id"]) for t in tasks]
    planning: set[str] = set()
    from .. import roles as roles_service
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT DISTINCT r.task_id FROM runs r
                JOIN tasks t ON t.id = r.task_id
                WHERE r.task_id IN ({marks})
                  AND r.status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})
                  AND (r.role_slug = t.planner OR r.role_slug = ?)""",
            (*chunk, roles_service.ONBOARDING_SLUG),
        ).fetchall()
        planning.update(str(r["task_id"]) for r in rows)
        rows = conn.execute(
            f"""SELECT DISTINCT source_task FROM board_drafts
                WHERE source_task IN ({marks}) AND status='pending'""",
            chunk,
        ).fetchall()
        planning.update(str(r["source_task"]) for r in rows)
    for task in tasks:
        task["planning_active"] = str(task["id"]) in planning
    return tasks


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
    from .. import wait_catalog
    d.update(wait_catalog.task_awaiting_human(conn, d).as_fields())
    remediation_read_model.attach_task_fields(conn, [d])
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
    # Keep legacy GET /tasks tie order stable on equal timestamps (rowid /
    # insertion order) even when SQLite picks the additive #449 list indexes.
    q += " ORDER BY created_at DESC, rowid ASC"
    tasks = [_row(r) for r in conn.execute(q, params)]
    attach_list_relations(conn, tasks)
    attach_planning_active(conn, tasks)
    _attach_dispatch_status(conn, tasks)
    _attach_workspaces(conn, tasks)
    # Batched so the lobby list path stays O(1) in queries (see human_wait).
    from .. import wait_catalog
    wait_catalog.attach_awaiting_human(conn, tasks)
    remediation_read_model.attach_task_fields(conn, tasks)
    return knowledge_binding.attach_bindings(conn, tasks)


# Compact task-list projection (#449): enough for lobby cards and status
# summaries while dropping description/intent brief/acceptance/knowledge data.
_TASK_LIST_COLUMNS = (
    "id", "title", "type", "status", "priority", "tags_json", "repo",
    "workspace_id", "assignee", "planner", "workflow_weight",
    "workflow_weight_source", "workflow_weight_reason", "clarification_status",
    "claimed_at", "lease_expires_at", "parent_id", "parent_step_id",
    "source_task_id", "source_cycle_key", "source_step_id",
    "source_workflow_id", "dispatch_status", "due_at", "issue_board_enabled",
    "created_at", "updated_at", "archived_at",
)
_TASK_LIST_SCOPES = ("active", "history", "all", "archived")


def _encode_task_cursor(created_at: str, tid: str) -> str:
    raw = json.dumps(
        {"created_at": created_at, "id": tid},
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_task_cursor(cursor: str) -> tuple[str, str]:
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("invalid task list cursor")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(
            padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - malformed client input
        raise ValueError("invalid task list cursor") from exc
    if not isinstance(data, dict):
        raise ValueError("invalid task list cursor")
    created_at = data.get("created_at")
    tid = data.get("id")
    if not isinstance(created_at, str) or not created_at             or not isinstance(tid, str) or not tid:
        raise ValueError("invalid task list cursor")
    return created_at, tid


def _parse_status_filter(status: str | None) -> list[str]:
    if status is None:
        return []
    values = [part.strip() for part in str(status).split(",") if part.strip()]
    from ...status_vocab import TASK_STATUSES
    allowed = set(TASK_STATUSES)
    invalid = [value for value in values if value not in allowed]
    if invalid:
        raise ValueError(f"invalid task status: {', '.join(invalid)}")
    return list(dict.fromkeys(values))


def _resolve_task_scope(scope: str | None, statuses: list[str], *,
                        include_archived: bool, archived_only: bool) -> str:
    if scope is not None:
        resolved = str(scope)
        if resolved not in _TASK_LIST_SCOPES:
            raise ValueError(f"invalid task list scope: {scope}")
        return resolved
    if archived_only:
        return "all"
    if include_archived:
        return "all"
    if statuses and any(s in TERMINAL_TASK_STATUSES for s in statuses):
        return "all"
    return "active"


def _compact_row(row) -> dict:
    d = dict(row)
    d["tags"] = jloads(d.pop("tags_json", "[]"), [])
    if "issue_board_enabled" in d:
        d["issue_board_enabled"] = bool(d["issue_board_enabled"])
    d["requested_weight"] = d.get("workflow_weight")
    d["requested_weight_source"] = d.get("workflow_weight_source")
    d["requested_weight_reason"] = d.get("workflow_weight_reason")
    return d


def list_page(conn: sqlite3.Connection, *, status: str | None = None,
              assignee: str | None = None, workspace_id: str | None = None,
              type: str | None = None, tag: str | None = None,
              parent_id: str | None = None, scope: str | None = None,
              include_archived: bool = False, archived_only: bool = False,
              limit: int = 50, cursor: str | None = None,
              extra_clause: str | None = None,
              extra_params: tuple | list = ()) -> dict:
    """Cursor-paginated compact task list (#449).

    Defaults to the active lobby window (unarchived ``todo/in_progress/
    in_review``); ``scope=history`` returns unarchived done/closed tasks and
    ``scope=archived`` the archived view. Ordering is ``created_at DESC,
    id DESC`` so the opaque cursor never repeats or skips a row.
    """
    try:
        size = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        size = 50
    statuses = _parse_status_filter(status)
    resolved_scope = _resolve_task_scope(
        scope, statuses, include_archived=include_archived,
        archived_only=archived_only)
    cursor_pair = _decode_task_cursor(cursor) if cursor is not None else None

    clauses: list[str] = []
    params: list = []
    if archived_only or resolved_scope == "archived":
        clauses.append("t.archived_at IS NOT NULL")
    elif not include_archived:
        clauses.append("t.archived_at IS NULL")
    if resolved_scope == "active":
        marks = ",".join("?" for _ in NON_TERMINAL_TASK_STATUSES)
        clauses.append(f"t.status IN ({marks})")
        params.extend(NON_TERMINAL_TASK_STATUSES)
    elif resolved_scope == "history":
        marks = ",".join("?" for _ in TERMINAL_TASK_STATUSES)
        clauses.append(f"t.status IN ({marks})")
        params.extend(TERMINAL_TASK_STATUSES)
    if statuses:
        marks = ",".join("?" for _ in statuses)
        clauses.append(f"t.status IN ({marks})")
        params.extend(statuses)
    if assignee:
        clauses.append("t.assignee=?"); params.append(assignee)
    if workspace_id:
        clauses.append("t.workspace_id=?"); params.append(workspace_id)
    if type:
        clauses.append("t.type=?"); params.append(type)
    if parent_id:
        clauses.append("t.parent_id=?"); params.append(parent_id)
    if tag:
        clauses.append("t.tags_json LIKE ?"); params.append(f'%"{tag}"%')
    if extra_clause:
        clauses.append(f"({extra_clause})")
        params.extend(extra_params)

    base_where = " AND ".join(clauses) if clauses else "1=1"
    total = int(conn.execute(
        f"SELECT COUNT(*) AS n FROM tasks t WHERE {base_where}",
        params).fetchone()["n"])

    page_clauses = list(clauses)
    page_params = list(params)
    if cursor_pair is not None:
        cursor_created, cursor_id = cursor_pair
        page_clauses.append(
            "(t.created_at < ? OR (t.created_at = ? AND t.id < ?))")
        page_params.extend([cursor_created, cursor_created, cursor_id])
    page_where = " AND ".join(page_clauses) if page_clauses else "1=1"
    selected = ", ".join(
        f"t.{column}" if column != "id" else "t.id"
        for column in _TASK_LIST_COLUMNS)
    rows = conn.execute(
        f"SELECT {selected} FROM tasks t WHERE {page_where} "
        "ORDER BY t.created_at DESC, t.id DESC LIMIT ?",
        (*page_params, size + 1)).fetchall()
    has_more = len(rows) > size
    page_rows = rows[:size]
    tasks = [_compact_row(row) for row in page_rows]
    attach_list_relations(conn, tasks)
    attach_planning_active(conn, tasks)
    _attach_dispatch_status(conn, tasks)
    _attach_workspaces(conn, tasks)
    from .. import wait_catalog
    wait_catalog.attach_awaiting_human(conn, tasks)
    remediation_read_model.attach_task_fields(conn, tasks)
    next_cursor = None
    if has_more and page_rows:
        oldest = page_rows[-1]
        next_cursor = _encode_task_cursor(
            str(oldest["created_at"]), str(oldest["id"]))
    return {
        "items": tasks,
        "next_cursor": next_cursor,
        "has_more": has_more,
        "total": total,
    }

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
