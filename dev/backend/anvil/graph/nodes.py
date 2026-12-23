"""Run-lifecycle 图节点（project / spawn / submit / await_review / review / process_exit）。

每个节点通过 `config["configurable"]["db_path"]` 开自己的连接、用 `thread_id`（= run_id）
读写 `runs` 行（写一律经 `services.runs`）。节点不重复调用 `services.tasks.*`——任务 5 态由
端点负责变更（保住既有测试契约）。

interrupt 恢复会从被 interrupt 的节点顶部重跑，因此 `interrupt()` 必须放在幂等节点里
（`await_review_node`），非幂等副作用放在它前面的 `submit_node`。
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import logging
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from langgraph.types import interrupt

from .. import config
from .. import config as app_config
from .. import run_status
from .. import shutdown as shutdown_service
from ..db import open_conn
from ..platform import factory
from ..services import (
    context_budget as context_budget_service,
    context_manifest as context_manifest_service,
    failure_taxonomy,
    knowledge as knowledge_service,
    ledger,
    memory as memory_service,
    roles as roles_service,
    runs as runs_service,
    runtime as runtime_service,
    sandbox as sandbox_service,
    tasks as tasks_service,
    tooling as tooling_service,
)
from ..services.mention_intent import MentionContext
from ..services.tasks.timeline_sql import (
    activity_scope_matches,
    cycle_scope_sql,
)
from ..util import jdumps, jloads, now_iso, read_text_file

logger = logging.getLogger("anvil.nodes")
from . import render


def _ctx(config) -> tuple[str, sqlite3.Connection]:
    """从 config 取 run_id（thread_id）与 db_path，开独立连接。"""
    cfg = config["configurable"]
    return cfg["thread_id"], open_conn(cfg["db_path"])


def _run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def _task(conn: sqlite3.Connection, task_id: str | None) -> dict | None:
    if not task_id:
        return None
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["scope_paths"] = jloads(d.pop("scope_paths_json"), [])
    d["acceptance"] = jloads(d.pop("acceptance_json"), [])
    d["tags"] = jloads(d.pop("tags_json", "[]"), [])
    return d


def _effective(conn: sqlite3.Connection, run: dict) -> dict:
    digest = run.get("profile_snapshot")
    if digest:
        row = conn.execute("SELECT payload_json FROM config_snapshots WHERE digest=?", (digest,)).fetchone()
        if row:
            return jloads(row["payload_json"], {})
    return roles_service.effective_config(conn, run["role_slug"]) or {}


def _runtime_id(effective: dict) -> str | None:
    rt = (effective.get("projection") or {}).get("runtime")
    if isinstance(rt, dict):
        return rt.get("id")
    return rt or None


def _persistent_session(conn: sqlite3.Connection, effective: dict) -> dict | None:
    """该角色运行时是否走常驻会话模式（claude-code stream-json 等）。"""
    from ..services import daemon as daemon_service

    mgr = daemon_service.get_manager()
    if not (mgr and mgr.enabled):
        return None
    runtime_id = _runtime_id(effective) or config.DEFAULT_RUNTIME
    definition = runtime_service.load_definitions().get(runtime_id) or {}
    sess = definition.get("session") or {}
    if sess.get("mode") != "persistent":
        return None
    return {"definition": definition, "session": sess, "runtime_id": runtime_id}


def _workspace_env(role_slug: str, workspace_path: str,
                   run_home: Path | None = None) -> dict:
    """运行时目录边界：任务 workspace（可写）/ 角色 home（私有）/ 知识库（只读）。

    ``run_home`` is the materialized pinned snapshot for this run; the runtime
    reads Role content from it instead of the live role home.
    """
    return {
        "ANVIL_ROLE_HOME": str(run_home or (config.AGENTS_DIR / role_slug)),
        "ANVIL_TASK_WORKSPACE": str(workspace_path),
        "ANVIL_KNOWLEDGE_ROOT": str(config.KNOWLEDGE_REPOS_DIR),
        "ANVIL_CHANNEL_ROOT": str(config.CHANNELS_DIR),
    }


class _RunSnapshotFailure(Exception):
    """The run's pinned snapshot cannot be used; the run was failed closed."""


def _fail_run_for_snapshot(conn: sqlite3.Connection, run: dict, reason) -> None:
    """Record an auditable failure and ensure no process is spawned."""
    runs_service.set_status(
        conn, run["id"], "failed", ended_at=now_iso(),
        failure_class="role_snapshot_unavailable", failure_message=str(reason),
        from_statuses=run_status.ACTIVE_RUN_STATUSES)
    ledger.emit_audit(
        conn, role_slug=run.get("role_slug"), task_id=run.get("task_id"),
        action="run.snapshot_unavailable",
        payload={"role": run.get("role_slug"), "run_id": run["id"],
                 "version": run.get("role_snapshot_version"),
                 "reason": str(reason)},
        now=now_iso())
    conn.commit()


def _run_home_for_execution(conn: sqlite3.Connection, run: dict) -> Path | None:
    """Materialize/verify the run's pinned published snapshot.

    Returns ``None`` for a legacy/unpinned run (current live read path). A
    pinned run whose snapshot is missing or has drifted is failed closed and
    raises :class:`_RunSnapshotFailure`; callers must not spawn.
    """
    from ..services import role_space
    try:
        return role_space.run_home_for_row(conn, run)
    except role_space.SnapshotUnavailable as exc:
        _fail_run_for_snapshot(conn, run, exc)
        raise _RunSnapshotFailure(str(exc)) from exc


def _render_persistent(conn: sqlite3.Connection, run: dict, task: dict | None,
                       effective: dict, role: dict, workspace_path: str,
                       run_home: Path | None = None):
    """常驻模式的启动模板：args_new / args_resume 由 daemon 在 spawn 时按 session_id 渲染。"""
    runtime_id = _runtime_id(effective) or config.DEFAULT_RUNTIME
    definition = runtime_service.load_definitions().get(runtime_id) or {}
    rt_row = runtime_service.get(conn, runtime_id) or {}
    executable = (
        rt_row.get("executable_path")
        or definition.get("executable") or definition.get("executable_path")
        or runtime_id
    )
    executable = runtime_service.effective_executable(executable) or executable
    rt_cfg = (effective.get("projection") or {}).get("runtime") or {}
    if not isinstance(rt_cfg, dict):
        rt_cfg = {}
    permission_mode = rt_cfg.get("permission_mode") or config.DEFAULT_PERMISSION_MODE
    effort = (rt_cfg.get("effort")
              or roles_service.runtime_effort((role or {}).get("definition") or {}))
    model_pool = rt_cfg.get("model_pool") or []
    context_window_floor = rt_cfg.get("context_window_floor")
    sess = definition.get("session") or {}
    inv = definition.get("invocation") or {}
    timeout = float(inv.get("timeout_seconds") or 3600)
    ctx = {
        "permission_mode": permission_mode,
        "effort": effort,
        "workspace_path": workspace_path,
        "task_id": task["id"] if task else "",
        "agent_slug": run["role_slug"],
        "session_token": "",  # daemon 注入角色级令牌
    }
    _, cwd, env = render.render_invocation(inv, ctx, default_cwd=workspace_path)
    env.update(_workspace_env(run["role_slug"], workspace_path, run_home))
    if runtime_id == "claude-code":
        # #362：网关 [1m] 只是标签。让常驻 Claude Code 按 200K 预算做原生
        # auto-compact，而不是把会话撑到 1M；窗口下限 150K，避免频繁压缩。
        env.setdefault(
            "CLAUDE_CODE_DISABLE_1M_CONTEXT",
            "1" if config.CLAUDE_DISABLE_1M_CONTEXT else "0")
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(
            _runtime_auto_compact_window(conn, run))
    return (
        executable,
        roles_service.model_args(runtime_id, rt_cfg, list(sess.get("args_new") or [])),
        roles_service.model_args(runtime_id, rt_cfg, list(sess.get("args_resume") or [])),
        cwd, env, timeout, ctx, model_pool, context_window_floor,
        runtime_id, workspace_path,
    )


def _run_field(run, key):
    """Read one field from a run dict or sqlite Row; missing means None."""
    try:
        return run[key]
    except (KeyError, IndexError, TypeError):
        return None


def _run_step_override(conn, run) -> dict | None:
    """The Run's per-step override, owned and read by ContextBudget (#396)."""
    if run is None:
        return None
    override = context_budget_service.override_for_run(
        conn, _run_field(run, "id"))
    if override is not None:
        return override
    return context_budget_service.get_step_override(
        conn, _run_field(run, "workflow_id"), _run_field(run, "step_id"))


def _runtime_auto_compact_window(conn, run) -> int:
    """Runtime auto-compact window for one Run, resolved by ContextBudget.

    The engine and the runtime now derive the same window: a per-step override
    raises it for the retry, the auto-compact floor stops it from thrashing,
    and no override keeps the conservative 200K default.
    """
    override = _run_step_override(conn, run) or {}
    budget = context_budget_service.resolve_context_budget(
        override_window=override.get("window_tokens") or 0,
        cfg=context_budget_service.process_budget_config())
    return budget.runtime_window


