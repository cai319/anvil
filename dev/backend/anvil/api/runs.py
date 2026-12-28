"""Run 端点（M2/M4）：创建 / 列表 / 查询 / 三档重置 / 释放进程。"""
from __future__ import annotations

import shutil

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config, run_status, services
from ..deps import Auth, get_auth, get_db, require_human
from ..platform import factory
from ..schemas import (
    ContextManifestOut,
    RunOut,
    RunSummaryOut,
    RunVisibilityOut,
    SubagentRecordOut,
)
from ..public_contract import strip_deprecated_cycle_fields
from ..util import ConflictError, now_iso, now_utc
from . import access
from .cycle_input import reject_legacy_execution_inputs, task_cycle_key

from ..api_models import ContractRouter

router = ContractRouter()


@router.post("/runs", status_code=201)
def start_run(body: dict, request: Request, conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    """手动「指派并执行」：人类为任务拉起角色 run。

    Agent 的唤醒路径是 @mention/step 调度，不经过该端点；若允许 Agent 调用，
    它就能替任意角色拉起进程（冒充/烧 token）。
    """
    reject_legacy_execution_inputs(body)
    role = body.get("role_slug") or auth.role or "qa-role"
    role_row = services.roles.get(conn, role)
    if role_row is None and services.roles.is_deleted(conn, role):
        raise HTTPException(status_code=404, detail="role not found")
    if role_row is not None and not role_row.get("enabled", True):
        raise HTTPException(status_code=409, detail=f"role {role} is disabled")
    task_id = body.get("task_id")
    task = services.tasks.get(conn, task_id) if task_id else None
    if task and task.get("plan_first"):
        raise HTTPException(
            status_code=409,
            detail="plan_first task must be dispatched to the planner; use task dispatch",
        )
    if task:
        conflict = services.tasks.planning_conflict(conn, task)
        if conflict:
            raise HTTPException(status_code=409, detail=conflict)
    # 幂等：同任务/cycle 同角色已有活跃 run 时直接返回它（不二次 spawn；多角色可各有一 run）。
    # v1.8x #227：公开输入是 cycle_id；legacy cycle_key 已在上方 422 拒绝。
    exact_cycle = "cycle_id" in body
    cycle_key = task_cycle_key(conn, task_id, body.get("cycle_id"))
    if task_id and role:
        existing = (services.runs.find_active_run(
            conn, task_id, role, cycle_key=cycle_key)
            if exact_cycle else services.runs.find_active_run(conn, task_id, role))
        if existing:
            return strip_deprecated_cycle_fields(existing)
    run = services.runs.create_run(conn, role, task_id, cycle_key=cycle_key)
    orch = getattr(request.app.state, "orchestrator", None)
    if orch:
        try:
            orch.pump(request.app.state.db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001
            pass
    return strip_deprecated_cycle_fields(run)


@router.get("/runs", response_model=list[RunSummaryOut])
def list_runs(role_slug: str | None = None, task_id: str | None = None,
              active: bool = False, conn=Depends(get_db),
              auth: Auth = Depends(get_auth)):
    """active=true 只返回活跃会话（含挂起等待），供主页实时看板使用。"""
    if access.is_agent(auth):
        if auth.task_id:
            if task_id and task_id != auth.task_id:
                raise HTTPException(status_code=403, detail="session is bound to another task")
            task_id = auth.task_id
        elif task_id:
            access.assert_task_read(conn, auth, task_id)
        elif role_slug and role_slug != auth.role:
            raise HTTPException(status_code=403, detail="cannot list another role's runs")
        else:
            role_slug = auth.role
    statuses = list(run_status.ACTIVE_RUN_STATUSES) if active else None
    runs = services.runs.list_runs(
        conn, role_slug=role_slug, task_id=task_id, statuses=statuses)
    if active:
        # 已删除角色的残留 run 不能出现在实时看板；快照不属于活跃角色。
        existing = {row["slug"] for row in conn.execute("SELECT slug FROM roles")}
        runs = [run for run in runs if run["role_slug"] in existing]
    if access.is_agent(auth) and not auth.task_id:
        # 角色级 token 可能跨任务；只返回仍有参与关系的任务 run，避免历史跨任务泄漏。
        runs = [run for run in runs
                if not run.get("task_id")
                or access.can_task_read(conn, auth, str(run["task_id"]))]
    return runs


@router.get("/runs/{rid}", response_model=RunOut)
def get_run(rid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    return run


@router.get("/runs/{rid}/sandbox")
def run_sandbox(rid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """该 run 的沙箱实例/能力/峰值/退出原因；前端运行详情卡片使用。"""
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    from ..services import sandbox as sandbox_service
    return sandbox_service.run_view(conn, run)


@router.get("/runs/{rid}/timeline")
def run_timeline(rid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """该 run 的生命周期迁移事件（运行会话追溯）。"""
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    return services.runs.run_timeline(conn, rid)


@router.get("/runs/{rid}/visibility", response_model=RunVisibilityOut)
def run_visibility(rid: str, path: str | None = None, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    """该 run 地址的统一可见性投影；可选授权一次运行时文件读取。

    CIC/timeline/inbox/subagent/file 共用同一套 task|cycle|slice|private 规则
    （v1.8x #222）。``path`` 存在时返回该路径是否可读及命中的可见性级别。
    """
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    from ..services import visibility
    viewer = visibility.viewer_for_run(conn, run)
    out = {
        "viewer": viewer.as_dict(),
        "visibility_values": list(visibility.VISIBILITIES),
        "subagent_output_reusable": visibility.subagent_output_reusable(),
    }
    if path:
        out["file"] = visibility.authorize_file_read(conn, viewer, path)
    return out


@router.get("/runs/{rid}/subagents", response_model=list[SubagentRecordOut])
def run_subagents(rid: str, status: str | None = None, limit: int = 100,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """该 run 的运行时子代理观测记录（只读；Anvil 不管理其状态机）。"""
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    return services.runs.list_subagents(
        conn, run_id=rid, status=status, limit=limit)


@router.get("/runs/{rid}/log")
def run_log(rid: str, conn=Depends(get_db),
            auth: Auth = Depends(require_human)):
    """该 run 的 stdout/stderr 日志。"""
    if services.runs.get_run(conn, rid) is None:
        raise HTTPException(status_code=404, detail="run not found")
    return services.runs.get_run_log(conn, rid)


@router.get("/runs/{rid}/snapshot")
def run_snapshot(rid: str, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    """该 run 冻结的 profile 快照（config snapshot）。"""
    if services.runs.get_run(conn, rid) is None:
        raise HTTPException(status_code=404, detail="run not found")
    snap = services.runs.get_snapshot(conn, rid)
    return snap or {}


def _terminate(run: dict) -> None:
    sid = run.get("native_session_id")
    if not sid:
        return
    try:
        factory.get_platform()[0].terminate(sid)
    except Exception:  # noqa: BLE001
        pass


def _backup_home(role_slug: str) -> str | None:
    home = config.AGENTS_DIR / role_slug
    if not home.exists():
        return None
    backups = config.DATA_DIR / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = now_utc().strftime("%Y%m%d-%H%M%SZ")
    target = backups / f"{role_slug}-{stamp}"
    try:
        return shutil.make_archive(str(target), "gztar", root_dir=str(home))
    except Exception:  # noqa: BLE001
        return None


def _clear_memory(role_slug: str) -> None:
    home = config.AGENTS_DIR / role_slug
    if not home.exists():
        return
    (home / "MEMORY.md").write_text("", encoding="utf-8")
    for sub in ("notes", "scratch"):
        d = home / sub
        if d.exists():
            for p in d.rglob("*"):
                if p.is_file():
                    p.unlink()


def _reset(run_id: str, mode: str, request: Request, conn) -> dict:
    run = services.runs.get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    # 已完成/已放弃的 run 不得被 reset 复活：重新执行会覆盖已交付的工作。
    # failed 仍保留人工 restart 恢复路径（由 check_step_run_restart / 自动恢复处理）。
    if run["status"] in ("completed", "abandoned"):
        raise HTTPException(
            status_code=409,
            detail=f"run is {run['status']}; cannot reset a finished run")
    # v1.81 #282: a pinned planner run whose brief moved on must not be
    # restarted against the old brief. Matching or legacy NULL pins proceed.
    brief_reason = services.clarification.planner_brief_current(conn, run)
    if brief_reason is not None:
        raise HTTPException(
            status_code=409,
            detail="任务简报在规划开始后已变更；重新保存简报会自动新起规划，"
                   "或重新确认/跳过后再重启。")
    from ..services import daemon as daemon_service
    from ..services import dispatch as dispatch_service
    from ..services import workflow as workflow_service

    # workflow step 的 run 失败后，step 已被 fail_step 重置；单纯把 run 改回 created
    # 会被 scheduler 当作 orphaned_step_run 再次回收。先校验/恢复 step 状态。
    rebind_step = False
    if run.get("workflow_id") and run.get("step_id"):
        try:
            rebind_step = workflow_service.check_step_run_restart(
                conn, run["workflow_id"], run["step_id"], run_id)
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    # 人工 restart 的标记语义：
    # - 重启回复 run → 重新武装它自己的回切（清 returned_at/attempts，重指向步骤 run）；
    # - 重启步骤 run → 清掉所有指向它的入站回切标记，立即解除看门狗阻塞。
    if int(run.get("context_return_after_turn") or 0):
        dispatch_service.rearm_context_return(conn, run_id)
    if run.get("workflow_id") and run.get("step_id"):
        dispatch_service.clear_inbound_context_returns(conn, run_id)
    mgr = daemon_service.get_manager()
    _terminate(run)
    run_cycle = run.get("cycle_key")
    if mode == "session":
        # 丢弃任务上下文前先固化知识快照（full reset 会连 notes 一起清，不需要）。
        try:
            services.memory.consolidate_context(
                conn, run["role_slug"], run.get("task_id"),
                "run-session-reset", run_id, cycle_key=run_cycle)
        except Exception:  # noqa: BLE001 —— 快照失败不阻断 reset
            pass

    # 常驻模式必须同时处理角色进程和 role_sessions：
    # - restart：杀进程但保留 session_id，下一次 --resume 同一上下文；
    # - session/full：杀进程并清空 session_id，下一次用 args_new 新建上下文。
    if mgr and mgr.enabled:
        if mode == "restart":
            # 先保留队列：下面先 pump 被重启的目标 run，再补投其余队列，
            # 避免遗留的 tester reply/mention 抢在目标步骤 run 前投递。
            mgr.restart_process(run["role_slug"], flush_queue=False)
        elif mode == "session":
            # 只清该 run 所属的 context；角色在其它任务/切片上的会话保留。
            # 传 run.stage 让 decide 等 stage 独立槽真正被清（队列/进程/session）。
            mgr.reset_session(
                run["role_slug"], task_id=run.get("task_id"),
                cycle_key=run_cycle,
                slice_id=str(run.get("step_id") or "").strip() or None,
                stage=run.get("stage"))
        else:
            mgr.reset_session(run["role_slug"])
    elif mode == "session":
        # one-shot / daemon 未启用：只清该 run 所属 context。
        _slice_id = str(run.get("step_id") or "").strip() or None
        daemon_service.clear_session(
            conn, run["role_slug"], "session reset",
            task_key_value=daemon_service.context_key(
                run.get("task_id"), run_cycle,
                slice_id=_slice_id, stage=run.get("stage")),
            task_id=run.get("task_id"), slice_id=_slice_id,
            stage=run.get("stage"))
    elif mode == "full":
        daemon_service.clear_session(conn, run["role_slug"], "full reset")

    if rebind_step:
        workflow_service.rebind_run_to_step(
            conn, run["workflow_id"], run["step_id"], run_id)

    services.runs.set_native_session(conn, run_id, None)
    # 人工显式重启：清理失败/恢复标记，让 UI 不再显示旧的失败徽标。
    services.runs.clear_recovery_markers(conn, run_id)
    conn.commit()

    backup = None
    if mode == "full":
        backup = _backup_home(run["role_slug"])
        _clear_memory(run["role_slug"])
        # 记忆索引同步清空（文件是真相，索引不能留下幽灵条目）
        conn.execute("DELETE FROM memories WHERE role_slug=?", (run["role_slug"],))
        conn.execute("DELETE FROM notes WHERE role_slug=?", (run["role_slug"],))
        try:
            conn.execute("DELETE FROM memory_fts WHERE role_slug=?", (run["role_slug"],))
        except Exception:  # noqa: BLE001
            pass
        conn.commit()

    if mode == "restart" and run.get("workflow_id") and run.get("step_id"):
        marker = f"manual-restart {run_id} {now_iso()}"
        dispatch_service.append_wake_note(
            conn, run_id,
            f"[{marker}] 人工重启：继续步骤 {run['step_id']}（workflow "
            f"{run['workflow_id']}）。旧的交叉确认/重复唤醒已处理，不要重复回复；"
            "先 `anvil step show` 确认步骤仍 running，再继续推进。",
            once_marker=marker)
        conn.commit()

    # 三档重置都回到 created，由调度器重新 project + spawn：
    # restart 保留 session_id；session/full 已清空 session_id。
    # CAS：仅活跃态 + failed 可复位；completed/abandoned 是不可逆终态。
    if not services.runs.set_status(
            conn, run_id, "created",
            from_statuses=run_status.RESTARTABLE_RUN_STATUSES,
            allow_terminal_source=True):
        raise HTTPException(
            status_code=409,
            detail="run finished while resetting; cannot revive terminal run")
    orch = getattr(request.app.state, "orchestrator", None)
    if orch:
        try:
            orch.pump(request.app.state.db_path, run_id, "wake", {})
        except Exception:  # noqa: BLE001
            pass
    if mgr and mgr.enabled and mode == "restart":
        try:
            mgr.flush_queue(run["role_slug"])
        except Exception:  # noqa: BLE001 —— 队列补投失败不阻断 reset 返回
            pass
    result = services.runs.get_run(conn, run_id) or {}
    return {**result, "reset": mode, "backup": backup}


@router.post("/runs/{rid}/restart")
def restart_run(rid: str, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """restart：结束进程、保留会话记忆，重新拉起（design §6.3）。"""
    return _reset(rid, "restart", request, conn)


@router.post("/runs/{rid}/session-reset")
def session_reset(rid: str, request: Request, conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    """session reset：丢弃会话上下文，保留 MEMORY.md 与 notes。"""
    return _reset(rid, "session", request, conn)


@router.post("/runs/{rid}/full-reset")
def full_reset(rid: str, request: Request, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    """full reset：会话与记忆全清，仅保留 profile/instruction；先自动备份 home。"""
    return _reset(rid, "full", request, conn)


@router.delete("/runs/{rid}", status_code=204)
def release_run(rid: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """释放进程（design §10 DELETE /runs/{id}）。

    与投影/唤醒并发时靠 CAS 先行协调：只有从活跃态成功迁到 abandoned 才算赢得
    取消；随后再终止进程、清 session。这样不会出现「已取消却拉起进程」——spawn
    投递前的 CAS 会因终态失败，刚起的进程由 spawn 的清理分支回收。
    """
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    # 终态不可逆：已完成/失败/已放弃的 run 不重写状态。
    if not services.runs.is_terminal_status(run["status"]):
        won = services.runs.set_status(
            conn, rid, "abandoned", ended_at=now_iso(),
            failure_class="abandoned_by_user",
            from_statuses=run_status.ACTIVE_RUN_STATUSES)
        if not won:
            return None  # 并发写者已推进状态；取消不再覆盖
        # 赢得取消后重新读会话，终止可能刚被投影/唤醒拉起的进程。
        run = services.runs.get_run(conn, rid) or run
        _terminate(run)
        services.runs.set_native_session(conn, rid, None)
    try:
        from ..services import daemon as daemon_service
        mgr = daemon_service.get_manager()
        if mgr is not None:
            mgr.clear_run(run["role_slug"], rid)
    except Exception:  # noqa: BLE001 —— 进程清理失败不改变释放语义
        pass
    return None


@router.get("/runs/{rid}/context-manifest", response_model=list[ContextManifestOut])
def context_manifest(rid: str, kind: str | None = None,
                     conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """本次 run 的 CIC/投影上下文清单（只含来源/预算元数据，不含正文）。"""
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    rows = services.context_manifest.list_for_run(conn, rid, kind=kind)
    if not rows:
        raise HTTPException(status_code=404, detail="context manifest not found")
    return rows


@router.get("/runs/{rid}/context-packet", response_model=ContextManifestOut)
def context_packet(rid: str, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    """v1.8x 公开上下文包（``context_packet``）；``CIC`` 仅内部名。

    返回该 run 最近一次按地址组装的上下文包 manifest：完整地址、区块
    （scope/source/version/digest）、裁剪、session mode、恢复与候选版本。
    """
    run = services.runs.get_run(conn, rid)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    access.assert_run_read(conn, auth, run)
    rows = services.context_packet.list_for_run(conn, rid)
    if not rows:
        raise HTTPException(status_code=404, detail="context packet not found")
    return rows[0]
