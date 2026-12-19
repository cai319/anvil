"""服务端角色状态推导：单一事实来源，前端只做标签/颜色映射。

当前只覆盖“任务内角色状态”（taskRoleState 的服务端等价物）；全局角色状态后续接入。
"""
from __future__ import annotations

from typing import Any

from .. import run_status


def evolving(conn, role: str) -> dict[str, Any]:
    """RSI 反思 run 派生状态：只用于 UI 徽标，不改变任务状态。"""
    from .. import config
    if not bool(getattr(config, "ROLE_RSI_ENABLED", False)):
        return {"evolving": False, "run_id": None}
    row = conn.execute(
        "SELECT id FROM runs WHERE role_slug=? AND origin='rsi_reflect' "
        "AND status IN ("
        + run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES) + ") "
        "ORDER BY started_at DESC LIMIT 1",
        (role, *run_status.ACTIVE_RUN_STATUSES)).fetchone()
    if row is None:
        return {"evolving": False, "run_id": None}
    return {"evolving": True, "run_id": str(row["id"])}


def _role_steps(steps: list[dict], role: str, slice_key: str | None,
                slice_id: str | None = None) -> list[dict]:
    """Select the role's steps for the active address.

    ``slice_id`` is the physical Slice identity (``workflow_steps.step_id``).
    An exact Slice match wins; legacy per-Cycle contexts (where the slot's
    ``slice_id`` column was backfilled from the Cycle key) fall back to the
    Cycle filter instead of silently matching nothing.
    """
    role_steps = [s for s in steps if s.get("role_slug") == role]
    if slice_id is not None:
        exact = [s for s in role_steps
                 if str(s.get("step_id")) == str(slice_id)]
        if exact:
            return exact
    if slice_key is not None:
        return [s for s in role_steps
                if (s.get("cycle_key") or None) == slice_key]
    if slice_id is not None:
        return []
    return role_steps


def _workflow_signal(steps: list[dict], role: str, slice_key: str | None,
                     slice_id: str | None = None) -> dict[str, bool]:
    selected = _role_steps(steps, role, slice_key, slice_id)
    return {
        "has_steps": bool(selected),
        "failed": any(s.get("status") == "failed" for s in selected),
        "rejected": any(s.get("status") == "rejected" for s in selected),
        "retry_wait": any(
            s.get("status") == "pending"
            and (int(s.get("recovery_count") or 0) > 0 or bool(s.get("next_retry_at")))
            for s in selected
        ),
        "running": any(s.get("status") == "running" for s in selected),
        "submitted": any(s.get("status") == "submitted" for s in selected),
        "pending": any(s.get("status") == "pending" for s in selected),
        # 决策步骤重做耗尽后，步骤是 failed，但真正需要的是 human 决定
        # “继续返工 / 调整 / 终止”；角色状态不应显示成 agent 执行失败。
        "needs_human": any(
            s.get("status") == "failed"
            and s.get("failure_reason") in (
                "rework_exhausted", "rework_escalated")
            for s in selected),
        "all_done": bool(selected) and all(
            s.get("status") in ("approved", "skipped") for s in selected),
    }


def _runtime_address(runtime: dict[str, Any], steps: list[dict]) -> dict[str, Any]:
    """Resolve where the runtime is currently executing (cycle/slice/step)."""
    step_id = runtime.get("current_step_id")
    slice_id = runtime.get("current_slice_id") or runtime.get("context_slice_id")
    cycle = runtime.get("current_cycle_key") or runtime.get("current_slice_key")
    ctx_cycle = runtime.get("context_cycle_key") or runtime.get("context_slice_key")
    step = None
    if step_id:
        step = next(
            (s for s in steps if str(s.get("step_id")) == str(step_id)), None)
    step_cycle = step.get("cycle_key") if step else None
    if not cycle:
        cycle = step_cycle or ctx_cycle
    if slice_id is None and step_id is not None:
        slice_id = step_id
    return {
        "cycle": cycle or None,
        "slice_id": slice_id,
        "step_id": step_id,
    }


def _focus_matches(
    *,
    focus_cycle_key: str | None,
    focus_slice_id: str | None,
    address: dict[str, Any],
) -> bool:
    if focus_slice_id is not None:
        if address["slice_id"] is not None or address["step_id"] is not None:
            wanted = str(focus_slice_id)
            return wanted in {
                str(address["slice_id"]), str(address["step_id"])}
        if focus_cycle_key is None:
            return False
    if focus_cycle_key is not None:
        return address["cycle"] == focus_cycle_key
    return False