def _task_workspace_path(conn: sqlite3.Connection, run: dict) -> str:
    """任务数据存储目录（不是知识库）；无 task_id 时返回空串。"""
    task_id = run.get("task_id")
    if not task_id:
        return ""
    from ..services import task_workspace as task_workspace_service
    # 派遣子任务与来源 task 共享 workspace/cwd，保证回切时 --resume 不因 cwd 变化轮换。
    return task_workspace_service.resolve_for_task(conn, task_id, create=True)


def _run_workspace_path(conn: sqlite3.Connection, run: dict, role: dict,
                        effective: dict, run_home: Path | None = None) -> str:
    """常驻运行：同一 (role, task) 复用第一次确定的 workspace/cwd。

    Claude Code 的会话按 cwd 分目录；如果每个 run 都建新 worktree，--resume 会
    找不到旧会话。优先级：
    1) 该任务槽已记录的 workspace（且不是旧的共享角色 home）；
    2) 本次 run 的 worktree（代码任务）；
    3) 任务 workspace（每任务独立数据目录）；
    4) 角色 home（回退/无任务运行）。
    旧槽指向角色 home 时会被忽略，首次唤醒触发一次 CIC 轮换。
    """
    role_home = str(role.get("home_path") or "")
    task_id = run.get("task_id")
    task = tasks_service.get(conn, task_id) if task_id else None
    if task and task.get("type") in ("dispatch", "dispatched") and task.get("parent_id"):
        # 派遣子任务必须与来源 task 使用同一 cwd；不能被旧槽/旧 worktree 覆盖。
        shared = _task_workspace_path(conn, run)
        if shared:
            return shared
    if _persistent_session(conn, effective) and run.get("task_id"):
        from ..services import daemon as daemon_service
        # 同一 task 的 workspace 在 slice 间共享；优先精确槽，再回退同 task 任意槽。
        target_key = daemon_service.context_key(
            run["task_id"], run.get("cycle_key"), origin=run.get("origin"),
            slice_id=str(run.get("step_id") or "").strip() or None)
        row = conn.execute(
            "SELECT workspace_path FROM role_task_sessions "
            "WHERE role_slug=? AND task_key=?",
            (run["role_slug"], target_key),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT workspace_path FROM role_task_sessions "
                "WHERE role_slug=? AND task_id=? "
                "ORDER BY COALESCE(last_active_at, updated_at) DESC LIMIT 1",
                (run["role_slug"], run["task_id"]),
            ).fetchone()
        slot_ws = row["workspace_path"] if row is not None else None
        if slot_ws:
            p = Path(slot_ws)
            # 旧数据把角色 home 当作任务 workspace；迁移到 per-task dir。
            if p.exists() and str(p) != role_home:
                return str(p)
    wt = run.get("worktree_path")
    if wt and Path(wt).exists():
        return wt
    tw = _task_workspace_path(conn, run)
    if tw:
        return tw
    return str(run_home) if run_home is not None else (
        role_home or str(config.AGENTS_DIR / run["role_slug"]))


def _instruction_md(role: dict) -> str:
    home = role.get("home_path")
    if not home:
        return ""
    try:
        return read_text_file(Path(home) / "instruction.md")
    except OSError:
        return ""


def _clip_text(text: str, max_chars: int) -> str:
    """P0-3 注入预算：超出字符上限时保留尾部，并显式标注截断（避免 context rot）。"""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    tail = text[-max_chars:]
    # 尽量从行边界开始，避免半行
    nl = tail.find("\n")
    if 0 <= nl < 200:
        tail = tail[nl + 1:]
    return "…（更早的会话已省略）\n" + tail


def _timeline_in_scope(entry: dict, slice_key: str | None,
                       task_wide: bool = False) -> bool:
    return activity_scope_matches(
        entry.get("cycle_key"), entry.get("step_id"),
        slice_key=slice_key, task_wide=task_wide)


# Prompt-render transcript reads are bounded to the newest N events.  The
# full task timeline read model resolves every mention's lifecycle (multiple
# SQL per mention), which made wake rendering scale with task history.
_TRANSCRIPT_QUERY_LIMIT = 100


def _bounded_transcript_rows(conn: sqlite3.Connection, task_id: str, *,
                             limit: int,
                             slice_key: str | None = None,
                             task_wide: bool = False) -> list[dict]:
    """Newest ``limit`` conversation rows from audit + activities, one query.

    Mirrors the timeline's scope filters (audit always task-wide; activities
    filtered by cycle_key) and ordering ``(created_at, key)`` without loading
    full history or running mention lifecycle resolution.
    """
    audit_sql = (
        "SELECT 'audit' AS src, id, role_slug, action AS kind, "
        "payload_json, created_at FROM audit "
        "WHERE task_id=? AND action!='dispatch.decision' "
        "AND action NOT LIKE 'human_todo.%'")
    audit_params: list = [task_id]
    activity_sql = (
        "SELECT 'activity' AS src, id, role_slug, kind, payload_json, "
        "created_at FROM activities WHERE task_id=?")
    activity_params: list = [task_id]
    scoped = str(slice_key or "").strip() or None
    scope_clauses, scope_params = cycle_scope_sql(
        scoped, task_wide=task_wide)
    if scope_clauses:
        activity_sql += " AND " + " AND ".join(scope_clauses)
        activity_params.extend(scope_params)
    sql = (
        "SELECT * FROM (" + audit_sql + " UNION ALL " + activity_sql + ") "
        "ORDER BY created_at DESC, (src || '-' || id) DESC LIMIT ?")
    rows = conn.execute(
        sql, (*audit_params, *activity_params, max(1, int(limit)))
    ).fetchall()
    out: list[dict] = []
    for row in reversed(rows):
        payload = jloads(row["payload_json"], {})
        out.append({
            "src": row["src"],
            "id": row["id"],
            "role": row["role_slug"],
            "kind": row["kind"],
            "payload": payload if isinstance(payload, dict) else {},
        })
    return out


def _conversation_transcript(conn: sqlite3.Connection, task_id: str | None,
                             max_chars: int = 4000,
                             slice_key: str | None = None,
                             task_wide: bool = False) -> str:
    """把最近任务会话（评论 + @提及 + 认领/提交/评审）拼成对话记录，作为续跑上下文。"""
    if not task_id:
        return ""
    lines: list[str] = []
    for e in _bounded_transcript_rows(
            conn, task_id, limit=_TRANSCRIPT_QUERY_LIMIT,
            slice_key=slice_key, task_wide=task_wide):
        role = e["role"] or "system"
        p = e["payload"] or {}
        if e["kind"] == "comment":
            lines.append(f"[{role}] {p.get('body', '')}")
        elif e["kind"] == "mention":
            lines.append(f"[{role}] @{p.get('target', '')}: {p.get('message', '')}")
        elif e["kind"] == "claim":
            lines.append(f"[{role}] 认领了任务")
        elif e["kind"] == "submit":
            lines.append(f"[{role}] 提交了评审")
        elif e["kind"] == "review":
            lines.append(f"[{role}] 评审 {'通过' if p.get('approve') else '驳回'}")
    return _clip_text("\n".join(lines), max_chars)


def _prompt(task: dict | None, transcript: str = "", extra: str = "",
            protocol: str | None = render.PROTOCOL) -> str:
    # extra（规划协议 / reminder 提示等）始终注入：即使有任务正文也不能被挤掉。
    # planner 自带完整协议，不能再拼通用 PROTOCOL（否则「必须 claim」会覆盖「不要 claim」）。
    head = "\n".join(p for p in (task.get("title"), task.get("description")) if p) if task else ""
    parts = [p for p in (head, extra, transcript, protocol) if p]
    return "\n\n".join(p for p in parts if p)


def _recent_transcript(conn: sqlite3.Connection, task_id: str | None, limit: int = 24,
                       max_chars: int = 1800, slice_key: str | None = None,
                       task_wide: bool = False) -> str:
    """最近 N 条任务会话（评论/@提及/提交/评审），用于步骤/回复上下文注入。"""
    if not task_id:
        return ""
    lines: list[str] = []
    for e in _bounded_transcript_rows(
            conn, task_id, limit=limit,
            slice_key=slice_key, task_wide=task_wide):
        role = e["role"] or "system"
        p = e["payload"] or {}
        if e["kind"] == "comment":
            lines.append(f"[{role}] {p.get('body', '')}")
        elif e["kind"] == "mention":
            lines.append(f"[{role}] @{p.get('target', '')}: {p.get('message', '')}")
        elif e["kind"] == "submit":
            lines.append(f"[{role}] 提交了评审")
        elif e["kind"] == "review":
            lines.append(f"[{role}] 评审 {'通过' if p.get('approve') else '驳回'}")
    return _clip_text("\n".join(lines), max_chars)


