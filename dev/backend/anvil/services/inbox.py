"""Inbox 聚合：HumanTodo 的唯一人类收件箱 adapter。

收件箱条目不再由每类业务各自的 collector 造型；``human_todos`` 是“人类要做什么”
的唯一事实源，本模块只负责把它映射成收件箱响应。操作仍复用各业务端点。
"""
from __future__ import annotations

import sqlite3

from ..util import jloads, now_iso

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


def _record_acknowledgement(conn: sqlite3.Connection, item_id: str,
                            actor: str) -> None:
    """Keep pre-cutover notice acks readable by ``human_todos.sync``."""
    conn.execute(
        "INSERT INTO inbox_acknowledgements (item_id, acknowledged_by, acknowledged_at) "
        "VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
        "acknowledged_by=excluded.acknowledged_by, "
        "acknowledged_at=excluded.acknowledged_at",
        (item_id, actor or "human", now_iso()))


def _todo_source(todo) -> str:
    """The canonical source id stored on the todo.

    The ``source`` column is authoritative for current rows; legacy rows that
    predate S2 keep their value in ``context["source"]`` (and, older still,
    after the ``human_todo_sync:`` provenance prefix).
    """
    column = str(getattr(todo, "source", "") or "")
    if column:
        return column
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
    # S5 (#315): interim until S3 replaces this table with source descriptors.
    # ``sla_overdue`` emits an l4_notice that the UI must bucket as a notice.
    "sla_overdue": "notification",
    # #307: one card per blocker, with folded contributor history/evidence.
    "blocker_escalation": "blocker",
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
    if source == "blocker_escalation":
        return f"blocker:{object_id}"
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
    mention_detail = None
    if todo.object_type == "mention":
        # Read-model display flags come from the mention payload; they are not
        # copied into the todo context (that would fork the intent source).
        from . import mention_intent

        payload = _mention_payload(conn, todo.object_id)
        message = str(payload.get("message") or "")
        clarification_status = None
        if todo.task_id:
            row = conn.execute(
                "SELECT clarification_status FROM tasks WHERE id=?",
                (todo.task_id,)).fetchone()
            if row is not None:
                clarification_status = row["clarification_status"]
        resolved = mention_intent.resolve(
            payload, message, clarification_status=clarification_status)
        meta.setdefault("reply_required", resolved.reply_required)
        if "park_run" in payload:
            meta.setdefault("park_run", payload["park_run"])
        if resolved.invalid_question:
            meta.setdefault("invalid_question", resolved.invalid_question)
        is_system = sender in SYSTEM_SENDERS
        if source == "notice":
            mention_detail = ("系统通知，仅告知" if is_system
                              else "仅通知，无需回复")
        else:
            needs_brief = (
                clarification_status == "in_progress"
                and "简报卡" in message
                and ("确认" in message or "跳过" in message))
            mention_detail = (
                "系统通知，请处理" if is_system
                else "请在任务简报卡确认或跳过" if needs_brief
                else "需要你回复后 agent 才继续")
    detail = mention_detail or (
        context.get("detail") or context.get("question")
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

    Read-only with respect to ``human_todos``: materialization happens at app
    startup and in the scheduler's ``reconcile.human_todo_sync`` phase, so a
    GET never writes, commits, or races a concurrent request.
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
    """人工确认一条仅通知条目已阅：resolve 对应的 ``l4_notice`` todo。

    L1/L2 todos reject the ack (they resolve through their business action).
    Old ``notification:`` ids remain readable for clients that still hold them.
    """
    item_id = str(item_id or "").strip()
    todo_id = str(todo_id or "").strip()
    todo = _todo_for_ack(conn, item_id, todo_id)
    if todo is not None:
        from . import human_todos

        human_todos.ack(conn, todo.id, by=actor or "human")
        legacy_id = _todo_item_id(todo)
        _ack_human_delivery(conn, item_id=legacy_id, todo=todo, actor=actor)
        if legacy_id.startswith("notification:"):
            # Keep pre-cutover notice acks readable by the next sync.
            _record_acknowledgement(conn, legacy_id, actor)
        conn.commit()
        return
    if not item_id.startswith("notification:"):
        raise ValueError("only notification items can be acknowledged")
    _ack_human_delivery(conn, item_id=item_id, todo=None, actor=actor)
    _record_acknowledgement(conn, item_id, actor)
    conn.commit()


def collect(conn: sqlite3.Connection) -> dict:
    """收件箱只读 HumanTodo：L1+L2 主列表，L4 在通知区。

    ``count`` 只统计真正需要人类动作的条目；仅通知条目计入 ``notice_count``，
    但仍出现在 ``items`` 中，交给收件箱的「通知」分区展示和手动「已阅」。
    """
    return _collect_from_todos(conn)
