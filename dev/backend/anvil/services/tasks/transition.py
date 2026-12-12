"""Task state transitions and lifecycle mutations (#190).

``transition_task`` is the single writer of ``tasks.status``: every status
change in this package goes through its ``from_statuses`` CAS. Claim / submit
/ review / cancel / reopen / archive / delete and the delegation review path
live here.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from ... import config, run_status
from ...util import ConflictError, jdumps, jloads, now_iso
from .. import governance, ledger, slice_decisions, task_workspace
from ..mention_intent import MentionContext
from .. import wake as wake_service
from ._common import (LEASE_SECONDS, NON_TERMINAL_TASK_STATUSES,
                      TERMINAL_TASK_STATUSES, _audit, _collect_changed_paths,
                      _denied, _ignore_patterns, _in_scope)
from .query import _role_claim, get
from .timeline import mention, notify_downstream

logger = logging.getLogger("anvil.tasks.transition")


def _completion_key(conn: sqlite3.Connection, tid: str, prefix: str) -> str:
    """Stable key for one terminal event: prefix + persisted ``updated_at``.

    The transition already wrote ``tasks.updated_at`` for this event, so a
    duplicate hook invocation (or a retry in the same event) derives the same
    key and cannot create a second row. Never reads audit.review/audit.submit.
    """
    row = conn.execute(
        "SELECT updated_at FROM tasks WHERE id=?", (tid,)).fetchone()
    stamp = (row["updated_at"] if row is not None else None) or now_iso()
    return f"{prefix}:{tid}:{stamp}"


def _record_role_evaluation(conn: sqlite3.Connection, tid: str, *,
                            completion_key: str,
                            terminal_status: str,
                            commit: bool = True) -> None:
    """Best-effort shadow evaluation at a terminal seam.

    Never raises: a scoring failure must not block completion or change task
    state. ``completion_key`` is explicit per terminal event; this helper never
    falls back to an audit.review/audit.submit event. ``commit=False`` stages
    the rows in the caller's transaction for callers that own the commit
    boundary.
    """
    try:
        from .. import role_evaluation
        role_evaluation.evaluate_task(
            conn, tid, completion_key=completion_key,
            terminal_status=terminal_status, commit=commit)
    except Exception:  # noqa: BLE001 —— 评分失败不影响任务完成
        logger.exception(
            "role evaluation failed task=%s key=%s", tid, completion_key)


def run_pending_role_evaluations(conn: sqlite3.Connection,
                                 pending: list[dict] | None) -> None:
    """Evaluate deferred terminal events after the caller's commit boundary.

    Used by the multi-task reconcile repair path: the repair commits the whole
    closeout batch first, then this runs each evaluation independently. A
    scoring failure is isolated per event and never touches committed state.
    """
    for item in pending or ():
        _record_role_evaluation(
            conn, str(item["task_id"]),
            completion_key=str(item["completion_key"]),
            terminal_status=str(item.get("terminal_status") or "closed"))


def _assert_can_terminate(t: dict) -> None:
    if t["status"] not in NON_TERMINAL_TASK_STATUSES:
        raise ConflictError(
            f"task {t['id']} is {t['status']}; only todo/in_progress/in_review "
            "can be manually terminated")

def _assert_can_reopen(t: dict) -> None:
    if t["status"] != "closed":
        raise ConflictError(
            f"task {t['id']} is {t['status']}; only a terminated task can be reopened")

def _assert_not_terminal(t: dict, action: str) -> None:
    if t["status"] in TERMINAL_TASK_STATUSES:
        raise ConflictError(f"task {t['id']} is {t['status']}; cannot {action}")

_TASK_COLUMN_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _write_task(
    conn: sqlite3.Connection,
    tid: str | None,
    *,
    new_status: str | None = None,
    fields: dict[str, object] | None = None,
    raw_sets: list[tuple[str, object]] | None = None,
    extra_where: str | None = None,
    extra_params: tuple | list = (),
    now: str | None = None,
    touch_updated_at: bool = True,
    from_statuses: tuple[str, ...] | list[str] | None = None,
) -> int:
    """Shared ``UPDATE tasks`` builder; the single runtime writer seam.

    ``tasks.status`` is only accepted through ``new_status`` so callers cannot
    smuggle a second status writer through ``fields``. ``raw_sets`` are
    internal-only SQL fragments (for example ``COALESCE``); a fragment may omit
    ``?`` when it needs no bound value.
    """
    sets: list[str] = []
    params: list[object] = []
    if new_status is not None:
        sets.append("status=?")
        params.append(new_status)
    for key, value in (fields or {}).items():
        if key == "status":
            raise ValueError("status is owned by transition_task")
        if not _TASK_COLUMN_RE.match(key):
            raise ValueError(f"invalid task column: {key!r}")
        sets.append(f"{key}=?")
        params.append(value)
    # 少数迁移需要保留 SQL 表达式（如 COALESCE）；赋值片段只允许内部代码传入。
    for assignment, value in (raw_sets or []):
        sets.append(assignment)
        if "?" in assignment:
            params.append(value)
    if touch_updated_at:
        sets.append("updated_at=?")
        params.append(now or now_iso())
    if not sets:  # pragma: no cover - callers always update something
        raise ValueError("nothing to update")
    if tid is None:
        if not extra_where:
            raise ValueError("bulk task update requires extra_where")
        sql = f"UPDATE tasks SET {', '.join(sets)} WHERE 1=1"
    else:
        sql = f"UPDATE tasks SET {', '.join(sets)} WHERE id=?"
        params.append(tid)
    if from_statuses is not None and bool(
            getattr(config, "STRICT_STATE_CAS", True)):
        allowed = tuple(from_statuses)
        if allowed:
            sql += " AND status IN (" + ",".join("?" * len(allowed)) + ")"
            params.extend(allowed)
        else:
            sql += " AND 0"
    if extra_where:
        sql += f" AND ({extra_where})"
        params.extend(extra_params)
    return conn.execute(sql, params).rowcount


def transition_task(
    conn: sqlite3.Connection,
    tid: str,
    new_status: str,
    *,
    from_statuses: tuple[str, ...] | list[str] | None = None,
    fields: dict[str, object] | None = None,
    raw_sets: list[tuple[str, object]] | None = None,
    extra_where: str | None = None,
    extra_params: tuple | list = (),
    now: str | None = None,
) -> bool:
    """任务状态的唯一写入点（CAS）。

    只负责 `tasks.status` 与附加列；mention/wake/audit/run 收尾等副作用仍由调用方执行。
    `from_statuses` 为空表示不做状态约束；空列表表示永不命中（防御式）。
    v1.70 回滚开关 ``config.STRICT_STATE_CAS=False`` 会忽略 ``from_statuses``
    （仅用于排障；默认开启）。
    """
    return _write_task(
        conn, tid, new_status=new_status, fields=fields, raw_sets=raw_sets,
        extra_where=extra_where, extra_params=extra_params, now=now,
        touch_updated_at=True, from_statuses=from_statuses) == 1


def update_task_fields(
    conn: sqlite3.Connection,
    tid: str | None,
    *,
    fields: dict[str, object] | None = None,
    raw_sets: list[tuple[str, object]] | None = None,
    extra_where: str | None = None,
    extra_params: tuple | list = (),
    now: str | None = None,
    touch_updated_at: bool = True,
) -> int:
    """Canonical non-status writer for ``tasks`` metadata; returns rowcount.

    Every runtime ``UPDATE tasks`` outside this module goes through this helper
    (or ``transition_task`` for status), so the writer manifest has exactly one
    task-row writer. Callers keep owning transaction boundaries and side
    effects; this function never commits.
    """
    return _write_task(
        conn, tid, fields=fields, raw_sets=raw_sets,
        extra_where=extra_where, extra_params=extra_params, now=now,
        touch_updated_at=touch_updated_at)


def _active_run_for_role(conn: sqlite3.Connection, tid: str, role: str):
    return conn.execute(
        "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
        f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)}) "
        "ORDER BY started_at DESC LIMIT 1",
        (tid, role),
    ).fetchone()

def _complete_runs(conn: sqlite3.Connection, tid: str, role: str | None = None) -> None:
    """角色贡献已提交或任务收口时，结束对应 run（不再参与 monitor）。"""
    from .. import runs as runs_service  # 惰性导入避免循环
    if role:
        rows = conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
            f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (tid, role)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND status NOT IN "
            f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (tid,),
        ).fetchall()
    for r in rows:
        runs_service.set_status(
            conn, r["id"], "completed", ended_at=now_iso(),
            from_statuses=run_status.ACTIVE_RUN_STATUSES)

def _team_all_submitted(conn: sqlite3.Connection, tid: str, assignees: list[str]) -> bool:
    if not assignees:
        return False
    rows = conn.execute(
        "SELECT role_slug, status FROM task_role_claims WHERE task_id=?", (tid,)
    ).fetchall()
    statuses = {r["role_slug"]: r["status"] for r in rows}
    return all(statuses.get(a) in ("submitted", "approved") for a in assignees)

def claim(conn: sqlite3.Connection, tid: str, role: str,
          paths: list[str] | None = None,
          work_class: str | None = None) -> dict:
    """认领任务。单负责人任务保持排他；多角色任务允许每个参与角色并行认领。

    ``work_class``（#306）缺省按 execution；委派 closeout 有明确信号时可安全
    推断为 closeout。工作类别只影响额度判定，不改变认领状态机。
    """
    from .. import dispatch_policy
    from .. import roles as roles_service
    if roles_service.is_onboarding(conn, role):
        raise ConflictError("onboarding assistant cannot claim tasks")
    conn.execute("BEGIN IMMEDIATE")
    try:
        t = get(conn, tid)
        if t is None:
            raise LookupError(tid)
        _assert_claimable(conn, t)
        resolved_class = governance.resolve_work_class(conn, t, work_class)
        governance.check_claim_allowed(conn, t, role, work_class=resolved_class)
        # #303: manual claim and the scheduler tick share one dispatch decision
        # surface. Shadow mode (flag off) only audits; it must not change the
        # existing claim result or error text.
        decision = dispatch_policy.evaluate(conn, t, role)
        if not decision.allows_dispatch() and config.DISPATCH_CIRCUIT_BREAKER:
            # #305: structured denial (outcome/scope/backoff_until/
            # consecutive_failures/reason/evidence) plus a readable message.
            raise dispatch_policy.DispatchBlockedError(decision)
        lease = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat()
        now = now_iso()
        if t["assignees"]:
            # 团队任务：每个 task_assignees 角色独立认领，互不排斥。
            if role not in t["assignees"]:
                raise ConflictError(f"role {role} is not an assignee of task {tid}")
            if t["status"] not in ("todo", "in_progress"):
                raise ConflictError(f"task {tid} is {t['status']}, cannot claim")
            existing = _role_claim(conn, tid, role)
            if existing and existing["status"] in ("submitted", "approved"):
                raise ConflictError(f"role {role} already submitted task {tid}")
            run = _active_run_for_role(conn, tid, role)
            conn.execute(
                "INSERT INTO task_role_claims (task_id, role_slug, status, run_id, claimed_at, "
                "lease_expires_at, updated_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(task_id, role_slug) DO UPDATE SET status='working', "
                "run_id=excluded.run_id, claimed_at=excluded.claimed_at, "
                "lease_expires_at=excluded.lease_expires_at, submitted_at=NULL, summary=NULL, "
                "updated_at=excluded.updated_at",
                (tid, role, "working", run["id"] if run else None, now, lease, now),
            )
            transition_task(
                conn, tid, "in_progress",
                raw_sets=[
                    ("assignee=COALESCE(NULLIF(assignee,''), ?)", role),
                    ("claimed_at=COALESCE(claimed_at, ?)", now),
                ],
                fields={"lease_expires_at": lease},
                now=now)
        else:
            claimed = transition_task(
                conn, tid, "in_progress",
                from_statuses=("todo",),
                fields={"assignee": role, "claimed_at": now, "lease_expires_at": lease},
                extra_where="(assignee IS NULL OR assignee = '' OR assignee = ?)",
                extra_params=(role,), now=now,
            )
            if not claimed:
                if t["status"] not in ("todo", "in_progress"):
                    raise ConflictError(f"task {tid} is {t['status']}, cannot claim")
                owner = t.get("assignee") or ""
                if owner and owner != role:
                    raise ConflictError(
                        f"task {tid} is {t['status']} and exclusively claimed by {owner}; "
                        f"ask {owner} to `anvil task unclaim {tid}` or add you as a team "
                        f"assignee before claiming")
                raise ConflictError(f"task {tid} is not claimable (already claimed or not todo)")
            # 单负责人任务同样记录 claim，保证释放/提交/评审状态与团队任务一致。
            run = _active_run_for_role(conn, tid, role)
            conn.execute(
                "INSERT INTO task_role_claims (task_id, role_slug, status, run_id, claimed_at, "
                "lease_expires_at, updated_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(task_id, role_slug) DO UPDATE SET status='working', "
                "run_id=excluded.run_id, claimed_at=excluded.claimed_at, "
                "lease_expires_at=excluded.lease_expires_at, submitted_at=NULL, summary=NULL, "
                "release_requested_at=NULL, updated_at=excluded.updated_at",
                (tid, role, "working", run["id"] if run else None, now, lease, now),
            )
        _audit(conn, role, tid, "claim", {
            "paths": paths, "team": bool(t["assignees"]),
            "work_class": resolved_class,
        })
    except dispatch_policy.DispatchBlockedError as exc:
        # The claim transaction rolled back; persist the enforcement decision
        # separately so operators can see why the claim was denied.
        conn.rollback()
        _audit(conn, role, tid, "dispatch.enforced",
               {"surface": "claim", **exc.as_dict()})
        conn.commit()
        raise
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return get(conn, tid)

def _executing_roles(conn: sqlite3.Connection, tid: str) -> set[str]:
    """本任务上仍在执行的角色的 run；这些角色不能立即释放 claim。"""
    rows = conn.execute(
        "SELECT DISTINCT role_slug FROM runs WHERE task_id=? "
        f"AND status IN ({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)})",
        (tid, *run_status.EXECUTING_RUN_STATUSES),
    ).fetchall()
    return {r["role_slug"] for r in rows if r["role_slug"]}

def _reconcile_after_release(conn: sqlite3.Connection, tid: str, now: str,
                             released_roles: set[str]) -> None:
    """释放若干 claim 后，按剩余 working claim 维护任务负责人/状态。"""
    active = conn.execute(
        "SELECT role_slug FROM task_role_claims WHERE task_id=? AND status='working' "
        "ORDER BY claimed_at, role_slug LIMIT 1", (tid,)
    ).fetchone()
    task_row = conn.execute(
        "SELECT assignee, status FROM tasks WHERE id=?", (tid,)).fetchone()
    if task_row is None or task_row["status"] != "in_progress":
        return
    if active:
        assignee = task_row["assignee"]
        if not assignee or assignee in released_roles:
            assignee = active["role_slug"]
        conn.execute(
            "UPDATE tasks SET assignee=?, lease_expires_at=?, updated_at=? WHERE id=?",
            (assignee, now, now, tid),
        )
        return
    transition_task(
        conn, tid, "todo",
        fields={"assignee": None, "claimed_at": None, "lease_expires_at": None},
        now=now,
    )

def _release_or_defer_claims(conn: sqlite3.Connection, tid: str, role: str | None,
                             team: bool, now: str) -> tuple[list[str], list[str]]:
    """释放 claim；仍有执行中 run 的角色只登记延迟释放请求。"""
    role_specific = bool(team) and bool(role) and role != "human"
    if role_specific:
        rows = conn.execute(
            "SELECT role_slug, status FROM task_role_claims "
            "WHERE task_id=? AND role_slug=? AND status IN ('pending','working')",
            (tid, role),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT role_slug, status FROM task_role_claims "
            "WHERE task_id=? AND status IN ('pending','working')", (tid,)
        ).fetchall()

    executing = _executing_roles(conn, tid)
    released: list[str] = []
    deferred: list[str] = []
    for row in rows:
        slug = row["role_slug"]
        if slug in executing:
            conn.execute(
                "UPDATE task_role_claims SET release_requested_at=COALESCE(release_requested_at, ?), "
                "updated_at=? WHERE task_id=? AND role_slug=? AND status IN ('pending','working')",
                (now, now, tid, slug),
            )
            deferred.append(slug)
            continue
        conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, "
            "submitted_at=NULL, release_requested_at=NULL, updated_at=? "
            "WHERE task_id=? AND role_slug=? AND status IN ('pending','working')",
            (now, tid, slug),
        )
        released.append(slug)
    return released, deferred

def unclaim(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    """放弃任务认领。

    角色仍在执行本任务（run 处于 created/projecting/running）时不能立即释放
    claim，否则会出现“claim=released、角色仍在该 slice 执行”的矛盾状态。
    此时只登记 release_requested_at，等 run 结束后由调度器释放。
    """
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _assert_not_terminal(t, "unclaim")
    now = now_iso()

    # 团队任务由具体角色释放时只影响该角色；human/单负责人任务释放整体认领。
    released, deferred = _release_or_defer_claims(
        conn, tid, role, bool(t["assignees"]), now)

    _reconcile_after_release(conn, tid, now, set(released))
    _audit(conn, role, tid, "unclaim", {
        "released": sorted(released),
        "deferred": sorted(deferred),
    })
    conn.commit()
    return get(conn, tid)

def process_release_requests(conn: sqlite3.Connection) -> list[dict]:
    """执行已登记的延迟释放：对应角色没有活跃执行 run 后把 claim 置 released。"""
    rows = conn.execute(
        "SELECT task_id, role_slug FROM task_role_claims "
        "WHERE release_requested_at IS NOT NULL ORDER BY task_id, role_slug"
    ).fetchall()
    done: list[dict] = []
    by_task: dict[str, set[str]] = {}
    now = now_iso()
    for row in rows:
        tid, slug = row["task_id"], row["role_slug"]
        if slug in _executing_roles(conn, tid):
            continue
        cur = conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, "
            "submitted_at=NULL, release_requested_at=NULL, updated_at=? "
            "WHERE task_id=? AND role_slug=? AND status='working'",
            (now, tid, slug),
        )
        if cur.rowcount == 0:
            # 已 submitted/approved 或已 released：请求失效，不再延迟。
            conn.execute(
                "UPDATE task_role_claims SET release_requested_at=NULL, updated_at=? "
                "WHERE task_id=? AND role_slug=?", (now, tid, slug))
            continue
        by_task.setdefault(tid, set()).add(slug)
        done.append({"task_id": tid, "role_slug": slug})
        _audit(conn, slug, tid, "unclaim", {"released": [slug], "deferred": True})
    for tid, roles in by_task.items():
        _reconcile_after_release(conn, tid, now, roles)
    conn.commit()
    return done

def heartbeat(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    lease = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat()
    conn.execute("UPDATE tasks SET lease_expires_at=?, updated_at=? WHERE id=?", (lease, now_iso(), tid))
    if role:
        conn.execute(
            "UPDATE task_role_claims SET lease_expires_at=?, updated_at=? "
            "WHERE task_id=? AND role_slug=? AND status='working'",
            (lease, now_iso(), tid, role),
        )
    _audit(conn, role, tid, "heartbeat")
    conn.commit()
    return get(conn, tid)

def submit(conn: sqlite3.Connection, tid: str, *, summary: str | None = None,
           branch: str | None = None, changed_paths: list[str] | None = None,
           role: str | None = None,
           force_terminate_workflow: bool = False) -> dict:
    from .. import workflow as workflow_service
    # 与 create_workflow/finalize 共用 task 生命周期锁：人工强制收口后，新的
    # workflow 不能在“已终止旧 workflow、尚未写 in_review”的窗口里启动。
    with workflow_service.workflow_lifecycle_lock(
            conn, tid, required=True, wait_seconds=2.0):
        return _submit_locked(
            conn, tid, summary=summary, branch=branch,
            changed_paths=changed_paths, role=role,
            force_terminate_workflow=force_terminate_workflow)

def _submit_locked(conn: sqlite3.Connection, tid: str, *, summary: str | None = None,
                   branch: str | None = None, changed_paths: list[str] | None = None,
                   role: str | None = None,
                   force_terminate_workflow: bool = False) -> dict:
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _assert_submittable(conn, t)
    running_workflow = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    if running_workflow is not None:
        if not force_terminate_workflow or role not in (None, "human"):
            raise ConflictError(
                f"task {tid} has a running workflow {running_workflow['id']}; "
                "use workflow step submit, or terminate the workflow first")
        from .. import workflow as workflow_service
        workflow_service.terminate_running_workflows(
            conn, tid, "人工强制收口并提交任务评审")
    # 三交集之一：角色对 repo 无写权限 → 拒（scope ∩ role access ∩ .anvilignore）
    if not governance.role_can_write(conn, role, t["repo"]):
        raise ConflictError(f"role {role} has no write access to repo {t['repo']}")
    # 硬防线（§4.3）：不只信 Agent 自报的 changed_paths，尽量从 worktree/分支真实计算。
    changed = _collect_changed_paths(conn, t, role, changed_paths)
    # v1.62 #13：提交时记录 numstat 增删行数，供运行上限与审计使用。
    from .. import run_caps
    diff_stats = run_caps.collect_numstat(
        conn, tid, role, changed, base_branch=t.get("base_branch"))
    diff_record = {key: diff_stats[key] for key in ("added", "deleted", "total", "source")}
    patterns = _ignore_patterns(t)
    if changed:
        for p in changed:
            if _denied(p, patterns) or not _in_scope(p, t["scope_paths"]):
                raise ConflictError(f"path '{p}' out of scope or denied")
    if t["status"] != "in_progress":
        raise ConflictError(f"task {tid} is {t['status']}, expected in_progress to submit")

    now = now_iso()
    # 派遣子任务：角色提交即完成，不进入人工评审。
    if t.get("type") in ("dispatch", "dispatched"):
        if role and t.get("assignee") and role != t["assignee"]:
            raise ConflictError(
                f"task {tid} is assigned to {t['assignee']}, not {role}")
        if role:
            claim = _role_claim(conn, tid, role)
            if claim is not None:
                conn.execute(
                    "UPDATE task_role_claims SET status='approved', summary=?, "
                    "submitted_at=COALESCE(submitted_at, ?), lease_expires_at=NULL, "
                    "updated_at=? WHERE task_id=? AND role_slug=?",
                    (summary, now, now, tid, role))
        if not transition_task(
                conn, tid, "done",
                from_statuses=("in_progress",),
                fields={"lease_expires_at": None, "review_rejected_at": None},
                now=now):
            raise ConflictError(
                f"task {tid} state changed; refresh before submitting")
        _complete_runs(conn, tid, role)
        _audit(conn, role, tid, "submit", {
            "summary": summary, "branch": branch, "changed_paths": changed,
            "reported_paths": changed_paths, "diff_stats": diff_record,
            "final": True, "dispatch": True,
        })
        conn.commit()
        try:
            from .. import dispatch as dispatch_service
            dispatch_service.on_task_done(conn, tid)
        except Exception:  # noqa: BLE001 —— 回切/回流失败不阻断任务完成
            pass
        try:
            from .. import rsi as rsi_service
            rsi_service.observe_task_done(
                conn, tid, source="dispatch_submit", trigger="task_done",
                actor=role)
        except Exception:  # noqa: BLE001 —— RSI 观测失败不影响任务完成
            pass
        # Explicit evaluation boundary: stage the shadow rows, then commit once.
        _record_role_evaluation(
            conn, tid,
            completion_key=_completion_key(conn, tid, "dispatch"),
            terminal_status="done", commit=False)
        conn.commit()
        return get(conn, tid)  # type: ignore[return-value]
    if t["assignees"]:
        # 团队任务：每个角色独立提交；全部参与角色提交后才进入任务级评审。
        # 人类（Web 共享 token 的 role="human" 或 role=None）不是团队角色，
        # 提交即强制收口：把尚未提交的角色 claim 标记为 submitted 后进入任务级评审。
        force_finalize = role is None or role == "human"
        if not force_finalize:
            if role not in t["assignees"]:
                raise ConflictError(f"role {role} is not an assignee of task {tid}")
            claim = _role_claim(conn, tid, role)
            if claim is None or claim["status"] not in ("working", "claimed"):
                raise ConflictError(f"role {role} has not claimed task {tid}")
            conn.execute(
                "UPDATE task_role_claims SET status='submitted', summary=?, submitted_at=?, "
                "lease_expires_at=NULL, updated_at=? WHERE task_id=? AND role_slug=?",
                (summary, now, now, tid, role),
            )
            _complete_runs(conn, tid, role)
        if force_finalize:
            conn.execute(
                "UPDATE task_role_claims SET status='submitted', "
                "submitted_at=COALESCE(submitted_at, ?), lease_expires_at=NULL, updated_at=? "
                "WHERE task_id=? AND status IN ('pending','working')", (now, now, tid)
            )
        if not force_finalize and not _team_all_submitted(conn, tid, t["assignees"]):
            _audit(conn, role, tid, "submit", {"summary": summary, "branch": branch,
                                               "changed_paths": changed,
                                               "reported_paths": changed_paths,
                                               "diff_stats": diff_record,
                                               "partial": True})
            conn.commit()
            return get(conn, tid)  # type: ignore[return-value]

        # 全部提交（或人工收口）→ 任务进入评审
        if not transition_task(
                conn, tid, "in_review",
                from_statuses=("in_progress",),
                fields={"lease_expires_at": None, "review_rejected_at": None},
                now=now):
            raise ConflictError(
                f"task {tid} state changed; refresh before submitting")
        _complete_runs(conn, tid)
        if not _notify_delegator(conn, t, role, summary=summary):
            from .. import roles as roles_service
            names = []
            for slug in t["assignees"]:
                info = roles_service.get(conn, slug) or {}
                names.append(info.get("display_name") or slug)
            who = "、".join(names) or "负责角色"
            mention(conn, tid, role or "system", "human",
                    f"任务「{t.get('title') or tid}」的{who}已全部提交。"
                    "请打开任务会话核对各角色的提交摘要与交付件清单，然后通过或驳回；"
                    "驳回时请写明具体修改要求。",
                    context=MentionContext.REVIEW_REQUESTED)
        _audit(conn, role, tid, "submit", {"summary": summary, "branch": branch,
                                           "changed_paths": changed,
                                           "reported_paths": changed_paths,
                                           "diff_stats": diff_record,
                                           "final": True})
        conn.commit()
        return get(conn, tid)  # type: ignore[return-value]

    if not transition_task(
            conn, tid, "in_review",
            from_statuses=("in_progress",),
            fields={"review_rejected_at": None},
            now=now):
        raise ConflictError(
            f"task {tid} state changed; refresh before submitting")
    conn.execute(
        "UPDATE task_role_claims SET status='submitted', summary=?, submitted_at=?, "
        "lease_expires_at=NULL, updated_at=? WHERE task_id=? AND status IN ('pending','working')",
        (summary, now, now, tid),
    )
    _notify_delegator(conn, t, role, summary=summary)
    _audit(conn, role, tid, "submit", {"summary": summary, "branch": branch,
                                       "changed_paths": changed,
                                       "reported_paths": changed_paths,
                                       "diff_stats": diff_record})
    conn.commit()
    return get(conn, tid)

def complete_task_side_effects(conn: sqlite3.Connection, tid: str, *,
                               actor: str | None = None,
                               notify_parent: bool = True,
                               rsi_source: str = "review",
                               completion_key: str | None = None,
                               completion_prefix: str = "done",
                               terminal_status: str = "done") -> None:
    """任务完成后的共享副作用；不写 ``tasks.status``。

    最终评审通过路径与验收步骤（#291）共用：结束活跃 runs、收口 dispatch、
    唤醒委派父步骤、经验/RSI 捕获、下游交接通知。调用方负责先通过
    ``transition_task`` 把任务置为 ``done``。各副作用相互隔离，单项失败不阻断其余。
    """
    task = get(conn, tid)
    if task is None:
        raise LookupError(tid)
    # 任务内不再有活跃执行；避免 suspended run/session 永久残留。
    _complete_runs(conn, tid)
    conn.commit()
    try:
        from .. import dispatch as dispatch_service
        dispatch_service.on_task_done(conn, tid)
    except Exception:  # noqa: BLE001 —— 回切状态失败不阻断评审
        pass
    if notify_parent and task.get("parent_step_id"):
        _wake_parent_after_delegation(conn, task, actor)
    try:
        from .. import experience_capture
        experience_capture.capture_task_completion(conn, tid, actor=actor)
    except Exception:  # noqa: BLE001 —— 捕获失败不影响评审
        pass
    try:
        from .. import rsi as rsi_service
        rsi_service.observe_task_done(
            conn, tid, source=rsi_source, trigger="task_done", actor=actor)
    except Exception:  # noqa: BLE001 —— RSI 观测失败不影响评审
        pass
    notify_downstream(conn, tid)  # 完成后 @提及下游角色，触发交接
    # Shadow role evaluation: a stable key derived from the transition's
    # persisted updated_at, isolated from completion. The rows are staged in
    # this transaction and the caller-visible commit below is the single,
    # explicit evaluation boundary — eval never silently commits unrelated
    # in-flight writes on its own.
    key = completion_key or _completion_key(conn, tid, completion_prefix)
    _record_role_evaluation(
        conn, tid, completion_key=key, terminal_status=terminal_status,
        commit=False)
    conn.commit()


def review(conn: sqlite3.Connection, tid: str, approve: bool,
           role: str | None = None, *, feedback: str | None = None,
           notify_rework: bool = True, notify_parent: bool = True,
           rework_targets: list[str] | None = None,
           acceptance_criteria: list[str] | None = None) -> dict:
    from .. import rework_closure

    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    if t["status"] != "in_review":
        raise ConflictError(f"task {tid} is {t['status']}, expected in_review")
    if approve:
        from ..task_closeout import (
            CloseoutAction, apply_closeout, blocker_summary, decide_closeout,
        )
        outcome = decide_closeout(conn, tid)
        if outcome.action is not CloseoutAction.READY_FOR_HUMAN:
            apply_closeout(conn, outcome, actor=role)
            raise ConflictError(blocker_summary(outcome))
    # H9: a reject records the rework contract, not just free text. Defaults
    # come from the task's own assignees and acceptance criteria.
    default_targets = list(dict.fromkeys(
        [r for r in (t.get("assignees") or []) if r]
        + ([t["assignee"]] if t.get("assignee") else [])))
    targets = (rework_closure.normalize_targets(rework_targets)
               or default_targets)
    criteria = (rework_closure.normalize_criteria(acceptance_criteria)
                or rework_closure.normalize_criteria(
                    jloads(t.get("acceptance_json") or "[]", [])))
    count = int(t.get("review_rework_count") or 0)
    next_count = 0 if approve else count + 1
    escalate = (not approve) and rework_closure.should_escalate(next_count)
    new_status = "done" if approve else "in_progress"
    now = now_iso()
    # 驳回后重新起租：角色若始终不返工，治理 tick 仍能回收任务；返工 run 存活时
    # `_run_liveness` 会续租，不会误回收。
    lease = (None if approve else
             (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat())
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not transition_task(
                conn, tid, new_status,
                from_statuses=("in_review",),
                fields={"lease_expires_at": lease,
                        "review_rejected_at": None if approve else now,
                        "review_rework_count": next_count,
                        "review_escalated_at": (
                            now if escalate
                            else (None if approve else t.get(
                                "review_escalated_at")))},
                now=now):
            raise ConflictError(
                f"task {tid} state changed; refresh before reviewing")
        if approve:
            conn.execute(
                "UPDATE task_role_claims SET status='approved', updated_at=? "
                "WHERE task_id=?", (now, tid))
        else:
            # 驳回：已提交的角色回到 working，可重新派发/继续修改
            conn.execute(
                "UPDATE task_role_claims SET status='working', submitted_at=NULL, "
                "lease_expires_at=?, updated_at=? "
                "WHERE task_id=? AND status='submitted'", (lease, now, tid))
        _audit(conn, role, tid, "review", {
            "approve": approve,
            **({"feedback": feedback[:2000]} if feedback else {}),
            **({} if approve else {
                "rework_targets": targets,
                "acceptance_criteria": criteria,
                "review_rework_count": next_count,
                "rework_escalated": escalate,
            }),
        })
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if approve:
        rework_closure.resolve_task_escalation(
            conn, tid, by=role or "human", note="final_review_approved")
        conn.commit()
        complete_task_side_effects(
            conn, tid, actor=role, notify_parent=notify_parent,
            completion_prefix="review", terminal_status="done")
    else:
        if escalate:
            fresh = get(conn, tid) or t
            rework_closure.record_task_escalation(
                conn, fresh, count=next_count, actor=role)
            conn.commit()
        else:
            rework_closure.resolve_task_escalation(
                conn, tid, by=role or "human",
                note="final_review_rejected_below_threshold")
            conn.commit()
        if notify_rework:
            _notify_task_rework(conn, t, role, feedback)
        try:
            from .. import experience_capture
            experience_capture.capture_review_rejection(
                conn, tid, reviewer=role, actor=role)
        except Exception:  # noqa: BLE001 —— 捕获失败不影响评审
            pass
        try:
            from .. import rsi as rsi_service
            rsi_service.observe_rejection(
                conn, tid, reviewer=role, feedback=feedback)
        except Exception:  # noqa: BLE001 —— RSI 观测失败不影响评审
            pass
    return get(conn, tid)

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


def cancel(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    """人工终止任务（design §10 tasks/{id}/cancel）：终态 closed，保留审计。

    仅允许从非终态进入；done 是成功终态，closed 已是终止态，均拒绝。
    刻意不终止 run / 常驻角色进程：closed 可通过 reopen 恢复，保留会话上下文
    以便续跑；只有物理删除（delete）才回收进程。
    """
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _assert_can_terminate(t)
    now = now_iso()
    if not transition_task(
            conn, tid, "closed",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"lease_expires_at": None,
                    "review_rework_count": 0, "review_escalated_at": None},
            now=now):
        raise ConflictError(f"task {tid} state changed; refresh before cancelling")
    _release_or_defer_claims(conn, tid, role, bool(t["assignees"]), now)
    # 委派子任务被人工终止 = 视为已解除：唤醒父 step 继续，避免门禁永久卡死。
    if t.get("parent_step_id") and t.get("parent_id"):
        from .. import child_handoff
        child_handoff.notify(conn, t, "cancelled", actor=role or "system")
    # 父任务终止：派遣子任务随父任务终止；先关闭子任务，再由下面按 source 标记 cancelled。
    child_evaluations: list[dict] = []

    def _closed_child(cid: str) -> None:
        child_evaluations.append({
            "task_id": cid,
            "completion_key": _completion_key(conn, cid, "cancel_child"),
            "terminal_status": "closed",
        })

    child_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') IN ('dispatch','dispatched') "
        "AND status NOT IN ('done','closed')", (tid,)).fetchall()]
    for cid in child_ids:
        moved = transition_task(
            conn, cid, "closed",
            fields={"lease_expires_at": None}, now=now_iso())
        if moved:
            _closed_child(cid)
        _release_or_defer_claims(conn, cid, None, False, now_iso())
        for row in conn.execute(
                "SELECT id, source_task_id FROM task_dispatches WHERE target_task_id=? "
                "AND status IN ('open','return_ready','returning')", (cid,)).fetchall():
            if row["source_task_id"] != tid:
                conn.execute(
                    "UPDATE task_dispatches SET status='cancelled', updated_at=? WHERE id=?",
                    (now_iso(), row["id"]))
    # 父任务终止：delegation 子任务同样关闭，避免子任务继续等待/阻塞后续流程。
    delegation_children = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
        "AND parent_step_id IS NOT NULL "
        "AND status NOT IN ('done','closed')", (tid,)).fetchall()]
    for cid in delegation_children:
        moved = transition_task(
            conn, cid, "closed",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"lease_expires_at": None}, now=now_iso())
        if moved:
            _closed_child(cid)
        conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, "
            "updated_at=? WHERE task_id=? AND status IN ('pending','working')",
            (now_iso(), cid))
        from .. import runs as runs_service  # 惰性导入避免循环
        runs_service.abandon_active_runs_for_task(conn, cid, commit=False)
    # closed 是失败/终止，不是成功完成：派遣任务不再自动回切。
    now = now_iso()
    target_dispatch = conn.execute(
        "SELECT id FROM task_dispatches WHERE target_task_id=? "
        "AND status IN ('open','return_ready','returning')", (tid,)).fetchall()
    for row in target_dispatch:
        conn.execute(
            "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
            (now, row["id"]))
    for row in conn.execute(
            "SELECT id, target_task_id FROM task_dispatches WHERE source_task_id=? "
            "AND status IN ('open','return_ready','returning')", (tid,)).fetchall():
        conn.execute(
            "UPDATE task_dispatches SET status='cancelled', updated_at=? WHERE id=?",
            (now, row["id"]))
    from .. import knowledge_harvest  # 惰性导入，避免 services 循环
    knowledge_harvest.remove_task_reminder(conn, tid)
    slice_decisions.cancel_for_task(conn, tid, reason="task_closed")
    from .. import rework_closure  # H9 terminate path
    rework_closure.expire_task_escalation(
        conn, tid, by=role, note="task_closed", now=now)
    _audit(conn, role, tid, "cancel")
    conn.commit()
    _record_role_evaluation(
        conn, tid, completion_key=_completion_key(conn, tid, "cancel"),
        terminal_status="closed")
    # Every child task this cancel put into ``closed`` gets its own evaluation
    # with a stable per-child key (REE-COMPLETE-2 closed coverage).
    run_pending_role_evaluations(conn, child_evaluations)
    return get(conn, tid)

def close_after_workflow_termination(
        conn: sqlite3.Connection, tid: str, *, reason: str,
        actor: str | None = None, workflow_id: str | None = None,
        pending_evaluations: list[dict] | None = None) -> bool:
    """Human-confirmed workflow termination: move ``in_progress`` to ``closed``.

    Only the human reconcile repair path calls this (#290); background work must
    never auto-close. The task is closed only when it is still ``in_progress``
    and no other workflow is running, so a submit/review transition or a
    replacement execution is never overwritten. ``closed`` stays recoverable
    through :func:`reopen` (terminated latest workflow -> ``todo``).

    ``pending_evaluations`` is the caller-owned commit boundary: when given, the
    pending terminal event is appended and the caller evaluates it only after
    committing the closeout batch. Without it, this call commits the closeout
    and evaluates immediately (direct callers).
    """
    t = get(conn, tid)
    if t is None or t["status"] != "in_progress":
        return False
    if conn.execute(
            "SELECT 1 FROM workflows WHERE task_id=? AND status='running' "
            "LIMIT 1", (tid,)).fetchone() is not None:
        return False
    now = now_iso()
    if not transition_task(
            conn, tid, "closed", from_statuses=("in_progress",),
            # A closed task has no final review left; keep the rejected flag from
            # turning into a permanently unfixable dry-run hold (#294).
            fields={"lease_expires_at": None, "review_rejected_at": None,
                    "review_rework_count": 0, "review_escalated_at": None},
            now=now):
        return False
    _release_or_defer_claims(conn, tid, None, bool(t["assignees"]), now)
    # A closed task has no actionable human decision left.
    slice_decisions.cancel_for_task(conn, tid, reason="workflow_terminated")
    from .. import rework_closure as rework_service
    rework_service.expire_task_escalation(
        conn, tid, by=actor, note="task_closed", now=now)
    _audit(conn, actor, tid, "close_after_termination", {
        "workflow_id": workflow_id,
        "reason": reason,
        "from_status": "in_progress",
        "to_status": "closed",
    })
    completion_key = _completion_key(conn, tid, "workflow_termination")
    if pending_evaluations is not None:
        # The caller owns a larger commit boundary (multi-task repair batch):
        # evaluate only after it has committed the closeout.
        pending_evaluations.append({
            "task_id": tid,
            "completion_key": completion_key,
            "terminal_status": "closed",
        })
        return True
    # Direct callers: make the closeout boundary explicit before evaluating.
    conn.commit()
    _record_role_evaluation(
        conn, tid, completion_key=completion_key, terminal_status="closed")
    return True


def reopen(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    """重新打开已人工终止的任务，并接回已有执行。

    - 最新工作流 running → 任务回到 in_progress，由调度器继续原执行，
      不重新规划、不重新生成工作流。
    - 最新工作流 done → 任务进入 in_review，等待最终人工评审。
    - 无工作流 / 已 terminated/failed → todo，由人类决定重新派发或规划。
    """
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    _assert_can_reopen(t)
    latest = conn.execute(
        "SELECT status FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    status = "todo"
    if latest and latest["status"] == "running":
        status = "in_progress"
    elif latest and latest["status"] == "done":
        status = "in_review"
    if not transition_task(
            conn, tid, status,
            from_statuses=("closed",),
            fields={"assignee": None, "claimed_at": None, "lease_expires_at": None,
                    "archived_at": None, "review_rejected_at": None,
                    "review_rework_count": 0, "review_escalated_at": None},
            now=now_iso()):
        raise ConflictError(f"task {tid} state changed; refresh before reopening")
    conn.execute(
        "UPDATE task_role_claims SET status='pending', summary=NULL, run_id=NULL, "
        "claimed_at=NULL, lease_expires_at=NULL, submitted_at=NULL, updated_at=? WHERE task_id=?",
        (now_iso(), tid),
    )
    # 取消时移除了未触发的收割提醒；只有已落板（有 workflow）的任务才补回。
    if conn.execute(
            "SELECT 1 FROM workflows WHERE task_id=? LIMIT 1", (tid,)
    ).fetchone() is not None:
        from .. import knowledge_harvest  # 惰性导入，避免 services 循环
        knowledge_harvest.ensure_task_reminder_by_id(conn, tid)
    _audit(conn, role, tid, "reopen")
    conn.commit()
    return get(conn, tid)

def archive(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    """归档终态任务（done/closed）；不删除任务、run 或 timeline。"""
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    if t["status"] not in ("done", "closed"):
        raise ConflictError(
            f"task {tid} is {t['status']}; only done/closed tasks can be archived"
        )
    now = now_iso()
    cur = conn.execute(
        "UPDATE tasks SET archived_at=?, updated_at=? "
        "WHERE id=? AND status IN ('done','closed') AND archived_at IS NULL",
        (now, now, tid))
    if cur.rowcount != 1:
        raise ConflictError(f"task {tid} state changed; refresh before archiving")
    slice_decisions.cancel_for_task(conn, tid, reason="task_archived")
    _audit(conn, role, tid, "archive")
    try:
        from .. import sandbox as sandbox_service
        sandbox_service.cleanup_task_jobs(conn, tid)
    except Exception:  # noqa: BLE001 —— 清理失败不阻断归档
        pass
    conn.commit()
    return get(conn, tid)

def unarchive(conn: sqlite3.Connection, tid: str, role: str | None = None) -> dict:
    """取消归档；任务状态不变。"""
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    conn.execute(
        "UPDATE tasks SET archived_at=NULL, updated_at=? WHERE id=?",
        (now_iso(), tid),
    )
    _audit(conn, role, tid, "unarchive")
    conn.commit()
    return get(conn, tid)

def archive_completed(conn: sqlite3.Connection, workspace_id: str | None = None,
                      role: str | None = None) -> list[dict]:
    """批量归档 done/closed 任务，可按频道过滤。"""
    clauses = ["status IN ('done','closed')", "archived_at IS NULL"]
    params: list = []
    if workspace_id:
        clauses.append("workspace_id=?")
        params.append(workspace_id)
    rows = conn.execute(
        f"SELECT id FROM tasks WHERE {' AND '.join(clauses)}", params
    ).fetchall()
    ids = [r["id"] for r in rows]
    now = now_iso()
    for tid in ids:
        conn.execute(
            "UPDATE tasks SET archived_at=?, updated_at=? WHERE id=?",
            (now, now, tid),
        )
        slice_decisions.cancel_for_task(conn, tid, reason="task_archived")
        _audit(conn, role, tid, "archive")
        try:
            from .. import sandbox as sandbox_service
            sandbox_service.cleanup_task_jobs(conn, tid)
        except Exception:  # noqa: BLE001
            pass
    conn.commit()
    return [get(conn, tid) for tid in ids]

def delete(conn: sqlite3.Connection, tid: str, *, force: bool = False,
           role: str | None = None) -> bool:
    """物理删除任务（区别于 cancel：cancel 保留历史）。

    - 有活跃 run 或子任务时默认拒绝（409）；`force=True` 终止活跃 run、把子任务挂到根。
    - 级联删除 task_deps / task_assignees / activities / 关联 runs / audit。
    """
    t = get(conn, tid)
    if t is None:
        return False

    try:
        from .. import sandbox as sandbox_service
        sandbox_service.cleanup_task_jobs(conn, tid)
    except Exception:  # noqa: BLE001 —— 作业清理失败不阻断任务删除
        pass

    runs = conn.execute(
        "SELECT id, role_slug, native_session_id, status, started_at "
        "FROM runs WHERE task_id=?", (tid,)
    ).fetchall()
    active = [r for r in runs if r["status"] not in ("completed", "failed", "abandoned")]
    if active and not force:
        raise ConflictError(f"task {tid} has {len(active)} active run(s); use force to delete")

    children = conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') NOT IN ('dispatch','dispatched')", (tid,)).fetchall()
    if children and not force:
        raise ConflictError(f"task {tid} has child tasks; delete them first or use force")

    # 派遣子任务随父任务级联删除，不作为阻塞子任务；先清理它们，避免孤儿顶层任务。
    dispatch_children = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? "
        "AND COALESCE(type,'') IN ('dispatch','dispatched')", (tid,)).fetchall()]
    for cid in dispatch_children:
        try:
            delete(conn, cid, force=True, role=role)
        except Exception:  # noqa: BLE001 —— 级联清理失败不应阻断父任务删除
            pass

    # 派遣记录不随来源删除而保留回切能力：来源删除后只标记软关联失效/不再回切。
    now = now_iso()
    for row in conn.execute(
            "SELECT id, target_task_id FROM task_dispatches WHERE source_task_id=? "
            "AND status IN ('open','return_ready','returning')", (tid,)).fetchall():
        conn.execute(
            "UPDATE task_dispatches SET status='cancelled', updated_at=? WHERE id=?",
            (now, row["id"]))
    for row in conn.execute(
            "SELECT id FROM task_dispatches WHERE target_task_id=? "
            "AND status IN ('open','return_ready','returning')", (tid,)).fetchall():
        conn.execute(
            "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
            (now, row["id"]))

    # 删除前先让每个参与角色固化本任务知识快照，再终止/清理其运行时资源。
    # 快照写入 notes/knowledge/<task>/<time>-task-deleted.md（文件 + FTS），
    # 删除 activities/runs 后仍然保留，不会随任务物理删除而丢失。
    latest_run: dict[str, tuple[str, str]] = {}
    for r in runs:
        # 不要覆盖 delete(..., role) 的审计 actor：这里只是快照分组键。
        snapshot_role = r["role_slug"]
        if not snapshot_role:
            continue
        stamp = r["started_at"] or ""
        if snapshot_role not in latest_run or stamp > latest_run[snapshot_role][0]:
            latest_run[snapshot_role] = (stamp, r["id"])
    latest_run_id = {role: rid for role, (_stamp, rid) in latest_run.items()}
    slot_roles = {row["role_slug"] for row in conn.execute(
        "SELECT role_slug FROM role_task_sessions "
        "WHERE task_id=? OR task_key=?", (tid, tid)).fetchall()}
    task_roles = set(latest_run_id) | slot_roles
    consolidated: list[str] = []
    consolidation_errors: list[str] = []
    if task_roles:
        from .. import memory as memory_service
        for role_slug in sorted(task_roles):
            try:
                snap = memory_service.consolidate_context(
                    conn, role_slug, tid, "task-deleted", latest_run_id.get(role_slug))
                if snap:
                    consolidated.append(role_slug)
            except Exception as exc:  # noqa: BLE001 —— 快照失败不阻断删除，但写进删除审计
                consolidation_errors.append(f"{role_slug}: {exc}")

    # 任务共享知识不随任务物理删除：标记 archived，保留来源指针供频道/父任务追溯。
    try:
        from .. import task_knowledge as task_knowledge_service
        task_knowledge_service.archive_for_task(conn, tid)
    except Exception:  # noqa: BLE001 —— 归档失败不阻断删除
        pass

    # 清理该任务的运行时进程：按角色去重，从所有 run/上下文槽中收集。
    # cancel_task 只会终止「正忙于此任务」或「空闲且最后处理的就是此任务」的常驻进程，
    # 不会误杀正在处理其它任务的角色；平台 one-shot 只终止活跃 run 的 pg: 进程，
    # 避免 PID 复用导致误杀。
    if task_roles:
        from .. import daemon as daemon_service
        mgr = daemon_service.get_manager()
        if mgr is not None and mgr.enabled:
            for role_slug in sorted(task_roles):
                try:
                    mgr.cancel_task(role_slug, tid)
                except Exception:  # noqa: BLE001 —— 删除任务不因清理失败而回滚
                    pass
        # daemon 未启用/已停机时也要清掉角色镜像；enabled 时这里是幂等的兜底。
        for role_slug in sorted(task_roles):
            try:
                daemon_service.clear_session(
                    conn, role_slug, "task deleted",
                    task_key_value=daemon_service.task_key(tid),
                    all_slices=True)
            except Exception:  # noqa: BLE001
                pass
    if active:
        from ...platform import factory
        pm = None
        for r in active:
            sid = r["native_session_id"] or ""
            if not sid or sid.startswith("rs:"):
                continue
            if pm is None:
                try:
                    pm = factory.get_platform()[0]
                except Exception:  # noqa: BLE001
                    pm = None
            if pm:
                try:
                    pm.terminate(sid)
                except Exception:  # noqa: BLE001
                    pass
    if children and force:
        # 委派子任务依赖父任务的 workflow/step：父任务删除后既无法验收、也不该
        # 变成大厅里的顶层卡片。停止其活跃 run、关闭并归档，保留记录不提升为
        # 根任务；其余子任务仍按原语义解除父子关系。
        delegation_children = [str(r["id"]) for r in conn.execute(
            "SELECT id FROM tasks WHERE parent_id=? AND COALESCE(type,'')='delegation'",
            (tid,)).fetchall()]
        if delegation_children:
            from .. import runs as runs_service  # 惰性导入避免循环
            placeholders = ",".join("?" for _ in delegation_children)
            for run_row in conn.execute(
                    f"SELECT id FROM runs WHERE task_id IN ({placeholders}) "
                    "AND status IN ("
                    + run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
                    + ")", (*delegation_children, *run_status.ACTIVE_RUN_STATUSES),
                    ).fetchall():
                runs_service.set_status(
                    conn, run_row["id"], "abandoned", ended_at=now,
                    from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False)
            conn.execute(
                f"UPDATE task_role_claims SET status='released', lease_expires_at=NULL "
                f"WHERE task_id IN ({placeholders}) AND status<>'released'",
                delegation_children)
            conn.execute(
                f"UPDATE tasks SET status='closed', archived_at=COALESCE(archived_at, ?), "
                f"parent_step_id=NULL, parent_workflow_id=NULL, "
                f"parent_execution_no=NULL WHERE id IN ({placeholders})",
                (now, *delegation_children))
        conn.execute(
            "UPDATE tasks SET parent_id=NULL, parent_step_id=NULL, "
            "parent_workflow_id=NULL, parent_execution_no=NULL "
            "WHERE parent_id=? AND COALESCE(type,'')<>'delegation'", (tid,))

    # 任务删除时一并清掉其 workflow，避免孤儿步骤继续被调度器推进。
    workflow_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM workflows WHERE task_id=?", (tid,)).fetchall()]
    step_ids: list[str] = []
    for wf_id in workflow_ids:
        step_ids.extend(r["step_id"] for r in conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=?",
            (wf_id,)).fetchall())
    conn.execute("DELETE FROM gate_packets WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM decisions WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM decision_requests WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM workflow_dossiers WHERE task_id=?", (tid,))
    for wf_id in workflow_ids:
        conn.execute("DELETE FROM workflow_steps WHERE workflow_id=?", (wf_id,))
        conn.execute("DELETE FROM workflows WHERE id=?", (wf_id,))
    for step_id in step_ids:
        conn.execute(
            "DELETE FROM leases WHERE resource_type='step' AND resource_key=?",
            (step_id,))
    conn.execute(
        "DELETE FROM leases WHERE run_id IN (SELECT id FROM runs WHERE task_id=?)",
        (tid,))
    conn.execute("DELETE FROM context_manifests WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM wake_requests WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM action_cards WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM events WHERE task_id=?", (tid,))
    # 观测记录随任务清理（含 task_id 为空、仅 run 归属的历史行）。
    conn.execute(
        "DELETE FROM run_subagents WHERE task_id=? OR run_id IN "
        "(SELECT id FROM runs WHERE task_id=?)", (tid, tid))
    conn.execute("DELETE FROM runs WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_deps WHERE task_id=? OR depends_on=?", (tid, tid))
    conn.execute("DELETE FROM task_assignees WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_knowledge_repos WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_role_claims WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_reviewers WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_finding_boards WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_findings WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM task_finding_submissions WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM activities WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM sessions WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM role_inbox_cursors WHERE task_id=?", (tid,))
    # #240: canonical cursors are authoritative; clear them with the task too.
    conn.execute("DELETE FROM context_inbox_cursors WHERE task_id=?", (tid,))
    # 任务上下文槽（daemon 未启用/角色已停机时也要清，避免孤儿槽被下次同名任务复用）
    conn.execute(
        "DELETE FROM role_task_sessions WHERE task_id=? OR task_key=?", (tid, tid))
    # 任务数据目录保留到保留期结束（可审计/可恢复）；标记 deleted，由定期清理删除。
    task_workspace.mark_deleted(conn, tid, commit=False)
    from .. import knowledge_harvest  # 惰性导入，避免 services 循环
    knowledge_harvest.remove_task_reminder(conn, tid)
    # 任务删除后，指向它的待审批草案不能再出现在收件箱；保留行用于审计，
    # 但标记为 rejected，避免孤儿 pending 草案被直接批准。
    conn.execute(
        "UPDATE board_drafts SET status='rejected', decided_at=? "
        "WHERE source_task=? AND status='pending'", (now, tid))
    conn.execute("DELETE FROM audit WHERE task_id=?", (tid,))
    # Role evaluations are append-only while the task exists; physical task
    # deletion is the only cleanup path (annotations first, then evaluations).
    conn.execute(
        "DELETE FROM role_evaluation_annotations WHERE evaluation_id IN "
        "(SELECT id FROM role_evaluations WHERE task_id=?)", (tid,))
    conn.execute("DELETE FROM role_evaluations WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM tasks WHERE id=?", (tid,))
    # 留一条删除审计（task_id 仍可读，便于知道这个 id 曾经存在）；
    # events 不再回指已删除的任务，避免 id 复用后串入新任务的时间线。
    ledger.emit_audit(
        conn, role_slug=role,
        task_id=tid,
        event_task_id=None,
        action="delete",
        payload=jdumps({
            "title": t.get("title"), "force": force,
            "consolidated_roles": consolidated,
            "consolidation_errors": consolidation_errors,
        }),
        now=now_iso())
    conn.commit()
    return True

def _assert_claimable(conn: sqlite3.Connection, t: dict) -> None:
    """§5.4 认领守卫：depends_on 前置依赖须全部 done。"""
    for dep in t["depends_on"]:
        dt = get(conn, dep)
        if dt is None or dt["status"] != "done":
            raise ConflictError(f"dependency {dep} not done")

def _current_workflow_id(conn: sqlite3.Connection, tid: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    return row["id"] if row else None

def _assert_submittable(conn: sqlite3.Connection, t: dict) -> None:
    """§5.1 提交守卫：当前 execution 的委派未 done/closed 前父任务不可 submit。

    派遣子任务是空闲角色临时抽离的小切片，明确不阻塞父任务提交。
    closed（人工取消）视为已解除；旧 execution 的残留委派不阻塞新执行。
    """
    _assert_claimable(conn, t)
    latest = _current_workflow_id(conn, t["id"])
    sql = ("SELECT 1 FROM tasks WHERE parent_id=? "
           "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
           "AND status NOT IN ('done','closed')")
    params: list = [t["id"]]
    if latest:
        sql += " AND (parent_workflow_id IS NULL OR parent_workflow_id=?)"
        params.append(latest)
    if conn.execute(sql + " LIMIT 1", params).fetchone() is not None:
        raise ConflictError("child tasks not all done")

def _parent_step_target(conn: sqlite3.Connection, t: dict) -> dict | None:
    """Compatibility wrapper over the handoff module's parent resolver."""
    from .. import child_handoff
    return child_handoff.parent_target(conn, t)

def _notify_delegator(conn: sqlite3.Connection, t: dict, actor: str | None,
                      *, summary: str | None = None) -> bool:
    """委派提交后把结果交给发布者；同角色自委派等遗留数据才回到 human。"""
    if not t.get("parent_step_id"):
        return False
    from .. import child_handoff
    child_handoff.notify(conn, t, "submitted", actor=actor, summary=summary)
    return True