def _knowledge_hint(conn: sqlite3.Connection, run: dict,
                    task: dict | None) -> str:
    """紧凑知识提示：warm session 不走 CIC，也能看到知识库入口。"""
    try:
        task_id = run.get("task_id") or (task or {}).get("id")
        is_step = bool(run.get("step_id"))
        return knowledge_service.step_knowledge_hint(
            conn, run["role_slug"], task_id, task,
            max_chars=1200 if is_step else 320,
            compact=not is_step)
    except Exception:  # noqa: BLE001 —— 知识提示失败不阻断唤醒
        return ""


def _is_finding_reviewer(conn: sqlite3.Connection, task: dict | None,
                         role: str | None) -> bool:
    if not task or not task.get("issue_board_enabled") or not role:
        return False
    if role in (task.get("reviewer_roles") or []):
        return True
    tid = task.get("id")
    if not tid:
        return False
    return conn.execute(
        "SELECT 1 FROM task_reviewers WHERE task_id=? AND role_slug=? LIMIT 1",
        (tid, role),
    ).fetchone() is not None


def _with_wake_note(run: dict, text: str) -> str:
    """自动回切的一次性 continuation 放在 prompt 顶部，不改变原协议识别。"""
    note = str(run.get("wake_note") or "").strip()
    if not note:
        return text
    return ("## 回到原切片上下文\n" + note + "\n\n" + text).strip()


def _continuation_header(conn: sqlite3.Connection, run: dict) -> str:
    """步骤续跑头：首次/nudge/restart/回切统一告知当前状态与正确动作。"""
    if not run.get("step_id"):
        return ""
    step = conn.execute(
        "SELECT status, nudge_count, summary, feedback, failure_reason "
        "FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (run.get("workflow_id"), run["step_id"])).fetchone()
    if step is None:
        return ""
    note = str(run.get("wake_note") or "")
    if "manual-restart" in note or "人工重启" in note:
        source = "人工重启"
    elif "step-nudge" in note or "自动唤醒" in note:
        source = "步骤超时 nudge"
    elif "回到原切片" in note or "临时上下文" in note:
        source = "回复结束回切"
    else:
        source = "首次启动/继续"
    lines = [
        f"## 步骤续跑（{source}）",
        f"继续步骤 {run['step_id']}（workflow {run.get('workflow_id') or '-'}，"
        f"角色 {run.get('role_slug') or '-'}）。",
        f"当前步骤状态：{step['status']}；累计自动唤醒 "
        f"{int(step['nudge_count'] or 0)} 次。",
    ]
    if step["summary"]:
        lines.append(f"上次摘要：{str(step['summary'])[:400]}")
    if step["feedback"]:
        lines.append(f"最近反馈：{str(step['feedback'])[:400]}")
    if step["failure_reason"]:
        lines.append(f"失败原因：{str(step['failure_reason'])[:300]}")
    # child task 等待关系：委派/派遣的推进权在 Anvil，提示词必须显式告诉角色。
    try:
        from ..services import workflow as workflow_service
        wf = workflow_service.get_workflow(conn, run["workflow_id"])
        if wf is not None:
            wait = workflow_service.child_task_wait_state(
                conn, wf, run["step_id"], run.get("id"))
            items = "；".join(
                f"{c.get('id')}《{str(c.get('title') or '')[:60]}》{c.get('status')}"
                for c in wait["children"][:3])
            if wait["state"] == "delegation":
                lines.append(
                    f"等待中的委派：{items}。负责人完成后本步骤会被自动唤醒；"
                    "不要重复创建同一委派，也不要空转等待。")
            elif wait["state"] == "delegation_review":
                lines.append(
                    f"待验收的委派：{items}。先 `anvil task delegation-accept` "
                    "或 `delegation-reject` 处理；验收后把子任务结果摘要合入本 "
                    "step 的提交说明，再提交本步骤。")
            elif wait["state"] == "dispatch":
                lines.append("派遣回切已就绪，按回切消息处理后再提交本步骤。")
    except Exception:  # noqa: BLE001 —— 续跑头增强失败不影响主提示词
        pass
    lines.extend([
        "先执行 `anvil step show <workflow-id> --json` 确认步骤仍为 running；"
        "若已 approved/pending/被重排，不要 submit，改为回复或报告当前状态。",
        "旧的交叉确认/重复唤醒可能已处理，不要重复回复同一条消息；确认后继续推进本步骤。",
    ])
    return "\n".join(lines)


def _run_prompt_kind(conn: sqlite3.Connection, run: dict,
                     task: dict | None = None) -> str:
    """判定 run 的 prompt 类型（唯一分类入口）。

    findings | step | planning | reply | task；顺序即优先级。
    """
    prompt = run.get("prompt") or ""
    if prompt.startswith("[anvil:findings]"):
        return "findings"
    if prompt.startswith("[anvil:rsi-reflect]"):
        return "rsi_reflect"
    from ..services import clarification as clarification_service
    if prompt.startswith(clarification_service.CLARIFY_MARKER):
        return "clarify"
    if run.get("step_id"):
        return "step"
    from ..services import planning as planning_service
    if prompt.startswith(planning_service.PLAN_MARKER):
        return "planning"
    if prompt.startswith("[anvil:reply]"):
        return "reply"
    # 工作流任务上的非步骤 run = 被 @ 的会话回复（包括历史遗留无标记的 run）。
    if run.get("task_id"):
        from ..services import workflow as workflow_service
        try:
            if workflow_service.get_for_task(conn, run["task_id"]) is not None:
                return "reply"
        except Exception:  # noqa: BLE001
            pass
    return "task"


def _protocols_for_run(conn: sqlite3.Connection, run: dict,
                       task: dict | None, kind: str) -> str:
    """按 run 类型返回协议块（CLAUDE.md 投影与 prompt 注入共用同一来源）。"""
    if kind == "findings":
        return render.FINDING_PROTOCOL
    if kind == "rsi_reflect":
        return render.RSI_REFLECT_PROTOCOL
    if kind == "step":
        parts = [render.STEP_PROTOCOL]
        if _is_finding_reviewer(conn, task, run.get("role_slug")):
            parts.append(render.STEP_FINDING_PROTOCOL)
        return "\n\n".join(parts)
    if kind == "planning":
        return render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL
    if kind == "clarify":
        return render.CLARIFY_PROTOCOL
    if kind == "reply":
        return render.REPLY_PROTOCOL
    return render.PROTOCOL


def _prompt_for_run(conn: sqlite3.Connection, run: dict, task: dict | None) -> str:
    """按 run 类型选择协议：
    - 工作流步骤：步骤说明 + 最近会话（含 @ 反馈）+ STEP_PROTOCOL
    - 问题板复评：FINDING_PROTOCOL（可写 finding，不做普通 task submit）
    - 被 @ 的回复：任务背景 + 消息 + 最近会话 + REPLY_PROTOCOL（只讨论、不 claim/submit）
    - 普通任务：任务协议
    """
    prompt = run.get("prompt") or ""
    kind = _run_prompt_kind(conn, run, task)
    if kind == "rsi_reflect":
        # RSI 反思是一次性 no-task 工作：不能再拼通用任务协议（会要求
        # claim/submit，和反思 schema 冲突）。提示词本身已含硬规则与 schema，
        # 这里只补上稳定的 RSI 协议块。
        body = (prompt[len("[anvil:rsi-reflect]"):].strip()
                if prompt.startswith("[anvil:rsi-reflect]") else prompt)
        return _with_wake_note(
            run, "\n\n".join(p for p in (
                body, _protocols_for_run(conn, run, task, kind)) if p))
    if kind == "findings":
        body = prompt[len("[anvil:findings]"):].strip()
        head = "\n".join(p for p in ((task or {}).get("title"),
                                     (task or {}).get("description")) if p)
        return _with_wake_note(
            run, "\n\n".join(p for p in (
                head, body, _protocols_for_run(conn, run, task, kind)) if p))
    if kind == "step":
        from ..services import agent_inbox
        task_id = run.get("task_id")
        parts = [_continuation_header(conn, run), prompt]
        if task_id:
            slice_id = str(run.get("step_id") or "").strip() or None
            unread = agent_inbox.unread_count(
                conn, run["role_slug"], task_id, cycle_key=run.get("cycle_key"),
                slice_id=slice_id)
            if unread:
                items = agent_inbox.items(
                    conn, run["role_slug"], task_id, limit=3,
                    cycle_key=run.get("cycle_key"), slice_id=slice_id)
                lines = "\n".join(f"- [{i['role']}] {i['text'][:300]}" for i in items)
                parts.append(
                    "<!-- ANVIL:UNREAD_START -->\n"
                    f"## 未读会话（{unread} 条，最近 3 条）\n{lines}\n\n"
                    f"处理完反馈后执行 `anvil inbox commit --task {task_id} --up-to <最大消息 id>`；"
                    f"完整未读用 `anvil inbox check --task {task_id}` 按需拉取（拉模式）。\n"
                    "<!-- ANVIL:UNREAD_END -->")
        hint = _knowledge_hint(conn, run, task)
        if hint:
            parts.append(hint)
        parts.append(_protocols_for_run(conn, run, task, kind))
        return _with_wake_note(run, "\n\n".join(p for p in parts if p))
    if kind == "clarify":
        # 澄清 run：只澄清、不规划；协议已在 run prompt 里，不能再拼通用 PROTOCOL。
        # 会话时间线由上下文包（冷唤醒）或 CIC（回退路径）提供一次，run prompt
        # 不再重复拼 transcript，避免同一消息出现两份。warm 增量留给后续 ticket。
        from ..services import clarification as clarification_service
        body = prompt[len(clarification_service.CLARIFY_MARKER):].strip()
        base = _prompt(task, extra=body, protocol=None)
        hint = _knowledge_hint(conn, run, task)
        return _with_wake_note(run, "\n\n".join(p for p in (base, hint) if p))
    if kind == "planning":
        # 规划 run（Cindy / planner）：不能因为任务已有 workflow 就被误判为回复。
        # 时间线只由上下文包 / CIC 注入一次，这里不再重复拼 transcript。
        from ..services import planning as planning_service
        body = prompt[len(planning_service.PLAN_MARKER):].strip()
        base = _prompt(task, extra=body, protocol=None)
        hint = _knowledge_hint(conn, run, task)
        return _with_wake_note(run, "\n\n".join(p for p in (base, hint) if p))
    if kind == "reply":
        body = prompt[len("[anvil:reply]"):].strip() if prompt.startswith("[anvil:reply]") else prompt
        recent = _recent_transcript(
            conn, run.get("task_id"), slice_key=run.get("cycle_key"))
        head = "\n".join(p for p in ((task or {}).get("title"), (task or {}).get("description")) if p)
        parts = [head, body or "你在任务会话中被 @，请阅读最近会话并回复。",
                 ("## 最近会话\n" + recent) if recent else "",
                 _knowledge_hint(conn, run, task),
                 _protocols_for_run(conn, run, task, kind)]
        return _with_wake_note(run, "\n\n".join(p for p in parts if p))
    hint = _knowledge_hint(conn, run, task)
    body = prompt + ("\n\n" + hint if hint else "")
    return _with_wake_note(
        run, _prompt(task, _conversation_transcript(
            conn, run.get("task_id"), slice_key=run.get("cycle_key")), body))


def _protocol_for_run(conn: sqlite3.Connection, run: dict) -> str:
    """投影到 CLAUDE.md 的协议必须与 run 类型一致（步骤/问题板/规划/回复/普通任务）。"""
    task = tasks_service.get(conn, run["task_id"]) if run.get("task_id") else None
    kind = _run_prompt_kind(conn, run, task)
    return _protocols_for_run(conn, run, task, kind)


def _render_invocation(conn: sqlite3.Connection, run: dict, task: dict | None,
                       effective: dict, role: dict, workspace_path: str,
                       run_home: Path | None = None) -> tuple[str, list[str], str, dict]:
    runtime_id = _runtime_id(effective) or config.DEFAULT_RUNTIME
    definitions = runtime_service.load_definitions()
    definition = definitions.get(runtime_id) or {}
    rt_row = runtime_service.get(conn, runtime_id) or {}
    executable = (
        rt_row.get("executable_path")
        or definition.get("executable") or definition.get("executable_path")
        or runtime_id
    )
    executable = runtime_service.effective_executable(executable) or executable
    rt_cfg = (effective.get("projection") or {}).get("runtime") or {}
    permission_mode = (rt_cfg.get("permission_mode") if isinstance(rt_cfg, dict) else None) or config.DEFAULT_PERMISSION_MODE
    effort = ((rt_cfg.get("effort") if isinstance(rt_cfg, dict) else None)
              or roles_service.runtime_effort((role or {}).get("definition") or {}))

    # 运行级会话令牌（design §10 末段）：绑定 role + task，Agent 无法自填 X-Anvil-Role 冒充。
    token = secrets.token_urlsafe(24)
    timeout = float((definition.get("invocation") or {}).get("timeout_seconds") or 3600)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=timeout + 300)).isoformat()
    conn.execute("DELETE FROM sessions WHERE run_id=?", (run["id"],))
    conn.execute(
        "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at, expires_at) "
        "VALUES (?,?,?,?,?,?)",
        (token, run["role_slug"], run["id"], run.get("task_id"), now_iso(), expires),
    )
    conn.commit()

    ctx = {
        "permission_mode": permission_mode,
        "effort": effort,
        "prompt": _prompt_for_run(conn, run, task),
        "workspace_path": workspace_path,
        "task_id": task["id"] if task else "",
        "agent_slug": run["role_slug"],
        "session_token": token,
    }
    inv = definition.get("invocation") or {}
    timeout = float(inv.get("timeout_seconds") or 3600)  # run 级超时冻结值（P0-2 单一真相）
    args, cwd, env = render.render_invocation(inv, ctx, default_cwd=workspace_path)
    env.update(_workspace_env(run["role_slug"], workspace_path, run_home))
    return executable, roles_service.model_args(runtime_id, rt_cfg, args), cwd, env, timeout


