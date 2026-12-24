"""派遣子任务：来源 task 下的非阻塞 child + 新上下文 + 共享 workspace。

与 delegation 子任务的区别：
- 不设置 parent_id / parent_step_id，不阻塞来源 workflow；
- 目标角色不因派遣获得来源 task 的读取权限；
- 完成后可按 task_dispatches.return_* 自动回到原切片上下文。
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, run_status
from ..util import ConflictError, jdumps, new_id, now_iso, seconds_since
from . import context_router, ledger, roles as roles_service
from . import runs as runs_service
from . import sandbox as sandbox_service
from . import tasks as tasks_service
from .mention_intent import MentionContext


class DispatchError(Exception):
    pass


def _request_hash(source_task_id: str, source_cycle_key: str | None,
                  target_role: str, message: str) -> str:
    normalized = " ".join(str(message or "").split()).strip().lower()
    raw = "|".join([source_task_id, source_cycle_key or "", target_role, normalized])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _title_from_message(message: str, target_role: str) -> str:
    text = " ".join(str(message or "").split()).strip()
    if text.startswith("@"):
        text = text.split(maxsplit=1)[1] if " " in text else ""
    first = text.splitlines()[0].strip() if text else ""
    return (first[:120] or f"{target_role} · 派遣任务")


def _dispatch_depth(conn: sqlite3.Connection, task_id: str) -> int:
    depth = 0
    seen: set[str] = set()
    cur = task_id
    while cur and cur not in seen:
        seen.add(cur)
        row = conn.execute(
            "SELECT source_task_id FROM tasks WHERE id=?", (cur,)).fetchone()
        if row is None or not row["source_task_id"]:
            break
        depth += 1
        cur = row["source_task_id"]
    return depth


def _active_dispatch(conn: sqlite3.Connection, request_hash: str,
                     source_task_id: str, source_cycle_key: str | None,
                     target_role: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM task_dispatches WHERE request_hash=? AND source_task_id=? "
        "AND COALESCE(source_cycle_key,'')=COALESCE(?,'') "
        "AND target_role=? "
        "AND status IN ('open','return_ready','returning') LIMIT 1",
        (request_hash, source_task_id, source_cycle_key, target_role)).fetchone()
    return dict(row) if row else None


def _return_point(conn: sqlite3.Connection, target_role: str) -> tuple[str | None, str | None, str | None]:
    current = context_router.current_context(conn, target_role)
    context_key = current.get("context_key")
    run_id = current.get("run_id")
    task_id = current.get("task_id")
    slice_key = current.get("slice_key")
    if not run_id and task_id:
        # 进程空闲释放后 current_run_id 为空：找该上下文最近一个 suspended run。
        # 上下文 key 的 slice 段现在是 per-slice identity（step_id），而 runs 用
        # (step_id, cycle slice_key) 记录；优先按槽的显式列定位。
        slot = conn.execute(
            "SELECT slice_id, cycle_key FROM role_task_sessions "
            "WHERE role_slug=? AND task_key=?",
            (target_role, context_key)).fetchone() if context_key else None
        q = ("SELECT id FROM runs WHERE task_id=? AND role_slug=? AND status='suspended'")
        params: list = [task_id, target_role]
        cycle_expr = "cycle_key"
        if slot is not None and slot["slice_id"]:
            q += " AND step_id=?"
            params.append(slot["slice_id"])
        elif slot is not None and slot["cycle_key"]:
            q += f" AND {cycle_expr}=?"
            params.append(slot["cycle_key"])
        elif slice_key:
            q += f" AND {cycle_expr}=?"
            params.append(slice_key)
        else:
            q += f" AND {cycle_expr} IS NULL"
        row = conn.execute(q + " ORDER BY started_at DESC LIMIT 1", params).fetchone()
        run_id = row["id"] if row else None
    step_id = None
    if run_id:
        row = conn.execute("SELECT step_id FROM runs WHERE id=?", (run_id,)).fetchone()
        step_id = row["step_id"] if row else None
    return context_key, run_id, step_id


def create_dispatch(conn: sqlite3.Connection, *, source_task_id: str,
                    target_role: str, message: str, requester: str,
                    title: str | None = None, acceptance: list[str] | None = None,
                    scope_paths: list[str] | None = None,
                    source_cycle_key: str | None = None,
                    source_slice_key: str | None = None,
                    source_step_id: str | None = None,
                    source_run_id: str | None = None,
                    force: bool = False,
                    reason_code: str = "explicit",
                    reason_json: dict | None = None) -> dict:
    """原子创建派遣子任务 + 目标 run + task_dispatches 记录（不 pump）。

    来源迭代用 ``source_cycle_key`` 表达；``source_slice_key`` 保留为旧输入别名。
    两者同时提供时以 cycle_key 为准；DB 只写 ``source_cycle_key``（#180）。
    """
    # 旧调用方只传 slice_key：视为 cycle_key；legacy 列不再写入。
    source_cycle_key = str(source_cycle_key or source_slice_key or "").strip() or None
    target_role = str(target_role or "").strip()
    if not target_role:
        raise DispatchError("target_role is required")
    role = roles_service.get(conn, target_role)
    if role is None or not role.get("enabled", True):
        raise DispatchError(f"unknown or disabled target role: {target_role}")
    if roles_service.is_onboarding(conn, target_role):
        raise DispatchError("onboarding assistant cannot receive dispatched tasks")
    source = tasks_service.get(conn, source_task_id)
    if source is None:
        raise DispatchError(f"source task not found: {source_task_id}")
    if source.get("status") in ("done", "closed") or source.get("archived_at"):
        raise DispatchError("source task is terminal; dispatch is not allowed")
    requester = (requester or "human").strip() or "human"
    if requester != "human" and not context_router.is_participant(
            conn, source_task_id, requester):
        raise DispatchError("requester is not a participant of the source task")
    # 派遣子任务复用来源 task 的 workspace，目标角色必须是来源 task 的参与者。
    if not context_router.is_participant(conn, source_task_id, target_role):
        raise DispatchError(
            f"target role {target_role} is not a participant of the source task; "
            "add it to the source task before dispatching")
    if _dispatch_depth(conn, source_task_id) >= max(0, int(config.DISPATCH_MAX_DEPTH)):
        raise DispatchError(
            f"dispatch depth limit reached ({config.DISPATCH_MAX_DEPTH})")
    request_hash = _request_hash(source_task_id, source_cycle_key, target_role, message)
    if not force:
        # 幂等优先：已有活跃 dispatch 时必须直接复用，不能因为此刻 frozen/满载
        # 把重复 mention 变成治理错误。
        existing = _active_dispatch(
            conn, request_hash, source_task_id, source_cycle_key, target_role)
        if existing is not None:
            task = tasks_service.get(conn, existing["target_task_id"])
            run = runs_service.find_active_run(
                conn, existing["target_task_id"], target_role, slice_key=None)
            return {"task": task, "run": run, "dispatch": existing, "reused": True}
    else:
        request_hash = f"{request_hash}:force:{new_id()}"

    # 新建 dispatch 会立即为该角色创建 run，必须与 claim 走同一套准入闸门
    # （冻结 / 每日 token 预算 / 并发 / 运行环境 / dispatch policy 熔断）。
    from . import governance  # 惰性导入，避免 dispatch↔governance 的初始化环
    admission = governance.admission_gate(
        conn, source, target_role, surface="mention.dispatch")
    if not admission.allowed:
        raise DispatchError(
            f"dispatch blocked by governance: {admission.reason}")

    # 运行时环境门禁必须在创建任何 task/dispatch/run 之前完成：金丝雀缓存写入
    # 会 commit，若放在部分写入之后失败，rollback 无法收回已提交的孤儿 task。
    ready, unavailable = sandbox_service.runtime_dispatch_guard(
        conn, role_slug=target_role)
    if not ready:
        raise DispatchError(f"target runtime unavailable: {unavailable}")

    source_workflow_id = None
    if source_run_id:
        row = conn.execute(
            "SELECT workflow_id FROM runs WHERE id=?", (source_run_id,)).fetchone()
        source_workflow_id = row["workflow_id"] if row else None
    if not source_workflow_id:
        row = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (source_task_id,)).fetchone()
        source_workflow_id = row["id"] if row else None
    return_context_key, return_run_id, return_step_id = _return_point(conn, target_role)
    dispatch_id = new_id()
    now = now_iso()
    created_by = "human" if requester == "human" else f"agent:{requester}"
    task = tasks_service.create(
        conn,
        title=(title or "").strip() or _title_from_message(message, target_role),
        # 派遣是来源 task 下的非阻塞子任务，不是顶层任务；不参与 step 委派阻塞。
        type="dispatch",
        parent_id=source_task_id,
        parent_step_id=None,
        # workspace/repo/base_branch 由 tasks.create 从 parent 继承，禁止覆盖。
        scope_paths=scope_paths or [],
        description=message,
        acceptance=acceptance or [],
        assignee=target_role,
        created_by=created_by,
        commit=False,
    )
    tid = task["id"]
    tasks_service.update_task_fields(
        conn, tid,
        fields={
            "source_task_id": source_task_id,
            "source_cycle_key": source_cycle_key,
            "source_step_id": source_step_id,
            "source_workflow_id": source_workflow_id,
            "requested_by": requester,
            "dispatch_reason": reason_code,
            "dispatch_reason_json": jdumps(reason_json or {}),
        },
        now=now,
    )
    try:
        conn.execute(
            "INSERT INTO task_dispatches "
            "(id, source_task_id, source_workflow_id, source_step_id, "
            " source_cycle_key, requester_run_id, requested_by, target_task_id, target_role, "
            " request_hash, return_context_key, return_run_id, return_step_id, "
            " reason_code, reason_json, status, attempts, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',0,?,?)",
            (dispatch_id, source_task_id, source_workflow_id,
             source_step_id, source_cycle_key, source_run_id, requester,
             tid, target_role, request_hash, return_context_key, return_run_id, return_step_id,
             reason_code, jdumps(reason_json or {}), now, now),
        )
    except sqlite3.IntegrityError as exc:
        # 并发重复请求：回滚本次未提交的 task/run，复用已存在的活跃 dispatch。
        conn.rollback()
        existing = _active_dispatch(
            conn, request_hash, source_task_id, source_cycle_key, target_role)
        if existing is not None:
            task = tasks_service.get(conn, existing["target_task_id"])
            run = runs_service.find_active_run(
                conn, existing["target_task_id"], target_role, slice_key=None)
            return {"task": task, "run": run, "dispatch": existing, "reused": True}
        raise DispatchError(f"duplicate dispatch request: {exc}") from exc
    prompt = (
        "[anvil:dispatch] 你收到一个派遣子任务（来源 workflow 期间临时加入的小切片）。"
        "它挂在来源任务下，不推进 workflow、不阻塞父任务；请使用本任务自己的上下文独立完成。\n\n"
        f"来源任务：{source_task_id}"
        + (f" / 切片 {source_cycle_key}" if source_cycle_key else "")
        + f"\n请求者：{requester}\n\n请求：\n{message}\n")
    if acceptance:
        prompt += "\n验收标准：\n" + "\n".join(f"- {x}" for x in acceptance)
    prompt += ("\n\n完成后用 `anvil task submit` 提交结果；派遣子任务提交即 done，"
               "不进入人工评审。不要把来源任务的原始对话当作本任务上下文。")
    run = runs_service.create_run(
        conn, target_role, tid, prompt=prompt,
        dispatch_id=dispatch_id, origin="dispatch", commit=False)
    ledger.emit(
        conn, "dispatch.created", task_id=source_task_id,
        slice_key=source_cycle_key, step_id=source_step_id, run_id=source_run_id,
        actor_type="human" if requester == "human" else "role", actor=requester,
        payload={
            "dispatch_id": dispatch_id, "target_task_id": tid,
            "target_role": target_role, "cycle_key": source_cycle_key,
            "reason_code": reason_code, "reason": reason_json or {},
        },
        mirror_activity=True, activity_kind="dispatch", activity_role=requester,
    )
    conn.commit()
    dispatch_row = conn.execute(
        "SELECT * FROM task_dispatches WHERE id=?", (dispatch_id,)).fetchone()
    return {
        "task": tasks_service.get(conn, tid),
        "run": runs_service.get_run(conn, run["id"]),
        "dispatch": dict(dispatch_row) if dispatch_row else None,
        "reused": False,
    }


def append_wake_note(conn: sqlite3.Connection, run_id: str | None, note: str,
                     *, once_marker: str | None = None) -> None:
    """追加一次性 continuation；多个派遣结果不会被 COALESCE 吞掉。

    once_marker 用于 scheduler 重试：同一 marker 已存在时不再重复追加。
    run 行写入统一走 ``services.runs``。
    """
    runs_service.append_wake_note(conn, run_id, note, once_marker=once_marker)


def _result_summary(conn: sqlite3.Connection, task_id: str, limit: int = 1500) -> str:
    from . import child_handoff
    return (child_handoff.result_summary(conn, task_id, limit=limit)
            or "任务已完成")


def _notify_dispatch_completed(conn: sqlite3.Connection, d: dict,
                               target_task_id: str, summary: str,
                               status: str, reason: str | None) -> None:
    """结果回流幂等：mention + dispatch.completed ledger 只发一次。"""
    if d.get("result_notified_at"):
        return
    requester = str(d.get("requested_by") or "")
    cycle_key = d.get("source_cycle_key")
    if requester and requester != str(d.get("target_role") or ""):
        target = requester if requester != "human" else "human"
        # 失败必须向上抛：result_notified_at 只能在 mention + ledger 都成功后写，
        # 否则 scheduler 的 retry_dispatch_notifications 无法补投。
        tasks_service.mention(
            conn, d["source_task_id"], "system", target,
            f"派遣任务 {target_task_id}「{_task_title(conn, target_task_id)}」"
            f"已完成，结果：{summary}",
            slice_key=cycle_key,
            context=(MentionContext.DISPATCH_COMPLETED
                     if target == "human" else None))
    ledger.emit(
        conn, "dispatch.completed", task_id=d["source_task_id"],
        slice_key=cycle_key, step_id=d.get("source_step_id"),
        run_id=d.get("requester_run_id"),
        actor_type="system", actor="dispatch",
        payload={"dispatch_id": d["id"], "target_task_id": target_task_id,
                 "target_role": d.get("target_role"), "summary": summary,
                 "return_status": status, "return_reason": reason},
        mirror_activity=True, activity_kind="dispatch_result", activity_role="system",
    )
    conn.execute(
        "UPDATE task_dispatches SET result_notified_at=? WHERE id=?",
        (now_iso(), d["id"]))


def retry_completed_notification(conn: sqlite3.Connection, d: dict) -> bool:
    """scheduler 补投：target task done 但 result_notified_at 仍为空。"""
    target_task_id = str(d.get("target_task_id") or "")
    if not target_task_id or d.get("result_notified_at"):
        return False
    summary = _result_summary(conn, target_task_id)
    _notify_dispatch_completed(
        conn, d, target_task_id, summary,
        str(d.get("status") or "open"), None)
    return True


def _return_state(conn: sqlite3.Connection, row: dict) -> tuple[bool | None, str | None]:
    """True=可回切；None=稍后再试；False=放弃并标记 no_return。"""
    run_id = row.get("return_run_id")
    context_key = row.get("return_context_key")
    if not run_id or not context_key:
        return False, "no_return_run"
    run = conn.execute(
        "SELECT task_id, role_slug, cycle_key, status, step_id, workflow_id, "
        "started_at, native_session_id FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        return False, "return_run_missing"
    if run["status"] in ("completed", "failed", "abandoned",
                         "submitted", "reviewing"):
        return False, f"return_run_{run['status']}"
    if run["status"] != "suspended":
        return None, "return_run_busy"
    # 原 run 正在等人类确认时不能被派遣回切 resume，否则会绕过 HITL。
    # 新 slice 级 pending 决策优先；旧 role+cycle 等待按当前 slice/execution 收窄。
    from . import wait_catalog
    if wait_catalog.run_wait_fact(conn, dict(run)).waiting_for_human:
        return False, "return_run_waiting_human"
    sid = str(run["native_session_id"] or "")
    if sid and not sid.startswith("rs:"):
        # one-shot 运行没有可恢复的常驻会话；resume 会新建进程并丢失原上下文。
        return False, "return_run_one_shot"
    task = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (run["task_id"],)).fetchone()
    if task is None or task["status"] in ("done", "closed") or task["archived_at"]:
        return False, "return_task_terminal"
    if row.get("return_step_id"):
        step = conn.execute(
            "SELECT ws.status, w.status AS wf_status "
            "FROM workflow_steps ws JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE ws.run_id=? AND ws.step_id=?",
            (run_id, row["return_step_id"])).fetchone()
        if step is None or step["status"] != "running" or step["wf_status"] != "running":
            return False, "return_step_not_running"
    slot = conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=? LIMIT 1",
        (row.get("target_role"), context_key)).fetchone()
    if slot is None:
        return False, "return_context_missing"
    return True, None


def on_task_done(conn: sqlite3.Connection, target_task_id: str) -> dict | None:
    """派遣任务 done：写结果回流，并把回切状态推进到 return_ready/no_return。

    实际 resume 由 scheduler 的 resolve_dispatch_returns 完成，保证崩溃后可恢复。
    """
    row = conn.execute(
        "SELECT * FROM task_dispatches WHERE target_task_id=? AND status IN "
        "('open','return_ready') ORDER BY created_at DESC LIMIT 1",
        (target_task_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    summary = _result_summary(conn, target_task_id)
    ok, reason = _return_state(conn, d)
    now = now_iso()
    if ok:
        status = "return_ready"
    elif ok is None:
        # 原 run 还在执行：保持 open，等下一次对账；结果已可回流。
        status = d["status"]
    else:
        status = "no_return"
    conn.execute(
        "UPDATE task_dispatches SET status=?, updated_at=? WHERE id=?",
        (status, now, d["id"]))
    tasks_service.update_task_fields(conn, target_task_id, now=now)
    if ok:
        append_wake_note(conn, d["return_run_id"],
                         _return_note(conn, d, target_task_id))
    elif ok is False:
        _wake_publisher_after_no_return(conn, d, target_task_id, summary)
    _notify_dispatch_completed(conn, d, target_task_id, summary, status, reason)
    conn.commit()
    return {**d, "status": status, "result_summary": summary}


def _wake_publisher_after_no_return(conn: sqlite3.Connection, d: dict,
                                    target_task_id: str, summary: str) -> None:
    """No resumable context: hand the result to the publisher as a step wake.

    The old path only wrote a ``woken`` mention, so a one-shot or released
    context left the result unread. If the source step is still runnable, a
    normal step wake creates or resumes the publisher run. If the publisher is
    unavailable, record L3 ops instead of a human business todo.
    """
    from . import child_handoff
    from . import wake as wake_service
    child = tasks_service.get(conn, target_task_id)
    if child is None:
        return
    handoff = child_handoff.route(conn, child)
    if handoff.is_human:
        return
    if not handoff.is_publisher or not handoff.publisher:
        child_handoff.ops_alert(conn, child, "dispatch_no_return", summary)
        return
    workflow_id = handoff.workflow_id
    step_id = handoff.step_id
    if not (handoff.task_id and workflow_id and step_id):
        return
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()
    if step is None or str(step["status"]) != "running":
        return
    wake_service.enqueue(
        conn, task_id=handoff.task_id, role_slug=handoff.publisher,
        workflow_id=workflow_id, step_id=step_id,
        reason="dispatch.result",
        note=_return_note(conn, d, target_task_id))


def _task_title(conn: sqlite3.Connection, task_id: str) -> str:
    row = conn.execute("SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()
    return str(row["title"] or task_id) if row else task_id


def _return_note(conn: sqlite3.Connection, d: dict, target_task_id: str) -> str:
    summary = _result_summary(conn, target_task_id)
    cycle_key = d.get("source_cycle_key")
    return (
        f"派遣任务 {target_task_id}「{_task_title(conn, target_task_id)}」已完成。\n"
        f"结果摘要：{summary}\n"
        f"来源任务：{d['source_task_id']}"
        + (f" / 切片 {cycle_key}" if cycle_key else "")
        + "\n请把该结果与当前切片工作合并；不要重复创建同一个派遣任务。")


def _promote_open_returns(conn: sqlite3.Connection) -> None:
    """任务 done 时原 run 还在忙：等它 suspended 后由对账推进 return_ready。"""
    rows = conn.execute(
        "SELECT d.* FROM task_dispatches d JOIN tasks t ON t.id=d.target_task_id "
        "WHERE d.status='open' AND t.status='done'").fetchall()
    for raw in rows:
        d = dict(raw)
        ok, reason = _return_state(conn, d)
        summary = _result_summary(conn, d["target_task_id"])
        now = now_iso()
        if ok is None:
            # 崩溃恢复时即使 return run 还在忙，也要先幂等回流结果。
            _notify_dispatch_completed(conn, d, d["target_task_id"], summary,
                                       d["status"], reason)
            conn.commit()
            continue
        if ok:
            conn.execute(
                "UPDATE task_dispatches SET status='return_ready', updated_at=? WHERE id=?",
                (now, d["id"]))
            tasks_service.update_task_fields(conn, d["target_task_id"], now=now)
            append_wake_note(conn, d["return_run_id"],
                             _return_note(conn, d, d["target_task_id"]))
            status = "return_ready"
        else:
            conn.execute(
                "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
                (now, d["id"]))
            tasks_service.update_task_fields(conn, d["target_task_id"], now=now)
            status = "no_return"
        _notify_dispatch_completed(conn, d, d["target_task_id"], summary, status, reason)
        conn.commit()


def pending_return(conn: sqlite3.Connection, run_id: str) -> dict | None:
    """Only an actionable return to this exact attempt can suppress a nudge."""
    limit = max(0, config.DISPATCH_RETURN_MAX_ATTEMPTS)
    now = datetime.now(timezone.utc)
    for row in conn.execute(
            "SELECT id, target_task_id, target_role, status, attempts, "
            "COALESCE(updated_at, created_at) AS since FROM task_dispatches "
            "WHERE return_run_id=? AND status IN ('return_ready','returning')",
            (run_id,)):
        # The resolver charges an attempt before it starts delivery.
        attempts = int(row["attempts"] or 0)
        if attempts > limit or (attempts == limit and row["status"] != "returning"):
            continue
        age = seconds_since(row["since"], now=now)
        if limit and age is not None and 0 <= age < config.DISPATCH_RETURN_WAIT_SECONDS:
            return dict(row)
    return None


def resolve_dispatch_returns(conn: sqlite3.Connection, pump,
                             max_attempts: int | None = None) -> int:
    """调度器对账：把 return_ready 的派遣回切真正 resume 原 run。"""
    from .. import config
    limit = max_attempts if max_attempts is not None else config.DISPATCH_RETURN_MAX_ATTEMPTS
    _promote_open_returns(conn)
    rows = conn.execute(
        "SELECT * FROM task_dispatches WHERE status IN ('return_ready','returning') "
        "ORDER BY updated_at").fetchall()
    done = 0
    for raw in rows:
        d = dict(raw)
        current = conn.execute(
            "SELECT status FROM task_dispatches WHERE id=?", (d["id"],)).fetchone()
        if current is None or current["status"] not in ("return_ready", "returning"):
            continue
        ok, reason = _return_state(conn, d)
        if ok is False:
            conn.execute(
                "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
                (now_iso(), d["id"]))
            tasks_service.update_task_fields(
                conn, d["target_task_id"], now=now_iso())
            conn.commit()
            continue
        if ok is None:
            continue
        attempts = int(d.get("attempts") or 0) + 1
        if attempts > max(0, int(limit)):
            # 已超过预算：不再尝试。
            conn.execute(
                "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
                (now_iso(), d["id"]))
            tasks_service.update_task_fields(
                conn, d["target_task_id"], now=now_iso())
            conn.commit()
            continue
        cur = conn.execute(
            "UPDATE task_dispatches SET status='returning', attempts=?, updated_at=? "
            "WHERE id=? AND status IN ('return_ready','returning')",
            (attempts, now_iso(), d["id"]))
        conn.commit()
        if cur.rowcount != 1:
            continue
        ok_pump = bool(pump(d["return_run_id"], "resume"))
        run = conn.execute("SELECT status FROM runs WHERE id=?",
                           (d["return_run_id"],)).fetchone()
        # pump 可能因 run 并发进入 submitted/completed 而空转；只有仍可投递才算回切成功。
        returned_ok = (
            ok_pump and run is not None
            and runs_service.is_dispatchable_status(run["status"])
        )
        if returned_ok:
            now = now_iso()
            # 同一个 return run 的多个派遣结果已在 wake_note 中合并；一次 resume
            # 即视为全部返回，避免为同一 run 重复 pump。
            siblings = conn.execute(
                "SELECT id, target_task_id FROM task_dispatches "
                "WHERE return_run_id=? AND status IN ('return_ready','returning')",
                (d["return_run_id"],)).fetchall()
            for s in siblings:
                conn.execute(
                    "UPDATE task_dispatches SET status='returned', returned_at=?, "
                    "updated_at=? WHERE id=?", (now, now, s["id"]))
                tasks_service.update_task_fields(
                    conn, s["target_task_id"], now=now)
            done += 1
        elif attempts >= max(0, int(limit)):
            conn.execute(
                "UPDATE task_dispatches SET status='no_return', updated_at=? WHERE id=?",
                (now_iso(), d["id"]))
            tasks_service.update_task_fields(
                conn, d["target_task_id"], now=now_iso())
        else:
            conn.execute(
                "UPDATE task_dispatches SET status='return_ready', updated_at=? WHERE id=?",
                (now_iso(), d["id"]))
        conn.commit()
    return done


def _find_suspended_run(conn: sqlite3.Connection, role_slug: str,
                        context_key: str | None) -> str | None:
    """按上下文 key 找最近 suspended run（idle release 后 current_run_id 可能为空）。"""
    if not context_key:
        return None
    from . import daemon as daemon_service
    task_id, slice_key = daemon_service.context_parts(context_key)
    if not task_id:
        return None
    q = ("SELECT id FROM runs WHERE task_id=? AND role_slug=? "
         "AND status='suspended'")
    params: list = [task_id, role_slug]
    # A per-slice context key carries the Slice identity (step_id) in its
    # slice segment. Resolve explicit slot columns first so a suspended run
    # with cycle_key='A', step_id='A.execute' is found from
    # 'T1::slice::A.execute' (#236 R4). Never treat the step id as a Cycle.
    slot = conn.execute(
        "SELECT slice_id, cycle_key FROM role_task_sessions "
        "WHERE role_slug=? AND task_key=?",
        (role_slug, context_key)).fetchone()
    order = "started_at DESC"
    if slot is not None and (slot["slice_id"] or slot["cycle_key"]):
        sid = str(slot["slice_id"] or "")
        ckey = str(slot["cycle_key"] or "")
        if sid and ckey and sid != ckey:
            # Per-slice slot: prefer the exact Slice, fall back to its Cycle.
            q += " AND (step_id=? OR cycle_key=?)"
            params.extend([sid, ckey])
            order = "CASE WHEN step_id=? THEN 0 ELSE 1 END, started_at DESC"
            params.append(sid)
        elif sid:
            # Flat Slice slots can carry the same value in both columns.
            q += " AND (step_id=? OR cycle_key=?)"
            params.extend([sid, sid])
        else:
            q += " AND cycle_key=?"
            params.append(ckey)
    elif slice_key:
        # Legacy fallback: the slice segment may be either coordinate
        # depending on the producer. Match both without guessing.
        q += " AND (step_id=? OR cycle_key=?)"
        params.extend([slice_key, slice_key])
    else:
        q += " AND cycle_key IS NULL"
    found = conn.execute(
        q + f" ORDER BY {order} LIMIT 1", params).fetchone()
    return found["id"] if found else None


def record_context_return(conn: sqlite3.Connection, *, switched_run_id: str,
                          return_context_key: str | None,
                          return_run_id: str | None) -> None:
    """临时上下文处理：在切过去的 run 上记录“本轮结束后回到 B”。

    允许重复 arm（同一 run 再次切走）并重新指向最新返回目标；每次 arm 都
    复位 returned_at/attempts，否则 resolver 的扫描会永久看不到这条标记。
    """
    if not switched_run_id or not return_context_key:
        return
    if not return_run_id and return_context_key == _context_for_run(conn, switched_run_id):
        return
    switched = conn.execute(
        "SELECT role_slug FROM runs WHERE id=?", (switched_run_id,)).fetchone()
    if switched is None:
        return
    if not return_run_id:
        return_run_id = _find_suspended_run(
            conn, switched["role_slug"], return_context_key)
    if not return_run_id or return_run_id == switched_run_id:
        return
    ret = conn.execute(
        "SELECT status FROM runs WHERE id=?", (return_run_id,)).fetchone()
    if ret is None or ret["status"] in ("completed", "failed", "abandoned",
                                        "submitted", "reviewing"):
        return
    current = conn.execute(
        "SELECT context_return_after_turn, context_return_run_id, "
        "context_return_context_key FROM runs WHERE id=?",
        (switched_run_id,)).fetchone()
    same_pending = bool(
        current is not None
        and int(current["context_return_after_turn"] or 0)
        and str(current["context_return_run_id"] or "") == str(return_run_id)
        and str(current["context_return_context_key"] or "") == str(return_context_key))
    now = now_iso()
    if same_pending:
        # 同一目标重复 arm：只恢复可见性，不刷新 armed_at/attempts/backoff，
        # 否则高频 mention 可以无限延长“有界等待”。
        runs_service.touch_context_return(conn, switched_run_id)
    else:
        # 目标变化：重置 TTL/attempts，并记录新的 arm 时间。
        runs_service.arm_context_return(
            conn, switched_run_id, return_run_id=return_run_id,
            armed_at=now, context_key=return_context_key)
    conn.commit()


def _audit_context_return(conn: sqlite3.Connection, run: dict,
                          action: str, reason: str) -> None:
    try:
        ledger.emit_audit(
            conn, role_slug=run.get("role_slug"),
            task_id=run.get("task_id"),
            action=action,
            payload=jdumps({"run_id": run.get("id"),
                     "target": run.get("context_return_run_id"),
                     "reason": reason}),
            now=now_iso())
    except Exception:  # noqa: BLE001 —— 审计失败不阻断状态收敛
        pass


def _context_return_age_seconds(run: dict, now: datetime) -> float | None:
    # armed_at 是 TTL/代际锚点：重试不延长它，同目标重复 arm 也不刷新它。
    parsed = _parse_dt(run.get("context_return_armed_at")
                       or run.get("context_return_last_attempt_at")
                       or run.get("started_at"))
    if parsed is None:
        return None
    return max(0.0, (now - parsed).total_seconds())


def _context_return_deadline_exceeded(run: dict, now: datetime) -> bool:
    max_wait = max(0, int(config.CONTEXT_RETURN_MAX_WAIT_SECONDS))
    if max_wait <= 0:
        return False
    age = _context_return_age_seconds(run, now)
    return age is not None and age > max_wait


def _context_return_attempts_exhausted(run: dict) -> bool:
    limit = max(0, int(config.CONTEXT_RETURN_MAX_ATTEMPTS))
    return int(run.get("context_return_attempts") or 0) >= limit


def context_return_is_blocking(conn: sqlite3.Connection, target_run_id: str | None,
                               now: datetime | None = None) -> bool:
    """看门狗判据：指向 target 的 armed 标记是否仍值得等待。

    有界：attempts 耗尽或超过 CONTEXT_RETURN_MAX_WAIT_SECONDS 后不再阻塞。
    """
    if not target_run_id:
        return False
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        "SELECT status, context_return_attempts, context_return_armed_at, "
        "context_return_last_attempt_at, started_at FROM runs "
        "WHERE context_return_run_id=? AND context_return_after_turn=1 "
        "AND status IN "
        f"({run_status.sql_list(run_status.SUSPENDED_RUN_STATUSES + run_status.TERMINAL_RUN_STATUSES)})",
        (target_run_id,)).fetchall()
    for raw in rows:
        run = dict(raw)
        if _context_return_attempts_exhausted(run):
            continue
        if _context_return_deadline_exceeded(run, now):
            continue
        return True
    return False


def expire_stale_context_returns(conn: sqlite3.Connection, target_run_id: str | None,
                                 now: datetime | None = None) -> int:
    """清除指向 target 且已过期/attempts 耗尽的 armed 标记。"""
    if not target_run_id:
        return 0
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        "SELECT * FROM runs WHERE context_return_run_id=? "
        "AND context_return_after_turn=1", (target_run_id,)).fetchall()
    cleared = 0
    for raw in rows:
        run = dict(raw)
        deadline = _context_return_deadline_exceeded(run, now)
        exhausted = _context_return_attempts_exhausted(run)
        if not (deadline or exhausted):
            continue
        _clear_context_return(conn, run["id"], now_iso())
        _audit_context_return(conn, run, "context_return.expired",
                              "deadline" if deadline else "attempts")
        cleared += 1
    if cleared:
        conn.commit()
    return cleared


def clear_inbound_context_returns(conn: sqlite3.Connection,
                                  target_run_id: str | None) -> int:
    """人工 restart 步骤 run 时，清掉所有指向它的回切标记。"""
    if not target_run_id:
        return 0
    rows = conn.execute(
        "SELECT * FROM runs WHERE context_return_run_id=? "
        "AND context_return_after_turn=1", (target_run_id,)).fetchall()
    for raw in rows:
        run = dict(raw)
        _clear_context_return(conn, run["id"], now_iso())
        _audit_context_return(conn, run, "context_return.cleared",
                              "target restarted")
    if rows:
        conn.commit()
    return len(rows)


def rearm_context_return(conn: sqlite3.Connection, run_id: str) -> bool:
    """人工 restart 回复 run：重新武装它自己的回切标记。

    清 returned_at/attempts（重启 TTL），必要时按上下文重找当前步骤 run；
    找不到目标则清标记。返回是否仍 armed。
    """
    raw = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if raw is None:
        return False
    run = dict(raw)
    if not int(run.get("context_return_after_turn") or 0):
        return False
    target_id = run.get("context_return_run_id")
    target = conn.execute("SELECT status FROM runs WHERE id=?",
                          (target_id,)).fetchone() if target_id else None
    if target is None or target["status"] in (
            "completed", "failed", "abandoned", "submitted", "reviewing"):
        target_id = _find_suspended_run(
            conn, run.get("role_slug") or "", run.get("context_return_context_key"))
    if not target_id or target_id == run_id:
        _clear_context_return(conn, run_id, now_iso())
        _audit_context_return(conn, run, "context_return.cleared",
                              "rearm without target")
        conn.commit()
        return False
    runs_service.arm_context_return(
        conn, run_id, return_run_id=target_id, armed_at=now_iso())
    conn.commit()
    return True


def _context_for_run(conn: sqlite3.Connection, run_id: str) -> str | None:
    row = conn.execute(
        "SELECT task_id, cycle_key, step_id, stage FROM runs WHERE id=?",
        (run_id,)).fetchone()
    if row is None or not row["task_id"]:
        return None
    from . import daemon as daemon_service
    return daemon_service.context_key(
        row["task_id"], row["cycle_key"], stage=row["stage"],
        slice_id=str(row["step_id"] or "").strip() or None)


def _context_return_note(conn: sqlite3.Connection, run: dict) -> str:
    """临时处理上下文的结果摘要：让回切后的角色知道发生了什么。"""
    task = conn.execute(
        "SELECT title FROM tasks WHERE id=?", (run.get("task_id"),)).fetchone()
    title = str(task["title"] or run.get("task_id") or "") if task else ""
    status = str(run.get("status") or "")
    lines = [f"你临时去处理的上下文「{title}」已结束（run {run['id']}，状态 {status}）。"]
    if run.get("step_id"):
        step = conn.execute(
            "SELECT title, summary, feedback, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?",
            (run.get("workflow_id"), run.get("step_id"))).fetchone()
        if step is not None:
            if step["summary"]:
                lines.append(f"结果摘要：{str(step['summary'])[:1200]}")
            if step["feedback"]:
                lines.append(f"反馈：{str(step['feedback'])[:800]}")
            if step["failure_reason"]:
                lines.append(f"失败原因：{str(step['failure_reason'])[:400]}")
    if run.get("failure_class"):
        lines.append(f"失败分类：{run['failure_class']}")
    lines.append("请回到原切片继续；不要再次自动切回临时上下文。")
    return "\n".join(lines)


def _parse_dt(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _context_return_valid(conn: sqlite3.Connection, ret: sqlite3.Row,
                          ret_key: str) -> bool:
    if ret is None or ret["status"] != "suspended":
        return False
    sid = str(ret["native_session_id"] or "")
    if sid and not sid.startswith("rs:"):
        return False
    task = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?",
        (ret["task_id"],)).fetchone()
    if task is None or task["status"] in ("done", "closed") or task["archived_at"]:
        return False
    if ret["step_id"]:
        step = conn.execute(
            "SELECT ws.status, w.status AS wf_status FROM workflow_steps ws "
            "JOIN workflows w ON w.id=ws.workflow_id WHERE ws.run_id=?",
            (ret["id"],)).fetchone()
        if step is None or step["status"] != "running" or step["wf_status"] != "running":
            return False
    slot = conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=? LIMIT 1",
        (ret["role_slug"], ret_key)).fetchone()
    if slot is None:
        return False
    from . import wait_catalog
    if wait_catalog.run_wait_fact(conn, dict(ret)).waiting_for_human:
        return False
    return True


def _clear_context_return(conn: sqlite3.Connection, run_id: str, now: str) -> None:
    runs_service.clear_context_return(conn, run_id, now)


def _context_return_arm_token(run: dict) -> str:
    return str(run.get("context_return_armed_at") or "")


def _clear_context_return_if_current(conn: sqlite3.Connection, run: dict,
                                     now: str) -> bool:
    """代际 CAS：只有 armed_at 仍是快照值时才清，避免清掉刚被重新 arm 的目标。"""
    return runs_service.clear_context_return_if_current(
        conn, run["id"], armed_at=_context_return_arm_token(run), now=now)


def resolve_context_returns(conn: sqlite3.Connection, pump) -> int:
    """临时切换的 run 已结束/失败 → 自动 resume 原来的切片/任务 run 一次。

    同一个 return run 的多个临时结果合并为一次 pump；submitted/reviewing 不等待；
    失败按 attempts/backoff 重试，避免重复追加 wake_note 或永久挂起。
    """
    rows = conn.execute(
        "SELECT * FROM runs WHERE context_return_after_turn=1 "
        "ORDER BY id").fetchall()
    groups: dict[tuple[str, str], list[dict]] = {}
    for raw in rows:
        run = dict(raw)
        ret_id = run.get("context_return_run_id")
        ret_key = run.get("context_return_context_key")
        if not ret_id or not ret_key:
            _clear_context_return(conn, run["id"], now_iso())
            continue
        groups.setdefault((ret_id, ret_key), []).append(run)
    conn.commit()

    done = 0
    for (ret_id, ret_key), entries in groups.items():
        now_dt = datetime.now(timezone.utc)
        # 有界等待：过期或 attempts 耗尽的条目先清掉，避免永久抑制步骤。
        kept: list[dict] = []
        for run in entries:
            deadline = _context_return_deadline_exceeded(run, now_dt)
            exhausted = _context_return_attempts_exhausted(run)
            if deadline or exhausted:
                if _clear_context_return_if_current(conn, run, now_iso()):
                    _audit_context_return(conn, run, "context_return.expired",
                                          "deadline" if deadline else "attempts")
                else:
                    # 并发二次 arm 改了代际：留给下一 tick 按新目标处理。
                    kept.append(run)
            else:
                kept.append(run)
        if len(kept) != len(entries):
            conn.commit()
        if not kept:
            continue
        entries = kept

        ret = conn.execute(
            "SELECT id, task_id, role_slug, cycle_key, status, step_id, workflow_id, "
            "started_at, native_session_id FROM runs WHERE id=?", (ret_id,)).fetchone()
        if ret is None or ret["status"] in (
                "completed", "failed", "abandoned", "submitted", "reviewing"):
            for run in entries:
                _clear_context_return_if_current(conn, run, now_iso())
            conn.commit()
            continue
        if ret["status"] != "suspended":
            # 临时上下文仍在 running/created：有界等待，过期由上面的分支清掉。
            continue
        if not _context_return_valid(conn, ret, ret_key):
            for run in entries:
                _clear_context_return_if_current(conn, run, now_iso())
            conn.commit()
            continue

        valid: list[dict] = []
        for run in entries:
            if run["status"] in ("submitted", "reviewing"):
                # 临时工作已进入 HITL；按非阻塞规则不等待，清标记。
                _clear_context_return_if_current(conn, run, now_iso())
                continue
            if run["status"] not in ("suspended", "completed", "failed", "abandoned"):
                continue
            valid.append(run)
        if not valid:
            conn.commit()
            continue

        attempts = max(int(run.get("context_return_attempts") or 0) for run in valid) + 1
        limit = max(0, int(config.CONTEXT_RETURN_MAX_ATTEMPTS))
        if attempts > limit:
            for run in valid:
                _clear_context_return_if_current(conn, run, now_iso())
            conn.commit()
            continue
        last_attempts = [
            parsed for parsed in (_parse_dt(run.get("context_return_last_attempt_at"))
                                  for run in valid) if parsed is not None
        ]
        # 首次尝试不等待 backoff；重试才退避。
        if attempts > 1 and last_attempts:
            backoff = max(0.0, float(config.CONTEXT_RETURN_BACKOFF_SECONDS))
            delay = min(300.0, backoff * (2 ** max(0, attempts - 2)))
            if (datetime.now(timezone.utc) - max(last_attempts)).total_seconds() < delay:
                continue

        # claim + commit → 追加 note + commit → pump（pump 期间不持事务）。
        # 代际 CAS：期间若被二次 arm 改了 armed_at，rowcount=0，交由下一 tick。
        now = now_iso()
        claimed: list[dict] = []
        claimable_statuses = (
            run_status.SUSPENDED_RUN_STATUSES + run_status.TERMINAL_RUN_STATUSES)
        for run in valid:
            if runs_service.claim_context_return_attempt(
                    conn, run["id"], attempts=attempts, attempted_at=now,
                    armed_at=_context_return_arm_token(run),
                    from_statuses=claimable_statuses):
                claimed.append(run)
        conn.commit()
        if not claimed:
            continue

        # 同一 return run 的多个结果合并；note 用 run id 去重，pump 失败不会重复膨胀。
        for run in claimed:
            append_wake_note(
                conn, ret_id, _context_return_note(conn, run),
                once_marker=f"run {run['id']}")
        conn.commit()

        ok_pump = bool(pump(ret_id, "resume"))
        ret_after = conn.execute(
            "SELECT status FROM runs WHERE id=?", (ret_id,)).fetchone()
        returned_ok = bool(
            ok_pump and ret_after is not None
            and runs_service.is_dispatchable_status(ret_after["status"]))
        if returned_ok:
            cleared = sum(
                1 for run in claimed
                if _clear_context_return_if_current(conn, run, now_iso()))
            if cleared:
                done += 1
        elif attempts >= limit:
            for run in claimed:
                _clear_context_return_if_current(conn, run, now_iso())
        conn.commit()
    return done


def list_dispatches(conn: sqlite3.Connection, source_task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT d.*, t.title AS target_title, t.status AS target_status "
        "FROM task_dispatches d LEFT JOIN tasks t ON t.id=d.target_task_id "
        "WHERE d.source_task_id=? ORDER BY d.created_at DESC",
        (source_task_id,)).fetchall()
    return [dict(r) for r in rows]
