"""Inbox 聚合（信息架构重构）：四类人机决策点的统一只读入口。

条目只在这里聚合；操作复用现有端点（task review / board approve / lessons / proposals）。
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..util import jloads, now_iso, seconds_since
from . import memory as memory_service, mention_intent, mention_lifecycle

# 系统伪发送者：workflow 引擎/系统通知不是真实 Agent 角色。
SYSTEM_SENDERS = {"workflow": "工作流引擎", "system": "系统"}


def _actor_kind(actor: str | None) -> str:
    """收件箱展示用的触发者类别：system / human / agent。"""
    if (actor or "") in SYSTEM_SENDERS:
        return "system"
    if actor == "human":
        return "human"
    return "agent"


def _attach_task_titles(conn: sqlite3.Connection, items: list[dict]) -> None:
    """补齐条目的任务名。

    多数 collector 只带 ``task_id``；收件箱需要直接显示“来自哪个任务”，
    所以统一在聚合末尾一次查询，避免改动 12 个 collector 的 SQL。
    lesson 没有 task_id，但有 ``meta.source_task``，同样解析标题。
    """
    ids: set[str] = set()
    for item in items:
        if item.get("task_id"):
            ids.add(str(item["task_id"]))
        source_task = (item.get("meta") or {}).get("source_task")
        if source_task:
            ids.add(str(source_task))
    titles: dict[str, str] = {}
    pending = list(ids)
    for start in range(0, len(pending), 500):
        chunk = pending[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"SELECT id, title FROM tasks WHERE id IN ({placeholders})", chunk):
            titles[row["id"]] = row["title"]
    for item in items:
        task_id = item.get("task_id")
        source_task = (item.get("meta") or {}).get("source_task")
        title = titles.get(str(task_id)) if task_id else (
            titles.get(str(source_task)) if source_task else None)
        item["task_title"] = title
        meta = item.get("meta")
        if meta is not None and source_task:
            meta["source_task_title"] = titles.get(str(source_task))


def _acknowledged_ids(conn: sqlite3.Connection) -> set[str]:
    try:
        return {str(r["item_id"]) for r in conn.execute(
            "SELECT item_id FROM inbox_acknowledgements")}
    except sqlite3.OperationalError:
        # 旧库尚未执行 ensure_inbox_ack 时按“没有已阅”处理。
        return set()


def _record_acknowledgement(conn: sqlite3.Connection, item_id: str,
                            actor: str) -> None:
    conn.execute(
        "INSERT INTO inbox_acknowledgements (item_id, acknowledged_by, acknowledged_at) "
        "VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
        "acknowledged_by=excluded.acknowledged_by, "
        "acknowledged_at=excluded.acknowledged_at",
        (item_id, actor or "human", now_iso()))


def _adapter_enabled() -> bool:
    """HumanTodo adapter needs both the inbox switch and persistence."""
    return bool(getattr(config, "HUMAN_TODO_INBOX", False)
                and getattr(config, "HUMAN_TODO_WRITE", False))


def _todo_source(todo) -> str:
    context = todo.context if isinstance(todo.context, dict) else {}
    source = context.get("source")
    if source:
        return str(source)
    provenance = str(todo.provenance or "")
    return provenance.split(":", 1)[1] if ":" in provenance else ""


# Source -> legacy inbox ``kind`` so existing UI partitions keep working.
_TODO_SOURCE_KINDS = {
    "slice_decision": "slice_decision",
    "decision": "decision",
    "acceptance": "decision",
    "gate": "gate",
    "rework_escalation": "gate",
    "finding": "finding",
    "finding_board": "finding",
    "board_draft": "draft",
    "task_review": "review",
    "delegation": "delegation",
    "clarification": "clarification",
    "lesson": "lesson",
    "proposal": "proposal",
    "action": "action",
    "rsi_candidate": "rsi_candidate",
    "runtime_proposal": "runtime_proposal",
    "poc_job": "poc_job",
    "mention_reply": "mention",
    "notice": "notification",
}


def _todo_item_id(todo) -> str:
    source = _todo_source(todo)
    object_id = str(todo.object_id)
    if source == "task_review":
        return f"review:{object_id}"
    if source == "delegation":
        return f"delegation:{object_id}"
    if source == "lesson":
        return f"lesson:{object_id}"
    if source == "proposal":
        return f"proposal:{object_id}"
    if source == "action":
        return f"action:{object_id}"
    if source == "rsi_candidate":
        return f"rsi_candidate:{object_id}"
    if source == "runtime_proposal":
        return f"runtime_proposal:{object_id}"
    if source == "poc_job":
        return f"poc_job:{object_id}"
    if source in ("gate", "rework_escalation"):
        return f"gate:{object_id}"
    if source in ("decision", "acceptance"):
        return f"decision:{object_id}"
    if source == "slice_decision":
        return f"slice_decision:{object_id}"
    if source == "board_draft":
        return f"draft:{object_id}"
    if source == "finding_board":
        return f"finding:{object_id}"
    if source == "finding":
        return f"finding_item:{object_id}"
    if source == "clarification":
        return f"clarification:{object_id}"
    if source == "mention_reply":
        return f"mention:{todo.task_id}:{object_id}"
    if source == "notice":
        return f"notification:{todo.task_id}:{object_id}"
    return f"{todo.kind.value}:{todo.id}"


def _finding_evidence(conn: sqlite3.Connection, finding_id: str) -> list[dict]:
    try:
        row = conn.execute(
            "SELECT evidence_json FROM task_findings WHERE id=?",
            (str(finding_id),)).fetchone()
    except sqlite3.OperationalError:
        return []
    if row is None:
        return []
    return [entry for entry in jloads(row["evidence_json"] or "[]", [])
            if isinstance(entry, dict)]


def _mention_payload(conn: sqlite3.Connection, activity_id: str) -> dict:
    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE id=?",
            (str(activity_id),)).fetchone()
    except sqlite3.OperationalError:
        return {}
    if row is None:
        return {}
    payload = jloads(row["payload_json"] or "{}", {})
    return payload if isinstance(payload, dict) else {}


def _mention_evidence(conn: sqlite3.Connection, activity_id: str) -> list[dict]:
    payload = _mention_payload(conn, activity_id)
    refs = payload.get("evidence")
    return [entry for entry in (refs or []) if isinstance(entry, dict)]


def _packet_evidence(conn: sqlite3.Connection, object_id: str) -> list[dict]:
    """Evidence recorded on the latest gate packet of a workflow step."""
    workflow_id, _, step_id = str(object_id).partition(":")
    if not workflow_id or not step_id:
        return []
    try:
        row = conn.execute(
            "SELECT evidence_json FROM gate_packets WHERE workflow_id=? "
            "AND step_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (workflow_id, step_id)).fetchone()
    except sqlite3.OperationalError:
        return []
    if row is None:
        return []
    return [entry for entry in jloads(row["evidence_json"] or "[]", [])
            if isinstance(entry, dict)]


def _todo_evidence(conn: sqlite3.Connection, todo, context: dict) -> list[dict]:
    """Evidence the human can inspect without leaving the card.

    Prefer the todo's own refs, then the producer context, then the source
    object (finding evidence / mention payload evidence). Read-only and
    bounded; never fetched from an external system here.
    """
    refs = [dict(item) for item in todo.evidence_refs if isinstance(item, dict)]
    if refs:
        return refs[:20]
    from_context = context.get("evidence_refs") or context.get("evidence")
    if isinstance(from_context, list):
        refs = [item for item in from_context if isinstance(item, dict)]
    if not refs and todo.object_type == "finding":
        refs = _finding_evidence(conn, todo.object_id)
    if not refs and todo.object_type == "mention":
        refs = _mention_evidence(conn, todo.object_id)
    if not refs and todo.object_type == "workflow_step":
        refs = _packet_evidence(conn, todo.object_id)
    return refs[:20]


def _todo_history(context: dict) -> list[dict]:
    """Small folded history (last rejections/events), newest last."""
    recent = context.get("recent_rejections")
    if isinstance(recent, list) and recent:
        return [
            {"at": item.get("at"), "actor": item.get("actor"),
             "text": str(item.get("feedback") or "")[:240]}
            for item in recent[-3:] if isinstance(item, dict)
        ][-3:]
    history = context.get("history")
    if isinstance(history, list):
        return [item for item in history[-3:] if isinstance(item, dict)]
    return []


def _todo_recommended_default(context: dict) -> str | None:
    recommendation = context.get("recommendation")
    if isinstance(recommendation, dict):
        for key in ("recommended_default", "action", "recommended_action"):
            if recommendation.get(key):
                return str(recommendation[key])
    for key in ("recommended_default", "recommended_action"):
        if context.get(key):
            return str(context[key])
    return None


def _todo_item(conn: sqlite3.Connection, todo) -> dict:
    """Map a HumanTodo onto the additive InboxItemOut shape."""
    context = todo.context if isinstance(todo.context, dict) else {}
    source = _todo_source(todo)
    sender = context.get("role_slug") or context.get("sender")
    meta = {key: value for key, value in context.items() if key != "source"}
    meta.update({
        "todo_id": todo.id,
        "todo_kind": todo.kind.value,
        "object_type": todo.object_type,
        "object_id": todo.object_id,
        "action": todo.action,
        "blocking": todo.blocking,
        "expected_action": todo.expected_action,
    })
    if todo.object_type == "mention":
        # Read-model display flags come from the mention payload; they are not
        # copied into the todo context (that would fork the intent source).
        payload = _mention_payload(conn, todo.object_id)
        for key in ("reply_required", "park_run", "invalid_question"):
            if key in payload:
                meta.setdefault(key, payload[key])
    detail = (context.get("detail") or context.get("question")
              or context.get("message") or todo.expected_action or "")
    return {
        "id": _todo_item_id(todo),
        "kind": _TODO_SOURCE_KINDS.get(source, todo.kind.value),
        "title": todo.title,
        "detail": detail,
        "task_id": todo.task_id,
        "created_at": todo.created_at,
        "actor": sender,
        "actor_kind": _actor_kind(sender),
        "role_slug": context.get("role_slug"),
        "meta": meta,
        "todo_id": todo.id,
        "todo_kind": todo.kind.value,
        "object_type": todo.object_type,
        "object_id": todo.object_id,
        "action": todo.action,
        "blocking": todo.blocking,
        "due_at": todo.due_at,
        "expected_action": todo.expected_action,
        "evidence_refs": _todo_evidence(conn, todo, context),
        "recommended_default": _todo_recommended_default(context),
        "history": _todo_history(context),
    }


def _collect_from_todos(conn: sqlite3.Connection) -> dict:
    """Adapter: L1+L2 in the main list, L4 in the notice area, L3 excluded.

    Read-only with respect to ``human_todos``: materialization happens in the
    scheduler's ``reconcile.human_todo_sync`` phase, so a GET never writes,
    commits, or races a concurrent request.
    """
    from . import human_todos

    todos = human_todos.list_open(
        conn, kinds=["l1_gate", "l2_request", "l4_notice"])
    items = [_todo_item(conn, todo) for todo in todos]
    _attach_task_titles(conn, items)
    items.sort(key=lambda item: item["created_at"] or "", reverse=True)
    notice_count = sum(1 for item in items if item["todo_kind"] == "l4_notice")
    count = sum(1 for item in items
                if item["todo_kind"] in ("l1_gate", "l2_request")
                and item["blocking"])
    return {"count": count, "notice_count": notice_count, "items": items}


def _todo_for_ack(conn: sqlite3.Connection, item_id: str, todo_id: str):
    from . import human_todos

    if todo_id:
        todo = human_todos.get(conn, todo_id)
        if todo is not None:
            return todo
    if item_id:
        todo = human_todos.get(conn, item_id)
        if todo is not None:
            return todo
        for candidate in human_todos.list_open(conn):
            if _todo_item_id(candidate) == item_id:
                return candidate
    return None


def _ack_human_delivery(conn: sqlite3.Connection, *, item_id: str,
                        todo, actor: str) -> None:
    """Write an inbox acknowledgement back to the human mention delivery.

    Only the human delivery moves (``read``); the role deliveries of the same
    message keep their own unread state.
    """
    from . import mentions

    activity_id = None
    if todo is not None and str(todo.object_type) == "mention":
        activity_id = str(todo.object_id)
    elif item_id.startswith("notification:"):
        activity_id = item_id.rsplit(":", 1)[-1]
    if not activity_id:
        return
    try:
        mentions.mark_human(
            conn, int(activity_id), mentions.READ, by=actor or "human")
    except (TypeError, ValueError):
        return


def acknowledge(conn: sqlite3.Connection, item_id: str, actor: str, *,
                todo_id: str | None = None) -> None:
    """人工确认一条仅通知条目已阅。

    With the HumanTodo adapter on, this resolves an ``l4_notice`` todo; L1/L2
    todos reject the ack (they resolve through their business action). Without
    the adapter the legacy ``notification:`` prefix rule is unchanged.
    """
    item_id = str(item_id or "").strip()
    todo_id = str(todo_id or "").strip()
    if _adapter_enabled():
        todo = _todo_for_ack(conn, item_id, todo_id)
        if todo is not None:
            from . import human_todos

            human_todos.ack(conn, todo.id, by=actor or "human")
            legacy_id = _todo_item_id(todo)
            _ack_human_delivery(conn, item_id=legacy_id, todo=todo, actor=actor)
            if legacy_id.startswith("notification:"):
                # Keep the legacy predicate/table in sync so a later fallback
                # to the old collectors does not resurrect the notice.
                _record_acknowledgement(conn, legacy_id, actor)
            conn.commit()
            return
    if not item_id.startswith("notification:"):
        raise ValueError("only notification items can be acknowledged")
    _ack_human_delivery(conn, item_id=item_id, todo=None, actor=actor)
    _record_acknowledgement(conn, item_id, actor)
    conn.commit()


def collect(conn: sqlite3.Connection) -> dict:
    """聚合待人类处理条目：review / mention / draft / lesson / proposal，created_at 倒序。

    ``count`` 只统计真正需要人类动作的条目；仅通知条目计入 ``notice_count``，
    但仍出现在 ``items`` 中，交给收件箱的「通知」分区展示和手动「已阅」。

    With ``HUMAN_TODO_INBOX`` and ``HUMAN_TODO_WRITE`` both on, the main view
    is an adapter over ``human_todos`` (L1+L2) with L4 in the notice area. When
    writes are off the legacy collectors remain the source of truth.
    """
    if _adapter_enabled():
        return _collect_from_todos(conn)

    items: list[dict] = []
    items.extend(_reviews(conn))
    items.extend(_delegations(conn))
    items.extend(_delegation_requests(conn))
    items.extend(_mentions(conn))
    items.extend(_slice_decisions(conn))
    items.extend(_drafts(conn))
    items.extend(_lessons(conn))
    items.extend(_proposals(conn))
    items.extend(_workflow_gates(conn))
    items.extend(_workflow_decisions(conn))
    items.extend(_action_cards(conn))
    items.extend(_blocked_delegations(conn))
    items.extend(_finding_boards(conn))
    items.extend(_rsi_candidates(conn))
    items.extend(_runtime_proposals(conn))
    items.extend(_poc_approvals(conn))
    _attach_task_titles(conn, items)
    items.sort(key=lambda i: i["created_at"] or "", reverse=True)
    notice_count = sum(1 for i in items if i["kind"] == "notification")
    return {
        "count": len(items) - notice_count,
        "notice_count": notice_count,
        "items": items,
    }


def _reviews(conn: sqlite3.Connection) -> list[dict]:
    from . import human_wait

    # H6: only a completed board with *gating* submitted findings suppresses the
    # final-review card; low/info findings are batch-coverable and must not hide
    # the task's real next action.
    board_blocked = {str(item["task_id"])
                     for item in human_wait.completed_boards_with_submitted_findings(
                         conn, task_statuses=("in_review",))}
    out = []
    for r in conn.execute(
        """SELECT t.id, t.title, t.updated_at FROM tasks t
            WHERE t.status='in_review'
              AND COALESCE(t.type,'')!='delegation'
            ORDER BY t.updated_at"""
    ).fetchall():
        if str(r["id"]) in board_blocked:
            continue
        roles = [x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_role_claims WHERE task_id=? AND status IN ('submitted','approved')",
            (r["id"],),
        )]
        detail = "、".join(roles) + " 已提交 · 等你通过或驳回" if roles else "等你通过或驳回"
        out.append({
            "id": f"review:{r['id']}", "kind": "review", "title": r["title"],
            "detail": detail, "task_id": r["id"], "created_at": r["updated_at"],
            "actor": "、".join(roles) if roles else None,
            "actor_kind": "agent",
            "meta": {"roles": roles},
        })
    return out


def _delegations(conn: sqlite3.Connection) -> list[dict]:
    """委派待验收：子任务 in_review、父任务仍活跃。"""
    out = []
    rows = conn.execute(
        """SELECT t.id, t.title, t.updated_at, t.type, t.status,
                  t.parent_id, t.parent_step_id, t.parent_workflow_id,
                  t.created_by, t.assignee, t.artifact_step_id,
                  t.blocking_step_id, t.reason, ws.title AS step_title
             FROM tasks t
             JOIN tasks p ON p.id=t.parent_id
             LEFT JOIN workflow_steps ws ON ws.workflow_id=t.parent_workflow_id
                  AND ws.step_id=t.parent_step_id
            WHERE t.type='delegation' AND t.status='in_review'
              AND p.status NOT IN ('done','closed')
            ORDER BY t.updated_at"""
    ).fetchall()
    from . import child_handoff
    for r in rows:
        if not child_handoff.route(conn, dict(r)).is_human:
            continue
        step = r["step_title"] or r["parent_step_id"] or "-"
        owner = r["assignee"] or "负责人"
        out.append({
            "id": f"delegation:{r['id']}", "kind": "delegation",
            "title": f"委派待验收：{r['title']}",
            "detail": f"父步骤 {step} · {owner} 已提交 · 等你通过或打回",
            "task_id": r["id"], "created_at": r["updated_at"],
            "actor": r["assignee"],
            "actor_kind": "agent",
            "meta": {"parent_id": r["parent_id"],
                     "parent_step_id": r["parent_step_id"],
                     "step_title": r["step_title"],
                     "artifact_step_id": r["artifact_step_id"],
                     "blocking_step_id": r["blocking_step_id"],
                     "reason": r["reason"],
                     "assignee": r["assignee"],
                     "created_by": r["created_by"]},
        })
    return out


def _delegation_requests(conn: sqlite3.Connection) -> list[dict]:
    """待创建的结构化委派请求：PM 已登记意图，父 step 角色尚未消费（#37）。

    请求不是 delegation，不写 tasks 行；这里把它显示成待办，避免「已经
    发起委派」与「父 step 还没创建」之间出现黑箱。
    """
    from . import delegation_lineage

    out = []
    rows = conn.execute(
        """SELECT r.*, t.title AS task_title, ws.title AS parent_step_title
             FROM delegation_requests r
             JOIN tasks t ON t.id=r.task_id
             LEFT JOIN workflow_steps ws
               ON ws.workflow_id=r.workflow_id AND ws.step_id=r.parent_step_id
            WHERE r.status='pending' AND t.status NOT IN ('done','closed')
            ORDER BY r.created_at"""
    ).fetchall()
    for r in rows:
        lineage = delegation_lineage.lineage_label(
            r["artifact_step_id"], r["blocking_step_id"])
        step = r["parent_step_title"] or r["parent_step_id"] or "-"
        title = r["title"] or f"修复 {r['artifact_step_id'] or '产物'}"
        detail = f"父步骤 {step} · 待 {r['assignee']} 创建"
        if lineage:
            detail += f" · {lineage}"
        out.append({
            "id": f"delegation_request:{r['id']}",
            "kind": "delegation_request",
            "title": f"待创建委派：{title}",
            "detail": detail,
            "task_id": r["task_id"],
            "created_at": r["created_at"],
            "actor": r["assignee"],
            "actor_kind": "agent",
            "meta": {
                "request_id": r["id"],
                "status": r["status"],
                "workflow_id": r["workflow_id"],
                "parent_step_id": r["parent_step_id"],
                "step_title": r["parent_step_title"],
                "assignee": r["assignee"],
                "artifact_step_id": r["artifact_step_id"],
                "blocking_step_id": r["blocking_step_id"],
                "lineage": lineage,
                "reason": r["reason"],
                "requested_by": r["requested_by"],
                "due_at": r["due_at"],
            },
        })
    return out


def _mention_display(r: sqlite3.Row, msg: str) -> tuple[str, str, str]:
    from . import slice_criteria
    sender = r["role_slug"] or "human"
    who = SYSTEM_SENDERS.get(sender, sender)
    display_msg = (slice_criteria.strip_block(msg)
                   or "（已记录本 slice 准则）")
    return sender, who, display_msg


def _mentions(conn: sqlite3.Connection) -> list[dict]:
    """@human 提及：待回复与仅通知分开聚合，各按 (任务, 发送角色) 取最新一条。

    - ``kind="mention"``：需要人类回复/决策；沿用原 HITL 生命周期。
    - ``kind="notification"``：默认仅通知；不进 ``count``，可在收件箱手动「已阅」。

    任务进入 in_review 后，最终评审/问题板条目已经是该任务唯一的可执行待办；
    此后的 @human 评价/交付件说明保留在任务时间线，但不再单独生成收件箱条目。
    """
    rows = conn.execute(
        """SELECT a.id AS aid, a.task_id, a.role_slug, a.payload_json, a.created_at,
                  t.title, t.status AS task_status, t.clarification_status,
                  d.state AS delivery_state
             FROM activities a JOIN tasks t ON t.id = a.task_id
             LEFT JOIN mention_deliveries d
                    ON d.activity_id = a.id AND d.role_slug = 'human'
            WHERE a.kind='mention'
              AND (d.id IS NOT NULL
                   OR json_extract(a.payload_json, '$.target')='human')
            ORDER BY a.id"""
    ).fetchall()
    latest_reply: dict[tuple[str, str], sqlite3.Row] = {}
    latest_notice: dict[tuple[str, str], sqlite3.Row] = {}
    for r in rows:
        p = jloads(r["payload_json"], {})
        # slice 级决策由 _slice_decisions 专门列条目。
        if p.get("decision_id"):
            continue
        msg = str(p.get("message", ""))
        key = (r["task_id"], r["role_slug"] or "")
        resolved = mention_intent.resolve(
            p, msg, clarification_status=r["clarification_status"])
        if resolved.reply_required:
            latest_reply[key] = r
        else:
            latest_notice[key] = r

    acked = _acknowledged_ids(conn)
    out: list[dict] = []

    for (tid, _sender), r in latest_reply.items():
        p = jloads(r["payload_json"], {})
        msg = str(p.get("message", ""))
        # 单一生命周期判定：直接回应，或已被终态/归档/事件清除抑制。
        lc = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(r["aid"]), task_scoped=True)
        if lc.responded or lc.state is mention_lifecycle.MentionState.SUPPRESSED:
            continue
        # in_review 由 review/finding 条目统一承载。
        if r["task_status"] == "in_review":
            continue
        sender, who, display_msg = _mention_display(r, msg)
        is_system = sender in SYSTEM_SENDERS
        needs_brief_confirm = (
            r["clarification_status"] == "in_progress"
            and "简报卡" in msg
            and ("确认" in msg or "跳过" in msg)
        )
        detail = ("系统通知，请处理" if is_system
                  else "请在任务简报卡确认或跳过" if needs_brief_confirm
                  else "需要你回复后 agent 才继续")
        resolved = mention_intent.resolve(
            p, msg, clarification_status=r["clarification_status"])
        meta: dict = {
            "activity_id": str(r["aid"]),
            "sender": sender,
            "message": display_msg,
            "event": p.get("event"),
            "reply_required": resolved.reply_required,
        }
        if resolved.invalid_question:
            meta["invalid_question"] = resolved.invalid_question
        if needs_brief_confirm:
            meta["action_hint"] = "confirm_brief"
        out.append({
            "id": f"mention:{tid}:{r['aid']}", "kind": "mention",
            "title": f"{who}：{display_msg}",
            "detail": detail,
            "task_id": tid,
            "created_at": r["created_at"],
            "actor": who,
            "actor_kind": _actor_kind(sender),
            "meta": meta,
        })

    for (tid, _sender), r in latest_notice.items():
        p = jloads(r["payload_json"], {})
        msg = str(p.get("message", ""))
        item_id = f"notification:{tid}:{r['aid']}"
        if item_id in acked:
            continue
        # 通知分支只应用直接回应与终态/归档/简报确认；
        # step/role 事件清除是 reply 分支专属（保持旧行为）。
        lc = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(r["aid"]), task_scoped=True)
        if lc.responded or lc.reason in (
                mention_lifecycle.WITHDRAWN, mention_lifecycle.TERMINAL,
                mention_lifecycle.ARCHIVED, mention_lifecycle.BRIEF_CONFIRMED):
            continue
        if r["task_status"] == "in_review":
            continue
        sender, who, display_msg = _mention_display(r, msg)
        is_system = sender in SYSTEM_SENDERS
        resolved = mention_intent.resolve(
            p, msg, clarification_status=r["clarification_status"])
        meta = {
            "activity_id": str(r["aid"]),
            "sender": sender,
            "message": display_msg,
            "event": p.get("event"),
            "reply_required": resolved.reply_required,
            "notification": True,
        }
        if resolved.invalid_question:
            meta["invalid_question"] = resolved.invalid_question
        out.append({
            "id": item_id, "kind": "notification",
            "title": f"{who}：{display_msg}",
            "detail": "系统通知，仅告知" if is_system else "仅通知，无需回复",
            "task_id": tid,
            "created_at": r["created_at"],
            "actor": who,
            "actor_kind": _actor_kind(sender),
            "meta": meta,
        })
    return out


def _drafts(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute(
        """SELECT d.id, d.goal, d.tree_json, d.created_by, d.source_task,
                  d.created_at, d.kind
             FROM board_drafts d
             LEFT JOIN tasks t ON t.id = d.source_task
            WHERE d.status='pending'
              AND (d.source_task IS NULL
                   OR (t.id IS NOT NULL AND t.status NOT IN ('done','closed')
                       AND t.archived_at IS NULL))
            ORDER BY d.created_at"""
    ).fetchall():
        tree = jloads(r["tree_json"], {})
        kind = r["kind"] or "tasks"
        meta: dict = {"draft_kind": kind, "created_by": r["created_by"]}
        raw_repos = tree.get("knowledge_repos") or []
        meta["tags"] = tree.get("tags") or []
        meta["knowledge_repos"] = [
            {"repo": x.get("repo") or x.get("name") or str(x),
             "reason": x.get("reason") if isinstance(x, dict) else None}
            for x in raw_repos if isinstance(x, (str, dict))
        ]
        if r["source_task"]:
            row = conn.execute(
                "SELECT knowledge_repos_locked FROM tasks WHERE id=?",
                (r["source_task"],)).fetchone()
            meta["binding_locked"] = bool(row and row["knowledge_repos_locked"])
            running = conn.execute(
                "SELECT id, execution_no FROM workflows "
                "WHERE task_id=? AND status='running' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (r["source_task"],),
            ).fetchone()
            meta["running_workflow"] = bool(running)
            meta["running_workflow_id"] = running["id"] if running else None
            meta["running_execution_no"] = running["execution_no"] if running else None
        if kind == "role_suggestion":
            from . import board as board_service
            from . import roles as roles_service
            roles = tree.get("suggested_roles") or tree.get("roles") or []
            missing = tree.get("missing_capabilities") or []
            mode = board_service.role_suggestion_apply_mode(tree)
            requested = tree.get("requested_assignees") or [
                x.get("slug") for x in roles if isinstance(x, dict) and x.get("slug")]
            requested = [str(x) for x in requested if str(x).strip()]
            bound = {x["role_slug"] for x in conn.execute(
                "SELECT role_slug FROM task_assignees WHERE task_id=?",
                (r["source_task"],))} if r["source_task"] else set()
            running_id, running_roles = (board_service.running_workflow_roles(
                conn, r["source_task"]) if r["source_task"] else (None, set()))
            covered = set(requested) <= running_roles if running_id else None
            if mode == board_service.ROLE_SUGGESTION_AUTHORIZE:
                detail = (f"by {r['created_by']} · 授权制：请求 {len(requested)} 个角色"
                          " · 批准后由规划者创建/绑定")
                title = f"角色追加授权 — {r['goal']}"
            else:
                detail = f"by {r['created_by']} · 建议 {len(roles)} 个角色"
                title = f"角色建议 — {r['goal']}"
            if missing:
                detail += " · 缺失能力：" + "、".join(str(x) for x in missing[:6])
            meta.update({
                "assessment": tree.get("assessment") or "",
                "missing_capabilities": missing,
                "apply_mode": mode,
                "requested_assignees": requested,
                "already_bound": [slug for slug in requested if slug in bound],
                "covered_by_running_workflow": covered,
                "suggested_roles": [
                    {"slug": x.get("slug"), "display_name": x.get("display_name"),
                     "description": x.get("description"),
                     "exists": roles_service.get(conn, str(x.get("slug") or "")) is not None,
                     "bound": str(x.get("slug") or "") in bound}
                    for x in roles if isinstance(x, dict)
                ],
            })
        elif kind == "workflow_revision":
            from . import board as board_service
            impact = tree.get("impact") or {}
            detail = f"by {r['created_by']} · {impact.get('summary') or '增量修订'}"
            meta["workflow_revision"] = {
                "draft_id": r["id"],
                "base_workflow_id": tree.get("base_workflow_id"),
                "impact": impact,
            }
            if r["source_task"]:
                meta["role_suggestion_blockers"] = board_service.role_suggestion_blockers(
                    conn, r["source_task"], include_unconsumed=False)
            title = f"工作流修订 — {r['goal']}"
        elif kind == "workflow":
            from . import board as board_service
            n = len(tree.get("steps") or [])
            detail = f"by {r['created_by']} · {n} 个步骤 · 批准后按依赖自动派发"
            meta["step_count"] = n
            if r["source_task"]:
                meta["role_suggestion_blockers"] = board_service.role_suggestion_blockers(
                    conn, r["source_task"], include_unconsumed=True)
            title = f"工作流草案 — {r['goal']}"
        else:
            n = len(tree.get("children") or [])
            detail = f"by {r['created_by']} · {n} 个子任务 · 批准后按依赖自动派发"
            title = f"工作流草案 — {r['goal']}"
        out.append({
            "id": f"draft:{r['id']}", "kind": "draft", "title": title,
            "detail": detail, "task_id": r["source_task"], "created_at": r["created_at"],
            "actor": r["created_by"],
            "actor_kind": "agent",
            "meta": meta,
        })
    return out


def _action_cards(conn: sqlite3.Connection) -> list[dict]:
    """Agent 准备的危险/管理操作：等待自然人一键执行或拒绝。"""
    from . import actions as actions_service

    out = []
    for c in actions_service.pending_for_inbox(conn):
        out.append({
            "id": f"action:{c['id']}", "kind": "action",
            "title": f"操作申请：{c['label']}",
            "detail": f"by {c['role_slug']} · 任务 {c['task_id']}"
                      + (f" · {c['reason'][:50]}" if c.get("reason") else ""),
            "task_id": c["task_id"], "created_at": c["created_at"],
            "actor": c["role_slug"],
            "actor_kind": "agent",
            "meta": {"role_slug": c["role_slug"], "reason": c.get("reason")},
        })
    return out


def _slice_decisions(conn: sqlite3.Connection) -> list[dict]:
    """Slice 级 pending 决策：按 slice 列条目，meta 带 cycle/loop 供分组。

    与正式 gate/decision packet 同列一个收件箱；答复或取消后不再出现。
    """
    from . import human_wait

    out = []
    for d in human_wait.pending_slice_decisions(conn):
        questions = d.get("questions") or []
        first = questions[0].get("text") if questions else ""
        detail = first or f"{d.get('role_slug') or '角色'} 已在该块发起人工决策，等待你答复"
        out.append({
            "id": f"slice_decision:{d['id']}",
            "kind": "slice_decision",
            "title": f"待决策：{d.get('slice_title') or d['slice_id']}",
            "detail": detail,
            "task_id": d["task_id"],
            "created_at": d["created_at"],
            "actor": d.get("role_slug"),
            "actor_kind": "agent",
            "meta": {
                "decision_id": d["id"],
                "workflow_id": d["workflow_id"],
                "slice_id": d["slice_id"],
                "cycle_key": d.get("cycle_key"),
                "loop_item_id": d.get("loop_item_id"),
                # 分组键：loop 聚合优先，否则按 cycle。
                "group": (d.get("loop_item_id")
                          or d.get("cycle_key") or d["slice_id"]),
                "role_slug": d.get("role_slug"),
                "question_count": len(questions),
                "state": d["state"],
            },
        })
    return out


def _blocked_delegations(conn: sqlite3.Connection) -> list[dict]:
    """委派被治理闸门阻塞且已超过告警阈值：可见，不只是 audit 事件。"""
    out = []
    rows = conn.execute(
        """SELECT s.task_id, s.reason, s.first_seen_at, t.title, t.parent_id,
                  t.parent_step_id, ws.title AS step_title
             FROM task_starvation s
             JOIN tasks t ON t.id=s.task_id
             LEFT JOIN workflow_steps ws ON ws.workflow_id=t.parent_workflow_id
                  AND ws.step_id=t.parent_step_id
            WHERE t.type='delegation' AND t.status NOT IN ('done','closed')
              AND s.alerted_at IS NOT NULL
            ORDER BY s.first_seen_at"""
    ).fetchall()
    for r in rows:
        step = r["step_title"] or r["parent_step_id"] or "-"
        out.append({
            "id": f"governance_block:{r['task_id']}", "kind": "governance_block",
            "title": f"委派被治理阻塞：{r['title']}",
            "detail": f"父步骤 {step} 等待 · {r['reason']}",
            "task_id": r["task_id"], "created_at": r["first_seen_at"],
            "meta": {"reason": r["reason"], "parent_id": r["parent_id"],
                     "parent_step_id": r["parent_step_id"]},
        })
    return out


def _workflow_gates(conn: sqlite3.Connection) -> list[dict]:
    """工作流 gate 步骤：角色已提交，等待自然人审核。"""
    from . import human_wait

    from . import reviews as review_service

    out = []
    # Detection is owned by the shared predicate; the kind scope preserves the
    # existing inbox behaviour (decision steps render in their own category).
    for r in human_wait.submitted_gate_steps(
            conn, kinds=("task", "plan_slices")):
        packet = review_service.latest_packet(conn, r["workflow_id"], r["step_id"])
        waiting = 0
        if packet and packet.get("created_at"):
            elapsed = seconds_since(packet["created_at"])
            if elapsed is not None:
                waiting = max(0, int(elapsed))
        question = (packet or {}).get("question") or ""
        out.append({
            "id": f"gate:{r['workflow_id']}:{r['step_id']}", "kind": "gate",
            "title": f"步骤审核：{r['title']}",
            "detail": question or (
                f"{r['role_slug']} 已提交 · {r.get('task_title') or ''}"
                + (f" · {r['summary'][:40]}" if r.get("summary") else "")),
            "task_id": r.get("task_id"), "created_at": r["updated_at"],
            "actor": r["role_slug"],
            "actor_kind": "agent",
            "meta": {
                "workflow_id": r["workflow_id"], "step_id": r["step_id"],
                "role_slug": r["role_slug"],
                "packet_id": (packet or {}).get("id"),
                "authority": (packet or {}).get("authority") or "human",
                "question": question,
                "evidence_count": len((packet or {}).get("evidence") or []),
                "waiting_seconds": waiting,
                "deadline_at": (packet or {}).get("deadline_at"),
            },
        })
    return out


def _workflow_decisions(conn: sqlite3.Connection) -> list[dict]:
    """Decision steps waiting for a human (human or joint authority)."""
    from . import human_wait

    out = []
    for p in human_wait.pending_decision_packets(conn):
        waiting = 0
        if p.get("created_at"):
            elapsed = seconds_since(p["created_at"])
            if elapsed is not None:
                waiting = max(0, int(elapsed))
        recommendation = p.get("recommendation") or {}
        accepts_task = bool(p.get("accepts_task"))
        if accepts_task:
            # #292: the acceptance packet is the task sign-off. Say so up front
            # so the inbox and the decision card use the same consequence copy.
            title = f"最终验收（通过即结项）：{p.get('title') or p['step_id']}"
            detail = (
                "通过即结项：批准后任务直接完成，不再进行任务级最终评审。 "
                + (p.get("question")
                   or f"{p.get('role_slug')} 的最终验收等待人工确认"))
        else:
            title = f"待决策：{p.get('title') or p['step_id']}"
            detail = p.get("question") or f"{p.get('role_slug')} 的决策等待人工确认"
        if recommendation.get("decision"):
            detail += f" · AI 建议：{recommendation['decision']}"
            if recommendation.get("feedback"):
                detail += f"（{str(recommendation['feedback'])[:60]}）"
        out.append({
            "id": f"decision:{p['workflow_id']}:{p['step_id']}", "kind": "decision",
            "title": title,
            "detail": detail,
            "task_id": p.get("task_id"), "created_at": p["created_at"],
            "actor": p.get("role_slug"),
            "actor_kind": "agent",
            "meta": {
                "workflow_id": p["workflow_id"], "step_id": p["step_id"],
                "role_slug": p.get("role_slug"),
                "packet_id": p["id"],
                "authority": p.get("authority") or "human",
                "accepts_task": accepts_task,
                "question": p.get("question") or "",
                "evidence_count": len(p.get("evidence") or []),
                "waiting_seconds": waiting,
                "deadline_at": p.get("deadline_at"),
                "recommendation": recommendation,
                "task_title": p.get("task_title"),
            },
        })
    return out


def _lessons(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute(
        "SELECT * FROM lessons WHERE status='pending' ORDER BY created_at"
    ).fetchall():
        lesson = memory_service.lesson_view(r, conn)
        # 标题不截断：审批人需要先看清主张；完整正文/字段由单条详情接口提供。
        title = lesson["title"] or "待审批共享经验"
        detail = lesson["tldr"] or "知识库升格提案"
        out.append({
            "id": f"lesson:{lesson['id']}", "kind": "lesson",
            "title": title,
            "detail": detail,
            "task_id": None, "created_at": lesson["created_at"],
            "actor": lesson["source_role"],
            "actor_kind": "agent",
            "meta": {
                "lesson_id": lesson["id"],
                "tldr": lesson["tldr"],
                "tags": lesson["tags"],
                "repo": lesson["repo"],
                "source_role": lesson["source_role"],
                "source_task": lesson["source_task"],
                # 详情随收件箱一起返回：点击即开，不依赖额外 GET，也避免旧进程 404。
                "lesson": lesson,
            },
        })
    return out


def _finding_boards(conn: sqlite3.Connection) -> list[dict]:
    """问题板已完成且有未确认 finding：任务待评审或仍在进行中。

    Board detection is the shared S7 predicate. #289 also surfaces
    ``in_progress`` tasks: the human still has to confirm the submitted
    findings before the task can enter final review. Reopened boards and
    ``changes_requested`` findings stay out (the shared probe excludes them).
    """
    from . import human_wait

    rows = human_wait.completed_boards_with_submitted_findings(
        conn, task_statuses=("in_review", "in_progress"))
    out = []
    for r in rows:
        reviewers = [x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_reviewers WHERE task_id=? ORDER BY added_at",
            (r["task_id"],),
        )]
        out.append({
            "id": f"finding:{r['task_id']}", "kind": "finding",
            "title": f"问题板待确认 — {r['title']}",
            "detail": f"{int(r['pending'] or 0)} 条 finding 待确认"
                      + (f" · reviewer: {', '.join(reviewers)}" if reviewers else ""),
            "task_id": r["task_id"],
            "created_at": r["completed_at"] or "",
            "actor": "、".join(reviewers) if reviewers else None,
            "actor_kind": "agent",
            "meta": {
                "finding_pending": int(r["pending"] or 0),
                "finding_confirmed": int(r["confirmed"] or 0),
                "finding_false_positive": int(r["false_positive"] or 0),
                "finding_summary": r["summary"] or "",
                "reviewers": reviewers,
            },
        })
    return out


def _poc_approvals(conn: sqlite3.Connection) -> list[dict]:
    """等待人工批准的 relaxed PoC 作业。"""
    try:
        rows = conn.execute(
            "SELECT j.id, j.task_id, j.finding_id, j.profile, "
            "       json_extract(j.spec_json, '$.network') AS network, "
            "       j.created_by, j.created_at, t.title "
            "FROM sandbox_jobs j LEFT JOIN tasks t ON t.id=j.task_id "
            "WHERE j.status='waiting_approval' ORDER BY j.created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{
        "id": f"poc_job:{r['id']}",
        "kind": "poc_job",
        "title": f"PoC 作业待批准 — {r['title'] or r['finding_id'] or r['id']}",
        "detail": f"profile {r['profile']} · network {r['network']} · by {r['created_by']}",
        "task_id": r["task_id"],
        "created_at": r["created_at"] or "",
        "actor": r["created_by"],
        "actor_kind": "agent",
        "meta": {
            "job_id": r["id"],
            "finding_id": r["finding_id"],
            "profile": r["profile"],
            "network": r["network"],
            "created_by": r["created_by"],
        },
    } for r in rows]


def _rsi_candidates(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, role_slug, status, tier, created_at FROM proposals "
        "WHERE kind='strategy' AND tier='human_approval' "
        "AND status IN ('draft','pending') ORDER BY created_at").fetchall()
    return [{
        "id": f"rsi_candidate:{r['id']}",
        "kind": "rsi_candidate",
        "title": f"角色演化候选 — {r['role_slug']}",
        "detail": f"状态 {r['status']} · 层级 {r['tier']}",
        "task_id": None,
        "created_at": r["created_at"],
        "actor": r["role_slug"],
        "actor_kind": "agent",
        "meta": {"candidate_id": r["id"], "role": r["role_slug"],
                 "status": r["status"], "tier": r["tier"]},
    } for r in rows]


def _runtime_evidence_by_proposal(
        conn: sqlite3.Connection, proposal_ids: list[str]) -> dict[str, dict]:
    """运行时提案的证据以事件形式落库；按 correlation_id 取每个提案最新一条。"""
    evidence: dict[str, dict] = {}
    for proposal_id in proposal_ids:
        row = conn.execute(
            "SELECT payload_json FROM events "
            "WHERE event_type='runtime_proposal.evidence' AND correlation_id=? "
            "ORDER BY id DESC LIMIT 1", (proposal_id,)).fetchone()
        if row:
            payload = jloads(row["payload_json"], {}) or {}
            evidence[str(proposal_id)] = payload.get("evidence") or {}
    return evidence


def _evidence_task(evidence: dict) -> tuple[str | None, str | None]:
    """从运行时提案证据里取出它指向的任务（用于展示“关联任务”）。"""
    audit = evidence.get("audit_row") or {}
    event_row = evidence.get("event_row") or {}
    task_id = (evidence.get("task_id") or audit.get("task_id")
               or event_row.get("task_id"))
    audit_payload = audit.get("payload") or {}
    task_title = (evidence.get("task_title") or audit_payload.get("title")
                  or (evidence.get("task") or {}).get("title"))
    return (str(task_id) if task_id else None,
            str(task_title) if task_title else None)


def _runtime_proposals(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, component_type, component_key, title, severity, status, "
        "       origin, origin_role, summary, proposed_change_md, evidence_count, "
        "       runtime_id, created_at FROM runtime_proposals "
        "WHERE status IN ('draft','open','triaged') ORDER BY created_at").fetchall()
    evidence_by_id = _runtime_evidence_by_proposal(
        conn, [str(r["id"]) for r in rows])
    out = []
    for r in rows:
        evidence = evidence_by_id.get(str(r["id"])) or {}
        related_task_id, related_task_title = _evidence_task(evidence)
        related_task_deleted = False
        if related_task_id:
            task = conn.execute(
                "SELECT title FROM tasks WHERE id=?", (related_task_id,)).fetchone()
            if task:
                related_task_title = task["title"]
            else:
                related_task_deleted = True
        out.append({
            "id": f"runtime_proposal:{r['id']}",
            "kind": "runtime_proposal",
            "title": f"运行时提案 — {r['title']}",
            "detail": f"{r['component_type']} · {r['component_key']} · "
                      f"{r['severity']} · {r['status']}",
            "task_id": None,
            "created_at": r["created_at"],
            "actor": r["origin_role"],
            "actor_kind": "agent",
            "meta": {
                "proposal_id": r["id"],
                "component_type": r["component_type"],
                "component_key": r["component_key"],
                "severity": r["severity"],
                "status": r["status"],
                "origin": r["origin"],
                "origin_role": r["origin_role"],
                "runtime_id": r["runtime_id"],
                "summary": r["summary"],
                "proposed_change_md": r["proposed_change_md"],
                "evidence_count": r["evidence_count"],
                "related_task_id": related_task_id,
                "related_task_title": related_task_title,
                "related_task_deleted": related_task_deleted,
            },
        })
    return out


def _proposals(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute(
        "SELECT id, role_slug, field, rationale, created_at FROM proposals "
        "WHERE status='pending' AND COALESCE(kind,'')!='strategy' "
        "ORDER BY created_at"
    ).fetchall():
        detail = f"by {r['role_slug']} · 字段 {r['field']}"
        if r["rationale"]:
            detail += f" · 依据：{r['rationale'][:40]}"
        out.append({
            "id": f"proposal:{r['id']}", "kind": "proposal",
            "title": f"角色自改提案 — {r['field']}",
            "detail": detail, "task_id": None, "created_at": r["created_at"],
            "actor": r["role_slug"],
            "actor_kind": "agent",
            "meta": {
                "role_slug": r["role_slug"],
                "field": r["field"],
                "rationale": r["rationale"],
            },
        })
    return out