def _project_catalog(conn: sqlite3.Connection, effective: dict, workspace_path: str, role_slug: str, *, run=None) -> None:
    """投影角色勾选的 skill/MCP + 工具 allowlist（design §3.5 步骤 3–4）。

    优先用 run 冻结快照中的 tools（配置快照语义：中途改配置不影响已开始的运行），
    快照缺失时才回退实时配置。
    """
    tools = (effective.get("projection") or {}).get("tools") or roles_service.get_tools(conn, role_slug)
    selected_skills = tools.get("skills", [])
    selected_mcp = tools.get("mcp", [])
    if run is not None:
        try:
            override = _run_step_override(conn, run)
        except Exception:  # noqa: BLE001
            override = None
        if override:
            if override.get("skills") is not None:
                selected_skills = list(override["skills"])
            if override.get("mcp") is not None:
                selected_mcp = list(override["mcp"])
    runtime_id = _runtime_id(effective) or config.DEFAULT_RUNTIME
    definition = runtime_service.load_definitions().get(runtime_id) or {}
    cat = definition.get("catalog") or {}

    proj = effective.get("projection") or {}
    skills_target_tpl = ((proj.get("skills") or {}).get("target")
                         or "{{workspace_path}}/.claude/skills/")
    skills_target = Path(render.render_template(str(skills_target_tpl), {"workspace_path": workspace_path}))

    # skills：运行时自身目录优先；DB 注册的 skill 作为兜底写入 SKILL.md
    skills_dir = os.path.expanduser(str(cat.get("skills_dir", "")))
    if selected_skills:
        target = skills_target
        target.mkdir(parents=True, exist_ok=True)
        for name in selected_skills:
            dst = target / name
            src = Path(skills_dir) / name if skills_dir else None
            if dst.exists():
                continue
            if src and src.is_dir():
                try:
                    os.symlink(src, dst)
                except OSError:
                    shutil.copytree(src, dst)
                continue
            skill = tooling_service.get_skill(conn, name)
            if skill:
                try:
                    dst.mkdir(parents=True, exist_ok=True)
                    (dst / "SKILL.md").write_text(skill.get("content") or "", encoding="utf-8")
                except OSError:
                    pass

    # mcp：运行时自身配置 + Anvil 注册表合并
    mcp_config = os.path.expanduser(str(cat.get("mcp_config", "")))
    mcp_pointer = str(cat.get("mcp_pointer", "mcpServers"))
    mcp_cfg = proj.get("mcp") or {}
    mcp_target_tpl = (mcp_cfg.get("target")
                      or "{{workspace_path}}/.mcp.json")
    mcp_target = Path(render.render_template(str(mcp_target_tpl), {"workspace_path": workspace_path}))
    # Claude Code reads MCP servers from .mcp.json/--mcp-config, not from
    # .claude/settings.json; only the tool allowlist belongs in settings.
    settings_target_tpl = (mcp_cfg.get("settings_target")
                           or "{{workspace_path}}/.claude/settings.json")
    settings_target = Path(render.render_template(
        str(settings_target_tpl), {"workspace_path": workspace_path}))
    chosen: dict = {}
    if mcp_config and os.path.isfile(mcp_config):
        try:
            data = json.loads(read_text_file(mcp_config))
            servers = data.get(mcp_pointer, {}) or {}
            chosen.update({k: servers[k] for k in selected_mcp if k in servers})
        except Exception:  # noqa: BLE001
            pass
    chosen.update(tooling_service.mcp_config_for(conn, selected_mcp, runtime_id))
    if (selected_mcp and chosen) or mcp_target.name == ".mcp.json":
        try:
            settings = mcp_target
            settings.parent.mkdir(parents=True, exist_ok=True)
            existing = json.loads(read_text_file(settings)) if settings.exists() else {}
            existing["mcpServers"] = chosen
            settings.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001 —— 投影失败不阻断运行
            pass

    # 工具 allowlist → Claude Code permissions.allow（M3 工具裁剪投影）
    allow = _allow_entries(tools.get("allowlist") or [])
    if allow:
        try:
            settings = settings_target
            settings.parent.mkdir(parents=True, exist_ok=True)
            existing = json.loads(read_text_file(settings)) if settings.exists() else {}
            permissions = existing.get("permissions") or {}
            permissions["allow"] = allow
            existing["permissions"] = permissions
            settings.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def _allow_entries(allowlist: list[dict]) -> list[str]:
    """把 `[{server, tools:[...]}]` 转成 Claude Code 的 mcp__server__tool 形式。"""
    entries: list[str] = []
    for item in allowlist:
        if not isinstance(item, dict):
            continue
        server = item.get("server") or item.get("name")
        tools = item.get("tools") or []
        if server and tools:
            entries.extend(f"mcp__{server}__{tool}" for tool in tools)
        elif server:
            entries.append(str(server))
        else:
            entries.extend(str(t) for t in tools)
    return entries


