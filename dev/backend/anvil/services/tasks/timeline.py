"""Task timeline, comments, mentions and HITL waiting queries (#190).

Append-only activity/timeline views plus the mention helpers the scheduler and
graph use to decide whether a role is still waiting on a human.
"""
from __future__ import annotations

import sqlite3

from ...util import ConflictError, jloads
from .. import ledger, mention_intent
from .query import get


def _clarification_status(conn: sqlite3.Connection, tid: str) -> str | None:
    """Read the task's clarification stage once for legacy mention resolution."""
    row = conn.execute(
        "SELECT clarification_status FROM tasks WHERE id=?", (tid,)).fetchone()
    return row["clarification_status"] if row is not None else None


def _resolve_mention_payload(payload: dict,
                             clarification_status: str | None) -> dict:
    """Add resolved intent/flags/question diagnostic to a human @mention payload.

    Persisted flags win; legacy rows are normalized through the single read-time
    resolver.  ``build_payload`` writes the persisted subset (``reply_required``,
    ``park_run``, ``invalid_question``); ``intent`` and the question-block status
    are read-model-only additions.
    """
    result = mention_intent.resolve(
        payload, clarification_status=clarification_status)
    enriched = mention_intent.build_payload(payload, result)
    enriched["intent"] = result.intent.value
    enriched["question_block"] = result.question_block.status.value
    return enriched


