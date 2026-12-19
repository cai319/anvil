"""Run 生命周期 + 配置快照冻结 + 分支隔离（M2 7–8）。

`create_run` 在 run 创建瞬间冻结 profile 快照（config_snapshots + runs.profile_snapshot），
并按 design §4.3 做 worktree 分支隔离（`agent/<slug>/<task>` 分支，best-effort）。

运行 8 态由 LangGraph 编排控制面（`anvil.graph`）迁移；本模块只提供 `create_run`（status=created）
与 `set_status`/`set_native_session`/`find_active_run` 等最小写原语——`running` 归 spawn 节点。
"""
from __future__ import annotations

import codecs
import hashlib
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config, request_context, run_status, slo_metrics
from ..public_contract import strip_deprecated_cycle_fields
from ..util import (ConflictError, decode_text_file, jdumps, jloads, new_id,
                    now_iso, now_utc, parse_utc, safe_repo_segment,
                    validate_repo_name)
from . import context_window_policy
from . import ledger
from . import roles as roles_service
from . import task_paths
from . import tasks as tasks_service
from .execution_snapshot import ExecutionSnapshotRef

# run 日志展示上限：只读文件末尾这么多字节，避免大日志撑爆内存/响应。
RUN_LOG_TAIL_BYTES = 200_000


def _workflow_snapshot_state(
        conn: sqlite3.Connection, workflow_id: str | None
        ) -> tuple[dict | None, bool]:
    """Return ``(fixed map, legacy_unpinned)`` for a workflow.

    A workflow created after #338 always has a fixed map; that map is used
    as-is and the publish pointer is never re-read. A pre-#338 legacy workflow
    has no map and is explicitly ``unpinned``: its in-flight runs keep the
    legacy live read path instead of hot-switching to a snapshot published
    between two handoffs.
    """
    if not workflow_id:
        return None, False
    row = conn.execute(
        "SELECT role_snapshot_map FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if row is None:
        return None, True
    snapshot_map = jloads(row["role_snapshot_map"], None)
    if snapshot_map is None:
        return None, True
    return snapshot_map, False


def _inherited_workflow_snapshot_state(
        conn: sqlite3.Connection, *, workflow_id: str | None,
        task_id: str | None, role_slug: str | None = None
        ) -> tuple[dict | None, bool]:
    """#338/#339: resolve the workflow map a new run must inherit.

    A step run carries ``workflow_id``; a derived child task (dispatch or
    delegation) has no workflow of its own but points at the parent workflow.
    Either way the persisted map is authoritative; the publish pointer is never
    re-read, and a legacy map-less workflow stays on the legacy path.
    """
    if workflow_id:
        return _workflow_snapshot_state(conn, workflow_id)
    if not task_id:
        return None, False
    row = conn.execute(
        "SELECT source_workflow_id, parent_workflow_id FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None:
        return None, False
    parent_wid = row["source_workflow_id"] or row["parent_workflow_id"]
    if parent_wid:
        return _workflow_snapshot_state(conn, parent_wid)
    # Task-scoped entry points (POST /runs, governance wake, closeout findings
    # runs) carry no workflow id. Inherit the task's own running (or latest)
    # workflow map instead of re-resolving the publish pointer.
    wf = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, "
        "created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if wf is None:
        return None, False
    snapshot_map, legacy = _workflow_snapshot_state(conn, wf["id"])
    if (snapshot_map is not None and role_slug
            and role_slug not in snapshot_map):
        # A task-scoped run of a role that is not part of this workflow (the
        # planner/router Cindy, a governance wake, a closeout findings run) is
        # not bound by the workflow map. Falling through to the normal pointer
        # path keeps such runs working; workflow-bound runs (workflow_id or a
        # derived child task) still fail closed when their role is missing.
        return None, False
    return snapshot_map, legacy


def create_run(conn: sqlite3.Connection, role_slug: str, task_id: str | None = None,
               prompt: str | None = None, step_id: str | None = None,
               workflow_id: str | None = None, slice_key: str | None = None,
               stage: str | None = None,
               dispatch_id: str | None = None,
               origin: str | None = None,
               commit: bool = True, *,
               cycle_key: str | None = None,
               brief_version: int | None = None,
               completion_policy: str | None = None,
               snapshot: ExecutionSnapshotRef | None = None,
               workflow_snapshot_map: dict | None = None,
               aux_context: bool = False,
               request_id: str | None = None,
               rework_packet_id: str | None = None,
               requested_session_mode: str | None = None) -> dict:
    """冻结快照 + 插入 run（status='created'）+ best-effort worktree + 建日志文件。不拉起子进程。

    `prompt` 用于无任务的 run（reminder / 直接消息），有任务时由任务内容组装提示。
    `cycle_key` 是 run 的 cycle 归属（T42 起为权威字段）；旧调用点可继续传
    `slice_key`（按 cycle_key 语义落库）。v1.71 起只写 cycle_key；legacy 列只读。
    `brief_version` 仅规划 run 使用：钉住规划所依据的已确认简报版本；其余调用
    一律写 NULL（见 v1.81 #282）。
    `completion_policy` 是 run 的结束契约：``submit``（默认，任务 run 必须由
    提交/评审关闭）或 ``turn``（一次性 job，本轮 turn 结束即 completed）。
    未显式给出时，``origin='rsi_reflect'`` 自动落到 ``turn``。
    `aux_context=True` 表示无任务的后台 aux run（每日复盘/提醒/lesson 补齐）：
    在 ``AUX_FRESH_CONTEXT`` 开启且未显式给 stage 时分配 ``aux:<run_id>``
    独立 stage 并写 ``context.aux_slot_allocated`` 审计。RSI 反思不传此参数，
    继续使用自己的 ``__rsi_reflect__`` 槽。
    """
    policy = str(completion_policy or (
        "turn" if origin == "rsi_reflect" else "submit"))
    if commit:
        # A plan commit owns the transaction; a starter that calls create_run
        # without commit=False must not commit mid-plan.  Check sys.modules so
        # ordinary run creation does not import the planner.
        _planner = sys.modules.get("anvil.services.dispatch_plan")
        if _planner is not None and _planner.in_plan_commit():
            commit = False
    effective_cycle = cycle_key if cycle_key is not None else slice_key
    from . import role_space

    # #338: a workflow-fixed role -> snapshot map is inherited by every run the
    # workflow creates (steps, retries/restarts, handoffs, derived child tasks).
    # The map is authoritative; this is the only place a snapshot is selected.
    # A task-scoped run with no explicit workflow inherits its task's workflow
    # map. #339: a pre-#338 workflow has no map and is explicitly unpinned, so
    # its in-flight runs keep the legacy live path instead of hot-switching.
    legacy_unpinned = False
    if snapshot is None and workflow_snapshot_map is None:
        workflow_snapshot_map, legacy_unpinned = _inherited_workflow_snapshot_state(
            conn, workflow_id=workflow_id, task_id=task_id,
            role_slug=role_slug)
    # #337: a run resolves exactly one published snapshot at creation. Missing/
    # mismatched/unreadable snapshots fail closed (failed run + audit), never
    # falling back to live Role files.
    snapshot_version: int | None = None
    snapshot_digest: str | None = None
    snapshot_status: str | None = None
    snapshot_error: str | None = None
    pinning_enabled = bool(getattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False))
    if snapshot is None and workflow_snapshot_map is not None:
        try:
            snapshot = role_space.resolve_run_snapshot(
                conn, role_slug, workflow_map=workflow_snapshot_map)
        except role_space.SnapshotUnavailable as exc:
            snapshot_error = str(exc)
    elif snapshot is None and not legacy_unpinned and pinning_enabled:
        try:
            # The pinned read path is an explicit cutover. While the flag is
            # off, new runs keep the legacy live path even for a published
            # Role; the migration still seals baselines regardless.
            snapshot = role_space.resolve_run_snapshot(conn, role_slug)
        except role_space.SnapshotUnavailable as exc:
            snapshot_error = str(exc)
    elif snapshot is not None:
        try:
            role_space.verify_run_snapshot(
                conn, role_slug, int(snapshot.version),
                str(snapshot.manifest_digest))
        except role_space.SnapshotUnavailable as exc:
            snapshot_error = str(exc)
    if snapshot is not None:
        snapshot_version = int(snapshot.version)
        snapshot_digest = str(snapshot.manifest_digest)
        # A caller-supplied snapshot that failed verification is recorded for
        # audit but is not a usable pin.
        snapshot_status = role_space.SNAPSHOT_UNAVAILABLE if snapshot_error \
            else role_space.SNAPSHOT_PINNED
    elif snapshot_error is not None:
        snapshot_status = role_space.SNAPSHOT_UNAVAILABLE
    elif (workflow_snapshot_map is not None or legacy_unpinned):
        # The workflow fixed this Role as unpinned at creation (never published),
        # or this is a pre-#338 workflow with no fixed map. Keep the legacy live
        # path; never re-read the publish pointer.
        snapshot_status = role_space.SNAPSHOT_UNPINNED
    else:
        # An unpublished Role on the non-workflow path is also not attributable
        # to a published snapshot; record that explicitly as diagnostics.
        snapshot_status = role_space.SNAPSHOT_UNPINNED

    # #337/#338: a pinned run freezes the definition/tools captured by its
    # snapshot, not the live rows, so a profile/tools edit between handoffs
    # cannot change an in-flight run that still reports the old digest.
    if snapshot_version is not None:
        effective = role_space.version_effective_config(
            conn, role_slug, snapshot_version) or {}
    else:
        effective = roles_service.effective_config(conn, role_slug) or {}
    # v1.60：在 run 创建瞬间冻结沙箱策略（限额/网络/来源），后续执行只读快照。
    try:
        from ..sandbox import policy as sandbox_policy
        policy_task = tasks_service.get(conn, task_id) if task_id else None
        effective["sandbox_policy"] = sandbox_policy.as_dict(
            sandbox_policy.resolve_for_run(effective, policy_task))
    except Exception:  # noqa: BLE001 —— 策略解析失败不阻断建 run；spawn 时会再解析
        pass
    payload = jdumps(effective)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO config_snapshots (digest, payload_json, created_at) VALUES (?,?,?)",
        (digest, payload, now_iso()),
    )

    rid = new_id()
    trace_id = (request_context.sanitize_request_id(request_id)
                or request_context.get_request_id())
    # #364: taskless background aux runs get a fresh aux:<run_id> stage so they
    # do not resume the long-lived shared __global__ session. Explicit stages
    # and RSI reflection (which never passes aux_context) are left untouched.
    aux_allocated = bool(
        aux_context and not task_id and not str(stage or "").strip()
        and getattr(config, "AUX_FRESH_CONTEXT", False))
    if aux_allocated:
        stage = f"{context_window_policy.AUX_STAGE_PREFIX}{rid}"
    worktree = _worktree_path(rid)
    log_path = _log_path(role_slug, rid)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text(
            f"# run {rid}  role={role_slug}  task={task_id}  "
            f"cycle={effective_cycle or '-'}  started={now_iso()}"
            f"  request_id={trace_id or '-'}\n", encoding="utf-8")
    # #340 #337: performance/soak attribution follows the snapshot the run
    # actually read; only a legacy/unpinned run falls back to the live active
    # evolution version.
    active_version = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1",
        (role_slug,)).fetchone()
    role_space_version = (
        snapshot_version if snapshot_version is not None
        else (int(active_version["version"]) if active_version else None))
    working_set_hash = None
    try:
        working_set_hash = role_space.working_set(conn, role_slug)["hash"]
    except Exception:  # noqa: BLE001 —— 工作集计算失败不应阻断 run
        pass

    initial_status = "failed" if snapshot_error else "created"
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, profile_snapshot, worktree_path, "
        "log_path, prompt, step_id, workflow_id, cycle_key, stage, dispatch_id, origin, "
        "role_space_version, working_set_hash, brief_version, completion_policy, "
        "role_snapshot_version, role_snapshot_digest, role_snapshot_status, "
        "failure_class, failure_message, started_at, request_id, "
        "rework_packet_id, requested_session_mode) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, role_slug, task_id, initial_status, digest, str(worktree), str(log_path),
         prompt, step_id, workflow_id, effective_cycle, stage, dispatch_id, origin,
         role_space_version, working_set_hash, brief_version, policy,
         snapshot_version, snapshot_digest, snapshot_status,
         "role_snapshot_unavailable" if snapshot_error else None,
         snapshot_error, now_iso(), trace_id,
         rework_packet_id, requested_session_mode),
    )
    if commit:
        conn.commit()

    if aux_allocated:
        # #364: observable allocation of a fresh taskless aux slot.
        ledger.emit_audit(
            conn, role_slug=role_slug, task_id=None,
            action="context.aux_slot_allocated",
            payload={"role": role_slug, "run_id": rid, "stage": stage,
                     "context_key": context_window_policy.aux_slot(rid),
                     "scope": "aux"},
            now=now_iso(),
        )
        if commit:
            conn.commit()

    if snapshot_error is not None:
        # Auditable fail-closed: the run exists, is terminal, and no process will
        # ever be spawned for it. Callers that pump wake see a terminal status.
        ledger.emit_audit(
            conn, role_slug=role_slug, task_id=task_id,
            action="run.snapshot_unavailable",
            payload={"role": role_slug, "run_id": rid,
                     "workflow_id": workflow_id, "reason": snapshot_error},
            now=now_iso(),
        )
        if commit:
            conn.commit()
        return get_run(conn, rid)

    # 派遣子任务共享来源 task 的 workspace/cwd，不使用 per-run worktree。
    task = tasks_service.get(conn, task_id) if task_id else None
    dispatch_child = bool(
        task and task.get("type") in ("dispatch", "dispatched") and task.get("parent_id"))
    if not dispatch_child:
        _create_worktree(conn, rid, role_slug, task_id, worktree)
    # 任务/步骤唤醒优先：终止该角色在跑的 RSI 反思 run（可抢占）。
    if commit and task_id and origin != "rsi_reflect":
        try:
            from . import rsi as rsi_service
            rsi_service.preempt(conn, role_slug, reason=f"task run {rid}")
        except Exception:  # noqa: BLE001 —— 抢占失败不阻断 run 创建
            pass
    return get_run(conn, rid)  # type: ignore[return-value]