def _deferred_to_cold_packet(conn: sqlite3.Connection, run: dict,
                             task: dict | None, effective: dict) -> bool:
    """#373: 常驻会话的冷唤醒是否会由 Context Packet 投递易变上下文。

    只有常驻会话走 daemon 投递链（``_send_locked`` 冷包）；one-shot 运行把完整
    prompt 交给 CLI，不能把易变内容从投影里拿掉。``CONTEXT_PACKET_DEDUPE``
    关闭时保持旧投影。
    """
    if not getattr(app_config, "CONTEXT_PACKET_DEDUPE", False):
        return False
    if not _persistent_session(conn, effective):
        return False
    kind = _run_prompt_kind(conn, run, task)
    from ..services import context_packet
    if kind in (
            context_packet.STAGE_PLANNING, context_packet.STAGE_CLARIFY,
            context_packet.STAGE_STEP, context_packet.STAGE_REPLY):
        return True
    return bool(str(run.get("step_id") or "").strip())


def _event_recovery_reason(state: dict | None) -> str | None:
    payload = (state or {}).get("payload") or {}
    if isinstance(payload, dict):
        value = payload.get("recovery_reason")
        if value:
            return str(value)
    return None


def _project_run(conn: sqlite3.Connection, run: dict, *,
                 mark_status: bool = True, memo=None,
                 recovery_reason: str | None = None,
                 projectable_statuses: tuple[str, ...] | None = None) -> None:
    """执行一次投影（CLAUDE.md/AGENTS.md + skills/MCP）；幂等。

    ``memo``（``WakeMemo``）与同一次唤醒的上下文包共享知识与原则计算。
    """
    run_id = run["id"]
    role = roles_service.get(conn, run["role_slug"]) or {}
    task = _task(conn, run.get("task_id"))
    effective = _effective(conn, run)
    try:
        run_home = _run_home_for_execution(conn, run)
    except _RunSnapshotFailure:
        return
    if run_home is not None:
        # Project the pinned snapshot's instruction, never the live file.
        role = dict(role, home_path=str(run_home))
    workspace_path = _run_workspace_path(
        conn, run, role, effective, run_home=run_home)
    proj = effective.get("projection") or {}
    # #373: 冷包会单独投递易变知识；投影只写 L0，避免同一事实出现两次。
    # 但只有常驻会话（或确实由冷包投递）才有“别处”可投递：one-shot 运行把完整
    # prompt 交给 CLI，稳定投影会把易变知识整段丢掉，因此保持完整投影。
    stable_projection = _deferred_to_cold_packet(
        conn, run, task, effective) or (
            bool(getattr(app_config, "PROJECTION_STABLE_ONLY", False))
            and bool(_persistent_session(conn, effective)))
    ctx = memory_service.context_for_task(
        conn, run["role_slug"], task, memo=memo, run_id=run_id,
        slice_key=run.get("cycle_key") or run.get("slice_key"),
        step_id=run.get("step_id"), home=run_home)
    # projection.instruction.target 由运行时 YAML 决定（Claude→CLAUDE.md，Codex→AGENTS.md…）
    target_tpl = ((proj.get("instruction") or {}).get("target")
                  or "{{workspace_path}}/CLAUDE.md")
    target = Path(render.render_template(str(target_tpl), {"workspace_path": workspace_path}))
    render.project_instruction(
        target, _instruction_md(role), task or {},
        system_prompt=proj.get("system_prompt") or "",
        responsibilities=proj.get("responsibilities") or [],
        capabilities=ctx.get("capabilities", ""),
        memory=ctx["memory"], snapshot=ctx.get("snapshot", ""),
        notes=ctx["notes"], lessons=ctx["lessons"],
        channel_knowledge=ctx.get("channel_knowledge", ""),
        task_knowledge=ctx.get("task_knowledge", ""),
        topic_knowledge=ctx.get("topic_knowledge", ""),
        knowledge_repos=ctx.get("knowledge_repos"),
        prompt=(((str(run.get("wake_note") or "").strip() + "\n\n")
                 if run.get("wake_note") else "") + (run.get("prompt") or "")),
        # 工作区 CLAUDE.md 只写稳定角色/任务契约；阶段协议由上下文包在唤醒时
        # 注入一次，不再在投影里重复一份（冷包含协议，warm 包只给增量）。
        protocol="",
        stable_only=stable_projection,
    )
    _project_catalog(conn, effective, workspace_path, run["role_slug"], run=run)
    if app_config.CONTEXT_MANIFEST_ENABLED:
        memory = str(ctx.get("memory") or "")
        notes = "\n".join(str(x) for x in (ctx.get("notes") or []))
        lessons = "\n".join(str(x) for x in (ctx.get("lessons") or []))
        manifest = [
            {"name": "identity", "layer": "L0", "kind": "identity",
             "chars": len(str(proj.get("system_prompt") or "")) + len(_instruction_md(role))},
            {"name": "capabilities", "layer": "L0", "kind": "capabilities",
             "scope": "role", "chars": len(str(ctx.get("capabilities") or ""))},
            {"name": "role_principles", "layer": "L3", "kind": "principles",
             "scope": "role", "source_ids": [run["role_slug"]], "chars": len(memory)},
            {"name": "related_knowledge", "layer": "L2", "kind": "knowledge",
             "scope": "role_or_task", "chars": len(notes)},
            {"name": "topic_knowledge", "layer": "L2", "kind": "topic_knowledge",
             "scope": "topic",
             "chars": len(str(ctx.get("topic_knowledge") or ""))},
            {"name": "shared_lessons", "layer": "L4", "kind": "lesson",
             "scope": "shared", "chars": len(lessons)},
            {"name": "channel_knowledge", "layer": "L1", "kind": "channel_knowledge",
             "scope": "channel", "chars": len(str(ctx.get("channel_knowledge") or ""))},
            {"name": "task_knowledge", "layer": "L1", "kind": "task_knowledge",
             "scope": "task", "chars": len(str(ctx.get("task_knowledge") or ""))},
            {"name": "task", "layer": "L1", "kind": "task",
             "scope": "task", "source_ids": [task.get("id")] if task else [],
             "chars": len(str((task or {}).get("description") or ""))},
            # 阶段协议不在投影里（由上下文包注入），manifest 不再记 protocol 块。
        ]
        # #363/#373: 稳定投影下易变块不进指令文件，改为 Context Packet / 唤醒
        # 增量投递；manifest 只统计真正写入 L0 前缀的块，避免虚报注入。
        stable_only = stable_projection
        deferred = {
            "related_knowledge", "topic_knowledge", "shared_lessons",
            "channel_knowledge", "task_knowledge", "task",
        }
        total_chars = 0
        for block in manifest:
            if stable_only and block["name"] in deferred:
                block["injected"] = False
                block["reason"] = "deferred_to_context_packet"
            else:
                total_chars += int(block["chars"])
        try:
            context_manifest_service.record(
                conn, run_id=run_id, role_slug=run["role_slug"],
                task_id=run.get("task_id"), slice_key=run.get("cycle_key"),
                kind="projection",
                budget_chars=0, total_chars=total_chars,
                blocks=manifest)
            conn.commit()
        except Exception:  # noqa: BLE001 —— manifest 失败不影响投影
            pass
    if mark_status:
        # CAS：投影只允许从 created/projecting/suspended 进入 projecting；
        # 若并发已把 run 推到 running 或终态，不覆盖（终态不可复活）。
        # #453: background dispatch preparation additionally excludes a run
        # that was externally suspended after the request returned.
        runs_service.set_status(
            conn, run_id, "projecting",
            from_statuses=(projectable_statuses
                           if projectable_statuses is not None
                           else run_status.PROJECTABLE_RUN_STATUSES),
            recovery_reason=recovery_reason)


def project_run_by_path(db_path: str, run_id: str, *, memo=None,
                        force: bool = False) -> bool:
    """供 daemon 在实际投递前调用：打开独立连接投影一次，幂等。

    ``memo`` 由投递队列按唤醒创建，投影与随后的上下文包共享同一份计算。
    ``force`` 允许同 run 的上下文轮换/重投在投影文件丢失时重建投影。
    """
    conn = open_conn(db_path)
    try:
        run = _run(conn, run_id)
        if not run:
            return False
        if run.get("native_session_id") and not force:
            return False
        # 终态不可复活：daemon 投递前也不再为已取消/完成的 run 投影。
        if runs_service.is_terminal_status(run.get("status")):
            return False
        _project_run(conn, run, mark_status=False, memo=memo)
        return True
    finally:
        conn.close()


