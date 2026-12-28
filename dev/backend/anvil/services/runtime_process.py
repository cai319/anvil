"""角色进程生命周期：spawn、stdio 读取、退出与空闲回收。"""
from __future__ import annotations

import json
import secrets
import subprocess
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config
from .. import shutdown as shutdown_service
from ..db import open_conn
from ..sandbox.ports import SpawnRequest
from ..util import ConflictError, decode_child_output, jdumps, now_iso
from . import attempt_cleanup, context_budget, failure_taxonomy, runtime_errors, sandbox as sandbox_service
from .daemon_common import (
    _Role, _SpawnSpec, _attachment_chars, _clean_env,
    _is_context_overflow, _is_payload_overflow, _is_resume_unavailable,
    clear_session, extract_turn_usage, logger, task_id_of,
)


def ensure_mcp_config_files(args: list[str] | None) -> list[str]:
    """Create missing ``--mcp-config`` files before spawning an agent CLI.

    The runtime args always pass ``--mcp-config <workspace>/.mcp.json``. If a
    rotation/retry races with workspace cleanup or projection skipped, Claude
    CLI exits with "MCP config file not found" and the daemon only sees a
    broken pipe, burning all delivery retries. Writing an empty config keeps
    startup working; the next projection restores the managed content.
    """
    created: list[str] = []
    items = [str(a) for a in (args or [])]
    for i, arg in enumerate(items[:-1]):
        if arg != "--mcp-config":
            continue
        target = items[i + 1].strip()
        if not target or "{{" in target:
            continue
        path = Path(target).expanduser()
        try:
            if path.is_file():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"mcpServers": {}}\n', encoding="utf-8")
            created.append(str(path))
        except OSError:
            continue
    return created