def mark_reply_run(conn: sqlite3.Connection, run_id: str, *,
                   source_context_address: str | None = None,
                   target_context_address: str | None = None,
                   target_role_slug: str | None = None,
                   handled_in_context_address: str | None = None,
                   reply_scope: str | None = None,
                   reply_to: str | None = None,
                   message: str | None = None,
                   candidate_version_id: str | None = None,
                   commit: bool = True) -> bool:
    """Tag an existing run as ``run_kind=reply`` with explicit addresses.

    Reply runs stay outside the work Attempt/step binding; this helper only
    writes the reply metadata columns. The caller owns the transaction when
    ``commit=False``.
    """
    cur = conn.execute(
        "UPDATE runs SET run_kind='reply', source_context_address=?, "
        "target_context_address=?, target_role_slug=?, "
        "handled_in_context_address=?, reply_scope=?, reply_to=?, message=?, "
        "candidate_version_id=? WHERE id=?",
        (source_context_address, target_context_address, target_role_slug,
         handled_in_context_address, reply_scope, reply_to, message,
         candidate_version_id, run_id))
    if commit:
        conn.commit()
    return bool(cur.rowcount)


def _decode_failure_log_tail_ref(row: dict | None) -> dict | None:
    """Expose the persisted log-tail reference as a dict in the read model."""
    if row and isinstance(row.get("failure_log_tail_ref"), str):
        row["failure_log_tail_ref"] = jloads(row["failure_log_tail_ref"], None)
    return row


def get_run(conn: sqlite3.Connection, rid: str) -> dict | None:
    r = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    return _decode_failure_log_tail_ref(dict(r)) if r else None


# Run-status category sets live in `anvil.run_status` (single source, T36).


def is_terminal_status(status: str | None) -> bool:
    return str(status or "") in run_status.TERMINAL_RUN_STATUSES


def completes_on_turn_end(run_row, *, is_reminder: bool = False) -> bool:
    """Whether a run's contract says "close at this turn boundary".

    ``is_reminder`` keeps backward compatibility for reminder runs created
    before ``completion_policy`` existed. New one-shot jobs pass
    ``completion_policy='turn'`` at creation instead of relying on a side table.
    """
    if is_reminder:
        return True
    if run_row is None:
        return False
    try:
        policy = str(run_row["completion_policy"] or "submit")
    except (KeyError, IndexError, TypeError):
        policy = "submit"
    return policy == "turn"


def is_dispatchable_status(status: str | None) -> bool:
    return str(status or "") in run_status.DISPATCHABLE_RUN_STATUSES


# Compact run-list projection (#447): status/display fields only.  Heavy or
# internal columns (prompt, profile_snapshot, paths/session ids, wake notes,
# context-return orchestration) stay on the single-run detail endpoint.
RUN_SUMMARY_COLUMNS = (
    "id", "role_slug", "task_id", "status", "started_at", "ended_at",
    "step_id", "workflow_id", "cycle_key", "origin", "dispatch_id",
    "timeout_seconds", "role_snapshot_version", "role_snapshot_digest",
    "role_snapshot_status", "failure_class", "failure_message",
    "failure_log_tail_ref", "suspend_kind", "recovery_count",
    "next_retry_at", "recovered_by", "recovery_of_run_id",
    "recovery_exhausted",
)


