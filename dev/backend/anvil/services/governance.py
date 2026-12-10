"""治理（M2）：租约回收 / 全场冻结 / Token 预算闸门 / 并发闸门 / 审计。

owner 口径：成本统一用 token 量，不计算金额；Token 预算未设阈值 = 不限。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config, run_status
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import ledger

# 四层闸门的默认值（design §5.6）。仅当 settings 中显式写入时覆盖。
DEFAULT_MAX_PARALLEL_SYSTEM = 6
DEFAULT_MAX_PARALLEL_RUNTIME = 4
# 认领工作类别（#306）。默认 execution；closeout/verification 使用保留额度。
WORK_CLASS_EXECUTION = "execution"
WORK_CLASS_CLOSEOUT = "closeout"
WORK_CLASS_VERIFICATION = "verification"
WORK_CLASSES = (
    WORK_CLASS_EXECUTION, WORK_CLASS_CLOSEOUT, WORK_CLASS_VERIFICATION)
# 非 execution 工作可用的保留槽位：execution 保持原有 limit 不变，
# closeout/verification 可在角色/运行时级额外使用 `reserve` 个槽位，避免短收尾
# 被长执行切片饿死。保留数可设为 0（关掉保留）；系统级上限不扩展，对所有
# 工作类别一视同仁。这样 execution 的默认行为完全不变。
DEFAULT_CLOSEOUT_RESERVE_ROLE = 1
DEFAULT_CLOSEOUT_RESERVE_RUNTIME = 1
# 可以占用保留槽位的工作类别。
RESERVED_WORK_CLASSES = frozenset({WORK_CLASS_CLOSEOUT, WORK_CLASS_VERIFICATION})


class ClaimDenied(ConflictError):
    """治理闸门拒绝认领，附带结构化事实（HTTP / 告警共用同一份）。

    ``facts`` 至少包含 ``work_class`` / ``pool`` / ``pool_name`` / ``current`` /
    ``limit`` / ``occupants`` / ``message``。HTTP 适配器直接把它作为 409 的
    detail 返回；饥饿告警直接读取同一份 facts，不解析人类可读文案。
    """

    def __init__(self, message: str, facts: dict):
        super().__init__(message)
        self.facts = dict(facts or {})
        self.facts.setdefault("message", message)


def get_setting(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    return row["value"]


def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str(value), now_iso()),
    )
    conn.commit()


def get_limits(conn: sqlite3.Connection) -> dict:
    """系统级 / 运行时级并发上限 + 每日 Token 预算（None = 不限）。"""
    def as_int(key: str, default: int) -> int:
        raw = get_setting(conn, key)
        try:
            return int(raw) if raw is not None and raw != "" else default
        except (TypeError, ValueError):
            return default

    raw_budget = get_setting(conn, "daily_token_budget")
    try:
        daily_budget = int(raw_budget) if raw_budget not in (None, "") else None
    except (TypeError, ValueError):
        daily_budget = None
    return {
        "max_parallel_system": as_int("max_parallel_system", DEFAULT_MAX_PARALLEL_SYSTEM),
        "max_parallel_runtime": as_int("max_parallel_runtime", DEFAULT_MAX_PARALLEL_RUNTIME),
        "closeout_reserve_role": as_int(
            "closeout_reserve_role", DEFAULT_CLOSEOUT_RESERVE_ROLE),
        "closeout_reserve_runtime": as_int(
            "closeout_reserve_runtime", DEFAULT_CLOSEOUT_RESERVE_RUNTIME),
        "daily_token_budget": daily_budget,
    }


def update_limits(conn: sqlite3.Connection, *, max_parallel_system=None,
                  max_parallel_runtime=None, daily_token_budget=None) -> dict:
    if max_parallel_system is not None:
        set_setting(conn, "max_parallel_system", int(max_parallel_system))
    if max_parallel_runtime is not None:
        set_setting(conn, "max_parallel_runtime", int(max_parallel_runtime))
    if daily_token_budget is not None:
        set_setting(conn, "daily_token_budget",
                    "" if daily_token_budget == "" else int(daily_token_budget))
    return get_limits(conn)


def _load_role_definitions(conn: sqlite3.Connection) -> dict[str, dict]:
    """一次读取全部角色定义；调度 tick 内复用，避免逐候选查 roles（N+1）。"""
    return {
        str(row["slug"]): jloads(row["definition_json"], {})
        for row in conn.execute("SELECT slug, definition_json FROM roles")
    }


def _runtime_from_definition(definition: dict | None) -> str | None:
    if not definition:
        return None
    rt = definition.get("runtime")
    if isinstance(rt, dict):
        return rt.get("id")
    return rt or None


def runtime_of_role(conn: sqlite3.Connection, role: str,
                    *, role_definitions: dict[str, dict] | None = None) -> str | None:
    if role_definitions is not None:
        return _runtime_from_definition(role_definitions.get(role))
    row = conn.execute("SELECT definition_json FROM roles WHERE slug=?", (role,)).fetchone()
    if not row:
        return None
    return _runtime_from_definition(jloads(row["definition_json"], {}))


# 并发额度只统计真正占用进程的阶段；suspended/submitted/reviewing 都是空闲等待，
# 不应把角色/系统额度占满（design §5.6 “同时最多几个运行”）。
# 集合来自 `anvil.run_status.EXECUTING_RUN_STATUSES`（单一来源，T36）。


def _active_run_rows(conn: sqlite3.Connection):
    """当前活跃 run（正在创建/投影/运行）；空闲 claim 与挂起会话不占并发额度。"""
    return conn.execute(
        "SELECT role_slug, task_id FROM runs WHERE status IN "
        f"({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)})",
        run_status.EXECUTING_RUN_STATUSES,
    ).fetchall()


def _active_count(conn: sqlite3.Connection, runtime_id: str | None = None,
                  *, role_definitions: dict[str, dict] | None = None) -> int:
    rows = _active_run_rows(conn)
    if runtime_id is None:
        return len(rows)
    # 一次取角色定义后按 runtime 归属计数；不再为每个角色单独查 roles。
    definitions = (role_definitions if role_definitions is not None
                   else _load_role_definitions(conn))
    return sum(
        1 for r in rows
        if r["role_slug"]
        and _runtime_from_definition(definitions.get(r["role_slug"])) == runtime_id
    )


def _role_active_count(conn: sqlite3.Connection, role: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE role_slug=? AND status IN "
        f"({run_status.sql_placeholders(run_status.CONCURRENCY_RUN_STATUSES)})",
        (role, *run_status.CONCURRENCY_RUN_STATUSES),
    ).fetchone()
    return int(row["n"])


def _active_role_rows(conn: sqlite3.Connection):
    """角色额度统计口径（projecting/running）；created 只是排队项。"""
    return conn.execute(
        "SELECT role_slug FROM runs WHERE status IN "
        f"({run_status.sql_placeholders(run_status.CONCURRENCY_RUN_STATUSES)})",
        run_status.CONCURRENCY_RUN_STATUSES,
    ).fetchall()


def _pool_occupants(conn: sqlite3.Connection, pool: str, *,
                    role: str | None = None, runtime_id: str | None = None,
                    role_definitions: dict[str, dict] | None = None) -> dict:
    """当前占用该额度池的角色/运行时（供结构化拒绝事实展示）。

    口径与计数保持一致：角色池只看 projecting/running（created 不占角色额度），
    运行时/系统池看 EXECUTING（含 created）。
    """
    if pool == "role":
        rows = _active_role_rows(conn)
    else:
        rows = _active_run_rows(conn)
    definitions = (role_definitions if role_definitions is not None
                   else _load_role_definitions(conn))
    roles: set[str] = set()
    runtimes: set[str] = set()
    for r in rows:
        rrole = r["role_slug"]
        rrt = _runtime_from_definition(definitions.get(rrole)) if rrole else None
        if pool == "role" and rrole != role:
            continue
        if pool == "runtime" and rrt != runtime_id:
            continue
        if rrole:
            roles.add(str(rrole))
        if rrt:
            runtimes.add(str(rrt))
    return {"roles": sorted(roles), "runtimes": sorted(runtimes)}


def _delegation_closeout_signal(conn: sqlite3.Connection, task: dict) -> bool:
    """委派子任务是否已失去仍在等待它的父执行（可安全推断为 closeout）。

    只在有明确信号时返回 True：父 workflow 已结束，父步骤已 approved/skipped，
    或父任务已 done/closed。普通执行中的委派（父 step 仍 running）保持
    execution，绝不靠猜测把工作归到非 execution 类别。
    """
    if str(task.get("type") or "").strip().lower() != "delegation":
        return False
    try:
        wf_id = task.get("parent_workflow_id")
        if wf_id:
            row = conn.execute(
                "SELECT status FROM workflows WHERE id=?", (wf_id,)).fetchone()
            if row is not None and str(row["status"] or "") != "running":
                return True
            step_id = task.get("parent_step_id")
            if step_id:
                row = conn.execute(
                    "SELECT status FROM workflow_steps WHERE workflow_id=? "
                    "AND step_id=?", (wf_id, step_id)).fetchone()
                if row is not None and str(row["status"] or "") in (
                        "approved", "skipped"):
                    return True
        parent_id = task.get("parent_id")
        if parent_id:
            row = conn.execute(
                "SELECT status FROM tasks WHERE id=?", (parent_id,)).fetchone()
            if row is not None and str(row["status"] or "") in ("done", "closed"):
                return True
    except sqlite3.OperationalError:
        return False
    return False


def resolve_work_class(conn: sqlite3.Connection, task: dict,
                       work_class: str | None = None) -> str:
    """解析认领工作类别：显式值优先，否则安全推断，最终默认 execution。"""
    if work_class is not None:
        value = str(work_class).strip().lower()
        if value not in WORK_CLASSES:
            raise ClaimDenied(
                f"unknown work class {work_class!r}; expected one of "
                f"{', '.join(WORK_CLASSES)}",
                {"work_class": value, "pool": "invalid", "pool_name": "invalid",
                 "current": None, "limit": None,
                 "occupants": {"roles": [], "runtimes": []},
                 "message": f"unknown work class {work_class!r}"})
        return value
    if _delegation_closeout_signal(conn, task):
        return WORK_CLASS_CLOSEOUT
    return WORK_CLASS_EXECUTION


def _reserved_cap(limit: int | None, reserve: int | None, *,
                  work_class: str) -> int | None:
    """角色/运行时额度：execution 用 limit，非 execution 额外加 reserved slots。

    execution 的判定与 #306 之前逐字一致；closeout/verification 在 role/runtime
    级各多出 ``reserve`` 个槽位（limit<=0 时不扩展，避免“停用”角色被绕过）。
    系统级不调用本函数，因此保留槽位不豁免系统上限。
    """
    if limit is None:
        return None
    base = int(limit)
    if work_class in RESERVED_WORK_CLASSES and base > 0:
        return base + max(0, int(reserve or 0))
    return base


def _denial_facts(*, work_class: str, pool: str, pool_name: str,
                  current: int | None, limit: int | None,
                  occupants: dict | None = None,
                  detail: str | None = None) -> dict:
    message = detail or (
        f"{pool_name} concurrency limit {limit} reached "
        f"(work class {work_class}, current {current}, "
        f"occupants roles={','.join((occupants or {}).get('roles') or []) or '-'} "
        f"runtimes={','.join((occupants or {}).get('runtimes') or []) or '-'})")
    return {
        "work_class": work_class,
        "pool": pool,
        "pool_name": pool_name,
        "current": current,
        "limit": limit,
        "occupants": occupants or {"roles": [], "runtimes": []},
        "message": message,
    }


def daily_tokens_used(conn: sqlite3.Connection) -> int:
    """今日已消耗 token（来自 CLI result.usage 的记录）。"""
    from . import tokens as tokens_service
    return int(tokens_service.summary(conn)["today_total_tokens"])


def tick(conn: sqlite3.Connection, force: bool = False, dispatch: bool = True,
         plans_only: bool = False) -> dict:
    """完整调度循环（§6.1）：回收租约 → 扫 todo → 匹配 eligible agent → wake → 饥饿升级。

    force 用于测试后门（fake clock）：跳过 lease 到期判断，直接回收全部 in_progress。
    dispatch=False 时只回收租约、不自动 wake todo（派发完全由「指派并执行」手动决定）。
    """
    now = now_iso()
    if force:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE status='in_progress' AND archived_at IS NULL"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE status='in_progress' AND archived_at IS NULL "
            "AND lease_expires_at IS NOT NULL "
            "AND lease_expires_at < ? AND NOT EXISTS ("
            "  SELECT 1 FROM workflows w WHERE w.task_id=tasks.id AND w.status='running')",
            (now,),
        ).fetchall()
    for r in rows:
        tid = r["id"]
        # 等待模型响应/等待其它角色/HITL 等待都是“活着”，续租而不是回收。
        if _run_liveness(conn, tid):
            _renew_lease(conn, now, tid)
            continue
        from . import tasks as tasks_service
        tasks_service.transition_task(
            conn, tid, "todo",
            fields={"assignee": None, "claimed_at": None, "lease_expires_at": None},
            now=now)
        _terminate_runs(conn, tid)  # 回收前终止仍存活的子进程（防孤儿烧钱）
        from . import runs as runs_service
        for run in conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND status NOT IN "
            f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (tid,)).fetchall():
            runs_service.set_status(
                conn, run["id"], "abandoned", ended_at=now,
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
        conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, updated_at=? "
            "WHERE task_id=? AND status='working'", (now, tid)
        )

    # 团队任务的角色级租约：某个角色失联不应拖住其他正在工作的角色。
    expired_claims = conn.execute(
        "SELECT task_id, role_slug FROM task_role_claims "
        "WHERE status='working' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
        (now,),
    ).fetchall()
    for c in expired_claims:
        # 角色仍在跑（或处于挂起等待）→ 续租，不能把活跃会话判成失联。
        if _run_liveness(conn, c["task_id"], c["role_slug"]):
            _renew_lease(conn, now, c["task_id"], c["role_slug"])
            continue
        conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, updated_at=? "
            "WHERE task_id=? AND role_slug=?", (now, c["task_id"], c["role_slug"])
        )
        _terminate_runs(conn, c["task_id"], c["role_slug"])  # 角色级回收同样终止子进程
        from . import runs as runs_service
        for run in conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND role_slug=? AND status NOT IN "
            f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (c["task_id"], c["role_slug"])).fetchall():
            runs_service.set_status(
                conn, run["id"], "abandoned", ended_at=now,
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
        other = conn.execute(
            "SELECT role_slug FROM task_role_claims WHERE task_id=? AND status='working' "
            "ORDER BY claimed_at LIMIT 1", (c["task_id"],)
        ).fetchone()
        task_row = conn.execute("SELECT assignee FROM tasks WHERE id=?", (c["task_id"],)).fetchone()
        if task_row and task_row["assignee"] == c["role_slug"]:
            from .tasks.transition import update_task_fields
            update_task_fields(
                conn, c["task_id"],
                fields={"assignee": other["role_slug"] if other else None},
                now=now,
            )
        ledger.emit_audit(
            conn, role_slug=c["role_slug"],
            task_id=c["task_id"],
            action="lease_expired",
            payload=jdumps({}),
            now=now)

    _cleaner_check(conn)

    # 到期的 reminder（design §6.4）：cron / at / when 三种形态，触发时创建无任务 run。
    from . import reminders as reminders_service  # 惰性导入避免循环
    fired = reminders_service.fire_due_reminders(conn)

    # 父 workflow 已收口 / 任务已终态的 pending 委派请求无法再消费，统一取消。
    from . import delegation_requests as delegation_requests_service
    delegation_requests_service.cancel_stale(conn, now=now)

    # 扫 todo → wake eligible agent。依赖感知：只派发「所有 depends_on 均已 done/closed」的任务
    # （下游等上游完成才开工）。有显式绑定角色的按角色派发；无角色的自动挑 eligible agent。
    woken = 0
    starved = 0
    if dispatch:
        from . import dispatch_policy
        from . import starvation as starvation_service
        # 预加载一次角色定义：逐个候选反复查 roles 是 tick 内的 N+1。
        role_definitions = _load_role_definitions(conn)
        # #303: runtime history is shared by every candidate on the same
        # runtime; load it at most once per runtime per tick.
        runtime_history_cache: dict[str, list] = {}
        # #305: manual-clear markers are also shared across candidates.
        circuit_resets = dispatch_policy.load_circuit_resets(conn)
        # #308: runtime quota incidents are shared by every candidate on the
        # same runtime (observability only; never decides enforcement).
        runtime_incidents = dispatch_policy.load_runtime_incidents(conn)

        def _enforced_skip_audit(task_id: str, role: str | None,
                                 decision, surface: str) -> None:
            """Record why enforcement skipped a wake (not only claim denials)."""
            ledger.emit_audit(
                conn, role_slug=role, task_id=task_id,
                action="dispatch.enforced",
                payload=jdumps({"surface": surface, **decision.as_dict()}),
                now=now)

        def _dispatch_decision(task_row: dict, role: str):
            runtime_id = runtime_of_role(
                conn, role, role_definitions=role_definitions)
            runtime_history = None
            if runtime_id:
                if runtime_id not in runtime_history_cache:
                    runtime_history_cache[runtime_id] = (
                        dispatch_policy.load_runtime_history(
                            conn, runtime_id, now=now))
                runtime_history = runtime_history_cache[runtime_id]
            return dispatch_policy.evaluate(
                conn, task_row, role, now=now, runtime_id=runtime_id,
                runtime_history=runtime_history,
                # An absent incident is passed as ``{}`` (known-empty) so the
                # evaluator does not fall back to a per-candidate DB query.
                runtime_incident=(runtime_incidents.get(runtime_id, {})
                                  if runtime_id else {}),
                circuit_resets=circuit_resets, audit_allow=False)
        for t in conn.execute(
            "SELECT * FROM tasks WHERE status='todo' AND archived_at IS NULL "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM task_deps d JOIN tasks dt ON dt.id = d.depends_on "
            "  WHERE d.task_id = tasks.id AND dt.status NOT IN ('done','closed')"
            ")"
        ).fetchall():
            task_dict = dict(t)
            # #306: the scheduler and the manual claim share the same claim
            # decision, including the work class. Delegation closeout work is
            # inferred from an explicit signal (parent execution already gone).
            work_class = resolve_work_class(conn, task_dict)
            roles = _assigned_roles(conn, t["id"])
            # 计划先行落板的子任务（有 parent_id）自动按依赖执行；顶层任务仍由人工「派发」触发，
            # 否则新建任务会绕过 Cindy 规划直接开跑。
            # plans_only=True（后台调度器）：只自动跑计划子任务；手动 /control/tick 保持原语义。
            auto_ok = (not plans_only) or config.AUTO_DISPATCH or bool(t["parent_id"])
            if roles:
                if not auto_ok:
                    continue
                woke = False
                blocked: list[str] = []
                blocked_facts: list[dict] = []
                for role in roles:
                    denial = _claim_denial(
                        conn, task_dict, role, work_class=work_class,
                        role_definitions=role_definitions)
                    if denial is not None:
                        blocked.append(f"{role}: {denial}")
                        blocked_facts.append({"role": role, **denial.facts})
                        continue
                    # #303: the scheduler and the manual claim share this one
                    # decision surface. While the flag is off the decision is
                    # audited only; dispatch ordering is unchanged.
                    decision = _dispatch_decision(task_dict, role)
                    if not decision.allows_dispatch() and config.DISPATCH_CIRCUIT_BREAKER:
                        blocked.append(
                            f"{role}: {decision.outcome}: {decision.reason}")
                        _enforced_skip_audit(t["id"], role, decision, "scheduler")
                        continue
                    if _wake(conn, role, t["id"]):
                        woken += 1
                        woke = True
                if not woke:
                    reason = ("; ".join(blocked)
                              or "assigned roles blocked by governance gates")
                    payload: dict = {"reason": reason, "work_class": work_class}
                    if blocked_facts:
                        # Structured claim-denial facts: the alert and the HTTP
                        # error render this same object, never parse the prose.
                        payload["claim_denials"] = blocked_facts
                    ledger.emit_audit(
                        conn, role_slug=None,
                        task_id=t["id"],
                        action="starvation",
                        payload=jdumps(payload),
                        now=now)
                    # 被治理闸门卡住：blockage 模块记录首次阻塞/原因历史（#304）。
                    # 可见告警仍沿用旧口径：只有委派子任务会 @ PM/父步骤角色。
                    starvation_service.observe_gate(
                        conn, t["id"], reason, now,
                        facts=(blocked_facts[0] if blocked_facts else None))
                    if str(t["type"] or "") == "delegation":
                        starvation_service.alert(conn, t["id"], now)
                    starved += 1
                else:
                    starvation_service.clear(conn, t["id"])
                continue
            if plans_only and not config.AUTO_DISPATCH:
                continue  # 后台调度器不自动认领无主任务（避免绕过人工派发）
            role = _pick_eligible_agent(
                conn, task_dict, work_class=work_class,
                role_definitions=role_definitions)
            if role:
                decision = _dispatch_decision(task_dict, role)
                if not decision.allows_dispatch() and config.DISPATCH_CIRCUIT_BREAKER:
                    _enforced_skip_audit(t["id"], role, decision, "scheduler")
                    ledger.emit_audit(
                        conn, role_slug=None,
                        task_id=t["id"],
                        action="starvation",
                        payload=jdumps({
                            "reason": f"{decision.outcome}: {decision.reason}",
                            "dispatch_policy": decision.as_dict(),
                        }),
                        now=now)
                    starved += 1
                elif _wake(conn, role, t["id"]):
                    woken += 1
            else:
                # 饥饿升级：无 eligible agent → 审计告警
                ledger.emit_audit(
                    conn, role_slug=None,
                    task_id=t["id"],
                    action="starvation",
                    payload=jdumps({"reason": "no eligible agent"}),
                    now=now)
                starved += 1
        starvation_service.prune(conn)
    conn.commit()
    return {"reclaimed": len(rows), "woken": woken, "starved": starved, "reminders_fired": fired}


# 与 tasks.LEASE_SECONDS 保持一致；只用于续租，避免跨模块循环导入。
LEASE_RENEW_SECONDS = 1800


def _run_liveness(conn: sqlite3.Connection, task_id: str,
                  role_slug: str | None = None) -> bool:
    """该任务/角色是否仍有“活着”的非终态 run，租约到期时据此续租而不是回收。

    - created/projecting/submitted/reviewing/suspended：控制面或 HITL 等待，续租；
    - running：只有会话进程仍存活才续租（死进程交给 monitor/reaper）；
    - 没有非终态 run：不续租，按原逻辑回收。
    """
    q = ("SELECT id, status, native_session_id FROM runs WHERE task_id=? "
         "AND status NOT IN "
         f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})")
    params: list = [task_id]
    if role_slug:
        q += " AND role_slug=?"
        params.append(role_slug)
    from ..platform import factory  # 惰性导入避免循环

    try:
        pm = factory.get_platform()[0]
    except Exception:  # noqa: BLE001
        pm = None
    for r in conn.execute(q, params).fetchall():
        status = r["status"]
        if status in ("created", "projecting", "suspended", "submitted", "reviewing"):
            return True
        if status != "running":
            continue
        sid = (r["native_session_id"] or "")
        if sid.startswith("rs:"):
            try:
                from . import daemon as daemon_service
                mgr = daemon_service.get_manager()
                if mgr is not None and getattr(mgr, "enabled", False):
                    st = mgr.status(sid[3:])
                    if st.get("alive"):
                        return True
            except Exception:  # noqa: BLE001
                pass
        elif sid and pm is not None:
            try:
                if pm.probe(sid).alive:
                    return True
            except Exception:  # noqa: BLE001
                pass
    return False


def _renew_lease(conn: sqlite3.Connection, now: str, task_id: str,
                 role_slug: str | None = None) -> None:
    lease = (datetime.now(timezone.utc)
             + timedelta(seconds=LEASE_RENEW_SECONDS)).isoformat()
    if role_slug:
        conn.execute(
            "UPDATE task_role_claims SET lease_expires_at=?, updated_at=? "
            "WHERE task_id=? AND role_slug=?", (lease, now, task_id, role_slug))
        return
    from .tasks.transition import update_task_fields
    update_task_fields(conn, task_id, fields={"lease_expires_at": lease}, now=now)
    conn.execute(
        "UPDATE task_role_claims SET lease_expires_at=?, updated_at=? "
        "WHERE task_id=? AND status='working'", (lease, now, task_id))


def _terminate_runs(conn: sqlite3.Connection, task_id: str, role_slug: str | None = None) -> None:
    """回收/废弃前终止仍存活的子进程（防孤儿进程继续烧 token）。"""
    from ..platform import factory  # 惰性导入避免循环

    q = ("SELECT native_session_id FROM runs WHERE task_id=? "
         "AND status NOT IN "
         f"({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})")
    params: list = [task_id]
    if role_slug:
        q += " AND role_slug=?"
        params.append(role_slug)
    try:
        pm = factory.get_platform()[0]
    except Exception:  # noqa: BLE001
        return
    for r in conn.execute(q, params).fetchall():
        if r["native_session_id"]:
            try:
                pm.terminate(r["native_session_id"])
            except Exception:  # noqa: BLE001
                pass


def _cleaner_check(conn: sqlite3.Connection) -> int:
    """MEMORY.md 体积监控（零 token）：超限时给角色排一条自修剪提醒，每天至多一次。"""
    if not config.CLEANER_ENABLED:
        return 0
    today = datetime.now(timezone.utc).date().isoformat()
    now = now_iso()
    n = 0
    for role in conn.execute("SELECT slug FROM roles WHERE enabled=1").fetchall():
        slug = role["slug"]
        key = f"cleaner:{slug}"
        if get_setting(conn, key) == today:
            continue
        path = Path(config.AGENTS_DIR) / slug / "MEMORY.md"
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= config.CLEANER_MAX_BYTES:
            continue
        prompt = (
            f"你的 MEMORY.md 已有 {size} 字节，超过建议大小（{config.CLEANER_MAX_BYTES} 字节）。"
            "请回顾近期任务与 notes：合并重复要点、删除过时内容、保留仍然准确的事实，"
            "把值得共享的经验用 `anvil lesson propose` 提出，保持记忆精简（建议 ≤300 行）。"
        )
        conn.execute(
            "INSERT INTO reminders (id, role_slug, kind, fire_at, prompt, status, next_fire_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (new_id(), slug, "at", now, prompt, "pending", now, now),
        )
        set_setting(conn, key, today)
        n += 1
    return n


def _claim_allowed(conn: sqlite3.Connection, task: dict, role: str,
                   *, work_class: str | None = None,
                   role_definitions: dict[str, dict] | None = None) -> bool:
    return _claim_denial(
        conn, task, role, work_class=work_class,
        role_definitions=role_definitions) is None


def _claim_denial(conn: sqlite3.Connection, task: dict, role: str,
                  *, work_class: str | None = None,
                  role_definitions: dict[str, dict] | None = None
                  ) -> ClaimDenied | None:
    """返回治理闸门的结构化拒绝（None = 允许），供饥饿告警展示同一份事实。"""
    try:
        check_claim_allowed(
            conn, task, role, work_class=work_class,
            role_definitions=role_definitions)
        return None
    except ClaimDenied as exc:
        return exc
    except ConflictError as exc:
        return ClaimDenied(str(exc), {
            "work_class": work_class or WORK_CLASS_EXECUTION,
            "pool": "governance", "pool_name": "governance",
            "current": None, "limit": None,
            "occupants": {"roles": [], "runtimes": []},
            "message": str(exc),
        })


def _pick_eligible_agent(conn: sqlite3.Connection, task: dict,
                         *, work_class: str | None = None,
                         role_definitions: dict[str, dict] | None = None) -> str | None:
    """匹配 eligible agent：频道成员（write/admin）∩ 四层闸门；不满足就换下一个。"""
    if task.get("archived_at"):
        return None
    wid = task.get("workspace_id")
    rows = []
    if wid:
        rows = conn.execute(
            "SELECT role_slug AS slug FROM workspace_participants "
            "WHERE workspace_id=? ORDER BY role_slug", (wid,)
        ).fetchall()
    if not rows:
        rows = conn.execute("SELECT slug FROM roles WHERE enabled=1 ORDER BY slug").fetchall()
    for r in rows:
        if _claim_allowed(
                conn, task, r["slug"], work_class=work_class,
                role_definitions=role_definitions):
            return r["slug"]
    return None


def _assigned_roles(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """任务 Roster：task_assignees，或历史单负责人 assignee。"""
    from .tasks import roster_roles
    return roster_roles(conn, task_id)


def _wake(conn: sqlite3.Connection, role: str, task_id: str) -> bool:
    """唤醒：为该任务创建 run（created，快照+worktree）并记审计；已有活跃 run 则跳过。"""
    from . import runs as runs_service  # 惰性导入避免 tasks↔governance↔runs 循环

    existing = conn.execute(
        "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
        "AND status IN ('created','projecting','running','submitted','reviewing')",
        (task_id, role),
    ).fetchone()
    if existing:
        return False
    runs_service.create_run(conn, role, task_id)
    ledger.emit_audit(
        conn, role_slug=role,
        task_id=task_id,
        action="wake",
        payload=jdumps({"hint": task_id}),
        now=now_iso())
    return True


def is_frozen(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM settings WHERE key='freeze'").fetchone()
    return bool(row and row["value"] == "1")


def set_freeze(conn: sqlite3.Connection, frozen: bool) -> dict:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('freeze', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        ("1" if frozen else "0", now_iso()),
    )
    conn.commit()
    return {"frozen": frozen}


def check_claim_allowed(conn: sqlite3.Connection, task: dict, role: str,
                        *, work_class: str | None = None,
                        role_definitions: dict[str, dict] | None = None) -> None:
    """认领前的治理闸门：全场冻结 / 每日 Token 预算达限 / 并发达限 → ClaimDenied(409)。

    ``work_class`` 缺省按 execution；closeout/verification 可使用保留槽位，
    但系统级上限对所有工作类别一视同仁。
    """
    resolved = resolve_work_class(conn, task, work_class)
    if is_frozen(conn):
        raise ClaimDenied("global freeze active", _denial_facts(
            work_class=resolved, pool="freeze", pool_name="freeze",
            current=None, limit=None, detail="global freeze active"))

    limits = get_limits(conn)
    if role_definitions is None:
        role_definitions = _load_role_definitions(conn)

    # 每日 Token 闸门（软闸门：未设阈值 = 不限）
    budget = limits["daily_token_budget"]
    if budget is not None and daily_tokens_used(conn) >= budget:
        message = f"daily token budget {budget} exhausted"
        raise ClaimDenied(message, _denial_facts(
            work_class=resolved, pool="budget", pool_name="daily_token_budget",
            current=daily_tokens_used(conn), limit=budget, detail=message))

    # 并发闸门：角色级 max_parallel（按活跃 run 计数；空闲 claim 不占额度）。
    # execution 让出保留槽位；closeout/verification 可用完整上限。
    max_parallel = _role_max_parallel(
        conn, role, role_definitions=role_definitions)
    if max_parallel is not None:
        cap = _reserved_cap(
            max_parallel, limits["closeout_reserve_role"],
            work_class=resolved)
        active = _role_active_count(conn, role)
        if active >= cap:
            occupants = _pool_occupants(
                conn, "role", role=role, role_definitions=role_definitions)
            reserved_note = (
                f", reserved for {', '.join(sorted(RESERVED_WORK_CLASSES))}"
                if resolved == WORK_CLASS_EXECUTION else "")
            message = (
                f"role {role} concurrency limit {cap} reached "
                f"(work class {resolved}, current {active}{reserved_note})")
            raise ClaimDenied(message, _denial_facts(
                work_class=resolved, pool="role", pool_name=f"role:{role}",
                current=active, limit=cap, occupants=occupants,
                detail=message))

    # 并发闸门：运行时级（避免同一订阅被打爆）
    runtime_id = runtime_of_role(
        conn, role, role_definitions=role_definitions)
    runtime_cap = _reserved_cap(
        limits["max_parallel_runtime"], limits["closeout_reserve_runtime"],
        work_class=resolved)
    if runtime_id is not None:
        active = _active_count(
            conn, runtime_id, role_definitions=role_definitions)
        if active >= runtime_cap:
            occupants = _pool_occupants(
                conn, "runtime", runtime_id=runtime_id,
                role_definitions=role_definitions)
            message = (
                f"runtime {runtime_id} concurrency limit {runtime_cap} reached "
                f"(work class {resolved}, current {active})")
            raise ClaimDenied(message, _denial_facts(
                work_class=resolved, pool="runtime",
                pool_name=f"runtime:{runtime_id}", current=active,
                limit=runtime_cap, occupants=occupants, detail=message))

    # 并发闸门：系统级（对所有工作类别一致，保留槽位不豁免系统上限）
    system_cap = limits["max_parallel_system"]
    system_active = _active_count(conn)
    if system_active >= system_cap:
        occupants = _pool_occupants(
            conn, "system", role_definitions=role_definitions)
        message = (
            f"system concurrency limit {system_cap} reached "
            f"(work class {resolved}, current {system_active})")
        raise ClaimDenied(message, _denial_facts(
            work_class=resolved, pool="system", pool_name="system",
            current=system_active, limit=system_cap, occupants=occupants,
            detail=message))


def budget_status(conn: sqlite3.Connection, role: str | None = None) -> dict:
    """Token 使用量 + 并发/Token 预算。金额不再计算，也不对外暴露。"""
    from . import tokens as tokens_service
    summary = tokens_service.summary(conn, scope=role)
    return {
        "role": role,
        "input_tokens": summary["input_tokens"],
        "output_tokens": summary["output_tokens"],
        "total_tokens": summary["total_tokens"],
        "today_total_tokens": summary["today_total_tokens"],
        **get_limits(conn),
    }


def list_audit(conn: sqlite3.Connection, task_id: str | None = None, limit: int = 100,
               role: str | None = None, action: str | None = None,
               date_from: str | None = None, date_to: str | None = None) -> list[dict]:
    clauses, params = [], []
    if task_id:
        clauses.append("task_id=?"); params.append(task_id)
    if role:
        clauses.append("role_slug=?"); params.append(role)
    if action:
        clauses.append("action=?"); params.append(action)
    if date_from:
        clauses.append("created_at >= ?"); params.append(date_from)
    if date_to:
        clauses.append("created_at <= ?"); params.append(date_to)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?", (*params, limit)
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = jloads(d.pop("payload_json"), {})
        out.append(d)
    return out


def role_can_write(conn: sqlite3.Connection, role: str | None, repo: str | None) -> bool:
    """角色对 repo 的写权限（三交集之一）。无 role/repo → 不限；repos 清单非空则为白名单。"""
    if not role or not repo:
        return True
    row = conn.execute("SELECT definition_json FROM roles WHERE slug=?", (role,)).fetchone()
    if not row:
        return True
    definition = jloads(row["definition_json"], {})
    repos = (definition.get("workspace") or {}).get("repos") or []
    if not repos:
        return True
    for r in repos:
        if isinstance(r, dict):
            name = r.get("name") or r.get("repo") or r.get("slug")
            access = r.get("access")
        else:
            name, access = str(r), None
        if name == repo:
            return access != "read"
    return False


def _role_max_parallel(conn: sqlite3.Connection, role: str,
                       *, role_definitions: dict[str, dict] | None = None) -> int | None:
    if role_definitions is not None:
        definition = role_definitions.get(role)
        if definition is None:
            return None
    else:
        row = conn.execute(
            "SELECT definition_json FROM roles WHERE slug=?", (role,)).fetchone()
        if not row:
            return None
        definition = jloads(row["definition_json"], {})
    concurrency = definition.get("concurrency") or {}
    # design §5.6：角色级默认 2
    return concurrency.get("max_parallel", 2)