def derive_task_role_state(
    *,
    task_status: str,
    claim_status: str | None,
    workflow_status: str | None,
    steps: list[dict],
    role: str,
    slice_key: str | None,
    run_status: str | None,
    return_pending: bool,
    runtime: dict[str, Any],
    related_task_ids: set[str] | list[str],
    has_context: bool,
    pending_decision: bool = False,
    slice_id: str | None = None,
    focus_cycle_key: str | None = None,
    focus_slice_id: str | None = None,
) -> dict[str, Any]:
    """返回 {state, queued, working_here, busy_elsewhere, ...}。状态优先级与前端一致。"""
    signal = _workflow_signal(steps, role, slice_key, slice_id=slice_id)
    related = set(related_task_ids)
    busy = bool(runtime.get("alive") and runtime.get("status") == "busy")
    busy_task = runtime.get("current_task_id")
    busy_same_task = bool(busy and busy_task in related)
    context_here = bool(
        runtime.get("alive") and runtime.get("context_task_id") in related
        and signal["running"]
    )
    address = _runtime_address(runtime, steps)
    focus_active = focus_cycle_key is not None or focus_slice_id is not None
    matches_focus = True
    if focus_active:
        matches_focus = _focus_matches(
            focus_cycle_key=focus_cycle_key,
            focus_slice_id=focus_slice_id,
            address=address,
        )
    working_here = bool((busy_same_task or context_here) and matches_focus)
    busy_other_cycle = bool(
        focus_active and busy_same_task and not matches_focus)
    busy_elsewhere = bool(busy and busy_task and busy_task not in related)
    active_on_task = busy_same_task or context_here
    working_cycle_key = address["cycle"] if active_on_task else None
    working_step_id = address["step_id"] if active_on_task else None
    queued = sum(
        1 for item in (runtime.get("queue") or [])
        if item.get("task_id") in related
    )

    task_closed = task_status == "closed" or workflow_status == "terminated"
    task_done = task_status == "done"
    task_in_review = task_status == "in_review"
    run_failed = run_status == "failed"
    run_waiting = run_status in ("submitted", "reviewing")
    failed = run_failed or signal["failed"] or signal["rejected"]
    # 等待人工只在「角色当前/最新 slice 有 pending 决策」时成立；角色在别的
    # slice 活跃时 working_here 优先级更高，会显示 working。
    waiting_human = (task_in_review or run_waiting or signal["submitted"]
                     or pending_decision)
    all_done = task_done or claim_status == "approved" or signal["all_done"]
    released = claim_status == "released"
    pending = claim_status == "pending" or (
        signal["has_steps"] and not signal["running"] and not signal["submitted"]
        and not failed and not signal["all_done"]
    )

    if working_here:
        state = "working"
    elif busy_other_cycle:
        state = "busy_other_cycle"
    elif task_closed:
        state = "closed"
    elif task_done:
        state = "done"
    elif signal["needs_human"]:
        state = "waiting_human"
    elif failed:
        state = "rework" if signal["rejected"] and not signal["failed"] else "failed"
    elif queued > 0:
        state = "queued"
    elif signal["retry_wait"]:
        state = "retry"
    elif waiting_human:
        state = "waiting_human"
    elif all_done:
        state = "done"
    elif busy_elsewhere and queued == 0:
        state = "not_involved"
    elif released:
        state = "released"
    elif return_pending:
        state = "return_pending"
    elif has_context and not busy_elsewhere:
        state = "idle"
    elif pending:
        state = "todo"
    else:
        state = "not_involved"

    return {
        "state": state,
        "queued": queued,
        "working_here": working_here,
        "busy_elsewhere": busy_elsewhere,
        "busy_other_cycle": busy_other_cycle,
        "working_cycle_key": working_cycle_key,
        "current_cycle_key": working_cycle_key,
        "working_step_id": working_step_id,
    }


def _runtime_or_empty(manager, role: str) -> dict[str, Any]:
    if manager is not None and getattr(manager, "enabled", False):
        try:
            return manager.status(role) or {}
        except Exception:  # noqa: BLE001 —— 观测失败按无运行时处理
            pass
    return {}


def preload_contexts(conn) -> dict[str, list[dict]]:
    """批量角色状态用：一次读出所有角色的任务上下文槽，避免按任务重复查询。"""
    grouped: dict[str, list[dict]] = {}
    for row in conn.execute("SELECT * FROM role_task_sessions").fetchall():
        item = dict(row)
        grouped.setdefault(str(item.get("role_slug") or ""), []).append(item)
    return grouped