def list_runs(conn: sqlite3.Connection, role_slug: str | None = None,
              task_id: str | None = None,
              statuses: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """List runs as compact summaries (no prompt/snapshot/internal fields)."""
    q = "SELECT " + ", ".join(RUN_SUMMARY_COLUMNS) + " FROM runs"
    clauses, params = [], []
    if role_slug:
        clauses.append("role_slug=?"); params.append(role_slug)
    if task_id:
        clauses.append("task_id=?"); params.append(task_id)
    if statuses:
        clauses.append("status IN (" + ",".join("?" * len(statuses)) + ")")
        params.extend(statuses)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY started_at DESC"
    return [_decode_failure_log_tail_ref(dict(r))
            for r in conn.execute(q, params)]


_ANY_SLICE = object()


def _effective_scope(slice_key, cycle_key):
    """输入归一：cycle_key 优先，未显式给出时退回旧 slice_key。"""
    return cycle_key if cycle_key is not _ANY_SLICE else slice_key


def find_active_run(conn: sqlite3.Connection, task_id: str,
                    role_slug: str | None = None,
                    slice_key=_ANY_SLICE, *,
                    cycle_key=_ANY_SLICE) -> dict | None:
    """任务当前非终态 run（可按角色/cycle 过滤，取最新一个）。

    注意：切片化后同一角色可能同时有多个 suspended run（不同 cycle）。
    需要精确上下文时必须传 cycle_key（旧调用点仍可传 slice_key）；省略表示
    “任意 cycle 的最新一个”，只适合展示/兼容路径，不应当作唯一活跃 run 的依据。
    cycle_key=None 只匹配 task 级 run。
    """
    scope_key = _effective_scope(slice_key, cycle_key)
    q = ("SELECT * FROM runs WHERE task_id=? AND status NOT IN "
         f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})")
    params: list = [task_id]
    if role_slug:
        q += " AND role_slug=?"
        params.append(role_slug)
    if scope_key is not _ANY_SLICE:
        if scope_key is None:
            q += " AND cycle_key IS NULL"
        else:
            q += " AND cycle_key=?"
            params.append(scope_key)
    q += " ORDER BY started_at DESC LIMIT 1"
    r = conn.execute(q, params).fetchone()
    return _decode_failure_log_tail_ref(dict(r)) if r else None


def find_running_step_run(conn: sqlite3.Connection, task_id: str,
                          role_slug: str, slice_key=_ANY_SLICE, *,
                          cycle_key=_ANY_SLICE) -> dict | None:
    """该角色当前 running workflow step 的 run（步骤仍 running 且 run 可投递）。

    mention 路由优先落在步骤 run，而不是新建/复用 reply run；步骤 run 若在
    created/projecting/running，调用方仍可把它作为 context_return 目标。
    """
    scope_key = _effective_scope(slice_key, cycle_key)
    q = ("SELECT r.* FROM runs r "
         "JOIN workflow_steps ws ON ws.workflow_id=r.workflow_id "
         "AND ws.step_id=r.step_id "
         "JOIN workflows w ON w.id=ws.workflow_id "
         "WHERE w.task_id=? AND ws.status='running' AND ws.run_id=r.id "
         "AND r.role_slug=? "
         f"AND r.status IN ({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)})")
    params: list = [task_id, role_slug]
    if scope_key is not _ANY_SLICE:
        if scope_key is None:
            q += " AND r.cycle_key IS NULL"
        else:
            q += " AND r.cycle_key=?"
            params.append(scope_key)
    q += " ORDER BY r.started_at DESC LIMIT 1"
    r = conn.execute(q, params).fetchone()
    return dict(r) if r else None


def _note_run_recovery_outcome(conn: sqlite3.Connection, prev, status: str,
                               run_id: str, ended_at: str | None,
                               failure_class: str | None) -> None:
    """Record process-level recovery success/failure for recovered Runs."""
    if prev is None:
        return
    recovery_of = str(prev["recovery_of_run_id"] or "").strip() or None
    recovery_count = int(prev["recovery_count"] or 0)
    if not recovery_of and recovery_count <= 0:
        return
    key = recovery_of or run_id
    if status == "completed":
        duration = None
        if recovery_of and ended_at:
            parent = conn.execute(
                "SELECT ended_at FROM runs WHERE id=?", (recovery_of,)).fetchone()
            if parent is not None and parent["ended_at"]:
                parent_dt = parse_utc(parent["ended_at"])
                end_dt = parse_utc(ended_at)
                if parent_dt is not None and end_dt is not None:
                    duration = max(0.0, (end_dt - parent_dt).total_seconds())
        slo_metrics.note_recovery_success(
            kind="run", cause="recovered", key=key,
            duration_seconds=duration)
    elif status in ("failed", "abandoned"):
        slo_metrics.note_recovery_failed(
            kind="run", cause=failure_class or status, key=key)