def prompt_for_run_by_path(db_path: str, run_id: str) -> str | None:
    """供 daemon 在写 stdin 前重算提示词；失败由调用方退回入队快照。"""
    conn = open_conn(db_path)
    try:
        run = _run(conn, run_id)
        if not run:
            return None
        return _prompt_for_run(conn, run, _task(conn, run.get("task_id")))
    finally:
        conn.close()


def project_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run or run.get("native_session_id"):
            return {}  # 已 spawn 过（重入守卫）或 run 不存在
        # 终态不可复活：已取消/完成/失败的 run 不再投影，更不会被 spawn 拉起。
        if runs_service.is_terminal_status(run.get("status")):
            return {}
        from ..services import run_delivery
        # #444: an already-queued run must not be re-projected/re-written by a
        # repeated wake/mention pump; delivery resolves it when the role is free.
        if run_delivery.is_queued(conn, run_id):
            return {}
        effective = _effective(conn, run)
        dispatch_prepare = bool(
            isinstance(state, dict)
            and (state.get("payload") or {}).get("_dispatch_prepare"))
        projectable = (("created", "projecting") if dispatch_prepare
                       else run_status.PROJECTABLE_RUN_STATUSES)
        if dispatch_prepare and run.get("status") not in projectable:
            return {}
        # 持久会话：投影推迟到 daemon 实际投递前，避免排队任务覆盖正在执行任务的
        # 共享 CLAUDE.md/.claude。one-shot 仍在此投影。
        recovery_reason = _event_recovery_reason(state)
        if app_config.DEFERRED_PROJECTION and _persistent_session(conn, effective):
            runs_service.set_status(
                conn, run_id, "projecting",
                from_statuses=projectable,
                recovery_reason=recovery_reason)
            return {}
        _project_run(conn, run, recovery_reason=recovery_reason,
                     projectable_statuses=projectable)
        return {}
    finally:
        conn.close()


# 投递优先级：数值越小越先投递。阻塞父 step 的委派插在普通 step 与
# findings 之间，避免它在 findings/mention 后面长期排队导致父 step 饿死。
PRIORITY_RETURN = 10
PRIORITY_STEP = 20
PRIORITY_BLOCKING_DELEGATION = 30
PRIORITY_FINDINGS = 40
PRIORITY_MENTION = 50
PRIORITY_DEFAULT = 100