def timeline(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """任务会话时间线：合并 audit（任务动作）与 activities（评论 + 运行事件），按时间排序。

    这是「任务即会话」视图的数据源——多角色围绕一个任务的认领/处理/评论/交接/运行全记录。
    ``@human`` 提及在读取时统一解析意图与 parking 标志，前端不再自行推断。
    """
    clarification_status = _clarification_status(conn, tid)
    out: list[dict] = []
    for r in conn.execute(
        "SELECT id, role_slug, task_id, NULL AS run_id, action AS kind, payload_json, created_at, "
        "NULL AS event_id, NULL AS workflow_id, NULL AS step_id, "
        "NULL AS cycle_key, NULL AS execution_no "
        "FROM audit WHERE task_id=? ORDER BY created_at, id", (tid,)
    ).fetchall():
        out.append(_timeline_row("audit", r))
    for r in conn.execute(
        "SELECT id, role_slug, task_id, run_id, kind, payload_json, created_at, "
        "event_id, workflow_id, step_id, cycle_key, execution_no "
        "FROM activities WHERE task_id=? ORDER BY created_at, id", (tid,)
    ).fetchall():
        out.append(_timeline_row(
            "activity", r, clarification_status=clarification_status))
    out.sort(key=lambda x: (x["ts"], x["key"]))
    return out


def _timeline_row(src: str, r, clarification_status: str | None = None) -> dict:
    payload = jloads(r["payload_json"], {})
    if (src == "activity" and r["kind"] == "mention"
            and payload.get("target") == "human"):
        payload = _resolve_mention_payload(payload, clarification_status)
    return {
        "key": f"{src}-{r['id']}",
        "ts": r["created_at"],
        "kind": r["kind"],
        "role": r["role_slug"],
        "task_id": r["task_id"],
        "run_id": r["run_id"],
        "seq": r["event_id"],
        "workflow_id": r["workflow_id"],
        "step_id": r["step_id"],
        "cycle_key": r["cycle_key"],
        "execution_no": r["execution_no"],
        "payload": payload,
    }


def list_activities(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """任务的评论 / @提及 / 运行迁移事件（与 audit 分离）。"""
    clarification_status = _clarification_status(conn, tid)
    rows = conn.execute(
        "SELECT id, task_id, role_slug, run_id, kind, payload_json, created_at "
        "FROM activities WHERE task_id=? ORDER BY created_at, id", (tid,)
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        payload = jloads(d.pop("payload_json"), {})
        if d["kind"] == "mention" and payload.get("target") == "human":
            payload = _resolve_mention_payload(payload, clarification_status)
        d["payload"] = payload
        out.append(d)
    return out

def comment(conn: sqlite3.Connection, tid: str, role: str, body: str,
            slice_key: str | None = None,
            step_id: str | None = None,
            run_id: str | None = None,
            criteria: dict | None = None) -> dict:
    """记录一条评论；工作步骤内的评论带上 step/run 坐标，供 slice 准则解析。"""
    ledger.emit(
        conn, "message.comment", task_id=tid, slice_key=slice_key,
        step_id=step_id, run_id=run_id,
        actor_type="human" if role == "human" else "role", actor=role,
        payload=({"body": body, "criteria": criteria} if criteria is not None
                 else {"body": body}),
        mirror_activity=True, activity_kind="comment",
        activity_role=role,
    )
    conn.commit()
    return get(conn, tid)

def context_note(conn: sqlite3.Connection, tid: str, role: str, body: str,
                 for_step: str | None = None) -> dict:
    """写入 task-wide、system 作者的备注，供未来 slice/step 的上下文使用。

    普通 comment 会被当前 run 的 slice 作用域限制，且 agent_inbox 会过滤自己发出的
    活动；这里用 role_slug=NULL、slice_key=NULL 的 comment 活动，保证任意未来切片可见，
    同时不产生 mention、不唤醒任何角色。
    """
    t = get(conn, tid)
    if t is None:
        raise LookupError(tid)
    body = (body or "").strip()
    if not body:
        raise ConflictError("note body is required")
    for_step = (for_step or "").strip() or None
    prefix = "系统备注" + (f"（给 {for_step}）" if for_step else "") + "："
    ledger.emit(
        conn, "message.context_note", task_id=tid, slice_key=None,
        actor_type="human" if role == "human" else "system",
        actor=role,
        payload={"body": prefix + body, "author": role, "for_step": for_step},
        mirror_activity=True, activity_kind="comment",
        activity_role=ledger.ACTIVITY_ROLE_NULL,
    )
    conn.commit()
    return get(conn, tid)

def mention(conn: sqlite3.Connection, tid: str, role: str, target: str,
            message: str, slice_key: str | None = None,
            decision_id: str | None = None,
            reply_to: str | None = None,
            step_id: str | None = None,
            run_id: str | None = None,
            clarify: bool = False,
            need_reply: bool = False,
            notify: bool = False,
            park: bool = False,
            decision: bool = False,
            context: mention_intent.MentionContext | str | None = None,
            event: str | None = None,
            question_block: mention_intent.QuestionBlock | None = None,
            reply_required: bool | None = None,
            park_run: bool | None = None) -> dict:
    """向目标（如 `human`）发起 @提及。

    ``@human`` 默认是**仅通知**（不需要回复、不进待办）。调用方用
    ``need_reply``（普通问答）、``decision``（正式拍板）或 ``park``（保持
    run 停住的通知）表达意图；也可传非持久化的 producer ``context`` 或
    ``event`` 让分类器推断。``clarify`` 只作为 payload/UI 上下文，不强制回复。
    分类统一委托给 :mod:`mention_intent`，持久化只是 ``reply_required`` /
    ``park_run`` / ``invalid_question``（以及显式传入的 ``event``）。

    ``decision_id`` 仅用于 slice 级决策请求：时间线 payload 带上它，UI 据此
    渲染问题卡并显示精确的决策编号。``reply_to`` 标记 human 的答复指向哪条决策。
    ``step_id`` 是发送方所在的 slice；旧调用不传时保持 cycle 级时间线。
    ``run_id`` 标识发送方所在的回合，用于同一回合多条 mention 的轮次去重。

    ``reply_required`` / ``park_run`` 是 v1.81 的兼容别名，E4 迁移调用方、
    E5 删除。
    """
    # Deprecated aliases keep old producers working until E4/E5.  An explicit
    # ``park_run=False`` must not be overridden by the default ``park=False``.
    if reply_required is not None:
        need_reply = need_reply or bool(reply_required)
    if park_run is not None:
        park = park or bool(park_run)

    payload: dict = {"target": target, "message": message}
    # Only clarification-stage questions may render as the locked "澄清问题"
    # card; a post-confirmation human question is a normal mention/decision.
    if clarify:
        payload["clarify"] = True
    if decision_id:
        payload["decision_id"] = decision_id
    if reply_to:
        payload["reply_to"] = reply_to
    # ``event`` is a persisted activity event; producer ``context`` never is.
    if event is not None:
        payload["event"] = event
    result = mention_intent.classify(
        target=target, message=message, context=context, event=event,
        need_reply=need_reply, notify=notify, park=park, decision=decision,
        decision_id=decision_id, question_block=question_block)
    payload = mention_intent.build_payload(payload, result)
    ledger.emit(
        conn, "message.mention", task_id=tid, slice_key=slice_key,
        step_id=step_id, run_id=run_id,
        actor_type="human" if role == "human" else "role", actor=role,
        payload=payload,
        mirror_activity=True, activity_kind="mention", activity_role=role,
    )
    conn.commit()
    return get(conn, tid)

def notify_downstream(conn: sqlite3.Connection, tid: str) -> int:
    """任务 done 后，@提及依赖它的下游任务的参与角色，作为「可以开工」的交接信号。"""
    downstream = conn.execute("SELECT task_id FROM task_deps WHERE depends_on=?", (tid,)).fetchall()
    for d in downstream:
        dtid = d["task_id"]
        roles = [x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?", (dtid,)
        )]
        for role in roles:
            mention(conn, dtid, "system", role, f"上游任务 {tid} 已完成，可以开始工作")
    return len(downstream)

def last_mention_index(timeline: list[dict], role: str) -> int | None:
    """该角色在时间线中最后一条「会停住 run」的 @提及下标；没有则 None。

    调度器、graph 节点与 HITL 判断都需要「角色最后一条 @」来区分是否仍在
    等待响应，统一在这里倒序扫描，避免各处重复实现。仅通知且
    ``park_run=false`` 的 mention 不参与等待判定。
    """
    for index in range(len(timeline) - 1, -1, -1):
        event = timeline[index]
        if event.get("kind") != "mention" or event.get("role") != role:
            continue
        if not mention_intent.resolve(event.get("payload") or {}).park_run:
            continue
        return index
    return None

def _mention_scope_sql(slice_key: str | None, step_id: str | None,
                       alias: str = "") -> tuple[list[str], list]:
    """与 ``_in_slice_scope`` / 时间线过滤一致的 mention 作用域条件。

    时间线行里 audit 的 step/slice 始终为 NULL，因此这些条件只约束 activities。
    """
    prefix = f"{alias}." if alias else ""
    cycle_expr = f"{prefix}cycle_key"
    clauses: list[str] = []
    params: list = []
    if step_id:
        clauses.append(f"({prefix}step_id IS NULL OR {prefix}step_id=?)")
        params.append(step_id)
        if slice_key:
            # 没有 step 坐标的历史事件按 cycle/slice 归属过滤。
            clauses.append(
                f"({prefix}step_id IS NOT NULL OR {cycle_expr} IS NULL "
                f"OR {cycle_expr}=?)")
            params.append(slice_key)
    elif slice_key:
        clauses.append(
            f"({cycle_expr} IS NULL OR {cycle_expr}=?)")
        params.append(slice_key)
    else:
        clauses.append(f"{cycle_expr} IS NULL")
    return clauses, params

def last_mention(conn: sqlite3.Connection, task_id: str, role: str, *,
                 slice_key: str | None = None, step_id: str | None = None,
                 since: str | None = None) -> dict | None:
    """该角色最近一条 @提及（有界查询，不再加载整段任务历史）。

    调度 tick 只需要「最后一条 @」即可判断是否仍在等待响应；这里用
    ``ORDER BY created_at DESC, id DESC LIMIT 1`` 只取一行。``slice_key`` /
    ``step_id`` / ``since`` 与 ``timeline`` 的过滤语义保持一致。
    """
    # 仅通知不参与“还在等谁”的判定；legacy 没有 park_run 时保持旧行为。
    # parked_sql() 与读时 resolve 的 parking 语义保持一致。
    clauses = ["task_id=?", "kind='mention'", "role_slug=?",
               f"{mention_intent.parked_sql()} != 0"]
    params: list = [task_id, role]
    scope, scope_params = _mention_scope_sql(slice_key, step_id)
    clauses.extend(scope)
    params.extend(scope_params)
    if since:
        clauses.append("created_at >= ?")
        params.append(since)
    row = conn.execute(
        "SELECT id, role_slug, task_id, run_id, kind, payload_json, created_at, "
        "event_id, workflow_id, step_id, cycle_key, execution_no "
        "FROM activities WHERE " + " AND ".join(clauses) +
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        tuple(params),
    ).fetchone()
    if row is None:
        return None
    entry = _timeline_row("activity", row)
    entry["id"] = row["id"]
    return entry

def _activity_after_sql(alias: str = "") -> str:
    """严格位于给定 activity 之后的行（按时间线的 ``(ts, key)`` 语义）。"""
    prefix = f"{alias}." if alias else ""
    # 时间线 key 是 ``activity-<id>`` 文本；同 created_at 时按该 key 排序。
    return (f"({prefix}created_at > ? OR ({prefix}created_at = ? AND "
            f"('activity-' || {prefix}id) > ?))")

def has_human_event_after(conn: sqlite3.Connection, task_id: str, entry: dict,
                          *, slice_key: str | None = None,
                          step_id: str | None = None) -> bool:
    """mention 之后是否有 human 作者事件（评论/操作），有界 EXISTS 查询。

    与旧 ``timeline`` 全量扫描语义一致：audit 的 key 在相同时间戳下排在
    activity 之后，因此 audit 用 ``created_at >= ts`` 判定为「之后」。
    """
    ts = entry["ts"]
    key = entry["key"]
    clauses = ["task_id=?", "role_slug='human'", _activity_after_sql()]
    params: list = [task_id, ts, ts, key]
    scope, scope_params = _mention_scope_sql(slice_key, step_id)
    clauses.extend(scope)
    params.extend(scope_params)
    if conn.execute(
            "SELECT 1 FROM activities WHERE " + " AND ".join(clauses) +
            " LIMIT 1", tuple(params)).fetchone():
        return True
    if conn.execute(
            "SELECT 1 FROM audit WHERE task_id=? AND role_slug='human' "
            "AND created_at >= ? LIMIT 1", (task_id, ts)).fetchone():
        return True
    return False

def has_mention_after(conn: sqlite3.Connection, task_id: str, entry: dict,
                      *, target: str, from_role: str | None = None,
                      slice_key: str | None = None,
                      step_id: str | None = None) -> bool:
    """mention 之后是否有指向 ``target`` 的 @提及（可选限定发送者）。"""
    ts = entry["ts"]
    key = entry["key"]
    clauses = ["task_id=?", "kind='mention'", _activity_after_sql(),
               "json_extract(payload_json, '$.target')=?"]
    params: list = [task_id, ts, ts, key, target]
    if from_role:
        clauses.append("role_slug=?")
        params.append(from_role)
    scope, scope_params = _mention_scope_sql(slice_key, step_id)
    clauses.extend(scope)
    params.extend(scope_params)
    return conn.execute(
        "SELECT 1 FROM activities WHERE " + " AND ".join(clauses) +
        " LIMIT 1", tuple(params)).fetchone() is not None

def waiting_for_human(conn: sqlite3.Connection, task_id: str | None,
                      role: str, slice_key: str | None = None, *,
                      step_id: str | None = None,
                      since: str | None = None) -> bool:
    """该角色最后一条 @ 是 @human 且之后没有人类回复 → 合法 HITL 等待。

    这是 slice 级决策（``decision_requests``）之前的 legacy 回退，带三个收窄条件：

    - ``step_id``：只作用于该 slice（``workflow_steps.step_id``）。没有 step 坐标
      的旧事件仍按 ``slice_key``（旧 cycle）归属，避免跨 cycle 误判。
    - ``since``：只考虑该时间点（通常是当前 run 的 ``started_at``）之后的提及；
      已被新一次执行取代的旧等待等价于取消。
    - 带 ``decision_id`` 的提及由新决策路径的状态决定（pending 阻塞、answered/
      cancelled 放行），不进入旧启发式；新路径优先。
    """
    if not task_id:
        return False
    last = last_mention(
        conn, task_id, role, slice_key=slice_key, step_id=step_id, since=since)
    if last is None:
        return False
    payload = last.get("payload") or {}
    # last_mention 已按 parking 语义过滤；显式 ``park_run=false`` 的提及不是等待。
    # Legacy 纯文本 @human 没有标志，读时归一为 parked，故意保留旧 run 的挂起，
    # 避免升级后调度器自动恢复仍在等人工的旧 planner run。
    if not mention_intent.resolve(payload).park_run:
        return False
    # 新 slice 级决策路径优先：决策提及不参与旧启发式。
    if payload.get("decision_id"):
        return False
    if payload.get("target") != "human":
        return False
    # 人类评论/mention 都视为已回应；保持与旧看门狗行为一致。
    if has_human_event_after(
            conn, task_id, last, slice_key=slice_key, step_id=step_id):
        return False
    # @human 之后又有角色 @ 回本角色：这是新的工作请求，不是单纯等人工。
    # 否则一条“无异议不用回复”的知会会永久压住后续 mention run 的自动恢复。
    if has_mention_after(
            conn, task_id, last, target=role,
            slice_key=slice_key, step_id=step_id):
        return False
    return True

def timeline_events(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """timeline 的别名；避免调用方为了一个判断反复拼 audit/activities。"""
    return timeline(conn, tid)