def set_status(conn: sqlite3.Connection, run_id: str, status: str, ended_at: str | None = None,
               failure_class: str | None = None,
               from_statuses: tuple[str, ...] | list[str] | None = None,
               failure_message: str | None = None,
               failure_log_tail_ref: dict | None = None,
               suspend_kind: str | None = None,
               commit: bool = True, *,
               actor_type: str | None = None,
               actor: str | None = None,
               activity_role: str | None = None,
               clear_suspend_kind: bool = True,
               allow_terminal_source: bool = False,
               recovery_reason: str | None = None) -> bool:
    """迁移 run 状态，并把迁移作为 activity 事件落库（供任务时间线/会话视图消费）。

    `from_statuses` 提供 compare-and-set 语义：只有当前状态在允许集合内才写入，
    否则返回 False。用于 turn 结束、投递、溢出恢复等可能与 scheduler 竞争的路径。
    v1.70 回滚开关 ``config.STRICT_STATE_CAS=False`` 会忽略 ``from_statuses``
    恢复旧的无守卫写入（仅用于排障；默认开启）。

    failure_class / failure_message 仅在显式传入时更新（不清空语义：终态后再迁移
    不抹掉失败归因）。``suspend_kind`` 只在 ``status='suspended'`` 时保留；其它状态
    默认自动清空（``clear_suspend_kind=True``），避免 failed/completed 留下过期的
    挂起分类。工作流步骤失败结束 run 的旧语义需要保留挂起分类时传
    ``clear_suspend_kind=False``。

    ``actor_type`` / ``actor`` / ``activity_role`` 覆盖 ``run.status_changed`` 事件的
    参与者投影；省略时沿用历史行为（有角色的 run 记 role/角色名）。

    ``commit=False`` 供已持有 ``BEGIN IMMEDIATE`` 的调用方把状态迁移并入同一事务；
    默认提交，保持既有调用点语义。

    终态（completed/failed/abandoned）默认不可复活：从终态迁出必须显式传
    ``allow_terminal_source=True``（人工 restart 路径），否则抛 ConflictError 且不写。
    """
    prev = conn.execute(
        "SELECT status, task_id, role_slug, workflow_id, step_id, cycle_key, "
        "ended_at, failure_class, failure_message, failure_log_tail_ref, "
        "suspend_kind, idle_suspend_count, recovery_count, recovery_of_run_id "
        "FROM runs WHERE id=?",
        (run_id,),
    ).fetchone()
    if prev is None:
        return False
    terminal_source = (
        str(prev["status"]) in run_status.TERMINAL_RUN_STATUSES
        and str(prev["status"]) != str(status))
    strict = bool(getattr(config, "STRICT_STATE_CAS", True))
    allowed_statuses = (
        tuple(str(s) for s in from_statuses)
        if from_statuses and strict else None)
    if terminal_source and not allow_terminal_source:
        # A status-scoped CAS that excludes the terminal source already rejects
        # the move by matching zero rows; only an unbounded (or explicitly
        # terminal-allowing) transition would revive a terminal run.
        allowed = tuple(str(s) for s in (from_statuses or ()))
        if not strict or from_statuses is None or str(prev["status"]) in allowed:
            raise ConflictError(
                f"run {run_id} is {prev['status']}; terminal runs cannot be revived")
    # #445: a repeated reconcile/delivery with the same status and key fields
    # must not execute UPDATE/commit or emit an empty status event.  CAS is
    # still honored: a guarded transition whose current status is outside
    # from_statuses already matches zero rows, so reject it without writing.
    if (allowed_statuses is not None
            and str(prev["status"]) not in allowed_statuses):
        return False
    same_status = str(prev["status"]) == str(status)
    same_fields = same_status and prev["ended_at"] == ended_at
    if same_fields and failure_class is not None:
        same_fields = prev["failure_class"] == failure_class
    if same_fields and failure_message is not None:
        same_fields = prev["failure_message"] == failure_message
    if same_fields and failure_log_tail_ref is not None:
        stored_ref = prev["failure_log_tail_ref"]
        desired_ref = jdumps(failure_log_tail_ref)
        same_fields = (
            stored_ref == desired_ref
            or jloads(stored_ref, None) == failure_log_tail_ref)
    if same_fields:
        if status == "suspended":
            if suspend_kind is not None:
                same_fields = prev["suspend_kind"] == suspend_kind
        elif clear_suspend_kind:
            same_fields = prev["suspend_kind"] is None
    if same_fields and (
            allowed_statuses is None
            or str(prev["status"]) in allowed_statuses):
        return True
    where = "id=?"
    params: list = [run_id]
    if allowed_statuses is not None:
        where += " AND status IN (" + ",".join("?" * len(allowed_statuses)) + ")"
        params.extend(allowed_statuses)
    sets = ["status=?", "ended_at=?"]
    values: list = [status, ended_at]
    if failure_class is not None:
        sets.append("failure_class=?")
        values.append(failure_class)
    if failure_message is not None:
        sets.append("failure_message=?")
        values.append(failure_message)
    if failure_log_tail_ref is not None:
        sets.append("failure_log_tail_ref=?")
        values.append(jdumps(failure_log_tail_ref))
    if status == "suspended":
        if suspend_kind is not None:
            sets.append("suspend_kind=?")
            values.append(suspend_kind)
        if (suspend_kind == SUSPEND_IDLE
                and str(prev["status"]) != "suspended"):
            sets.append("idle_suspend_count=COALESCE(idle_suspend_count,0)+1")
    elif clear_suspend_kind:
        sets.append("suspend_kind=NULL")
    cur = conn.execute(
        f"UPDATE runs SET {', '.join(sets)} WHERE {where}",
        (*values, *params))
    if cur.rowcount != 1:
        if commit:
            conn.commit()
        return False
    if prev and prev["status"] != status:
        execution_no = None
        if prev["workflow_id"]:
            wf = conn.execute(
                "SELECT execution_no FROM workflows WHERE id=?", (prev["workflow_id"],)
            ).fetchone()
            execution_no = wf["execution_no"] if wf else None
        event_payload = {"status": status, "prev": prev["status"],
                         "cycle_key": prev["cycle_key"]}
        if status == "suspended" and suspend_kind is not None:
            event_payload["suspend_kind"] = suspend_kind
        if recovery_reason:
            event_payload["recovery_reason"] = str(recovery_reason)
        ledger.emit(
            conn, "run.status_changed", task_id=prev["task_id"],
            workflow_id=prev["workflow_id"], execution_no=execution_no,
            step_id=prev["step_id"], run_id=run_id, slice_key=prev["cycle_key"],
            actor_type=(actor_type if actor_type is not None else
                        ("role" if prev["role_slug"] else "system")),
            actor=actor if actor is not None else prev["role_slug"],
            payload=event_payload,
            mirror_activity=True, activity_kind="run",
            activity_role=(activity_role if activity_role is not None
                           else prev["role_slug"]),
        )
    if status == "failed" and prev and prev["task_id"]:
        # #304: a started run that failed is a distinct blockage fact. The
        # blockage module owns the record; it ignores tasks that already left
        # ``todo`` (those are not a blockage).
        from . import starvation as starvation_service
        try:
            starvation_service.observe_run_failure(
                conn, prev["task_id"], failure_class,
                failure_log_tail_ref=failure_log_tail_ref,
                now=ended_at or now_iso())
        except sqlite3.OperationalError:
            # Pre-migration database: the additive table is created on startup.
            pass
    if status == "failed" and failure_class and prev:
        # #308: a provider limit failure opens the *runtime* circuit. Record the
        # incident and create (at most) one escalation card through #307's seam.
        from .failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES
        if str(failure_class) in PROVIDER_LIMIT_FAILURE_CLASSES:
            from . import runtime_quota as runtime_quota_service
            try:
                runtime_quota_service.observe_provider_failure(
                    conn, task_id=prev["task_id"],
                    role=prev["role_slug"], run_id=run_id,
                    failure_class=failure_class,
                    failure_log_tail_ref=failure_log_tail_ref,
                    ended_at=ended_at or now_iso(),
                    workflow_id=prev["workflow_id"],
                    step_id=prev["step_id"])
            except sqlite3.OperationalError:
                # Pre-migration database: additive table is created on startup.
                pass
    try:
        _note_run_recovery_outcome(conn, prev, status, run_id, ended_at,
                                   failure_class)
    except Exception:  # noqa: BLE001 —— telemetry must not break run lifecycle
        pass
    if status == "completed" and prev and prev["role_slug"]:
        # #308: a successful run ends the runtime's provider-limit incident
        # (the same fact the dispatch decision derives from run history).
        from . import runtime_quota as runtime_quota_service
        try:
            runtime_quota_service.observe_run_success(
                conn, prev["role_slug"], now=parse_utc(ended_at) or now_utc())
        except sqlite3.OperationalError:
            pass
    if commit:
        conn.commit()
    return True


def idle_suspended_run_candidates(
        conn: sqlite3.Connection, *, now: str | None = None,
        ttl_seconds: float | None = None, limit: int = 200) -> list[dict]:
    """Runs the idle step-less reaper would abandon right now (read-only)."""
    ttl = float(config.SUSPENDED_IDLE_RUN_TTL_SECONDS
                if ttl_seconds is None else ttl_seconds)
    max_suspends = max(0, int(getattr(
        config, "SUSPENDED_IDLE_MAX_SUSPENDS", 0) or 0))
    if ttl <= 0 and max_suspends <= 0:
        return []
    stamp_dt = parse_utc(now) or now_utc()
    cutoff = (stamp_dt - timedelta(seconds=max(0.0, ttl))).isoformat()
    params: list = [SUSPEND_IDLE]
    if ttl > 0 and max_suspends > 0:
        clause = (
            "(COALESCE(r.started_at, r.ended_at) < ? "
            "OR (COALESCE(r.idle_suspend_count,0) >= ? "
            "AND COALESCE(r.wake_note,'') = ''))")
        params.extend([cutoff, max_suspends])
    elif ttl > 0:
        clause = "COALESCE(r.started_at, r.ended_at) < ?"
        params.append(cutoff)
    else:
        clause = ("COALESCE(r.idle_suspend_count,0) >= ? "
                  "AND COALESCE(r.wake_note,'') = ''")
        params.append(max_suspends)
    params.append(max(1, int(limit)))
    rows = conn.execute(
        "SELECT r.* FROM runs r JOIN tasks t ON t.id=r.task_id "
        "WHERE r.status='suspended' AND r.suspend_kind=? "
        "AND (r.step_id IS NULL OR r.step_id='') "
        "AND (r.workflow_id IS NULL OR r.workflow_id='') "
        "AND COALESCE(r.origin,'') <> 'clarify' "
        "AND COALESCE(r.stage,'') <> 'clarify' "
        "AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
        "AND COALESCE(r.started_at, r.ended_at) IS NOT NULL "
        # #444: queued runs wait for delivery, not idle abandonment.
        "AND NOT EXISTS (SELECT 1 FROM run_deliveries d WHERE d.run_id=r.id "
        "AND d.status IN ('queued','delivering')) "
        "AND " + clause + " "
        "ORDER BY COALESCE(r.started_at, r.ended_at) LIMIT ?",
        tuple(params)).fetchall()
    out: list[dict] = []
    for raw in rows:
        run = dict(raw)
        # Never reap a run that is actually waiting on a human reply/decision.
        try:
            if _slice_has_pending_decision(conn, run):
                continue
            if _legacy_waiting_for_human(conn, run):
                continue
        except Exception:  # noqa: BLE001 —— 分类失败按保守跳过
            continue
        out.append({
            "run_id": run["id"],
            "role_slug": run.get("role_slug"),
            "task_id": run.get("task_id"),
            "origin": run.get("origin"),
            "started_at": run.get("started_at"),
            "idle_suspend_count": int(run.get("idle_suspend_count") or 0),
            "reason": ("idle_suspend_cap"
                       if (max_suspends > 0
                           and int(run.get("idle_suspend_count") or 0)
                           >= max_suspends)
                       else "idle_suspended_ttl"),
        })
    return out


def reap_idle_suspended_runs(conn: sqlite3.Connection, *,
                             now: str | None = None,
                             ttl_seconds: float | None = None,
                             limit: int = 200) -> int:
    """Bounded TTL/count reaper for idle step-less suspended runs on active tasks.

    Only ``suspended/idle`` runs with no step/workflow on non-terminal tasks
    are terminalized (``abandoned``, never physically deleted). Waiting-human
    / clarify / step runs are excluded. Returns the number reaped.
    """
    stamp_dt = parse_utc(now) or now_utc()
    stamp = stamp_dt.isoformat()
    candidates = idle_suspended_run_candidates(
        conn, now=stamp, ttl_seconds=ttl_seconds, limit=limit)
    reaped = 0
    for run in candidates:
        if set_status(
                conn, run["run_id"], "abandoned", ended_at=stamp,
                failure_class="idle_suspended_ttl",
                from_statuses=("suspended",), commit=False):
            ledger.emit_audit(
                conn, role_slug=run.get("role_slug"),
                task_id=run.get("task_id"), action="run.idle_reaped",
                payload=jdumps({
                    "run_id": run["run_id"],
                    "reason": run["reason"],
                    "idle_suspend_count": run["idle_suspend_count"],
                    "ttl_seconds": float(config.SUSPENDED_IDLE_RUN_TTL_SECONDS
                                         if ttl_seconds is None else ttl_seconds),
                    "started_at": run.get("started_at"),
                }),
                now=stamp)
            reaped += 1
    if reaped:
        conn.commit()
    return reaped


