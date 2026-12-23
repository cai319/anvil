"""Reminder 调度（design §6.4）：cron / at / when 三种形态。

到期的 reminder 生成一个无任务的 run，把 prompt 作为唤醒内容注入。Agent 侧的
`anvil reminder add` 与人工创建的 reminder 走同一条路径。

cron 解析不引第三方依赖：支持 `*`、`*/n`、`a,b`、`a-b`、`a-b/n` 五段表达式。
时间按本机时区计算（与用户对「每天早九点」的直觉一致），存储为带偏移的 ISO。
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta

from .. import config
from ..util import ConflictError, jdumps, now_iso, now_utc, parse_utc
from . import ledger


def _parse_field(field: str, lo: int, hi: int) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = max(1, int(raw_step))
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            start, end = (int(x) for x in part.split("-", 1))
        else:
            start = end = int(part)
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron field out of range: {field}")
        values.update(range(start, end + 1, step))
    return values


def _parse_cron(expr: str):
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("cron 表达式需要 5 段：分 时 日 月 周")
    minute = _parse_field(fields[0], 0, 59)
    hour = _parse_field(fields[1], 0, 23)
    dom = _parse_field(fields[2], 1, 31)
    month = _parse_field(fields[3], 1, 12)
    raw_dow = _parse_field(fields[4], 0, 7)
    dow = {0 if d == 7 else d for d in raw_dow}
    return minute, hour, dom, month, dow


def _cron_matches(parsed, dt: datetime) -> bool:
    minute, hour, dom, month, dow = parsed
    # Python: Monday=0 … Sunday=6；cron: Sunday=0 … Saturday=6
    cron_dow = (dt.weekday() + 1) % 7
    return (
        dt.minute in minute and dt.hour in hour and dt.day in dom
        and dt.month in month and cron_dow in dow
    )


def next_cron_fire(expr: str, after: datetime | None = None) -> str:
    """从 after（默认现在）开始逐分钟寻找下一次命中，最多向后找 366 天。"""
    parsed = _parse_cron(expr)
    t = (after or datetime.now().astimezone()).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        if _cron_matches(parsed, t):
            return t.isoformat()
        t += timedelta(minutes=1)
    raise ValueError(f"cron 表达式在 366 天内无命中: {expr}")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.now().astimezone().tzinfo)


def create_reminder(conn: sqlite3.Connection, *, role_slug: str | None, kind: str = "cron",
                    cron_expr: str | None = None, fire_at: str | None = None,
                    when_condition: str | None = None, prompt: str | None = None,
                    commit: bool = True) -> dict:
    kind = (kind or "cron").lower()
    if kind not in ("cron", "at", "when"):
        raise ConflictError(f"unknown reminder kind: {kind}")
    if kind == "cron":
        if not cron_expr:
            raise ConflictError("cron reminder requires cron_expr")
        next_fire = next_cron_fire(cron_expr)
    elif kind == "at":
        dt = _parse_iso(fire_at)
        if dt is None:
            raise ConflictError("at reminder requires ISO fire_at")
        next_fire = dt.isoformat()
    else:
        if not when_condition:
            raise ConflictError("when reminder requires when_condition (task id)")
        next_fire = now_iso()

    rid = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO reminders (id, role_slug, kind, cron_expr, fire_at, when_condition, prompt, "
        "status, next_fire_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, role_slug, kind, cron_expr, fire_at, when_condition, prompt, "pending", next_fire, now_iso()),
    )
    if commit:
        conn.commit()
    return get_reminder(conn, rid)  # type: ignore[return-value]


def get_reminder(conn: sqlite3.Connection, rid: str) -> dict | None:
    row = conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
    return dict(row) if row else None


def list_reminders(conn: sqlite3.Connection, role: str | None = None) -> list[dict]:
    if role:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE role_slug=? ORDER BY created_at DESC", (role,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM reminders ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def update_reminder(conn: sqlite3.Connection, rid: str, **fields) -> dict | None:
    if get_reminder(conn, rid) is None:
        return None
    allowed = {k: v for k, v in fields.items() if k in (
        "role_slug", "kind", "cron_expr", "fire_at", "when_condition", "prompt", "status"
    ) and v is not None}
    if not allowed:
        return get_reminder(conn, rid)
    if "cron_expr" in allowed:
        allowed["next_fire_at"] = next_cron_fire(allowed["cron_expr"])
    elif "fire_at" in allowed:
        allowed["next_fire_at"] = allowed["fire_at"]
    cols = ", ".join(f"{k}=?" for k in allowed)
    conn.execute(f"UPDATE reminders SET {cols} WHERE id=?", (*allowed.values(), rid))
    conn.commit()
    return get_reminder(conn, rid)


def delete_reminder(conn: sqlite3.Connection, rid: str) -> bool:
    cur = conn.execute("DELETE FROM reminders WHERE id=?", (rid,))
    conn.commit()
    return cur.rowcount > 0


def _condition_met(conn: sqlite3.Connection, condition: str) -> bool:
    """when_condition 形如 `T-1042` 或 `task:T-1042:done`。

    裸任务 ID 与 `task:<id>` 默认要求 `done`；显式状态则精确匹配。`closed` 是
    人工终止（取消），不是成功完成，不能作为完成信号。
    """
    tid = condition
    wanted = "done"
    if condition.startswith("task:"):
        parts = condition.split(":")
        tid = parts[1] if len(parts) > 1 else ""
        if len(parts) > 2 and parts[2].strip():
            wanted = parts[2].strip()
    row = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    return bool(row and row["status"] == wanted)


def retire_fired_reminders(conn: sqlite3.Connection) -> None:
    """启动时归档旧版已触发的一次性计划，不重放，不推测历史运行号。"""
    with conn:
        for row in conn.execute(
                "SELECT * FROM reminders WHERE kind IN ('at','when') AND status='fired'").fetchall():
            if conn.execute("DELETE FROM reminders WHERE id=? AND status='fired' AND kind IN ('at','when')",
                            (row["id"],)).rowcount:
                ledger.emit_audit(
                    conn, role_slug=row["role_slug"], task_id=None, action="reminder.retired",
                    payload={"reminder_id": row["id"], "kind": row["kind"],
                             "fire_at": row["fire_at"], "when_condition": row["when_condition"],
                             "reason": "already_fired"})


def create_reminder_run(conn: sqlite3.Connection, role_slug: str, prompt: str, *,
                        reminder: dict | None = None, scheduled_at: datetime | None = None) -> dict:
    """创建 reminder run，并记录触发前角色是否已有进程。

    reminder 结束后，daemon 只回收 was_alive=0 的临时进程；原本在干活的角色
    继续处理自己的任务队列（知识管理不抢占、也不终止原有工作）。

    Background reminder runs are step-less: they share the runtime/system
    concurrency pools through the same AdmitAndWake admission gate as other
    step-less runs, so a burst of reminders cannot bypass the caps and starve
    workflow steps. Blocked reminders stay pending for a later tick.
    """
    from . import daemon as daemon_service  # 惰性导入避免循环
    from . import governance  # 惰性导入避免循环
    from . import step_less_admission  # 惰性导入避免循环

    def _record_wake(run: dict) -> None:
        was_alive = False
        mgr = daemon_service.get_manager()
        if mgr is not None:
            try:
                was_alive = bool(mgr.status(role_slug).get("alive"))
            except Exception:  # noqa: BLE001 —— 状态查询失败不影响提醒本身
                was_alive = False
        conn.execute(
            "INSERT OR REPLACE INTO reminder_wakes "
            "(run_id, role_slug, was_alive, created_at) VALUES (?,?,?,?)",
            (run["id"], role_slug, 1 if was_alive else 0, now_iso()),
        )

        # 与运行创建共用同一事务。手动触发与调度并发时，只允许消费同一快照一次。
        if reminder is None:
            return
        rid = reminder["id"]
        if get_reminder(conn, rid) != reminder:
            raise ConflictError("提醒已变更或已触发")
        if scheduled_at is None and reminder["kind"] == "when":
            from .knowledge_harvest import HARVEST_PREFIX
            if prompt.startswith(HARVEST_PREFIX) and not _condition_met(conn, reminder["when_condition"] or ""):
                raise ConflictError("任务尚未完成，不能提前收割知识")
        once = reminder["kind"] in ("at", "when")
        if once:
            conn.execute("DELETE FROM reminders WHERE id=?", (rid,))
        elif scheduled_at is not None:
            _advance_cron(conn, reminder, scheduled_at)
        else:
            conn.execute("UPDATE reminders SET status='pending' WHERE id=?", (rid,))
        ledger.emit_audit(
            conn, role_slug=role_slug, task_id=None, action="reminder",
            payload={"reminder_id": rid, "run_id": run["id"], "kind": reminder["kind"],
                     "source": "scheduled" if scheduled_at is not None else "manual",
                     "removed": once, "fire_at": reminder["fire_at"],
                     "when_condition": reminder["when_condition"], "cron_expr": reminder["cron_expr"]})

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id=None,
            role_slug=role_slug,
            stage=None,
            surface="reminder",
            prompt=prompt,
            completion_policy="turn",
            aux_context=True,
            reuse_existing=False,
            on_created=_record_wake,
        ),
    )
    if not outcome.allowed:
        facts = dict(outcome.facts or {})
        if outcome.decision:
            facts.setdefault("dispatch_policy", outcome.decision)
        message = str(outcome.reason or facts.get("message") or "reminder blocked")
        facts.setdefault("message", message)
        raise governance.ClaimDenied(message, facts)
    return outcome.run


def _daily_review_prompt() -> str:
    from . import roles as roles_service  # 惰性导入避免循环
    return roles_service.DAILY_REVIEW_PROMPT


def _role_has_recent_activity(
        conn: sqlite3.Connection, role_slug: str, cutoff_iso: str) -> bool:
    """角色在 cutoff 之后是否有真实工作痕迹（Run / 活动 / 笔记）。

    自动每日复盘自身的 Run 不算活动：否则每天一次的复盘会让空闲门控
    永远命中。当前仍在运行的 reminder run 也通过 reminder_wakes 排除。
    """
    row = conn.execute(
        "SELECT 1 FROM runs WHERE role_slug=? "
        "AND COALESCE(started_at, ended_at) >= ? "
        "AND COALESCE(prompt, '') <> ? "
        "AND id NOT IN (SELECT run_id FROM reminder_wakes) LIMIT 1",
        (role_slug, cutoff_iso, _daily_review_prompt())).fetchone()
    if row is not None:
        return True
    if conn.execute(
            "SELECT 1 FROM activities a WHERE a.role_slug=? AND a.created_at >= ? "
            "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.id=a.run_id AND r.prompt=?) "
            "AND NOT EXISTS (SELECT 1 FROM reminder_wakes w WHERE w.run_id=a.run_id) LIMIT 1",
            (role_slug, cutoff_iso, _daily_review_prompt())).fetchone() is not None:
        return True
    return conn.execute(
        "SELECT 1 FROM notes WHERE role_slug=? AND "
        "COALESCE(updated_at, created_at) >= ? LIMIT 1",
        (role_slug, cutoff_iso)).fetchone() is not None


def _daily_review_skip_reason(
        conn: sqlite3.Connection, role_slug: str, prompt: str,
        now_utc_dt: datetime) -> str | None:
    """自动每日复盘的跳过原因；None 表示照常触发。

    只门控 prompt 与 ``DAILY_REVIEW_PROMPT`` 完全一致的自动 reminder，
    用户编辑过的自定义文案永不门控。整体开关关闭时同样只推进时间。
    """
    if prompt != _daily_review_prompt():
        return None
    if not bool(getattr(config, "DAILY_REVIEW_ENABLED", True)):
        return "disabled"
    if not bool(getattr(config, "DAILY_REVIEW_ACTIVITY_GATE", True)):
        return None
    hours = float(getattr(
        config, "DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS", 24))
    cutoff = (now_utc_dt - timedelta(hours=hours)).isoformat()
    if _role_has_recent_activity(conn, role_slug, cutoff):
        return None
    return "no_activity"


def _advance_cron(conn: sqlite3.Connection, row, now_dt: datetime) -> None:
    try:
        nxt = next_cron_fire(row["cron_expr"], now_dt)
        conn.execute("UPDATE reminders SET next_fire_at=? WHERE id=?", (nxt, row["id"]))
    except ValueError:
        conn.execute("UPDATE reminders SET status='error' WHERE id=?", (row["id"],))


def fire_due_reminders(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """触发所有到期 reminder，返回触发数量。由治理 tick 每轮调用。"""
    # 调度已经持有写事务，准入层不会替调用方回滚。审计失败时一并撤销运行和计划变更。
    with conn:
        return _fire_due_reminders(conn, now or datetime.now().astimezone())


def _fire_due_reminders(conn: sqlite3.Connection, now_dt: datetime) -> int:
    # 清理异常中断（未走到 turn result）的历史唤醒记录，避免表无限增长。
    # created_at 由 now_iso() 写为 UTC（+00:00）；cutoff 也必须规范到 UTC，
    # 否则本地偏移字符串参与比较会让正时区提前删除、负时区保留过久。
    now_utc_dt = parse_utc(now_dt) or now_utc()
    conn.execute("DELETE FROM reminder_wakes WHERE created_at < ?",
                 ((now_utc_dt - timedelta(days=7)).isoformat(),))
    fired = 0
    rows = conn.execute("SELECT * FROM reminders WHERE status='pending'").fetchall()
    for r in rows:
        due = False
        if r["kind"] == "cron":
            next_at = _parse_iso(r["next_fire_at"])
            due = next_at is not None and next_at <= now_dt
        elif r["kind"] == "at":
            fire_at = _parse_iso(r["fire_at"] or r["next_fire_at"])
            due = fire_at is not None and fire_at <= now_dt
        elif r["kind"] == "when":
            due = _condition_met(conn, r["when_condition"] or "")

        if not due:
            continue

        role = r["role_slug"]
        if not role or conn.execute(
                "SELECT 1 FROM roles WHERE slug=? AND enabled=1", (role,)).fetchone() is None:
            # 条件提醒（如任务完成知识收割）在角色暂不可用时保持 pending；
            # 角色重新启用后下一轮 tick 会自然触发。cron/at 提醒维持 error。
            if r["kind"] != "when":
                conn.execute("UPDATE reminders SET status='error' WHERE id=?", (r["id"],))
            continue
        prompt = r["prompt"] or ""
        skip_reason = (_daily_review_skip_reason(conn, role, prompt, now_utc_dt)
                       if r["kind"] == "cron" else None)
        if skip_reason is not None:
            # #365：空闲/停用时不创建 Run，只推进下次触发并留下审计。
            ledger.emit_audit(
                conn, role_slug=role,
                task_id=None,
                action="reminder.daily_review_skipped",
                payload=jdumps({
                    "reminder_id": r["id"],
                    "reason": skip_reason,
                    "lookback_hours": float(getattr(
                        config, "DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS", 24)),
                }),
                now=now_iso())
            _advance_cron(conn, r, now_dt)
            continue

        from . import governance as governance_service
        try:
            create_reminder_run(conn, role, prompt or "定时提醒",
                                reminder=dict(r), scheduled_at=now_dt)
        except governance_service.ClaimDenied:
            # Concurrency/budget/circuit blocked: leave pending and retry on
            # a later tick without advancing the schedule.
            continue
        fired += 1
    return fired