class RuntimeProcessMixin:
    # ---- #454 memory sampling ------------------------------------------------

    def _process_snapshot(self):
        """Return a cached process table snapshot for role RSS sampling."""
        interval = float(getattr(self, "rss_sample_interval_seconds", 0.0) or 0.0)
        now = time.monotonic()
        lock = getattr(self, "_rss_lock", None)
        if lock is None:
            return None
        with lock:
            if (interval > 0 and self._rss_table is not None
                    and now - self._rss_table_at < interval):
                return self._rss_table
            from ..sandbox import monitor
            try:
                table = monitor.sample_table()
            except Exception:  # noqa: BLE001 —— telemetry best effort
                table = None
            self._rss_table = table
            self._rss_table_at = now
            return table

    def _sample_role_rss(self, r: _Role) -> int | None:
        """Best-effort RSS bytes for the role process tree (override in tests)."""
        pid = getattr(getattr(r, "proc", None), "pid", None)
        if not pid:
            return None
        table = self._process_snapshot()
        if table is None:
            return None
        try:
            return table.tree_rss_bytes(int(pid))
        except Exception:  # noqa: BLE001 —— telemetry best effort
            return None

    def _role_rss_bytes(self, r: _Role, *, force: bool = False) -> int:
        proc = getattr(r, "proc", None)
        alive = False
        if proc is not None:
            try:
                alive = proc.poll() is None
            except Exception:  # noqa: BLE001
                alive = False
        if not alive:
            r.rss_bytes = 0
            r.rss_mib = 0.0
            r.rss_pid = None
            r.rss_sampled_at = 0.0
            return 0
        pid = getattr(proc, "pid", None)
        now = time.monotonic()
        interval = float(getattr(self, "rss_sample_interval_seconds", 0.0) or 0.0)
        if (not force and r.rss_pid == pid and r.rss_sampled_at
                and interval > 0 and now - r.rss_sampled_at < interval):
            return int(r.rss_bytes or 0)
        value = self._sample_role_rss(r)
        if value is None:
            value = int(r.rss_bytes or 0) if r.rss_pid == pid else 0
        value = max(0, int(value))
        r.rss_bytes = value
        r.rss_mib = round(value / (1024 * 1024), 3)
        r.rss_peak_bytes = max(int(r.rss_peak_bytes or 0), value)
        r.rss_pid = pid
        r.rss_sampled_at = now
        return value

    def _cached_role_rss_bytes(self, r: _Role) -> int:
        """Non-blocking RSS read for status surfaces; samples only on a miss."""
        proc = getattr(r, "proc", None)
        if proc is None:
            return 0
        try:
            if proc.poll() is not None:
                return 0
        except Exception:  # noqa: BLE001
            return 0
        pid = getattr(proc, "pid", None)
        interval = float(getattr(self, "rss_sample_interval_seconds", 0.0) or 0.0)
        if (r.rss_pid == pid and r.rss_sampled_at
                and interval > 0
                and time.monotonic() - r.rss_sampled_at < interval):
            return int(r.rss_bytes or 0)
        return self._role_rss_bytes(r, force=True)

    # ---- #454 planned process recycling ------------------------------------

    def _recycle_reason_for(self, r: _Role, *, sample_rss: bool = False
                            ) -> str | None:
        """Return a planned-recycle reason for an idle/finished role process."""
        max_turns = int(getattr(self, "max_consecutive_turns", 0) or 0)
        # A released foreground turn can still own native children. RSS is
        # a planned recycle threshold, not the sandbox resource limit.
        if r.background_wait.owner(r.proc_generation):
            return None
        if max_turns > 0 and int(r.consecutive_turns or 0) >= max_turns:
            return "max_turns"
        budget_mib = int(getattr(self, "rss_budget_mib", 0) or 0)
        if budget_mib > 0:
            rss_bytes = self._role_rss_bytes(r, force=sample_rss)
            if rss_bytes > budget_mib * 1024 * 1024:
                return "rss_budget"
        return None

    def _recycle_process_locked(self, r: _Role, reason: str, *,
                                conn=None) -> bool:
        """Recycle an idle/finished persistent process without marking failure.

        Persists the active context slot/session first, suppresses on_exit (a
        planned recycle is not an agent failure, ADR-0007), and leaves the slot
        resumable so the next wake resumes or rotates per existing budget rules.
        Caller must hold ``r.lock``.
        """
        if r.proc is None:
            r.consecutive_turns = 0
            return False
        if r.background_wait.owner(r.proc_generation):
            return False
        context_key = r.context_key
        session_id = r.session_id
        task_id = r.current_task_id or task_id_of(context_key)
        turns = int(r.consecutive_turns or 0)
        rss_bytes = 0
        try:
            rss_bytes = self._role_rss_bytes(r)
        except Exception:  # noqa: BLE001 —— telemetry must not block recycle
            rss_bytes = int(r.rss_bytes or 0)
        # 1) Persist slot/session before terminating the process.
        self._slot_persist(r, status="idle", conn=conn)
        # 2) Planned window: suppress reader-exit failure callbacks / monitor.
        r.suppress_exit = True
        r.switching = True
        try:
            self._clear_current_locked(r)
            self._kill_locked(r, graceful=True)
        finally:
            r.suppress_exit = False
            r.switching = False
        # 3) Leave the persisted slot idle + session available for next wake.
        self._slot_persist(r, status="idle", conn=conn)
        # 4) Reset per-process counters and free transient in-memory context.
        r.consecutive_turns = 0
        r.recycle_count = int(r.recycle_count or 0) + 1
        r.last_recycle_reason = reason
        r.last_recycle_at = now_iso()
        r.last_recycle_turns = turns
        r.last_recycle_rss_bytes = rss_bytes
        r.handoff_pending = ""
        r.handoff_selected_ids = []
        r.handoff_seen_intervals = []
        r.loaded_spec = None

        own = conn is None
        audit_conn = conn or open_conn(self.db_path)
        try:
            from . import ledger
            ledger.emit_audit(
                audit_conn, role_slug=r.role, task_id=task_id,
                action="role.process_recycled",
                payload=jdumps({
                    "reason": reason,
                    "turns": turns,
                    "rss_bytes": rss_bytes,
                    "rss_mib": round(rss_bytes / (1024 * 1024), 3),
                    "context_key": context_key,
                    "session_id": session_id,
                    "recycle_count": r.recycle_count,
                }),
                now=now_iso())
            audit_conn.commit()
        except Exception:  # noqa: BLE001 —— audit failure must not undo recycle
            logger.debug("role process recycle audit failed", exc_info=True)
        finally:
            if own:
                audit_conn.close()
        self._log(
            r.role,
            f"[anvil] process recycled reason={reason} turns={turns} "
            f"rss_mib={round(rss_bytes / (1024 * 1024), 1)} "
            f"session={'kept' if session_id else 'none'}")
        return True

    def rebase_after_stall(self, seconds: float) -> None:
        """Shift in-memory busy/active clocks after a scheduler/host stall.

        Host suspension freezes the role process too; the suspended interval
        must not be counted as the current turn's execution timeout.
        """
        try:
            gap = float(seconds)
        except (TypeError, ValueError):
            return
        if gap <= 0:
            return
        for r in list(self._roles.values()):
            lock = getattr(r, "lock", None)
            if lock is None:
                if r.busy_since:
                    r.busy_since += gap
                if r.last_active:
                    r.last_active += gap
                continue
            with lock:
                if r.busy_since:
                    r.busy_since += gap
                if r.last_active:
                    r.last_active += gap

    def recycle_process(self, role: str, reason: str = "manual") -> bool:
        """Planned recycle for a role process; preserves slot/session."""
        r = self._roles.get(role)
        if r is None:
            return False
        with r.lock:
            if r.switching:
                return False
            return self._recycle_process_locked(r, reason)

    def kill(self, role: str) -> None:
        r = self._roles.get(role)
        if r is None:
            return
        with r.lock:
            # 主动终止不算 agent 失败，不触发 on_exit / 自动清会话。
            r.suppress_exit = True
            self._slot_persist(r)
            self._kill_locked(r, graceful=True)
            r.suppress_exit = False

    def restart_process(self, role: str, *, flush_queue: bool = True) -> None:
        """终止常驻进程但保留所有任务上下文槽；下一次唤醒恢复对应任务。

        `flush_queue=False` 时先保留队列：调用方（restart 端点）应先 pump 被
        重启的目标 run，再调用 `flush_queue`，避免旧的 mention/reply 队列项
        抢在目标步骤 run 之前投递。
        """
        r = self._roles.get(role)
        if r is None:
            return
        with r.lock:
            r.suppress_exit = True
            # 计划内重启的杀人窗口：scheduler.monitor 不能把这当成进程死亡。
            r.switching = True
            try:
                self._slot_persist(r)
                # 重启只结束当前进程，不丢其它任务/后续消息的队列。
                self._clear_current_locked(r)
                self._kill_locked(r, graceful=True)
            finally:
                r.suppress_exit = False
                r.switching = False
            r.context_key = None
            r.loaded_spec = None
            r.session_id = None
            conn = open_conn(self.db_path)
            try:
                self._db_upsert(conn, r, status="dead")
                if flush_queue and r.queue:
                    self._flush_next_locked(conn, r)
            finally:
                conn.close()

    def shutdown(self) -> None:
        # 停机路径：不触发 on_exit（否则会把 run 标 failed/abandoned，与 suspend 语义冲突）
        shutdown_service.begin_shutdown()
        self._shutting_down = True
        self._stop.set()
        for r in list(self._roles.values()):
            with r.lock:
                self._slot_persist(r)
                self._kill_locked(r, graceful=True)

    def _acquire_workspace_lease(self, conn, r: _Role) -> None:
        """Serialize writers of one task workspace for the duration of a turn.

        Every role works in the same task worktree; without a write lease two
        concurrently running roles can overwrite each other's files. The lease
        is held from spawn to process exit (a turn), so idle/suspended roles do
        not block the task. Waiting is bounded; a stale lease expires by TTL.
        """
        task_id = r.current_task_id
        if not task_id or r.workspace_lease_id:
            return
        from . import leases
        deadline = time.monotonic() + float(
            getattr(config, "WORKSPACE_LEASE_WAIT_SECONDS", 600))
        while True:
            try:
                lease = leases.acquire(
                    conn, "task", f"workspace:{task_id}",
                    holder=r.role, run_id=r.current_run_id,
                    meta={"kind": "task_workspace"})
                r.workspace_lease_id = str(lease.get("id") or "") or None
                r.workspace_lease_task = str(task_id)
                return
            except ConflictError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)

    def _release_workspace_lease(self, conn, r: _Role) -> None:
        lease_id = r.workspace_lease_id
        r.workspace_lease_id = None
        r.workspace_lease_task = None
        if not lease_id:
            return
        try:
            from . import leases
            row = conn.execute(
                "SELECT fence FROM leases WHERE id=?", (lease_id,)).fetchone()
            fence = int(row["fence"]) if row is not None else None
            leases.release(conn, lease_id, owner=r.role, fence=fence,
                           ignore_inactive=True)
        except Exception:  # noqa: BLE001 —— 释放失败由 TTL 兜底
            logger.exception("workspace lease release failed role=%s", r.role)

    def _spawn(self, conn, r: _Role, spec: _SpawnSpec) -> None:
        from ..graph.render import render_template

        row = conn.execute(
            "SELECT token FROM role_sessions WHERE role_slug=?", (r.role,)
        ).fetchone()
        resume = bool(r.session_id)
        if resume and int(r.context_tokens or 0) >= self._cic_threshold(r):
            # 会话过大：不 resume，按 CIC 构造新会话首输入（见 _build_cic）
            resume = False
            r.cic_pending = True
        sid = r.session_id if resume else str(uuid.uuid4())
        if not resume:
            r.payload_chars = 0  # 新会话不再携带旧图片/附件
        token = (row["token"] if row else None) or self._issue_token(conn, r.role)

        tpl = spec.args_resume if resume else spec.args_new
        full_ctx = dict(spec.ctx, session_id=sid, session_token=token)
        args = [render_template(str(a), full_ctx) for a in tpl]
        created_mcp = ensure_mcp_config_files(args)
        if created_mcp:
            self._log(
                r.role,
                f"[anvil] created missing MCP config: {', '.join(created_mcp)}")
        merged_env = _clean_env(dict(spec.env, ANVIL_TOKEN=token, ANVIL_AGENT_SLUG=r.role))
        # ANVIL_TASK_ID 保留 spawn 时的任务 id（跨任务时以消息前缀为准），
        # 避免 agent 执行 `anvil inbox check` 等命令时 task_id 为空。

        # 二进制管道：由 _reader_loop 统一按 UTF-8/本地编码回退解码，
        # 避免 Windows text 模式按 GBK 解码或把 \n 改写成 \r\n。
        # v1.60 M0：整个角色进程经沙箱后端启动；Host 后端行为等价旧 Popen。
        from ..sandbox import env as sandbox_env
        from ..sandbox import instances as sandbox_instances
        from ..sandbox.ports import SandboxPolicy

        backend = sandbox_service.get_backend()
        policy_obj = None
        if isinstance(spec.sandbox_policy, dict) and spec.sandbox_policy:
            try:
                policy_obj = SandboxPolicy(**spec.sandbox_policy)
            except Exception:  # noqa: BLE001 —— 坏快照退回默认策略
                policy_obj = None
        resources = dict(policy_obj.resources) if policy_obj else {}
        instance_id = ""
        iid = sandbox_service.new_instance_id()
        root_dir = ""
        if config.SANDBOX_ENABLED and config.SANDBOX_MODE != "host-unsafe":
            try:
                root_dir = str(sandbox_instances.prepare(r.role, iid))
            except Exception as exc:  # noqa: BLE001
                self._log(r.role, f"[anvil] sandbox instance dir failed: {exc}")
        try:
            caps = backend.capabilities().as_dict()
        except Exception:  # noqa: BLE001 —— 能力探测失败不阻断启动
            caps = {}
        try:
            instance_id = sandbox_service.create_instance(
                conn, role_slug=r.role,
                scope_kind="role_session",
                scope_id=r.context_key or f"role:{r.role}",
                backend=getattr(backend, "name", "host"),
                profile=(policy_obj.profile if policy_obj else "standard"),
                capabilities=caps,
                root_dir=root_dir or None,
                rss_limit_mib=int(resources.get("rss_mib") or 0) or None,
                pids_limit=int(resources.get("pids") or 0) or None,
                disk_limit_mib=int(resources.get("disk_mib") or 0) or None,
                workspace_path=spec.workspace_path or spec.cwd,
                instance_id=iid,
            )
        except Exception as exc:  # noqa: BLE001 —— 观测表问题不能阻断执行
            self._log(r.role, f"[anvil] sandbox instance record failed: {exc}")
            instance_id = ""
        if config.SANDBOX_ENABLED and config.SANDBOX_MODE != "host-unsafe":
            try:
                home, tmp = sandbox_env.prepare_home(
                    spec.workspace_path or spec.cwd,
                    str(config.AGENTS_DIR / r.role),
                    root_dir or None,
                )
                merged_env = sandbox_env.apply_standard_env(
                    merged_env, home=home, tmp=tmp,
                    inject_claude_auth=spec.runtime_id == "claude-code",
                    runtime_id=spec.runtime_id)
            except Exception as exc:  # noqa: BLE001 —— 环境重定向失败不阻断启动
                self._log(r.role, f"[anvil] sandbox env redirect failed: {exc}")
        # One task workspace, one writer: hold the write lease for this turn.
        self._acquire_workspace_lease(conn, r)
        req = SpawnRequest(
            executable=spec.executable, args=args, cwd=spec.cwd,
            env=merged_env, instance_id=instance_id or None,
            instance_dir=root_dir or None,
            workspace_path=spec.workspace_path or spec.cwd,
            role_slug=r.role, policy=policy_obj,
        )
        try:
            sp = backend.spawn_persistent(req)
        except Exception:
            if instance_id:
                try:
                    sandbox_service.finish_instance(
                        conn, instance_id, exit_reason="spawn_error")
                except Exception:  # noqa: BLE001
                    pass
            raise
        proc = sp.popen
        r.sandbox_instance_id = instance_id or None
        r.sandbox_backend = getattr(backend, "name", None)
        r.sandbox_policy_digest = spec.sandbox_policy_digest
        if instance_id:
            try:
                sandbox_service.bind_instance(
                    conn, instance_id, pid=proc.pid,
                    native_handle=sp.native_handle, root_dir=root_dir or None)
            except Exception:  # noqa: BLE001
                pass
        r.proc = proc
        r.proc_generation += 1
        # 新进程不继承上一代的溢出/恢复标记。
        r.context_overflow = False
        r.context_overflow_reason = None
        r.context_overflow_proc = None
        r.resume_unavailable = None
        r.spawned_with_resume = resume
        self._log(r.role,
                  f"[anvil] spawn {spec.executable} {' '.join(str(a) for a in args)}")
        r.session_id = sid
        # A new session id is only a candidate until the CLI reports it in the
        # system init event. Never persist it before that confirmation.
        r.session_provisional = not resume
        r.token = token
        r.loaded_spec = spec
        r.model_pool = list(spec.model_pool or [])
        r.context_window_floor = spec.context_window_floor
        r.busy = False
        r.last_active = time.time()
        r.consecutive_turns = 0
        r.stop = False
        r.suppress_exit = False
        r.rss_bytes = 0
        r.rss_mib = 0.0
        r.rss_pid = None
        r.rss_sampled_at = 0.0
        try:
            # Warm the RSS cache so human status reads stay non-blocking.
            self._role_rss_bytes(r, force=True)
        except Exception:  # noqa: BLE001 —— telemetry must not block spawn
            pass
        self._db_upsert(conn, r, status="starting")
        r.reader = threading.Thread(
            target=self._reader_loop, args=(r,), daemon=True, name=f"anvil-role-{r.role}")
        r.reader.start()
        self._ensure_idle_thread()

    def _issue_token(self, conn, role: str) -> str:
        token = secrets.token_urlsafe(24)
        expires = (datetime.now(timezone.utc)
                   + timedelta(days=config.ROLE_SESSION_TOKEN_DAYS)).isoformat()
        conn.execute("DELETE FROM sessions WHERE role_slug=? AND task_id IS NULL", (role,))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)", (token, role, None, None, now_iso(), expires))
        conn.commit()
        return token

    def _flag_resume_unavailable(self, r: _Role, proc, text: str) -> None:
        """记录 resume 丢失：清内存会话、置 CIC，并结束坏进程。

        磁盘槽位的清理在退出路径统一做（与其它失败重置走同一处），这里先保证
        旧 session id 不会在退出竞态窗口里被写回。
        """
        with r.lock:
            if r.proc is not proc:
                return
            r.resume_unavailable = str(text or "")[:500]
            r.session_id = None
            r.session_provisional = False
            r.context_tokens = 0
            r.cic_pending = True
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass

    def _reader_loop(self, r: _Role) -> None:
        proc = r.proc
        assert proc is not None and proc.stdout is not None
        reader = uuid.uuid4().hex
        provider_failure = None
        try:
            for raw in proc.stdout:
                # 进程已被计划内上下文切换替换：不再处理旧进程的缓冲事件。
                if r.proc is not proc:
                    return
                line = decode_child_output(raw).strip()
                if not line:
                    continue
                if not line.startswith("{"):
                    self._log(r.role, line)  # claude 的警告行（如 unrecognized_model）
                    # `--resume` 找不到会话时 CLI 会打印该行并立即退出；记为
                    # resume_unavailable，由退出路径清会话 + 新会话重投。
                    if r.spawned_with_resume and _is_resume_unavailable(line):
                        self._flag_resume_unavailable(r, proc, line)
                        break
                    if _is_payload_overflow(line):
                        if r.proc is proc:
                            self._begin_context_overflow(r, "payload", proc)
                        break
                    if _is_context_overflow(line):
                        if r.proc is proc:
                            self._begin_context_overflow(r, "api_error", proc)
                        break
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    self._log(r.role, line)
                    continue
                if r.proc is not proc:
                    return
                # 结构化错误事件里也可能带 resume 丢失文本（不同 CLI/runtime）。
                if (r.spawned_with_resume and _is_resume_unavailable(line)
                        and (ev.get("is_error") or ev.get("isApiErrorMessage"))):
                    self._flag_resume_unavailable(r, proc, line)
                    break
                # 工具级启动失败（EPERM/ENOENT/sandbox deny）：这是环境坏了，不是
                # “等待下一条消息”。立即终止进程并给 run 打 runtime_env_error，
                # 让 process_exit 判失败，而不是在 55 秒后静默 suspend。
                limit = failure_taxonomy.runtime_provider_failure(ev)
                if limit:
                    # A terminal provider error must not become an idle turn.
                    # Bind the callback to the process and run that received it.
                    with r.lock:
                        if r.proc is not proc:
                            return
                        if not r.current_run_id:
                            continue
                        provider_failure = (r.current_run_id, limit)
                        self._append_run_log(r, f"[anvil] provider failure={limit}")
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    break
                env_reason = runtime_errors.runtime_env_error_from_event(ev)
                if env_reason:
                    with r.lock:
                        if r.proc is not proc:
                            return
                        r.runtime_env_error = env_reason
                        r.runtime_env_error_run = r.current_run_id
                    self._append_run_log(
                        r, f"[anvil] runtime environment error: {env_reason}")
                    self._log(
                        r.role,
                        "[anvil] runtime environment error; stopping role process: "
                        + env_reason)
                    try:
                        proc.terminate()
                    except Exception:  # noqa: BLE001
                        pass
                    break
                if ev.get("type") in ("system", "assistant", "user", "result"):
                    with r.lock:
                        if r.proc is not proc:
                            return
                        owner_run = r.current_run_id
                        generation, session = r.proc_generation, r.session_id
                        finished = r.background_wait.observe(r.current_run_id, generation, ev)
                        r.turn_output.observe(r.current_run_id, generation, ev, finished)
                        if finished:
                            r.last_active = time.time()
                            r.active_subagents.pop(finished[1], None)
                    attempt_cleanup.observe(self.db_path, reader, owner_run, ev)
                    if finished:
                        self._record_background_result(*finished, ev, generation, session)
                self._track_subagent(r, ev, proc)
                self._append_run_log(r, self._format_event(ev))
                # 图片/附件不计 token，但会计入请求体；累计到阈值时主动换新会话，
                # 避免撞上 “request too large (max 32mb)”。
                added_chars = _attachment_chars(ev)
                payload_hit = False
                if added_chars:
                    with r.lock:
                        if r.proc is not proc:
                            return
                        r.payload_chars = int(r.payload_chars or 0) + added_chars
                        payload_hit = bool(
                            r.current_run_id and config.PAYLOAD_HARD_RESET_CHARS > 0
                            and r.payload_chars >= config.PAYLOAD_HARD_RESET_CHARS)
                    if payload_hit:
                        self._begin_context_overflow(r, "payload", proc)
                        break
                etype = ev.get("type")
                if etype == "system" and ev.get("session_id"):
                    with r.lock:
                        if r.proc is not proc:
                            return
                        r.session_id = ev["session_id"]
                        r.session_provisional = False
                        model = ev.get("model") or ev.get("model_id")
                        if model:
                            r.model_id = str(model)
                elif etype == "result":
                    # Token 记账以 result 事件为准：assistant 事件没有 output_tokens，
                    # 且同一轮会重复带 input。每轮只记一次。
                    turn_usage = extract_turn_usage(ev)
                    if turn_usage:
                        with r.lock:
                            usage_task_id = r.current_task_id
                            usage_run_id = r.current_run_id
                        self._record_usage(r, turn_usage, usage_task_id, usage_run_id)
                    # 只认错误结果里的文本；正常 result 是 agent 的最终回答，
                    # 里面可能出现 “prompt is too long” 等字样（例如正在分析本 bug）。
                    result_text = str(ev.get("result") or ev.get("error") or "")
                    if ev.get("is_error") and _is_payload_overflow(result_text):
                        if r.proc is proc:
                            self._begin_context_overflow(r, "payload", proc)
                        break
                    if ev.get("is_error") and _is_context_overflow(result_text):
                        if r.proc is proc:
                            self._begin_context_overflow(r, "api_error", proc)
                        break
                    if r.proc is not proc:
                        return
                    self._wait_for_delivery(r, proc)
                    self._on_turn_result(r, ev, proc=proc)
                elif etype == "assistant":
                    msg = ev.get("message")
                    if not isinstance(msg, dict):
                        msg = {}
                    model = msg.get("model") or ev.get("model")
                    old_model = None
                    usage: dict = {}
                    switched = False
                    hard = False
                    is_api_error = bool(
                        ev.get("isApiErrorMessage") or model == "<synthetic>")
                    with r.lock:
                        if r.proc is not proc:
                            return
                        old_model = r.model_id
                        if model:
                            served = str(model)
                            r.served_model_id = served
                            if not old_model:
                                r.model_id = served
                            elif self._model_family(old_model) == self._model_family(served):
                                # init 别名可能更具体（deepseek-flash[1m] vs served deepseek-flash）；
                                # 同族时优先保留有明确窗口的变体，二者都明确则取较小窗口。
                                old_w, old_known = context_budget.model_window_info(
                                    old_model)
                                new_w, new_known = context_budget.model_window_info(
                                    served)
                                if new_known and (not old_known or new_w < old_w):
                                    r.model_id = served
                            else:
                                r.model_id = served
                        usage = msg.get("usage") or {}
                        if usage:
                            try:
                                ctx = sum(int(usage.get(k) or 0) for k in (
                                    "input_tokens", "cache_read_input_tokens",
                                    "cache_creation_input_tokens"))
                                if ctx:
                                    r.context_tokens = ctx
                            except (TypeError, ValueError):
                                pass
                        task_id, run_id = r.current_task_id, r.current_run_id
                        switched = bool(
                            old_model and r.model_id and r.model_id != old_model)
                        hard = bool(
                            not is_api_error
                            and r.current_run_id
                            and int(r.context_tokens or 0) >= self._hard_threshold(r))
                    self._log(r.role, self._assistant_text(ev))
                    if switched:
                        self._on_model_switch(r, old_model, r.model_id, task_id)
                    # 结构化 API 错误（synthetic assistant 消息）也要识别，避免只依赖
                    # 原始文本；同时检查单轮硬阈值——一次唤醒可能连续跑几百次工具调用，
                    # CLI 的自动压缩来不及介入。
                    if is_api_error:
                        blocks = msg.get("content") or []
                        err_text = "".join(
                            b.get("text", "") for b in blocks if isinstance(b, dict))
                        if _is_payload_overflow(err_text):
                            if r.proc is proc:
                                self._begin_context_overflow(r, "payload", proc)
                            break
                        if _is_context_overflow(err_text):
                            if r.proc is proc:
                                self._begin_context_overflow(r, "api_error", proc)
                            break
                        # 网络/API 不可达等 synthetic 错误不能按上下文水位轮换；
                        # CLI 常在错误后继续等待/重试，表现为角色一直“进行中”。
                        # 快速结束本轮，让 process_exit → 自动恢复/失败处理接管。
                        self._log(
                            r.role,
                            "[anvil] transient API error; stopping role process: "
                            + (err_text[:300] or "<no message>"),
                        )
                        try:
                            if r.proc is proc:
                                proc.terminate()
                        except Exception:  # noqa: BLE001
                            pass
                        break
                    if hard:
                        if r.proc is not proc:
                            return
                        self._begin_context_overflow(r, "threshold", proc)
                        break
        except Exception:  # noqa: BLE001 —— 解码/管道异常不能静默杀死 reader
            self._log(r.role, "[anvil] reader crashed:\n" + traceback.format_exc())
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        # 进程退出。stdout EOF 时 poll() 可能还是 None，wait 一下拿真实退出码，
        # 否则非零退出会被误判成正常退出，失败后仍会 --resume 旧上下文。
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                code = None
        # reader 已结束但进程仍不退出（例如 API 错误后 CLI 卡住）：强制回收，
        # 避免留下不受 daemon 管理的孤儿进程。
        if code is None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                code = proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                code = None
        # 失败后默认丢弃上下文：非零退出时下一次唤醒新建 session，
        # 避免坏 context 被 --resume 反复复现（可用 ANVIL_RESET_SESSION_ON_FAILURE=0 关闭）。
        overflow_run_id: str | None = None
        overflow_reason: str | None = None
        exit_run_id: str | None = None
        env_error: str | None = None
        env_error_run: str | None = None
        resume_error: str | None = None
        was_current = False
        suppress = False
        reset_key: str | None = None
        self._wait_for_delivery(r, proc)
        with r.lock:
            # 进程可能已被一次计划内上下文切换替换：旧 reader 只负责安静退出。
            if r.proc is not proc:
                return
            was_current = True
            suppress = bool(r.suppress_exit)
            # 启动失败是环境错误：不复用坏上下文，下一轮走新会话（CIC）。
            env_error = r.runtime_env_error
            env_error_run = r.runtime_env_error_run or r.current_run_id
            r.runtime_env_error = None
            r.runtime_env_error_run = None
            resume_error = r.resume_unavailable
            r.resume_unavailable = None
            auto_reset = (
                (code not in (None, 0) or bool(env_error) or bool(resume_error))
                and not suppress
                and not self._shutting_down
                and config.RESET_SESSION_ON_FAILURE
            )
            exit_run_id = r.current_run_id
            r.proc = None
            self._clear_current_locked(r)
            # resume 丢失必须清槽，即使 RESET_SESSION_ON_FAILURE 被关掉；
            # 否则下一轮还会 --resume 同一个不存在的会话。
            if auto_reset or resume_error:
                reset_key = r.context_key
                r.session_id = None
                r.session_provisional = False
                r.context_tokens = 0
                # 崩溃后的重试用 CIC：保留 MEMORY/工作流决策/知识快照，
                # 不从一张白纸重新开始。
                r.cic_pending = True
            # 只消费属于本进程的溢出标记；旧 reader 不能偷走新进程的标记。
            if (r.context_overflow
                    and r.context_overflow_proc in (None, proc)):
                overflow_run_id = exit_run_id
                overflow_reason = r.context_overflow_reason or "threshold"
                reset_key = r.context_key
                r.context_overflow = False
                r.context_overflow_reason = None
                r.context_overflow_proc = None
            elif (r.context_overflow and r.context_overflow_proc is not None
                  and r.context_overflow_proc.poll() is not None):
                # 标记属于已经死掉的旧进程：清掉，避免永久抑制后续溢出检测。
                r.context_overflow = False
                r.context_overflow_reason = None
                r.context_overflow_proc = None
        conn = open_conn(self.db_path)
        try:
            self._release_workspace_lease(conn, r)
            note = f"auto reset after exit code {code}" if auto_reset else None
            if resume_error:
                note = f"resume_unavailable: {resume_error}"
            if env_error:
                note = f"runtime_env_error: {env_error}"
            if overflow_run_id:
                note = f"context overflow ({overflow_reason}) run={overflow_run_id}"
            self._db_upsert(conn, r, status="dead", pid=None, error=note)
            if r.sandbox_instance_id:
                exit_reason = (
                    "exit_0" if code == 0
                    else ("eof" if code is None else f"exit_{code}"))
                try:
                    sandbox_service.finish_instance(
                        conn, r.sandbox_instance_id, exit_reason=exit_reason)
                except Exception:  # noqa: BLE001 —— 观测失败不改变退出语义
                    pass
                r.sandbox_instance_id = None
                r.sandbox_backend = None
            if reset_key:
                # 只清当前任务的槽；其它任务的上下文不受影响。
                clear_session(conn, r.role, note or "auto reset after failure",
                              task_key_value=reset_key)
        finally:
            conn.close()
        if not was_current:
            return
        if overflow_run_id and not self._shutting_down and self.on_context_overflow:
            # 不在 reader 线程里同步跑编排器：投递/拉起新进程会重新获取 r.lock。
            threading.Thread(
                target=self._notify_context_overflow,
                args=(r.role, overflow_run_id, overflow_reason or "threshold"),
                daemon=True, name=f"anvil-overflow-{r.role}").start()
        elif self.on_exit and not self._shutting_down and not suppress:
            try:
                # 只把实际执行的 run 交给编排器；排队 run 由 queue recovery 处理。
                # 环境错误即使 CLI 退出码为 0 也必须作为失败泵入。
                target_run = env_error_run or exit_run_id
                if resume_error:
                    # resume 丢失是独立失败类：main.py 会清 run 会话并重投同一 run，
                    # 不能再走普通 process_exit 把它判死。
                    self.on_exit(r.role, 0 if code is None else code, target_run,
                                 failure_class="resume_unavailable",
                                 failure_message=resume_error)
                elif env_error:
                    self.on_exit(r.role, 0 if code is None else code, target_run,
                                 failure_class="runtime_env_error",
                                 failure_message=env_error)
                elif provider_failure and target_run == provider_failure[0]:
                    self.on_exit(r.role, 0 if code is None else code, target_run,
                                 failure_class=provider_failure[1])
                else:
                    self.on_exit(r.role, 0 if code is None else code, target_run)
            except TypeError:
                # 兼容测试/旧注入回调的三参签名。
                self.on_exit(r.role, 0 if code is None else code, exit_run_id)
            except Exception:  # noqa: BLE001
                pass
        # 进程退出时如果还有排队消息（例如运行时每个 turn 后自行退出），
        # 不能只把角色标成 dead 等下一次外部唤醒；否则队列会永久悬空。
        if (not self._shutting_down and not suppress and not overflow_run_id
                and r.queue):
            threading.Thread(
                target=self._resume_queue_after_exit, args=(r.role,),
                daemon=True, name=f"anvil-queue-{r.role}").start()

    def _resume_queue_after_exit(self, role: str) -> None:
        """进程退出后恢复遗留队列：短暂等待 on_exit 的回调投递，再接管剩余消息。"""
        if self._shutting_down or self._stop.is_set():
            return
        # 给 on_exit 回调一个同步投递的机会；若它已拉起新进程，下面会检测到并跳过。
        if self._stop.wait(0.2):
            return
        r = self._roles.get(role)
        if r is None:
            return
        with r.lock:
            if (self._shutting_down or r.proc is not None or r.busy
                    or r.switching or not r.queue):
                return
            queued = len(r.queue)
            logger.info(
                "role queue resume after process exit role=%s queued=%s",
                r.role, queued,
            )
            self._log(
                r.role,
                f"[anvil] process exit left {queued} queued message(s); resuming queue",
            )
        conn = open_conn(self.db_path)
        try:
            with r.lock:
                if (self._shutting_down or r.proc is not None or r.busy
                        or r.switching or not r.queue):
                    return
                self._flush_next_locked(conn, r)
        except Exception:  # noqa: BLE001 —— 恢复失败不能让 daemon 崩溃
            self._log(r.role, "[anvil] queued resume failed:\n"
                              + traceback.format_exc())
        finally:
            conn.close()

    def _append_run_log(self, r: _Role, text: str | None) -> None:
        if not text or not r.current_log_path:
            return
        try:
            with r.log_lock:
                with open(r.current_log_path, "a", encoding="utf-8") as f:
                    f.write(text if text.endswith("\n") else text + "\n")
        except OSError:
            pass

    @staticmethod
    def _format_event(ev: dict) -> str | None:
        """把 stream-json 事件格式化为可读的「上下文/模型/工具」记录。"""
        t = ev.get("type")
        if t == "system":
            if ev.get("subtype") == "init":
                return (f"[system] init session={ev.get('session_id')} "
                        f"model={ev.get('model') or ev.get('model_id') or '-'}")
            return None
        if t in ("assistant", "user"):
            msg = ev.get("message")
            if not isinstance(msg, dict):
                return None
            blocks = msg.get("content")
            if not isinstance(blocks, list):
                return None
            out: list[str] = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    out.append(f"[{t}] {b.get('text', '')}")
                elif bt == "tool_use":
                    out.append(f"[tool_use] {b.get('name')} {jdumps(b.get('input') or {})}")
                elif bt == "tool_result":
                    content = b.get("content")
                    if isinstance(content, list):
                        content = "\n".join(
                            x.get("text", "") for x in content if isinstance(x, dict))
                    out.append(f"[tool_result] {content}")
            return "\n".join(out) if out else None
        if t == "result":
            usage = ev.get("usage") or {}
            out = [f"[result] usage={jdumps(usage)}"]
            if ev.get("result") is not None:
                out.append(str(ev.get("result")))
            return "\n".join(out)
        return None

    def _release_reminder_process(self, conn, r: _Role, run_id: str | None,
                                  reminder_row) -> None:
        """提醒结束后回收临时进程。

        触发前角色没有进程（was_alive=0）且没有新的当前任务/排队消息时，立即停止
        进程；触发前已在干活、或已有排队任务的角色保持不动，继续原来的工作。
        """
        if not run_id or reminder_row is None:
            return
        conn.execute("DELETE FROM reminder_wakes WHERE run_id=?", (run_id,))
        conn.commit()
        if reminder_row["was_alive"]:
            return
        if (r.proc is None or r.busy or r.switching or r.queue
                or r.current_task_id or r.background_wait.owner(r.proc_generation)):
            return
        self._slot_persist(r, status="idle", conn=conn)
        self._kill_locked(r, graceful=True)

    def _scan_idle_roles(self, now: float | None = None) -> None:
        stamp = time.time() if now is None else now
        for r in list(self._roles.values()):
            # 单个角色的异常不能杀死整个空闲扫描线程；否则后续所有 spawn
            # 都会失去队列兜底。线程自身由 _ensure_idle_thread 负责重建。
            try:
                with r.lock:
                    # 锁内重查：扫描到上锁之间可能已完成一次上下文切换/新唤醒。
                    if r.switching:
                        continue
                    if not r.busy and r.queue:
                        # 兜底：正常情况下 queue 会在 turn 边界或进程退出时刷新；
                        # 若因异常窗口留下“空闲但有队列”，不能在 idle 扫描里忽略。
                        logger.warning(
                            "stale role queue detected role=%s queued=%s; resuming",
                            r.role, len(r.queue),
                        )
                        self._log(
                            r.role,
                            f"[anvil] stale queue detected ({len(r.queue)}); resuming",
                        )
                        conn = open_conn(self.db_path)
                        try:
                            self._flush_next_locked(conn, r)
                        except Exception:  # noqa: BLE001
                            self._log(r.role, "[anvil] stale queue resume failed:\n"
                                              + traceback.format_exc())
                        finally:
                            conn.close()
                        continue
                    if r.proc is None:
                        continue
                    # Refresh observability cache even for busy roles; a single
                    # process table snapshot is shared across all roles.
                    try:
                        self._role_rss_bytes(r, force=True)
                    except Exception:  # noqa: BLE001
                        pass
                    if r.busy:
                        continue
                    idle_minutes = (stamp - (r.last_active or stamp)) / 60.0
                    reason = None
                    if (self.idle_release_minutes >= 0
                            and idle_minutes >= self.idle_release_minutes
                            and not r.background_wait.owner(r.proc_generation)):
                        reason = "idle_timeout"
                    else:
                        reason = self._recycle_reason_for(r, sample_rss=True)
                    if reason:
                        self._recycle_process_locked(r, reason)
            except Exception:  # noqa: BLE001 —— 单角色扫描失败不能杀死扫描线程
                logger.exception("idle scan failed role=%s", r.role)
                try:
                    self._log(r.role, "[anvil] idle scan failed:\n"
                                      + traceback.format_exc())
                except Exception:  # noqa: BLE001
                    pass

    def _idle_loop(self) -> None:
        while not self._stop.wait(30):
            self._scan_idle_roles()

    def _kill_locked(self, r: _Role, graceful: bool = True) -> None:
        proc = r.proc
        if proc is None:
            return
        flight = r.pending_write
        if flight and flight.proc is proc:
            graceful = False
            flight.retire(r)
            r.retiring_write = flight
        instance_id = r.sandbox_instance_id
        # 先与进程失联：旧 reader 仍可能有缓冲事件，必须立即停止回写共享状态，
        # 否则上下文切换后旧 turn 的 result 会修改新任务的 current_run/tokens。
        r.proc = None
        if r.context_overflow_proc is proc:
            r.context_overflow = False
            r.context_overflow_reason = None
            r.context_overflow_proc = None
        r.busy = False
        r.busy_since = None
        try:
            sandbox_service.terminate_process(proc, graceful=graceful)
        except Exception:  # noqa: BLE001 —— 后端异常不能留下不可回收的进程
            try:
                if not graceful:
                    proc.kill()
                elif getattr(proc, "stdin", None):
                    proc.stdin.close()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
        conn = open_conn(self.db_path)
        try:
            self._release_workspace_lease(conn, r)
            self._db_upsert(conn, r, status="dead", pid=None)
            if instance_id:
                try:
                    sandbox_service.finish_instance(
                        conn, instance_id, exit_reason="killed")
                except Exception:  # noqa: BLE001
                    pass
        finally:
            conn.close()
        r.sandbox_instance_id = None
        r.sandbox_backend = None

    @staticmethod
    def _assistant_text(ev: dict) -> str:
        try:
            blocks = (ev.get("message") or {}).get("content") or []
            return "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        except Exception:  # noqa: BLE001
            return ""