def _contexts_from_rows(rows: list[dict], task_id: str) -> list[dict]:
    from . import daemon as daemon_service

    contexts = []
    for row in rows:
        tid = row.get("task_id")
        slice_key = row.get("slice_key")
        if not tid:
            tid, slice_key = daemon_service.context_parts(row.get("task_key") or "")
            if tid == daemon_service.GLOBAL_TASK_KEY:
                tid = None
        if tid == task_id:
            # ``slice_key`` in role_task_sessions is legacy: for per-Slice rows
            # it holds the step id, while the explicit ``cycle_key`` column
            # holds the Cycle. Expose both coordinates separately so callers
            # never conflate them (R7/R10).
            cycle_key = row.get("cycle_key") or slice_key
            slice_id = row.get("slice_id") or slice_key
            contexts.append({
                **row, "task_id": tid, "slice_key": slice_key,
                "cycle_key": cycle_key, "slice_id": slice_id,
            })
    return contexts


def _task_contexts(conn, role: str, task_id: str) -> list[dict]:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM role_task_sessions WHERE role_slug=?", (role,)).fetchall()]
    return _contexts_from_rows(rows, task_id)


def task_role_states(conn, task_id: str, manager=None, *,
                     runtime_cache: dict[str, dict] | None = None,
                     contexts_cache: dict[str, list[dict]] | None = None,
                     cycle_key: str | None = None,
                     slice_id: str | None = None) -> list[dict]:
    """任务内每个角色一份状态；可选按 Cycle/Slice 聚焦。

    聚焦时角色只在本 Cycle 执行才显示 ``working``；同任务其他 Cycle 忙返回
    ``busy_other_cycle`` 并附实际所在 Cycle/步骤；未传聚焦参数保持任务级兼容。
    """
    from . import tasks as tasks_service
    from . import workflow as workflow_service

    task = tasks_service.get(conn, task_id)
    if task is None:
        return []
    workflow = workflow_service.get_for_task(conn, task_id)
    steps = (workflow or {}).get("steps") or []

    try:
        from . import dispatch as dispatch_service
        dispatches = dispatch_service.list_dispatches(conn, task_id)
    except Exception:  # noqa: BLE001 —— 派遣信息失败不阻断角色状态
        dispatches = []
    related = {task_id}
    try:
        related.update(d["id"] for d in tasks_service.list_delegations(conn, task_id))
    except Exception:  # noqa: BLE001
        pass
    related.update(
        d["target_task_id"] for d in dispatches if d.get("target_task_id"))

    focus_active = cycle_key is not None or slice_id is not None
    focus_cycle_key = cycle_key
    if focus_active and focus_cycle_key is None and slice_id is not None:
        focus_step = next(
            (s for s in steps if str(s.get("step_id")) == str(slice_id)), None)
        focus_cycle_key = focus_step.get("cycle_key") if focus_step else None

    runs = [dict(r) for r in conn.execute(
        "SELECT id, role_slug, status, started_at, cycle_key, workflow_id, step_id "
        "FROM runs WHERE task_id=?", (task_id,)).fetchall()]
    claims = {c["role_slug"]: c["status"] for c in (task.get("role_claims") or [])}
    roles = list(dict.fromkeys([
        *(task.get("assignees") or []),
        *claims.keys(),
        *(s.get("role_slug") for s in steps if s.get("role_slug")),
        *(d.get("target_role") for d in dispatches if d.get("target_role")),
    ]))

    out = []
    for role in roles:
        if runtime_cache is not None:
            if role not in runtime_cache:
                runtime_cache[role] = _runtime_or_empty(manager, role)
            runtime = runtime_cache[role]
        else:
            runtime = _runtime_or_empty(manager, role)
        if contexts_cache is not None:
            contexts = _contexts_from_rows(contexts_cache.get(role, []), task_id)
        else:
            contexts = _task_contexts(conn, role, task_id)
        has_context = any(c.get("session_id") for c in contexts)
        wf_slice = None
        wf_slice_id = None
        if contexts:
            wanted_key = runtime.get("context_key")
            wanted_slice = runtime.get("context_slice_key")
            wanted_slice_id = runtime.get("context_slice_id")
            chosen = next(
                (c for c in contexts if wanted_key and c.get("context_key") == wanted_key),
                None)
            if chosen is None and wanted_slice_id is not None:
                chosen = next(
                    (c for c in contexts
                     if (c.get("slice_id") or None) == wanted_slice_id), None)
            if chosen is None and wanted_slice is not None:
                chosen = next(
                    (c for c in contexts
                     if (c.get("cycle_key") or c.get("slice_key") or None)
                     == wanted_slice), None)
            chosen = chosen or contexts[0]
            wf_slice = chosen.get("cycle_key") or chosen.get("slice_key")
            wf_slice_id = chosen.get("slice_id")

        run_status = None
        latest_run = None
        current_run_id = runtime.get("current_run_id")
        if current_run_id and runtime.get("current_task_id") == task_id:
            latest_run = next((r for r in runs if r["id"] == current_run_id), None)
            run_status = latest_run["status"] if latest_run else None
        if run_status is None:
            if focus_active:
                role_runs = [
                    r for r in runs if r.get("role_slug") == role
                    and (r.get("cycle_key") or None) == focus_cycle_key
                ]
            else:
                role_runs = [
                    r for r in runs if r.get("role_slug") == role
                    and (not contexts
                         or (r.get("cycle_key") or None)
                         == (wf_slice or None))
                ]
            # 角色有 workflow 步骤时，步骤状态是权威事实；不要被后来的回复/mention
            # run 覆盖（例如后端重启把一条已发出回复的 mention run 标成 failed，
            # 会让已 approved 的角色无端显示“失败，需要处理”）。
            # 绑定步骤的 run 必须直接从该角色在选中步骤上的 run_id 取，不能先按
            # wf_slice 过滤：role_task_sessions 中若有 task 级 reply 槽且排在前面，
            # wf_slice 会是 None，按 cycle_key=None 过滤只会剩下无关的失败 reply
            # run，误把已完成的角色显示为 failed。
            selected_steps = (
                _role_steps(
                    steps, role,
                    focus_cycle_key if focus_active else wf_slice,
                    slice_id if focus_active else wf_slice_id)
                if (contexts or focus_active) else steps)
            step_run_ids = {
                str(s.get("run_id")) for s in selected_steps
                if s.get("run_id")
            }
            step_runs = [
                r for r in runs if r.get("role_slug") == role
                and str(r.get("id")) in step_run_ids
            ]
            candidates = step_runs or role_runs
            if not candidates and not focus_active:
                candidates = [r for r in runs if r.get("role_slug") == role]
            candidates.sort(
                key=lambda r: str(r.get("started_at") or ""), reverse=True)
            latest_run = candidates[0] if candidates else None
            run_status = latest_run["status"] if latest_run else None
        # 最新 run 绑定的 slice 若在等人工决策 → waiting_human；最新 run 在别的
        # slice 上则沿用该 run 的状态（活动时显示 working）。这里以角色在该任务
        # 的全局最新 run 为准，不受上下文槽聚焦的 slice 影响。
        pending_run = None
        if current_run_id and runtime.get("current_task_id") == task_id:
            pending_run = next((r for r in runs if r["id"] == current_run_id), None)
        if (focus_active and pending_run is not None
                and (pending_run.get("cycle_key") or None) != focus_cycle_key):
            pending_run = None
        if pending_run is None:
            role_runs = sorted(
                (r for r in runs if r.get("role_slug") == role
                 and (not focus_active
                      or (r.get("cycle_key") or None) == focus_cycle_key)),
                key=lambda r: str(r.get("started_at") or ""), reverse=True)
            pending_run = role_runs[0] if role_runs else None
        pending_decision = False
        if pending_run and pending_run.get("workflow_id") and pending_run.get("step_id"):
            from . import slice_decisions
            pending_decision = slice_decisions.pending_for_slice(
                conn, pending_run.get("workflow_id"), pending_run.get("step_id")
            ) is not None

        return_pending = any(
            d.get("target_role") == role
            and d.get("status") in ("return_ready", "returning")
            for d in dispatches)
        derived = derive_task_role_state(
            task_status=task.get("status") or "",
            claim_status=claims.get(role),
            workflow_status=(workflow or {}).get("status"),
            steps=steps,
            role=role,
            slice_key=focus_cycle_key if focus_active else wf_slice,
            slice_id=slice_id if focus_active else wf_slice_id,
            run_status=run_status,
            return_pending=return_pending,
            runtime=runtime,
            related_task_ids=related,
            has_context=has_context,
            pending_decision=pending_decision,
            focus_cycle_key=focus_cycle_key if focus_active else None,
            focus_slice_id=slice_id if focus_active else None,
        )
        out.append({"role_slug": role, **derived})
    return out