def abandon_active_runs_for_task(conn: sqlite3.Connection, task_id: str, *,
                                 failure_class: str | None = None,
                                 commit: bool = True) -> int:
    """把一个任务下所有活跃 run 迁移为 abandoned（任务关闭/委派收口专用）。

    选择候选行再逐条走 ``set_status`` 的 CAS，保证并发终态（例如刚好 completed）
    不会被覆盖。``commit=False`` 让调用方把迁移并入自己的事务。
    """
    rows = conn.execute(
        "SELECT id FROM runs WHERE task_id=? AND status IN ("
        + run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES) + ")",
        (task_id, *run_status.ACTIVE_RUN_STATUSES)).fetchall()
    now = now_iso()
    abandoned = 0
    for row in rows:
        if set_status(
            conn, row["id"], "abandoned", ended_at=now,
            failure_class=failure_class,
            from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False,
        ):
            abandoned += 1
    if commit:
        conn.commit()
    return abandoned


def append_wake_note(conn: sqlite3.Connection, run_id: str | None, note: str,
                     *, once_marker: str | None = None) -> None:
    """追加一次性 continuation；多个派遣结果不会被 COALESCE 吞掉。

    ``once_marker`` 用于 scheduler 重试：同一 marker 已存在时不再重复追加。
    调用方负责 commit（与既有 dispatch 行为一致）。
    """
    if not run_id or not note.strip():
        return
    row = conn.execute(
        "SELECT wake_note FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return
    existing = str(row["wake_note"] or "").strip()
    if once_marker and once_marker in existing:
        return
    merged = (existing + "\n\n" + note.strip()) if existing else note.strip()
    conn.execute(
        "UPDATE runs SET wake_note=?, idle_suspend_count=0 WHERE id=?",
        (merged, run_id))


def clear_wake_note(conn: sqlite3.Connection, run_id: str) -> None:
    """投递/恢复完成后消费一次性 wake note。"""
    conn.execute("UPDATE runs SET wake_note=NULL WHERE id=?", (run_id,))


def reset_idle_suspend_count(conn: sqlite3.Connection, run_id: str) -> None:
    """A new message/mention starts a fresh consecutive-suspension window."""
    conn.execute(
        "UPDATE runs SET idle_suspend_count=0 WHERE id=?", (run_id,))


def consume_wake_note(conn: sqlite3.Connection, run_id: str,
                      expected: str | None) -> bool:
    """按写前读到的原文 CAS 清空 wake note；不清掉渲染后追加的新 note。"""
    cur = conn.execute(
        "UPDATE runs SET wake_note=NULL WHERE id=? "
        "AND COALESCE(wake_note,'')=COALESCE(?,'')",
        (run_id, expected))
    return cur.rowcount > 0


def touch_context_return(conn: sqlite3.Connection, run_id: str) -> None:
    """同一目标重复 arm：只恢复可见性，不刷新 armed_at/attempts/backoff。"""
    conn.execute(
        "UPDATE runs SET context_return_after_turn=1, context_returned_at=NULL "
        "WHERE id=?", (run_id,))


def arm_context_return(conn: sqlite3.Connection, run_id: str, *,
                       return_run_id: str, armed_at: str,
                       context_key: str | None = None) -> None:
    """（重新）arm 上下文回切：重置目标、TTL 与 attempts。

    ``context_key`` 仅在目标变化时传入；同一上下文重新指向目标时保留原 key。
    """
    sets = ["context_return_run_id=?", "context_return_after_turn=1",
            "context_returned_at=NULL", "context_return_attempts=0",
            "context_return_last_attempt_at=NULL", "context_return_armed_at=?"]
    values: list = [return_run_id, armed_at]
    if context_key is not None:
        sets.insert(0, "context_return_context_key=?")
        values.insert(0, context_key)
    conn.execute(
        f"UPDATE runs SET {', '.join(sets)} WHERE id=?", (*values, run_id))


def clear_context_return(conn: sqlite3.Connection, run_id: str, now: str) -> None:
    conn.execute(
        "UPDATE runs SET context_return_after_turn=0, context_returned_at=? WHERE id=?",
        (now, run_id))


def clear_context_return_if_current(conn: sqlite3.Connection, run_id: str, *,
                                    armed_at: str, now: str) -> bool:
    """代际 CAS：只有 armed_at 仍是快照值时才清，避免清掉刚被重新 arm 的目标。"""
    cur = conn.execute(
        "UPDATE runs SET context_return_after_turn=0, context_returned_at=? "
        "WHERE id=? AND context_return_after_turn=1 "
        "AND IFNULL(context_return_armed_at,'')=?",
        (now, run_id, armed_at))
    return cur.rowcount > 0


def claim_context_return_attempt(conn: sqlite3.Connection, run_id: str, *,
                                 attempts: int, attempted_at: str, armed_at: str,
                                 from_statuses: tuple[str, ...]) -> bool:
    """占用一次回切尝试；armed_at 代际 CAS 防止覆盖并发二次 arm。"""
    allowed = tuple(str(s) for s in from_statuses)
    cur = conn.execute(
        "UPDATE runs SET context_return_attempts=?, "
        "context_return_last_attempt_at=? "
        "WHERE id=? AND context_return_after_turn=1 "
        "AND context_returned_at IS NULL "
        "AND status IN (" + ",".join("?" * len(allowed)) + ") "
        "AND IFNULL(context_return_armed_at,'')=?",
        (attempts, attempted_at, run_id, *allowed, armed_at))
    return cur.rowcount > 0


def mark_delivery_started(conn: sqlite3.Connection, run_id: str, *,
                          started_at: str | None = None) -> None:
    """投递时补 started_at 并清 ended_at（续跑重新计时）。"""
    conn.execute(
        "UPDATE runs SET started_at=COALESCE(started_at, ?), ended_at=NULL "
        "WHERE id=?", (started_at or now_iso(), run_id))


def reset_context_rotation_count(conn: sqlite3.Connection, run_id: str) -> bool:
    """正常 turn 结束后把连续上下文轮换计数归零（终态行不修改）。"""
    cur = conn.execute(
        "UPDATE runs SET context_rotation_count=0 WHERE id=? "
        f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
        (run_id,))
    return cur.rowcount > 0


def clear_recovery_markers(conn: sqlite3.Connection, run_id: str) -> None:
    """人工重启：清理旧的失败/恢复标记，避免 UI 继续显示失败徽标。"""
    conn.execute(
        "UPDATE runs SET failure_class=NULL, failure_log_tail_ref=NULL, "
        "ended_at=NULL, recovery_exhausted=0, next_retry_at=NULL, "
        "recovered_by=NULL WHERE id=?", (run_id,))


def mark_recovery_exhausted(conn: sqlite3.Connection, run_id: str, *,
                            suspend_kind: str | None = None,
                            from_statuses: tuple[str, ...] | None = None) -> None:
    """标记恢复预算耗尽；可同时把 suspend_kind 改为 environment。"""
    sets = ["recovery_exhausted=1"]
    values: list = []
    if suspend_kind is not None:
        sets.insert(0, "suspend_kind=?")
        values.append(suspend_kind)
    where = "id=?"
    params: list = [run_id]
    if from_statuses:
        allowed = tuple(str(s) for s in from_statuses)
        where += " AND status IN (" + ",".join("?" * len(allowed)) + ")"
        params.extend(allowed)
    conn.execute(
        f"UPDATE runs SET {', '.join(sets)} WHERE {where}", (*values, *params))


def record_recovery_attempt(conn: sqlite3.Connection, run_id: str, attempt: int,
                            *, ended_at: str | None = None) -> None:
    """记录一次自动恢复尝试（失败 pump 时可写入本次失败时间用于退避）。"""
    if ended_at is None:
        conn.execute(
            "UPDATE runs SET recovery_count=? WHERE id=?", (attempt, run_id))
    else:
        conn.execute(
            "UPDATE runs SET recovery_count=?, ended_at=? WHERE id=?",
            (attempt, ended_at, run_id))


def increment_recovery_count(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute(
        "UPDATE runs SET recovery_count=recovery_count+1 WHERE id=?", (run_id,))


def link_recovery_run(conn: sqlite3.Connection, run_id: str, *,
                      recovered_run_id: str, attempt: int,
                      wake_note: str | None = None) -> None:
    """把新恢复 run 关联回旧 run，并写入自动恢复 note。"""
    conn.execute(
        "UPDATE runs SET recovery_count=?, recovery_of_run_id=?, "
        "wake_note=? WHERE id=?",
        (attempt, recovered_run_id, wake_note, run_id))


def mark_recovered_by(conn: sqlite3.Connection, run_id: str,
                      recovered_by: str) -> None:
    conn.execute(
        "UPDATE runs SET recovered_by=?, next_retry_at=NULL WHERE id=?",
        (recovered_by, run_id))


def mark_spawned(conn: sqlite3.Connection, run_id: str, native_session_id: str,
                 timeout_seconds: float | None = None) -> None:
    """spawn 成功：写会话与 run 级超时，并重置 started_at（续跑重新计时，修 P0-1）。"""
    conn.execute(
        "UPDATE runs SET native_session_id=?, timeout_seconds=?, started_at=?, ended_at=NULL "
        "WHERE id=?",
        (native_session_id, timeout_seconds, now_iso(), run_id),
    )
    conn.commit()


def note_context_rotation(conn: sqlite3.Connection, run_id: str, *,
                          max_rotations: int | None = None) -> str:
    """记录一次上下文轮换；超过连续上限则把 run 判为失败。

    只用于 turn-end 高水位释放等“已经决定换会话”的路径；真正重投状态由调用方
    通过 `reset_run_for_redelivery` 设置。返回 `ok` / `failed` / `skip`。
    """
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or is_terminal_status(row["status"]):
        return "skip"
    count = int(row["context_rotation_count"] or 0) + 1
    if max_rotations is not None and count > max(0, int(max_rotations)):
        conn.execute("UPDATE runs SET context_rotation_count=? WHERE id=?", (count, run_id))
        if set_status(conn, run_id, "failed", ended_at=now_iso(),
                      failure_class="context_rotation_loop",
                      from_statuses=run_status.ACTIVE_RUN_STATUSES):
            ledger.emit_audit(
                conn, role_slug=row["role_slug"],
                task_id=row["task_id"],
                action="session.context_rotation_failed",
                payload=jdumps({"run_id": run_id, "count": count}),
                now=now_iso())
            try:
                from . import context_fit
                context_fit.observe_shadow(
                    conn, run_id=run_id,
                    trigger=context_fit.TRIGGER_ROTATION_LOOP)
            except Exception:  # noqa: BLE001 — shadow must not affect failure
                pass
            conn.commit()
        return "failed"
    conn.execute("UPDATE runs SET context_rotation_count=? WHERE id=?", (count, run_id))
    conn.commit()
    return "ok"


def reset_run_for_redelivery(conn: sqlite3.Connection, run_id: str, *,
                             reason: str = "context rotation",
                             max_rotations: int | None = None) -> str:
    """主动换会话（非错误）：清 run 的会话标记并重新投递，不消耗失败预算。

    与 `register_context_overflow` 的区别：这是正常上下文管理（达到水位主动换新），
    不应计入“溢出重试次数”，也不会因此通知人类；但连续轮换必须有上限，
    防止 CIC 本身超过硬阈值时无限 kill→CIC→spawn。
    """
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or is_terminal_status(row["status"]):
        return "skip"
    count = int(row["context_rotation_count"] or 0) + 1
    if max_rotations is not None and count > max(0, int(max_rotations)):
        conn.execute("UPDATE runs SET context_rotation_count=? WHERE id=?", (count, run_id))
        if set_status(conn, run_id, "failed", ended_at=now_iso(),
                      failure_class="context_rotation_loop",
                      from_statuses=run_status.ACTIVE_RUN_STATUSES):
            ledger.emit_audit(
                conn, role_slug=row["role_slug"],
                task_id=row["task_id"],
                action="session.context_rotation_failed",
                payload=jdumps({"run_id": run_id, "reason": reason, "count": count}),
                now=now_iso())
            try:
                from . import context_fit
                context_fit.observe_shadow(
                    conn, run_id=run_id,
                    trigger=context_fit.TRIGGER_ROTATION_LOOP)
            except Exception:  # noqa: BLE001 — shadow must not affect failure
                pass
            conn.commit()
        return "failed"
    # 更新 started_at，使 reset 前被 monitor 捕获的 process_exit 因 observed_started_at
    # 陈旧而让路；不能只把状态改回 created。
    cur = conn.execute(
        "UPDATE runs SET context_rotation_count=?, native_session_id=NULL, "
        "started_at=?, ended_at=NULL WHERE id=? AND status NOT IN "
        f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
        (count, now_iso(), run_id))
    conn.commit()
    if cur.rowcount != 1:
        return "skip"
    if not set_status(conn, run_id, "created", from_statuses=run_status.ACTIVE_RUN_STATUSES):
        return "skip"
    ledger.emit_audit(
        conn, role_slug=row["role_slug"],
        task_id=row["task_id"],
        action="session.context_rotation",
        payload=jdumps({"run_id": run_id, "reason": reason, "count": count}),
        now=now_iso())
    conn.commit()
    return "retry"


def recover_run_after_session_loss(conn: sqlite3.Connection, run_id: str, *,
                                   max_attempts: int | None = None,
                                   reason: str = "",
                                   failure_message: str | None = None) -> str:
    """`--resume` 的目标会话已不存在：同一 run 清会话后自动重投，或超限失败。

    Claude Code 在磁盘上找不到会话时会立即以非零码退出；这里不创建新 run，
    而是清掉 run 的认证会话标记并把状态退回 ``created``，让下一次 ``wake``
    用新会话 + CIC 重投同一份工作。``recovery_count`` 是唯一预算，超过
    ``RESUME_FALLBACK_MAX_ATTEMPTS`` 后判 ``failed/resume_unavailable``。

    返回 ``retry`` / ``failed`` / ``skip``。终态、等人工或并发终态的 run 一律
    ``skip``，不消耗预算。
    """
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or is_terminal_status(row["status"]):
        return "skip"
    run = dict(row)
    # v1.81 #282: pinned planner run with a changed/stale brief must not be
    # re-delivered against the old version. Mark it exhausted and notify once.
    from . import clarification as clarification_service
    brief_reason = clarification_service.planner_brief_current(conn, run)
    if brief_reason is not None:
        clarification_service.fail_run_for_brief_change(
            conn, run, brief_reason)
        return "failed"
    # 等待人工的挂起 run 绝不能自动重投（HITL 必须由 human 推动）。
    if str(run.get("status")) == run_status.SUSPENDED_RUN_STATUSES[0] \
            and not suspended_auto_recoverable(conn, run):
        return "skip"
    from . import wait_catalog
    if run.get("task_id") and run.get("role_slug") and (
            wait_catalog.run_wait_fact(conn, run).waiting_for_human):
        return "skip"
    limit = (int(config.RESUME_FALLBACK_MAX_ATTEMPTS)
             if max_attempts is None else int(max_attempts))
    attempt = int(run.get("recovery_count") or 0) + 1
    cur = conn.execute(
        "UPDATE runs SET recovery_count=?, native_session_id=NULL, "
        "started_at=?, ended_at=NULL WHERE id=? AND status NOT IN "
        f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
        (attempt, now_iso(), run_id),
    )
    conn.commit()
    if cur.rowcount != 1:
        return "skip"
    if attempt <= max(0, limit):
        if not set_status(conn, run_id, "created",
                          from_statuses=run_status.ACTIVE_RUN_STATUSES):
            return "skip"
        outcome = "retry"
    else:
        if not set_status(conn, run_id, "failed", ended_at=now_iso(),
                          failure_class="resume_unavailable",
                          failure_message=failure_message,
                          from_statuses=run_status.ACTIVE_RUN_STATUSES):
            return "skip"
        # 预算耗尽后不再交给通用 failed-run 恢复，避免同一故障无限换新 run。
        mark_recovery_exhausted(conn, run_id, from_statuses=("failed",))
        outcome = "failed"
    ledger.emit_audit(
        conn, role_slug=run.get("role_slug"), task_id=run.get("task_id"),
        action="session.resume_unavailable",
        payload=jdumps({"run_id": run_id, "reason": reason,
                        "attempt": attempt, "max_attempts": limit,
                        "outcome": outcome}),
        now=now_iso())
    conn.commit()
    return outcome


def register_context_overflow(conn: sqlite3.Connection, run_id: str, *,
                              max_retries: int, reason: str = "") -> str:
    """上下文溢出后的 run 处置：清会话回 created 重投，或超限判失败。

    返回 `retry` / `failed` / `skip`（run 不存在或已终态）。调用方在 `retry` 时
    泵 `wake`，`spawn` 会因 `cic_pending`/高水位走新会话 + CIC。
    """
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or is_terminal_status(row["status"]):
        return "skip"
    attempt = int(row["context_reset_count"] or 0) + 1
    cur = conn.execute(
        "UPDATE runs SET context_reset_count=?, native_session_id=NULL, "
        "started_at=?, ended_at=NULL WHERE id=? AND status NOT IN "
        f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
        (attempt, now_iso(), run_id),
    )
    conn.commit()
    if cur.rowcount != 1:
        return "skip"
    outcome = "retry" if attempt <= max(0, int(max_retries)) else "failed"
    if outcome == "retry":
        if not set_status(conn, run_id, "created", from_statuses=run_status.ACTIVE_RUN_STATUSES):
            outcome = "skip"
    else:
        if not set_status(conn, run_id, "failed", ended_at=now_iso(),
                          failure_class="context_overflow",
                          from_statuses=run_status.ACTIVE_RUN_STATUSES):
            outcome = "skip"
    ledger.emit_audit(
        conn, role_slug=row["role_slug"],
        task_id=row["task_id"],
        action="session.context_overflow",
        payload=jdumps({"run_id": run_id, "reason": reason, "attempt": attempt,
                 "outcome": outcome}),
        now=now_iso())
    try:
        from . import context_fit
        context_fit.observe_shadow(
            conn, run_id=run_id, trigger=context_fit.TRIGGER_OVERFLOW)
    except Exception:  # noqa: BLE001 — shadow must not affect retry/failure
        pass
    conn.commit()
    return outcome


SUSPEND_WAITING_HUMAN = "waiting_human"
SUSPEND_ENVIRONMENT = "environment"
SUSPEND_SYSTEM_RESTART = "system_restart"
SUSPEND_IDLE = "idle"
# #340: an operator paused this workflow's execution; it must not be resumed
# automatically by the watchdog.
SUSPEND_WORKFLOW_PAUSED = "workflow_paused"


def _slice_has_pending_decision(conn: sqlite3.Connection, run: dict) -> bool:
    """slice 级 pending 决策优先于旧的 role+slice_key 判断。"""
    workflow_id = run.get("workflow_id")
    step_id = run.get("step_id")
    if not workflow_id or not step_id:
        return False
    try:
        from . import slice_decisions
        return slice_decisions.pending_for_slice(
            conn, workflow_id, step_id) is not None
    except Exception:  # noqa: BLE001 —— 查询失败不影响分类
        return False


def _legacy_waiting_for_human(conn: sqlite3.Connection, run: dict) -> bool:
    """是否等待人类（统一消费 Wait Catalog 的 run_wait_fact）。"""
    task_id = run.get("task_id")
    role = run.get("role_slug")
    if not task_id or not role:
        return False
    try:
        from . import wait_catalog
        return wait_catalog.run_wait_fact(conn, run).waiting_for_human
    except Exception:  # noqa: BLE001 —— 分类失败按普通挂起处理
        return False


def suspend_kind_for(conn: sqlite3.Connection, run: dict) -> str:
    """挂起原因分类：等人回复 / 环境 / 系统重启 / 空闲等待。

    ``waiting_human`` 是旧分类，可能因 human 已回复或新一次 execution 取代而失效；
    遇到显式 ``waiting_human`` 时重新校验，避免陈旧分类永久阻塞。新 slice 级
    ``decision_requests`` 始终优先。
    """
    explicit = str(run.get("suspend_kind") or "")
    if explicit == SUSPEND_WAITING_HUMAN:
        if _slice_has_pending_decision(conn, run):
            return SUSPEND_WAITING_HUMAN
        if _legacy_waiting_for_human(conn, run):
            return SUSPEND_WAITING_HUMAN
        # 只有在具备 task/role 上下文、能确认等待已消失时才降级；上下文不足
        # （例如只传 suspend_kind 的分类调用）保持原分类，避免误自动恢复。
        if run.get("task_id") and run.get("role_slug"):
            return SUSPEND_IDLE
        return SUSPEND_WAITING_HUMAN
    if explicit:
        return explicit
    if _slice_has_pending_decision(conn, run):
        return SUSPEND_WAITING_HUMAN
    if _legacy_waiting_for_human(conn, run):
        return SUSPEND_WAITING_HUMAN
    return SUSPEND_IDLE


def suspended_auto_recoverable(conn: sqlite3.Connection, run: dict) -> bool:
    """suspended run 是否允许调度器自动唤醒。

    ``waiting_human`` 必须由 human 的回复/评审推动，绝不能走自动恢复；
    environment/system_restart/idle 可在环境修复或外部事件后恢复。
    """
    if _slice_has_pending_decision(conn, run):
        return False
    if suspend_kind_for(conn, run) in (
            SUSPEND_WAITING_HUMAN, SUSPEND_WORKFLOW_PAUSED):
        return False
    if _legacy_waiting_for_human(conn, run):
        return False
    return True


def suspend_active(conn: sqlite3.Connection) -> int:
    """优雅停机：活跃 run（running/projecting）终止子进程并转 suspended（可 @mention 唤醒续跑）。

    suspended 不是失败：不写 ended_at、不写 failure_class；无进程的「挂起等待」run 同样归入。
    """
    from ..platform import factory  # 惰性导入，避免 services→platform 顶层循环

    pm = factory.get_platform()[0]
    n = 0
    for r in conn.execute(
        "SELECT id, native_session_id FROM runs WHERE status IN ('running','projecting')"
    ).fetchall():
        if r["native_session_id"]:
            try:
                pm.terminate(r["native_session_id"])
            except Exception:  # noqa: BLE001 —— 停机路径尽力而为
                pass
        set_status(conn, r["id"], "suspended",
                   suspend_kind=SUSPEND_SYSTEM_RESTART,
                   from_statuses=("running", "projecting"))
        n += 1
    conn.commit()
    return n


def heal_stale_runs(conn: sqlite3.Connection) -> dict:
    """启动自愈：上一实例崩溃遗留的 running/projecting run 转 suspended（先终止孤儿进程）。"""
    from ..platform import factory

    pm = factory.get_platform()[0]
    healed = terminated = 0
    for r in conn.execute(
        "SELECT id, native_session_id FROM runs WHERE status IN ('running','projecting')"
    ).fetchall():
        sid = r["native_session_id"]
        if sid:
            try:
                if pm.probe(sid).alive:
                    pm.terminate(sid)  # 孤儿进程（其 CLI 回调已无服务端可寻）
                    terminated += 1
            except Exception:  # noqa: BLE001
                pass
        set_status(conn, r["id"], "suspended",
                   suspend_kind=SUSPEND_SYSTEM_RESTART,
                   from_statuses=("running", "projecting"))
        healed += 1
    conn.commit()
    return {"healed": healed, "terminated": terminated}


def abandon_orphan_active_runs(conn: sqlite3.Connection) -> int:
    """回收角色已删除但 run 仍活跃的残留会话。

    角色不存在时这些 run 不可能再被合法唤醒；标 abandoned 保留历史，并尽量终止
    遗留进程，避免实时看板继续显示幽灵会话。
    """
    rows = conn.execute(
        "SELECT r.id, r.native_session_id FROM runs r "
        "LEFT JOIN roles ro ON ro.slug=r.role_slug "
        "WHERE ro.slug IS NULL AND r.status IN ("
        + run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES) + ")",
        run_status.ACTIVE_RUN_STATUSES,
    ).fetchall()
    if not rows:
        return 0
    try:
        from ..platform import factory
        pm = factory.get_platform()[0]
    except Exception:  # noqa: BLE001
        pm = None
    abandoned = 0
    for row in rows:
        rid, native_session_id = row[0], row[1]
        if pm is not None and native_session_id:
            try:
                pm.terminate(native_session_id)
            except Exception:  # noqa: BLE001 —— 启动自愈尽力而为
                pass
        if set_status(
            conn, rid, "abandoned", ended_at=now_iso(),
            failure_class="role_missing", from_statuses=run_status.ACTIVE_RUN_STATUSES,
        ):
            abandoned += 1
    return abandoned


def rebase_started_at_after_stall(conn: sqlite3.Connection, run_id: str,
                                  started_at: str) -> bool:
    """Shift an active run's start clock past a scheduler/host suspension gap."""
    cur = conn.execute(
        "UPDATE runs SET started_at=? WHERE id=? AND status IN "
        "('created','projecting','running')", (started_at, run_id))
    return bool(cur.rowcount)


def terminate_run_process(conn: sqlite3.Connection, run_id: str, *,
                          daemon=None) -> bool:
    """Best-effort termination of the OS process currently serving a run.

    Used when a step's lease expires so an old Attempt cannot keep writing its
    process/log after the run has been failed and re-dispatched. Fencing still
    rejects any late API write, but terminating the process closes the orphan
    window. Persistent role processes are killed only when the run is still
    their bound ``current_run_id``; one-shot processes are terminated by
    ``native_session_id``.
    """
    row = conn.execute(
        "SELECT id, role_slug, native_session_id, status FROM runs WHERE id=?",
        (run_id,)).fetchone()
    if row is None:
        return False
    run = dict(row)
    sid = str(run.get("native_session_id") or "")
    if not sid:
        return False
    terminated = False
    if sid.startswith("rs:"):
        role = str(run.get("role_slug") or sid[3:])
        mgr = daemon
        if mgr is None:
            try:
                from . import daemon as daemon_service
                mgr = daemon_service.get_manager()
            except Exception:  # noqa: BLE001 — no manager: fencing isolates
                mgr = None
        if mgr is not None:
            clear = getattr(mgr, "clear_run", None)
            if callable(clear):
                try:
                    terminated = bool(clear(role, str(run_id)))
                except Exception:  # noqa: BLE001 — best effort
                    terminated = False
        return terminated
    try:
        from ..platform import factory
        pm = factory.get_platform()[0]
        pm.terminate(sid)
        return True
    except Exception:  # noqa: BLE001 — best effort; fence remains authoritative
        return False


def set_native_session(conn: sqlite3.Connection, run_id: str, native_session_id: str | None) -> None:
    conn.execute("UPDATE runs SET native_session_id=? WHERE id=?", (native_session_id, run_id))
    conn.commit()


def set_sandbox_instance(conn: sqlite3.Connection, run_id: str,
                         instance_id: str | None) -> None:
    """只写 run 的沙箱实例引用；绝不触碰 status/CAS。"""
    conn.execute("UPDATE runs SET sandbox_instance_id=? WHERE id=?", (instance_id, run_id))
    conn.commit()


def _worktree_path(run_id: str) -> Path:
    return task_paths.run_worktree_path(run_id)


def _log_path(role_slug: str, run_id: str) -> Path:
    return task_paths.run_log_path(role_slug, run_id)


def run_timeline(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    """该 run 的生命周期迁移事件（kind='run' 的 activities），供运行会话详情追溯。"""
    out = []
    for r in conn.execute(
        "SELECT id, role_slug, task_id, run_id, kind, payload_json, created_at "
        "FROM activities WHERE run_id=? AND kind='run' ORDER BY created_at, id", (run_id,)
    ).fetchall():
        out.append({
            "key": f"activity-{r['id']}",
            "ts": r["created_at"],
            "kind": r["kind"],
            "role": r["role_slug"],
            "task_id": r["task_id"],
            "run_id": r["run_id"],
            "payload": jloads(r["payload_json"], {}),
        })
    return out


def _drop_incomplete_utf8_tail(data: bytes) -> bytes:
    """只在整个数据是合法 UTF-8、且末尾缺续字节时丢弃残片。

    日志可能正被并发追加（末尾半个字符）。GBK/混合编码日志保持原样交给
    逐行回退，避免把完整的 GBK 末字符误当 UTF-8 残片删掉。
    """
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        decoder.decode(data, final=False)
    except UnicodeDecodeError:
        return data
    try:
        decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        # 增量解码器缓冲的就是末尾残片；exc.start 是相对缓冲区的偏移。
        tail_len = len(exc.object or b"")
        return data[:-tail_len] if 0 < tail_len <= 3 else data
    return data


def _read_log_tail(path: Path, limit: int = RUN_LOG_TAIL_BYTES) -> tuple[bytes, bool]:
    """读取日志末尾 limit 字节；返回 (data, truncated)。

    截断点必须落在完整字符/整行边界，否则首条残行会被解码回退成乱码
    （UTF-8 多字节被切成两半，或在 GBK 行中间起头）。
    """
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        if size <= limit:
            fh.seek(0)
            return _drop_incomplete_utf8_tail(fh.read()), False
        start = size - limit
        # 切点前一字节是换行 → 尾部正好从一行开头开始，保留首行。
        fh.seek(start - 1)
        at_line_start = fh.read(1) == b"\n"
        fh.seek(start)
        data = fh.read()
    if not at_line_start:
        # 丢掉截断点处的 UTF-8 续字节（最多 3 个）。
        skip = 0
        while skip < len(data) and skip < 3 and 0x80 <= data[skip] <= 0xBF:
            skip += 1
        if skip:
            data = data[skip:]
        # 从下一条完整行开始，避免展示半行。
        newline = data.find(b"\n")
        if newline != -1:
            data = data[newline + 1:]
    # 正在追加时末尾可能是半个字符：先丢掉不完整序列再解码。
    if data and not data.endswith(b"\n"):
        data = _drop_incomplete_utf8_tail(data)
    return data, True


def read_log_tail_text(log_path: str | Path | None,
                       limit: int = RUN_LOG_TAIL_BYTES) -> str:
    """Decoded tail of a run log, for failure-evidence classification.

    Best-effort: a missing/unreadable log yields ``""`` (unknown evidence).
    """
    if not log_path:
        return ""
    path = Path(log_path)
    if not path.exists():
        return ""
    try:
        data, _truncated = _read_log_tail(path, limit=limit)
    except OSError:
        return ""
    return decode_text_file(data)


def get_run_log(conn: sqlite3.Connection, run_id: str) -> dict:
    """读该 run 的 stdout/stderr 日志文件（末尾最多 200KB，避免大文件撑爆响应）。"""
    run = get_run(conn, run_id)
    if not run:
        return {"run_id": run_id, "content": "", "exists": False}
    p = Path(run["log_path"]) if run.get("log_path") else None
    if not p or not p.exists():
        return {"run_id": run_id, "content": "", "exists": False}
    try:
        data, truncated = _read_log_tail(p)
    except OSError:
        return {"run_id": run_id, "content": "", "exists": False}
    content = decode_text_file(data)
    if truncated:
        # 先解码再拼提示：ASCII 提示与残字节混在同一行会触发 locale 回退。
        content = f"... (truncated, showing last {len(data)} bytes)\n" + content
    return {"run_id": run_id, "log_path": str(p), "exists": True,
            "content": content}


def get_snapshot(conn: sqlite3.Connection, run_id: str) -> dict | None:
    """解析该 run 冻结的 profile 快照（config_snapshots by digest）。"""
    run = get_run(conn, run_id)
    if not run or not run.get("profile_snapshot"):
        return None
    row = conn.execute(
        "SELECT payload_json FROM config_snapshots WHERE digest=?", (run["profile_snapshot"],)
    ).fetchone()
    return jloads(row["payload_json"], {}) if row else None


def _create_worktree(conn: sqlite3.Connection, run_id: str, role_slug: str, task_id: str | None, worktree: Path) -> bool:
    """分支隔离（§4.3）：在共享 repo 上开独立 worktree + agent/<slug>/<task> 分支。

    best-effort：repo 不存在或非 git checkout 时返回 False，run 保持 status='created'，
    后续 spawn 节点回退到 agent home 投影/执行。不再在此置 running（running 归 spawn 节点）。
    """
    if not task_id:
        return False
    task = tasks_service.get(conn, task_id)
    # 执行数据来源优先取 task workspace.source_repo；旧数据/直接插入回退 tasks.repo。
    ws = conn.execute(
        "SELECT source_repo FROM task_workspaces WHERE task_id=?", (task_id,)
    ).fetchone()
    repo_name = (ws["source_repo"] if ws is not None else None) \
        or (task or {}).get("repo")
    if not repo_name:
        return False
    try:
        validate_repo_name(repo_name)
    except ValueError:
        return False
    repo_path = config.REPOS_DIR / safe_repo_segment(str(repo_name))
    if not (repo_path / ".git").exists():
        return False
    branch = f"agent/{role_slug}/{task_id}"
    try:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "add", "-b", branch, str(worktree)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        _exclude_sandbox_home(worktree)
        return True
    except Exception:  # noqa: BLE001
        return False


def _exclude_sandbox_home(worktree: Path) -> None:
    """把 `.anvil/` 写入 worktree 的 git exclude，避免沙箱 HOME 污染状态/提交。"""
    try:
        rel = subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "--git-path", "info/exclude"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10,
        )
        if rel.returncode != 0 or not (rel.stdout or "").strip():
            return
        path = Path(rel.stdout.strip())
        if not path.is_absolute():
            path = worktree / path
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if ".anvil/" not in existing.splitlines():
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                if existing and not existing.endswith("\n"):
                    fh.write("\n")
                fh.write(".anvil/\n")
    except Exception:  # noqa: BLE001 —— 排除失败仍由 diff 过滤兜底
        pass


def list_subagents(conn: sqlite3.Connection, *, run_id: str | None = None,
                   role_slug: str | None = None, task_id: str | None = None,
                   status: str | None = None,
                   limit: int = 100) -> list[dict]:
    """运行时 subagent 的只读历史（观测语义；不参与调度）。"""
    clauses: list[str] = []
    params: list = []
    if run_id:
        clauses.append("run_id=?"); params.append(run_id)
    if role_slug:
        clauses.append("role_slug=?"); params.append(role_slug)
    if task_id:
        clauses.append("task_id=?"); params.append(task_id)
    if status:
        clauses.append("status=?"); params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM run_subagents{where} "
        "ORDER BY started_at DESC, rowid DESC LIMIT ?",
        (*params, max(1, min(int(limit or 100), 500)))).fetchall()
    return [strip_deprecated_cycle_fields(dict(r)) for r in rows]