def _is_blocking_delegation(conn: sqlite3.Connection, run: dict) -> bool:
    """该 run 是否为仍阻塞父 step 的委派子任务（todo/in_progress 且有父 step）。"""
    task_id = run.get("task_id")
    if not task_id:
        return False
    row = conn.execute(
        "SELECT type, status, parent_id, parent_step_id FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None:
        return False
    return (str(row["type"] or "") == "delegation"
            and bool(row["parent_id"]) and bool(row["parent_step_id"])
            and row["status"] in ("todo", "in_progress"))


def _delivery_priority(conn: sqlite3.Connection, run: dict) -> int:
    """队列优先级：回切 > 步骤 > 阻塞委派 > findings > mention > 默认。"""
    run_id = run.get("id")
    if run.get("wake_note"):
        if conn.execute(
                "SELECT 1 FROM task_dispatches WHERE return_run_id=? "
                "AND status IN ('open','return_ready','returning') LIMIT 1",
                (run_id,)).fetchone():
            return PRIORITY_RETURN
        if conn.execute(
                "SELECT 1 FROM runs WHERE context_return_run_id=? "
                "AND context_return_after_turn=1 LIMIT 1",
                (run_id,)).fetchone():
            return PRIORITY_RETURN
    if run.get("step_id") or run.get("origin") == "step":
        return PRIORITY_STEP
    if _is_blocking_delegation(conn, run):
        return PRIORITY_BLOCKING_DELEGATION
    prompt = str(run.get("prompt") or "")
    if prompt.startswith("[anvil:findings]") or run.get("origin") == "findings":
        return PRIORITY_FINDINGS
    if run.get("origin") in ("mention", "dispatch") or run.get("dispatch_id"):
        return PRIORITY_MENTION
    if run.get("wake_note"):
        return PRIORITY_MENTION
    return PRIORITY_DEFAULT


@dataclass(frozen=True)
class RunDeliveryPlan:
    """Everything needed to spawn/send one persistent run, resolved at delivery."""

    executable: str
    args_new: list[str]
    args_resume: list[str]
    ctx: dict
    cwd: str
    env: dict
    timeout_seconds: float
    model_pool: list[str]
    context_window_floor: int | None
    runtime_id: str | None
    workspace_path: str | None
    sandbox_policy: dict
    prompt: str
    wake_note: str | None = None
    task_id: str | None = None
    slice_key: str | None = None
    slice_id: str | None = None
    stage: str | None = None


def _dispatch_policy_and_guard(conn: sqlite3.Connection, run: dict, role: dict,
                               task: dict | None, effective: dict
                               ) -> tuple[dict, bool, str]:
    """Resolve sandbox policy and enforce the dispatch canary gate."""
    from ..sandbox import policy as sandbox_policy
    resolved = sandbox_policy.resolve_for_run(effective, task)
    policy_dict = sandbox_policy.as_dict(resolved)
    ready, message = sandbox_service.runtime_dispatch_guard(
        conn, role_slug=run["role_slug"], task=task, policy=resolved)
    if not ready:
        runs_service.set_status(
            conn, run["id"], "failed", ended_at=now_iso(),
            failure_class="runtime_env_error", failure_message=message,
            from_statuses=("created", "projecting", "suspended"))
        ledger.emit_activity(
            conn, task_id=run.get("task_id"), role_slug="system",
            run_id=run["id"], kind="comment",
            payload=jdumps({"body": f"运行时环境不可用，已拒绝启动：{message}"}),
            now=now_iso())
        conn.commit()
    return policy_dict, bool(ready), message


def resolve_delivery_plan(conn: sqlite3.Connection, run_id: str
                          ) -> RunDeliveryPlan | None:
    """Build the delivery-time plan for a queued persistent run.

    Called only when a role actually delivers (idle or turn end): materializes
    the pinned snapshot home, projects the workspace, reloads runtime YAML and
    renders the prompt against the latest wake_note/unread messages. Returns
    ``None`` when the run is no longer deliverable (terminal/non-dispatchable,
    snapshot fail-closed or runtime guard rejection).
    """
    run = _run(conn, run_id)
    if not run:
        return None
    if runs_service.is_terminal_status(run.get("status")):
        return None
    if not runs_service.is_dispatchable_status(run.get("status")):
        return None
    role = roles_service.get(conn, run["role_slug"]) or {}
    task = _task(conn, run.get("task_id"))
    effective = _effective(conn, run)
    try:
        run_home = _run_home_for_execution(conn, run)
    except _RunSnapshotFailure:
        return None
    policy_dict, ready, _message = _dispatch_policy_and_guard(
        conn, run, role, task, effective)
    if not ready:
        return None
    workspace_path = _run_workspace_path(
        conn, run, role, effective, run_home=run_home)
    (exe, args_new, args_resume, cwd, env, timeout, pctx, model_pool,
     window_floor, runtime_id, ws_path) = _render_persistent(
        conn, run, task, effective, role, workspace_path, run_home)
    prompt = _prompt_for_run(conn, run, task)
    slice_id = str(run.get("step_id") or "").strip() or None
    return RunDeliveryPlan(
        executable=exe, args_new=list(args_new), args_resume=list(args_resume),
        ctx=dict(pctx), cwd=str(cwd), env=dict(env),
        timeout_seconds=float(timeout), model_pool=list(model_pool),
        context_window_floor=window_floor, runtime_id=runtime_id,
        workspace_path=ws_path, sandbox_policy=dict(policy_dict),
        prompt=prompt, wake_note=run.get("wake_note"),
        task_id=run.get("task_id"), slice_key=run.get("cycle_key"),
        slice_id=slice_id, stage=run.get("stage"))


def spawn_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run or run.get("native_session_id"):
            return {}  # 已 spawn（重入守卫）
        if run["status"] not in ("created", "projecting"):
            return {}  # 已被终止/推进的 run 不允许再拉起（防复活终态）
        role = roles_service.get(conn, run["role_slug"]) or {}
        task = _task(conn, run.get("task_id"))
        effective = _effective(conn, run)
        # 常驻会话模式：唤醒 = 入队/投递消息给角色进程（进程存活则复用）。
        persistent = _persistent_session(conn, effective)
        if persistent:
            from ..services import daemon as daemon_service
            from ..services import run_delivery
            mgr = daemon_service.get_manager()
            # #444: the persistent path only enqueues lightweight metadata now.
            # Prompt rendering / snapshot materialization / spec resolution are
            # deferred to actual delivery by the role daemon.
            if mgr is not None and hasattr(mgr, "enqueue_run_delivery"):
                try:
                    delivery = mgr.enqueue_run_delivery(
                        conn, run_id,
                        priority=_delivery_priority(conn, run))
                except Exception:  # noqa: BLE001 —— 无法入队/拉起即失败
                    logger.exception("persistent delivery enqueue failed for run %s", run_id)
                    runs_service.set_status(
                        conn, run_id, "failed", ended_at=now_iso(),
                        failure_class="spawn_error",
                        from_statuses=("created", "projecting"))
                    run_delivery.drop_for_run(conn, run_id, "spawn_error")
                    return {}
                if delivery and delivery.get("error"):
                    logger.warning("persistent delivery failed for run %s: %s",
                                   run_id, delivery.get("error"))
                return {}
            # Legacy/fake manager seam: preserve the existing injection
            # contract without building the heavy plan before the role accepts.
            priority = _delivery_priority(conn, run)
            run_delivery.enqueue(conn, run_id, priority=priority, commit=True)
            try:
                delivery = mgr.ensure_and_deliver(
                    conn, run["role_slug"], executable="", args_new=[],
                    args_resume=[], ctx={}, cwd=str(run.get("worktree_path") or ""),
                    env={}, prompt="", run_id=run_id,
                    task_id=run.get("task_id"),
                    slice_key=run.get("cycle_key"),
                    slice_id=str(run.get("step_id") or "").strip() or None,
                    stage=run.get("stage"), priority=priority,
                    sandbox_policy={}, timeout_seconds=run.get("timeout_seconds"))
            except Exception:  # noqa: BLE001 —— 无法拉起/投递即失败
                logger.exception("persistent spawn failed for run %s", run_id)
                runs_service.set_status(
                    conn, run_id, "failed", ended_at=now_iso(),
                    failure_class="spawn_error",
                    from_statuses=("created", "projecting"))
                run_delivery.drop_for_run(conn, run_id, "spawn_error")
                return {}
            if delivery.get("error"):
                logger.warning("persistent delivery failed for run %s: %s",
                               run_id, delivery.get("error"))
                run_delivery.drop_for_run(conn, run_id, "delivery_error")
                return {}
            if delivery.get("queued"):
                logger.debug("persistent delivery queued for run %s", run_id)
                return {}
            timeout = float(run.get("timeout_seconds") or 3600)
            runs_service.mark_spawned(conn, run_id, f"rs:{run['role_slug']}",
                                      timeout_seconds=timeout)
            run_delivery.mark_delivered(conn, run_id)
            if not runs_service.set_status(
                    conn, run_id, "running",
                    from_statuses=("created", "projecting"),
                    recovery_reason=_event_recovery_reason(state)):
                current = conn.execute(
                    "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
                if current is None or runs_service.is_terminal_status(current["status"]):
                    try:
                        daemon_service.get_manager().clear_run(run["role_slug"], run_id)
                    except Exception:  # noqa: BLE001
                        pass
                    runs_service.set_native_session(conn, run_id, None)
            return {}
        try:
            run_home = _run_home_for_execution(conn, run)
        except _RunSnapshotFailure:
            return {}
        sandbox_policy_dict, ready, _message = _dispatch_policy_and_guard(
            conn, run, role, task, effective)
        if not ready:
            return {}
        workspace_path = _run_workspace_path(
            conn, run, role, effective, run_home=run_home)
        try:
            executable, args, cwd, env, timeout = _render_invocation(
                conn, run, task, effective, role, workspace_path, run_home)
            pm = factory.get_platform()[0]
            spawn_kwargs = (
                {"sandbox_policy": sandbox_policy_dict}
                if getattr(pm, "supports_sandbox", False) else {})
            log_path = run.get("log_path")
            if log_path:
                Path(log_path).parent.mkdir(parents=True, exist_ok=True)
                with open(log_path, "ab") as logf:
                    result = pm.spawn(
                        executable, args, cwd, env, stdout=logf,
                        stderr=subprocess.STDOUT, **spawn_kwargs)
            else:
                result = pm.spawn(executable, args, cwd, env, **spawn_kwargs)
        except Exception:  # noqa: BLE001 —— 无法拉起子进程即失败，不做静默降级
            logger.exception("spawn failed for run %s", run_id)
            runs_service.set_status(
                conn, run_id, "failed", ended_at=now_iso(),
                failure_class="spawn_error",
                from_statuses=("created", "projecting"))
            return {}
        # P0-1/P0-2：写会话+冻结超时+重置 started_at（续跑重新计时），再置 running
        runs_service.mark_spawned(conn, run_id, result.native_session_id, timeout_seconds=timeout)
        if getattr(result, "sandbox_instance_id", None):
            runs_service.set_sandbox_instance(conn, run_id, result.sandbox_instance_id)
        if not runs_service.set_status(
                conn, run_id, "running",
                from_statuses=("created", "projecting"),
                recovery_reason=_event_recovery_reason(state)):
            # 并发终止已把 run 置为终态：结束刚拉起的进程，避免孤儿烧钱。
            try:
                factory.get_platform()[0].terminate(result.native_session_id)
            except Exception:  # noqa: BLE001
                pass
            runs_service.set_native_session(conn, run_id, None)
        runs_service.clear_wake_note(conn, run_id)
        conn.commit()
        return {}
    finally:
        conn.close()


def submit_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run:
            return {}
        if run["status"] == "running":
            # CAS：提交只允许 running -> submitted；并发取消/失败（终态）不被覆盖。
            runs_service.set_status(
                conn, run_id, "submitted", from_statuses=("running",))
        return {}
    finally:
        conn.close()


def await_review_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run:
            return {}
        if run["status"] == "submitted":
            # CAS：只允许 submitted -> reviewing；并发取消/终态不被覆盖。
            moved = runs_service.set_status(
                conn, run_id, "reviewing", from_statuses=("submitted",))
            # HITL：通知自然人来评审，把 @human 提及打进任务会话时间线
            if moved and run.get("task_id"):
                task = tasks_service.get(conn, run["task_id"]) or {}
                title = task.get("title") or "当前任务"
                role = roles_service.get(conn, run["role_slug"]) or {}
                role_name = role.get("display_name") or run["role_slug"]
                tasks_service.mention(
                    conn, run["task_id"], run["role_slug"], "human",
                    f"任务「{title}」已由{role_name}提交，进入评审。"
                    "请打开任务会话查看提交摘要与交付件清单，然后通过或驳回；"
                    "驳回时请写明具体修改要求。",
                    context=MentionContext.REVIEW_REQUESTED,
                )
        decision = interrupt({"kind": "review", "run_id": run_id, "task_id": run.get("task_id")})
        return {"review_decision": decision}
    finally:
        conn.close()


def review_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run:
            return {}
        decision = state.get("review_decision") or {}
        approve = decision.get("approve", False) if isinstance(decision, dict) else bool(decision)
        if approve:
            # CAS：只允许评审态 -> completed；已取消/失败/完成不可被覆盖。
            if runs_service.set_status(
                    conn, run_id, "completed", ended_at=now_iso(),
                    from_statuses=run_status.REVIEW_RUN_STATUSES):
                _clear_terminal_role_state(run, run_id)
        else:
            # 驳回：先 CAS 赢得评审态 -> projecting，再终止旧会话并清 session，
            # 回 project 重新投影 + 重新 spawn。并发取消（终态）不被复活。
            if runs_service.set_status(
                    conn, run_id, "projecting",
                    from_statuses=run_status.REVIEW_RUN_STATUSES):
                if run.get("native_session_id"):
                    try:
                        factory.get_platform()[0].terminate(run["native_session_id"])
                    except Exception:  # noqa: BLE001
                        pass
                runs_service.set_native_session(conn, run_id, None)
        return {}
    finally:
        conn.close()


def _clear_terminal_role_state(run: dict, run_id: str) -> None:
    """run 终态后同步清掉 daemon 上对应的 busy/current 状态。"""
    try:
        from ..services import daemon as daemon_service
        mgr = daemon_service.get_manager()
        if mgr is not None:
            mgr.clear_run(run["role_slug"], run_id)
    except Exception:  # noqa: BLE001 —— 清理失败不影响 run 状态
        logger.exception("clear terminal role state failed run=%s", run_id)


# process_exit 只允许从「进程实际可执行」的非终态迁移到 failed/abandoned；
# 用 CAS 防止退出写覆盖并发提交（submitted/reviewing）或人工释放（abandoned）。
# 已终态/已提交/挂起在上面已提前让路，这里再兜住读后写之间的竞争窗口。


def process_exit_node(state: dict, config) -> dict:
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run:
            return {}
        payload = state.get("payload") or {}
        # 陈旧探测让路：scheduler.monitor 先探测到进程已死，随后用户重启并重新 spawn
        # （mark_spawned 会重置 started_at）。此时旧探测泵入的 process_exit 不能把新
        # 进程判死，否则重启会表现为「失败 → 运行中 → 失败」。
        observed_started = payload.get("observed_started_at")
        if observed_started is not None and run.get("started_at") != observed_started:
            return {}
        # 依据 run 自身状态，而非 task 状态：已终态/已提交（评审流接管）/挂起（suspended）则不动。
        if run["status"] in ("completed", "failed", "abandoned", "submitted", "reviewing", "suspended"):
            if run["status"] in ("failed", "abandoned"):
                _clear_terminal_role_state(run, run_id)
            elif run["status"] in ("submitted", "reviewing", "suspended"):
                # 进程在提交/评审/挂起期间退出：角色不该继续显示这个 run 为 current。
                try:
                    from ..services import daemon as daemon_service
                    mgr = daemon_service.get_manager()
                    if mgr is not None:
                        mgr.clear_current(run["role_slug"], run_id)
                except Exception:  # noqa: BLE001
                    pass
            return {}
        # 上下文溢出由 daemon 回调自动换会话重投；monitor 可能在同一时刻泵 process_exit，
        # 这里必须让路，否则会把待重投的 run 判死（或与重投竞态）。
        rs = conn.execute(
            "SELECT last_error FROM role_sessions WHERE role_slug=?",
            (run["role_slug"],)).fetchone()
        last_error = str((rs["last_error"] if rs else "") or "")
        # 新溢出标记绑定具体 run；旧格式（无 run=）保留兼容，避免升级窗口误判。
        if (last_error.startswith("context overflow")
                and ("run=" not in last_error or f"run={run_id}" in last_error)):
            return {}
        exit_code = payload.get("exit_code")
        # 工具级 EPERM/ENOENT/sandbox deny：这是运行时环境坏了，必须失败而不是
        # suspend；即使 CLI 退出码为 0 也不能被“等待回复”守卫吞掉。
        payload_failure = payload.get("failure_class")
        if payload_failure == "runtime_env_error":
            message = str(payload.get("failure_message")
                          or "运行时环境不可用；修复后重试该 run。")
            if not runs_service.set_status(
                    conn, run_id, "failed", ended_at=now_iso(),
                    failure_class="runtime_env_error", failure_message=message,
                    from_statuses=run_status.EXECUTING_RUN_STATUSES):
                return {}
            _clear_terminal_role_state(run, run_id)
            ledger.emit_activity(
                conn, task_id=run.get("task_id"), role_slug="system",
                run_id=run_id, kind="comment",
                payload=jdumps({"body": (
                    f"运行时环境错误：{message}\n"
                    "本次 run 已失败（不是等待人工）。请 human 在宿主终端运行 "
                    "`anvil sandbox self-check --force`，再重试该任务/步骤；"
                    "角色请 @human 请求自检，不要自行执行（会 403）。")}),
                now=now_iso())
            conn.commit()
            return {}
        # 干净停机：不把正在退出的进程归因为 agent 失败（143/130 也不再是 system_restart
        # 特判）。活跃 run 由 suspend_active 统一转 suspended/system_restart；显式
        # failure_class（如 platform_timeout）仍然优先，在上面/下面按失败处理。
        if shutdown_service.is_shutting_down() and not payload_failure:
            return {}
        # 挂起：若该角色最后 @提及了某个角色（等待响应），则保持 running，等 @回来再 resume。
        if _waiting_for_reply(
                conn, run.get("task_id"), run["role_slug"],
                slice_key=run.get("cycle_key")):
            return {}
        # §7.4：退出但未 submit 永不 completed；非零→failed，否则 abandoned。
        # 失败分类（P0-4）：优先用泵入的分类（如 platform_timeout），否则按退出码归因。
        explicit = str(payload_failure) if payload_failure else None
        # #301/P3: always read the bounded log tail on a terminal exit, not only
        # for a non-zero code. A provider quota/TPD failure frequently ends the
        # CLI with exit 0 (or None) after the provider refuses the request; the
        # evidence is in the log, not the exit code.
        log_tail = runs_service.read_log_tail_text(run.get("log_path"))
        if exit_code not in (None, 0):
            # 失败分类（#301）：显式分类优先；否则用运行时输出/日志尾部证据
            # 归一化 quota/rate-limit，未知证据仍按 agent_exit_<code>。
            failure_class = failure_taxonomy.classify_failure(
                exit_code, explicit=explicit, log_tail=log_tail,
                structured_evidence=payload.get("failure_evidence"))
            log_tail_ref = failure_taxonomy.build_log_tail_reference(
                run_id, run.get("log_path"))
            terminal_set = runs_service.set_status(
                conn, run_id, "failed", ended_at=now_iso(),
                failure_class=failure_class,
                failure_message=payload.get("failure_message"),
                failure_log_tail_ref=log_tail_ref,
                from_statuses=run_status.EXECUTING_RUN_STATUSES)
        else:
            # one-shot job（completion_policy='turn'）在进程正常退出时就是完成；
            # 任务 run 仍遵守「未 submit 永不 completed」的旧契约。
            turn_completion = str(
                run.get("completion_policy") or "submit") == "turn"
            # P3: a zero/None exit can still be a provider limit. Only fail when
            # the evidence proves it and this is not a successful turn
            # completion; otherwise keep the legacy completed/abandoned outcome.
            provider_limit = (None if turn_completion else
                              failure_taxonomy.provider_limit_failure(
                                  log_tail,
                                  payload.get("failure_evidence")))
            outage_limit = (None if (turn_completion or provider_limit) else
                            failure_taxonomy.network_outage_failure(
                                log_tail, payload.get("failure_evidence")))
            classified_zero = provider_limit or outage_limit
            if classified_zero is not None:
                log_tail_ref = failure_taxonomy.build_log_tail_reference(
                    run_id, run.get("log_path"))
                terminal_set = runs_service.set_status(
                    conn, run_id, "failed", ended_at=now_iso(),
                    failure_class=classified_zero,
                    failure_message=payload.get("failure_message"),
                    failure_log_tail_ref=log_tail_ref,
                    from_statuses=run_status.EXECUTING_RUN_STATUSES)
            else:
                terminal = "completed" if turn_completion else "abandoned"
                terminal_set = runs_service.set_status(
                    conn, run_id, terminal, ended_at=now_iso(),
                    from_statuses=run_status.EXECUTING_RUN_STATUSES)
        # CAS 失败说明 run 已被并发写者（提交/评审/人工释放）接管；
        # 不要清理不属于本次退出终态的角色状态。
        if terminal_set:
            _clear_terminal_role_state(run, run_id)
        return {}
    finally:
        conn.close()


def resume_node(state: dict, config) -> dict:
    """resume：清空 run 的会话标记，让图重入 spawn 投递新一轮消息。

    - 常驻模式：进程本身长期存活（同一上下文），**不得终止**——spawn 会复用进程并投递消息。
    - one-shot 模式：终止旧子进程（若仍存活）再重新 spawn。
      防进程泄漏：@mention 唤醒时旧进程可能仍在运行；只清 native_session_id 会让旧进程
      变成无人跟踪的孤儿（实测同一角色短时间内叠出 3-5 个 claude 进程）。
    """
    run_id, conn = _ctx(config)
    try:
        run = _run(conn, run_id)
        if not run:
            return {}
        # 终态不可复活：已取消/完成/失败的 run 不再被 @唤醒重新拉起。
        if runs_service.is_terminal_status(run.get("status")):
            return {}
        persistent = _persistent_session(conn, _effective(conn, run))
        if not persistent and run.get("native_session_id"):
            try:
                factory.get_platform()[0].terminate(run["native_session_id"])
            except Exception:  # noqa: BLE001 —— 尽力终止，不阻塞续跑
                pass
        runs_service.set_native_session(conn, run_id, None)
        # resume 是显式重新投递：CAS 把活跃态推进到 projecting，让 project→spawn
        # 重入（投影只接受 created/projecting/suspended）。CAS 失败说明并发终态
        # 已接管，不复活。
        payload = state.get("payload") or {}
        recovery_reason = (
            payload.get("recovery_reason") if isinstance(payload, dict) else None)
        runs_service.set_status(
            conn, run_id, "projecting",
            from_statuses=run_status.DISPATCHABLE_RUN_STATUSES,
            recovery_reason=recovery_reason)
        return {}
    finally:
        conn.close()


def _waiting_for_reply(conn: sqlite3.Connection, task_id: str | None,
                       role_slug: str, slice_key: str | None = None) -> bool:
    """该角色最后一条 @提及是否在等待响应（角色或 human）。

    等待 human 确认也是合法的挂起态（HITL / plan_confirm_execute），不能判为 abandoned；
    人类通过 `POST /tasks/{id}/mention` @回该角色时，mention 端点会 resume 这个 run。
    """
    if not task_id:
        return False
    tl = [e for e in tasks_service.timeline(conn, task_id)
          if _timeline_in_scope(e, slice_key)]
    # 只看该角色自己发出的最后一条 @提及；系统/工作流通知（role=workflow）不算等待响应。
    # 对方已经 @ 回来 = 不再等待。只看「最后一次自己 @」之后的回复；
    # 历史上有过 @ 不代表现在仍在等（否则任何一次 mention 都会让 run 永久 running）。
    last = tasks_service.last_mention_index(tl, role_slug)
    if last is None:
        return False
    return not any(
        e["kind"] == "mention" and e["role"] != role_slug
        and (e.get("payload") or {}).get("target") == role_slug
        for e in tl[last + 1:])
