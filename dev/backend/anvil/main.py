"""Anvil FastAPI application factory.

Exposes `create_app(config: dict) -> FastAPI`, the contract QA's test suite
(`dev/tests/conftest.py`) depends on:

    config = {"db_url": "sqlite+aiosqlite:///<tmp>/test.db", "test_auth": True}
    app = create_app(config)

编排控制面（LangGraph，design §6）：构建运行生命周期图 + SqliteSaver 检查点，挂到
`app.state`。后台调度器仅在 `scheduler_enabled=True`（`server.py` 生产入口）时启动，
默认关闭以保持测试隔离。

运行时组件（graph/checkpointer/orchestrator/scheduler/daemon/workers）支持以关键字
参数注入：未提供的按生产默认接线构造，显式传 `None` 表示禁用；便于测试用 fake 替换
线程/进程组件而不修改进程级 manager。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from . import config, perf_metrics, run_status
from . import shutdown as shutdown_service
from .api import (
    human_todos, jobs,
    actions, agent_inbox, board, check_jobs, context_fit, context_slots, evaluations, event_log, events, evidence_release, feature_flags, findings, governance, inbox, knowledge_repos, memory, operations, planning_feedback, poc_jobs, quality_reviews, reminders, replies, roles, runs, runtimes, rsi, runtime_proposals, sandbox, system, tasks, templates, tooling, workflow, workspaces,
)
from .db import PoolTimeoutError, close_pool, connect, open_conn
from .deps import close_request_conn, token_is_valid
from .api.errors import error_body, install_error_handlers
from .services import background_jobs as background_jobs_service
from .services import cycle_split_plan as cycle_split_plan_service
from .services import daemon as daemon_service
from .services import eval_runner as eval_runner_service
from .services import features as features_service
from .services import human_todos as human_todos_service
from .services import knowledge_harvest as knowledge_harvest_service
from .services import ledger as ledger_service
from .services import mentions as mentions_service
from .services import reminders as reminder_service
from .services import role_space as role_space_service
from .services import roles as roles_service
from .services import runs as runs_service
from .services import sandbox as sandbox_service
from .services import sandbox_worker as sandbox_worker_service
from .graph import build_graph, get_checkpointer
from .graph.orchestrator import Orchestrator
from . import diagnostics
from .logging_setup import AccessLogMiddleware, setup_logging

logger = logging.getLogger("anvil.main")
from .scheduler import Scheduler
from .version import VERSION


def _db_path(db_url: str | None) -> str:
    if not db_url:
        return str(config.SQLITE_PATH)
    if ":memory:" in db_url:
        return ":memory:"
    if ":///" in db_url:
        return db_url.split(":///", 1)[1]
    return db_url


def _graph_db_path(db_path: str) -> str:
    """检查点独立文件：测试按 app db 派生 `*-graph.db`，生产用 config.GRAPH_DB_PATH。"""
    if db_path == ":memory:":
        return str(config.GRAPH_DB_PATH)
    if db_path == str(config.SQLITE_PATH):
        return str(config.GRAPH_DB_PATH)
    p = Path(db_path)
    return str(p.with_name(p.stem + "-graph.db"))


def _pump_role_exit(db_path: str, orchestrator, role: str, code: int,
                    run_id: str | None, failure_class: str | None = None,
                    failure_message: str | None = None) -> None:
    """常驻进程退出：只把实际执行的 run 泵进 process_exit。

    排队中的 run 仍是 running，但并未被这个进程执行；它们由 daemon 的队列恢复
    继续投递，不能在这里被连带判失败。

    ``resume_unavailable`` 是恢复路径而非终态：清 run 的会话标记后重投同一 run；
    预算耗尽才判 failed，并恢复 clarify 任务状态。该分支不能再走普通
    ``process_exit``，否则会把一个可重试的 run 直接判死。
    """
    if not run_id:
        return
    # 干净停机期间 reader 的退出泵让路：活跃 run 由 suspend_active 统一挂起，
    # 不写 failed/agent_exit_143，也不消耗失败预算。显式 failure_class 仍优先。
    if shutdown_service.is_shutting_down() and not failure_class:
        return
    retry = False
    c = open_conn(db_path)
    try:
        row = c.execute(
            "SELECT id, started_at FROM runs WHERE id=? AND role_slug=? "
            f"AND status IN ({run_status.sql_list(run_status.EXECUTING_RUN_STATUSES)})",
            (run_id, role),
        ).fetchone()
        if row is None:
            return
        if failure_class == "resume_unavailable":
            outcome = runs_service.recover_run_after_session_loss(
                c, row["id"],
                reason=failure_message or "resume session unavailable",
                failure_message=failure_message)
            if outcome == "failed":
                run = runs_service.get_run(c, row["id"]) or {}
                if (str(run.get("origin") or "") == "clarify"
                        and run.get("task_id")):
                    from .services import clarification
                    clarification.recover_after_failed_run(
                        c, run["task_id"], run_id=row["id"],
                        reason=failure_message or "resume_unavailable")
            elif outcome == "retry":
                retry = True
        else:
            payload = {
                "exit_code": code,
                "observed_started_at": row["started_at"],
            }
            if failure_class:
                payload["failure_class"] = failure_class
            if failure_message:
                payload["failure_message"] = failure_message
            orchestrator.pump(db_path, row["id"], "process_exit", payload)
    except Exception:  # noqa: BLE001
        pass
    finally:
        c.close()
    if retry and orchestrator is not None:
        try:
            orchestrator.pump(db_path, run_id, "wake", {})
        except Exception:  # noqa: BLE001 —— 失败时 scheduler 会拾取 created run
            pass


def _handle_context_overflow(db_path: str, orchestrator, run_id: str, reason: str,
                             max_retries: int) -> str:
    """上下文溢出后的恢复：retry 时清会话并重新 wake 当前 run；超限则判失败。"""
    conn = open_conn(db_path)
    try:
        if reason == "threshold":
            # 主动水位轮换：正常上下文管理，不计入失败/溢出重试预算；
            # 但连续轮换超过上限要失败，防止 CIC 本身超阈值时无限循环。
            outcome = runs_service.reset_run_for_redelivery(
                conn, run_id, reason=reason,
                max_rotations=config.CONTEXT_ROTATION_MAX_CONSECUTIVE)
        else:
            outcome = runs_service.register_context_overflow(
                conn, run_id, max_retries=max_retries, reason=reason)
    finally:
        conn.close()
    if outcome == "retry" and orchestrator is not None:
        try:
            orchestrator.pump(db_path, run_id, "wake", {})
        except Exception:  # noqa: BLE001 —— 失败时 scheduler 会拾取 created run
            pass
    return outcome


def _cleanup_orphans(conn) -> None:
    """清理 task 已删除但遗留的 workflow/steps/runs/sessions。

    历史版本 delete_task 未级联 workflow；任务删除后调度器仍会推进孤儿步骤
    并创建 run。启动时做一次幂等清理，避免孤儿继续烧 token。
    """
    orphan_wfs = conn.execute(
        "SELECT id FROM workflows WHERE task_id NOT IN (SELECT id FROM tasks)"
    ).fetchall()
    for wf in orphan_wfs:
        for table in ("workflow_steps", "workflow_slices", "workflow_nodes",
                      "work_item_edges"):
            try:
                conn.execute(
                    f"DELETE FROM {table} WHERE workflow_id=?", (wf["id"],))
            except Exception:  # noqa: BLE001 - additive tables may be absent
                pass
        conn.execute("DELETE FROM workflows WHERE id=?", (wf["id"],))
    for table in ("task_deps", "task_assignees", "task_role_claims", "task_knowledge_repos",
                  "task_reviewers", "task_finding_boards", "task_findings",
                  "task_finding_submissions", "gate_packets", "decisions",
                  "workflow_dossiers", "context_manifests", "wake_requests",
                  "action_cards", "events"):
        conn.execute(f"DELETE FROM {table} WHERE task_id IS NOT NULL "
                     "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM leases WHERE run_id IS NOT NULL "
        "AND run_id NOT IN (SELECT id FROM runs)")
    conn.execute(
        "DELETE FROM task_deps WHERE depends_on NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM runs WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM sessions WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM activities WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM role_inbox_cursors WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM context_inbox_cursors WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM role_task_sessions WHERE task_id IS NOT NULL "
        "AND task_id NOT IN (SELECT id FROM tasks)")
    conn.execute(
        "DELETE FROM reminders WHERE role_slug IS NOT NULL "
        "AND role_slug NOT IN (SELECT slug FROM roles)")
    # 角色已删除但历史任务/run 仍引用它：先回填展示快照，再回收不可能再唤醒的活跃 run。
    roles_service.backfill_snapshots(conn)
    runs_service.abandon_orphan_active_runs(conn)
    conn.commit()


class _LocalTokenMiddleware(BaseHTTPMiddleware):
    """统一 API 鉴权：/api/v1 下所有请求都必须携带有效 token。

    token 来源：
    - `X-Anvil-Session`（默认）
    - `?token=` 仅用于 SSE `/api/v1/events`（EventSource 无法自定义 header）

    有效 token = 未过期的运行级 session，或安装级人类 secret（`ANVIL_AUTH_TOKEN`
    或 data/auth-token）。测试旁路 `ANVIL_TEST_AUTH=1` 下跳过。
    """

    async def dispatch(self, request, call_next):
        perf_metrics.request_started()
        try:
            path = request.url.path
            if path.startswith("/api/v1"):
                test_auth = bool(getattr(request.app.state, "test_auth", False)) or config.test_auth_enabled()
                if not test_auth:
                    host = request.client.host if request.client else ""
                    loopback = host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")
                    if not config.AUTH_TOKEN and not loopback:
                        return JSONResponse(
                            error_body(
                                403, "remote access requires ANVIL_AUTH_TOKEN"),
                            status_code=403,
                        )
                    token = request.headers.get("X-Anvil-Session")
                    if not token and path == "/api/v1/events":
                        token = request.query_params.get("token")
                    if not token:
                        return JSONResponse(
                            error_body(401, "missing X-Anvil-Session"),
                            status_code=401)
                    # Token validation queries the session table; run it in the
                    # request threadpool so a DB-pool wait never blocks the event
                    # loop (and every other coroutine on it).
                    try:
                        valid = await run_in_threadpool(
                            token_is_valid, request, token)
                    except PoolTimeoutError as exc:
                        detail = str(exc) or "database busy; retry shortly"
                        return JSONResponse(
                            error_body(503, detail),
                            status_code=503,
                            headers={"Retry-After": "1"},
                        )
                    if not valid:
                        return JSONResponse(
                            error_body(401, "invalid X-Anvil-Session"),
                            status_code=401)
            return await call_next(request)
        finally:
            # 请求级连接由鉴权首次打开、get_db 复用，响应结束后归还连接池。
            try:
                await run_in_threadpool(close_request_conn, request)
            finally:
                perf_metrics.request_finished()


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """本地 UI/API 的通用防点击劫持与 MIME 嗅探头。"""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy", "frame-ancestors 'none'")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response


# 注入默认值哨兵：区分“未提供（按生产默认构造）”与“显式传 None（禁用）”。
_UNSET = object()


def _warn_frontend_build_version() -> None:
    """Warn when the built frontend dist does not match the backend version.

    v1.87.5 changed API response shapes (timeline page envelope, compact runs).
    Windows source installs must rebuild the frontend; a missing/stale
    ``dist/version.json`` would otherwise leave mismatched UI assets silently.
    """
    dist = Path(config.FRONTEND_DIST)
    if not dist.is_dir():
        return
    marker = dist / "version.json"
    try:
        import json
        data = json.loads(marker.read_text(encoding="utf-8"))
        built = str(data.get("version") or "") if isinstance(data, dict) else ""
    except (OSError, ValueError):
        built = ""
    if not built:
        logger.warning(
            "frontend build version marker missing (%s); rebuild the frontend "
            "from dev/frontend (version %s) to avoid API shape mismatch",
            marker, VERSION)
    elif built != str(VERSION):
        logger.warning(
            "frontend build version %s differs from backend %s; rebuild the "
            "frontend from dev/frontend", built, VERSION)


def create_app(
    cfg: dict | None = None,
    *,
    checkpointer=_UNSET,
    graph=_UNSET,
    orchestrator=_UNSET,
    scheduler=_UNSET,
    daemon=_UNSET,
    eval_worker=_UNSET,
    sandbox_job_worker=_UNSET,
    background_jobs=_UNSET,
) -> FastAPI:
    """构建应用；所有运行时组件可注入，未注入时按生产默认接线构造。

    注入用于测试以 fake 替换线程/进程组件（graph/scheduler/daemon/workers），
    避免依赖进程级 `daemon_service.get_manager()` 或启动真实后台线程。
    """
    cfg = cfg or {}
    try:
        profile = config.validate_config()
    except Exception as exc:  # ConfigValidationError: fail closed at startup
        logger.error("configuration validation failed: %s", exc)
        raise
    logger.info("anvil config profile=%s", profile)
    path = _db_path(cfg.get("db_url"))
    graph_db_path = _graph_db_path(path)
    if path != ":memory:":
        data_dir = Path(path).parent
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            data_dir.chmod(0o700)
        except OSError:
            pass
    # 人类 token：显式 env 或安装级随机 secret；Agent 子进程环境会剥离该值。
    _test_auth = (bool(cfg.get("test_auth"))
                  or config.test_auth_enabled())
    if _test_auth:
        # 测试旁路不需要落盘 token，避免污染真实 data/auth-token。
        config.AUTH_TOKEN = config.AUTH_TOKEN or "test-human-token"
    else:
        config.AUTH_TOKEN = config.resolve_auth_token()
    _init = connect(path)
    # 功能开关覆盖持久化在 settings；每次启动重新应用到 config。
    features_service.apply_overrides(_init)
    ledger_service.backfill_once(_init)
    # v1.84: materialise mention deliveries for legacy activities (idempotent).
    mentions_service.backfill(_init)
    # #353: import pre-ledger clarification history into the clarification
    # ledger (rounds/questions/answers), then project the authoritative round
    # onto tasks. Idempotent and marker-gated; fail closed like other startup
    # migrations so missing tables are never silently degraded.
    from .services import clarification as clarification_service
    clarification_service.backfill_ledger_once(_init)
    # #495: repair pre-fix runtime Split Plans through the canonical service
    # writer (marker-guarded, idempotent; db/ only owns schema/bootstrap).
    try:
        cycle_split_plan_service.ensure_runtime_split_plans(_init)
        _init.commit()
    except Exception:  # noqa: BLE001 —— repair retries on next startup
        logger.exception("startup runtime split plan repair failed")
        try:
            _init.rollback()
        except Exception:  # noqa: BLE001
            pass
    # 历史删除遗留的孤儿 workflow/run：启动时清理，避免调度器继续推进已删除任务。
    _cleanup_orphans(_init)
    # #452: 启动时一次幂等孤儿清理（checkpoint 线程、workspace/run home/日志/
    # 沙箱目录）；保留期清理由调度维护 phase 执行。
    try:
        from .services import history_retention as history_retention_service
        history_retention_service.register_graph_db_path(path, graph_db_path)
        # An in-memory main DB cannot prove which checkpoint threads are
        # orphaned, so never let startup cleanup touch a shared graph file.
        startup_graph_path = None if path == ":memory:" else graph_db_path
        history_retention_service.startup_cleanup(
            _init, graph_db_path=startup_graph_path)
    except Exception:  # noqa: BLE001 —— 孤儿清理失败不阻断启动
        logger.exception("startup orphan cleanup failed")
    # HumanTodo is the inbox source of truth: materialize after orphan cleanup,
    # before serving reads. A failure must not prevent startup; the scheduler retries.
    try:
        human_todos_service.sync(_init)
        _init.commit()
    except Exception:  # noqa: BLE001
        logger.exception("human todo startup sync failed")
    # 内置规划助理 Cindy 默认存在；创建任务/规划时也会幂等补齐。
    if config.onboarding_enabled():
        roles_service.ensure_onboarding(_init)
    # 跨平台/迁移修复：数据库里的角色 home_path 可能来自旧系统（如 macOS → Windows）。
    roles_service.repair_home_paths(_init)
    # #339: seal each Role's currently effective content as its initial published
    # snapshot before the pinned read path opens. This is a services-layer entry
    # point so the db layer never imports services; a partial failure leaves the
    # marker unset and retries on the next startup.
    try:
        role_space_service.ensure_initial_published_snapshots(_init)
    except Exception:  # noqa: BLE001 —— a seal failure must not prevent startup
        logger.exception("initial role snapshot seal failed")
    # 旧角色可能早于每日复盘功能创建；启动时为所有启用角色补齐/迁移 reminder。
    reminder_service.retire_fired_reminders(_init)
    roles_service.ensure_daily_review_reminders(_init)
    # 为尚未结束的顶层任务补齐知识收割提醒（历史 done 任务不追溯，避免自动消耗 token）。
    knowledge_harvest_service.backfill(_init)
    _init.close()  # 建表后即关，之后每请求独立连接

    # 编排控制面：同步 LangGraph + SqliteSaver（长驻 app 生命周期）。
    # 可注入编译好的图/检查点/编排器；未注入时按生产默认构造。
    if checkpointer is _UNSET:
        checkpointer = get_checkpointer(graph_db_path)
    if graph is _UNSET:
        graph = build_graph(checkpointer)
    if orchestrator is _UNSET:
        orchestrator = Orchestrator(graph, checkpointer)

    cfg_scheduler_enabled = bool(cfg.get("scheduler_enabled"))
    test_auth = bool(cfg.get("test_auth")) or config.test_auth_enabled()
    if test_auth and cfg_scheduler_enabled:
        raise RuntimeError(
            "ANVIL_TEST_AUTH is test-only and must not be enabled in the production server")
    if cfg.get("file_logging") is True:
        setup_logging()
    if cfg.get("scheduler_enabled") or cfg.get("file_logging") is True:
        _warn_frontend_build_version()

    # 常驻角色运行时（owner 2026-10-19）：生产入口（scheduler_enabled）默认启用；
    # 测试/纯 API 模式默认关闭（保持 one-shot 假进程可测），可用 ANVIL_PERSISTENT_RUNTIME 覆盖。
    persistent_enabled = config.PERSISTENT_RUNTIME == "1" or (
        config.PERSISTENT_RUNTIME == "auto" and cfg_scheduler_enabled)
    if daemon is _UNSET:
        role_daemon = daemon_service.init_manager(path, persistent_enabled)
    else:
        # 注入路径：当前应用直接使用 fake/替换实现，并绑定为进程级 manager，
        # API/服务层无需测试再改全局即可看到同一实例。
        role_daemon = daemon
        daemon_service.bind_manager(role_daemon)
    if persistent_enabled and role_daemon is not None:
        def _on_role_exit(role: str, code: int, run_id: str | None = None,
                          failure_class: str | None = None,
                          failure_message: str | None = None) -> None:
            _pump_role_exit(path, orchestrator, role, code, run_id,
                            failure_class=failure_class,
                            failure_message=failure_message)
        role_daemon.on_exit = _on_role_exit

        def _on_role_context_overflow(role: str, run_id: str, reason: str) -> None:
            """上下文溢出：清会话后用 CIC 新会话自动重投当前 run；超限则判失败。

            daemon 只负责发现并终止会话；run 的恢复动作放在这里，避免反向依赖编排器。
            """
            outcome = _handle_context_overflow(path, orchestrator, run_id, reason,
                                               config.CONTEXT_RESET_MAX_RETRIES)
            if outcome == "failed":
                try:
                    role_daemon.clear_run(role, run_id)
                except Exception:  # noqa: BLE001 —— 清理失败不改变 run 失败语义
                    pass
        role_daemon.on_context_overflow = _on_role_context_overflow

        def _on_project(role: str, run_id: str, task_id: str | None,
                        workspace_path: str | None, memo=None) -> None:
            """实际投递前投影当前任务（延迟投影）；memo 与上下文包共享。"""
            from pathlib import Path
            from .graph import nodes as graph_nodes
            missing = bool(workspace_path) and not (
                Path(workspace_path) / ".mcp.json").is_file()
            graph_nodes.project_run_by_path(
                path, run_id, memo=memo, force=missing)
        role_daemon.on_project = _on_project

        def _on_render(run_id: str) -> str | None:
            """写 stdin 前按最新 DB 重算提示词（排队期间新增的 wake_note/未读）。"""
            from .graph import nodes as graph_nodes
            return graph_nodes.prompt_for_run_by_path(path, run_id)
        role_daemon.on_render = _on_render

        def _on_resolve_delivery(conn, run_id: str):
            """#444: 真正投递前才解析 spawn 计划/物化快照/渲染 prompt。"""
            from .graph import nodes as graph_nodes
            return graph_nodes.resolve_delivery_plan(conn, run_id)
        role_daemon.on_resolve_delivery = _on_resolve_delivery

    # 调度器与后台 worker 同样可注入；未注入时按生产默认构造。
    # 默认调度器直接持有当前 daemon（不再依赖它去查全局 manager）。
    if scheduler is _UNSET:
        scheduler = (
            Scheduler(path, orchestrator, daemon=role_daemon,
                      graph_db_path=graph_db_path)
            if cfg_scheduler_enabled else None
        )
    if eval_worker is _UNSET:
        # v1.85: automatic evaluation is part of RSI admission, not an
        # optional manual feature. The worker runs whenever RSI is enabled;
        # candidates without a promote verdict never reach HITL.
        eval_worker = (
            eval_runner_service.EvalWorker(path)
            if config.ROLE_RSI_ENABLED else None
        )
    if sandbox_job_worker is _UNSET:
        sandbox_job_worker = (
            sandbox_worker_service.SandboxJobWorker(path)
            if cfg_scheduler_enabled else None
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 新实例启动：清除上一实例（同进程测试）的停机标记。
        shutdown_service.reset_shutdown()
        # 启动自愈（P0-3）：上一实例崩溃遗留的 running/projecting run → suspended（可 @mention 续跑）
        _conn = open_conn(path)
        try:
            runs_service.heal_stale_runs(_conn)
        finally:
            _conn.close()
        if scheduler:
            scheduler.start()
            sandbox_service.start_supervisor()
            _conn = open_conn(path)
            try:
                sandbox_service.reconcile_jobs_startup(_conn)
            finally:
                _conn.close()
            if sandbox_job_worker:
                sandbox_job_worker.start()
        if eval_worker:
            eval_worker.start()
        diagnostics.record("INFO", "system", "started", state="scheduler_on" if scheduler else "scheduler_off")
        yield
        diagnostics.record("INFO", "system", "stopping")
        # 干净停机最前面打标记：在停止 worker/scheduler 前让 monitor/reader 让路，
        # 避免把正常停机退出误判成 agent 失败。
        shutdown_service.begin_shutdown()
        if eval_worker:
            eval_worker.stop()
        if sandbox_job_worker:
            sandbox_job_worker.stop()
        bg_manager = getattr(app.state, "background_jobs", None)
        if bg_manager is not None and hasattr(bg_manager, "shutdown"):
            bg_manager.shutdown(wait=False)
        if scheduler:
            sandbox_service.stop_supervisor()
            scheduler.stop()
        # 常驻角色进程先关闭（各任务上下文槽保留 session，下次按任务 --resume）
        if role_daemon is not None:
            role_daemon.shutdown()
        # 优雅停机（P0-3）：终止活跃子进程（防孤儿烧钱），run 转 suspended（非 failed，可续跑）
        _conn = open_conn(path)
        try:
            runs_service.suspend_active(_conn)
        finally:
            _conn.close()
        # #446: 进程持有的空闲池连接随应用关闭释放（其余路径的空闲连接由池上限淘汰）。
        close_pool(path)

    app = FastAPI(title="Anvil", version=VERSION, lifespan=lifespan)
    install_error_handlers(app)
    app.state.db_path = path
    app.state.test_auth = test_auth
    app.state.auth_token = config.AUTH_TOKEN
    app.state.graph_db_path = graph_db_path
    app.state.checkpointer = checkpointer
    app.state.graph = graph
    app.state.orchestrator = orchestrator
    app.state.scheduler = scheduler
    app.state.scheduler_enabled = scheduler is not None
    app.state.daemon = role_daemon
    app.state.eval_worker = eval_worker
    app.state.sandbox_job_worker = sandbox_job_worker
    if background_jobs is _UNSET:
        bg_manager = background_jobs_service.BackgroundJobManager(path)
    else:
        bg_manager = background_jobs
    if bg_manager is not None and hasattr(bg_manager, "set_runtime_provider"):
        bg_manager.set_runtime_provider(lambda: app.state)
    app.state.background_jobs = bg_manager
    if scheduler is not None and hasattr(scheduler, "background_jobs"):
        scheduler.background_jobs = bg_manager

    @app.exception_handler(PoolTimeoutError)
    async def _db_pool_timeout_handler(
            request: Request, exc: PoolTimeoutError) -> JSONResponse:
        # The pool now waits only briefly by default; surface saturation as a
        # retryable 503 instead of a multi-second hang that ends in a 500.
        detail = str(exc) or "database busy; retry shortly"
        return JSONResponse(
            error_body(503, detail),
            status_code=503,
            headers={"Retry-After": "1"},
        )

    app.add_middleware(_LocalTokenMiddleware)
    app.add_middleware(_SecurityHeadersMiddleware)
    # 大厅/列表 JSON 在远程 Windows 客户端上会达到数 MB；gzip 可与访问日志共存。
    # Starlette 默认排除 text/event-stream，不会缓冲 SSE。
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    # 访问日志必须在鉴权外层，才能记录 401/403 等用户操作结果。
    app.add_middleware(AccessLogMiddleware)

    app.include_router(jobs.router, prefix="/api/v1", tags=["jobs"])
    app.include_router(runtimes.router, prefix="/api/v1/runtimes", tags=["runtimes"])
    app.include_router(roles.router, prefix="/api/v1", tags=["roles"])
    app.include_router(tasks.router, prefix="/api/v1/tasks", tags=["tasks"])
    app.include_router(
        tasks.delegation_request_router, prefix="/api/v1", tags=["tasks"])
    app.include_router(quality_reviews.router, prefix="/api/v1", tags=["tasks"])
    app.include_router(findings.router, prefix="/api/v1", tags=["findings"])
    app.include_router(inbox.router, prefix="/api/v1", tags=["inbox"])
    app.include_router(human_todos.router, prefix="/api/v1", tags=["human-todos"])
    app.include_router(
        evaluations.router, prefix="/api/v1", tags=["evaluations"])
    app.include_router(agent_inbox.router, prefix="/api/v1", tags=["agent-inbox"])
    app.include_router(actions.router, prefix="/api/v1", tags=["actions"])
    app.include_router(workflow.router, prefix="/api/v1", tags=["workflow"])
    app.include_router(
        evidence_release.router, prefix="/api/v1", tags=["evidence-release"])
    app.include_router(memory.router, prefix="/api/v1", tags=["memory"])
    app.include_router(knowledge_repos.router, prefix="/api/v1/knowledge", tags=["knowledge-repos"])
    app.include_router(workspaces.router, prefix="/api/v1", tags=["workspaces"])
    app.include_router(governance.router, prefix="/api/v1", tags=["governance"])
    app.include_router(
        operations.router, prefix="/api/v1", tags=["operations"])
    app.include_router(system.router, prefix="/api/v1", tags=["system"])
    app.include_router(
        context_slots.router, prefix="/api/v1", tags=["context-slots"])
    app.include_router(
        planning_feedback.router, prefix="/api/v1",
        tags=["planning-feedback"])
    # Same tag and position as before the split: the OpenAPI document and its
    # contract digest must stay byte-identical (#403).
    app.include_router(
        context_fit.router, prefix="/api/v1",
        tags=["planning-feedback"])
    app.include_router(
        replies.router, prefix="/api/v1", tags=["mentions"])
    app.include_router(feature_flags.router, prefix="/api/v1/features", tags=["features"])
    app.include_router(runs.router, prefix="/api/v1", tags=["runs"])
    app.include_router(sandbox.router, prefix="/api/v1", tags=["sandbox"])
    app.include_router(poc_jobs.router, prefix="/api/v1", tags=["poc-jobs"])
    app.include_router(check_jobs.router, prefix="/api/v1", tags=["check-jobs"])
    app.include_router(rsi.router, prefix="/api/v1", tags=["rsi"])
    app.include_router(runtime_proposals.router, prefix="/api/v1", tags=["runtime-proposals"])
    app.include_router(board.router, prefix="/api/v1", tags=["board"])
    app.include_router(templates.router, prefix="/api/v1", tags=["workflow-templates"])
    app.include_router(reminders.router, prefix="/api/v1", tags=["reminders"])
    app.include_router(tooling.router, prefix="/api/v1", tags=["tooling"])
    app.include_router(events.router, prefix="/api/v1", tags=["events"])
    app.include_router(event_log.router, prefix="/api/v1", tags=["event-log"])

    # 前端静态（打包后随 PyInstaller 数据目录，dev 用 frontend/dist build 产物）。
    if config.FRONTEND_DIST.exists():
        assets = config.FRONTEND_DIST / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404)
            root = config.FRONTEND_DIST.resolve()
            candidate = (root / full_path).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                # 路径穿越：绝不把 dist 之外的文件当静态资源返回
                raise HTTPException(status_code=404)
            if candidate.is_file():
                return FileResponse(candidate)
            index = root / "index.html"
            if index.exists():
                return FileResponse(index, headers={"Cache-Control": "no-cache"})
            raise HTTPException(status_code=404)

    return app


# Module-level app for `uvicorn anvil.main:app`, created lazily so importing
# this module (tests, tooling, CLI helpers) does not open the configured data
# directory. Opening a pre-v1.8x database must fail closed at app creation, not
# at import time.
def __getattr__(name: str):
    if name == "app":
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
