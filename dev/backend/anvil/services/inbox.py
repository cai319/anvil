"""Inbox 聚合：HumanTodo 的唯一人类收件箱 adapter。

收件箱条目不再由每类业务各自的 collector 造型；``human_todos`` 是“人类要做什么”
的唯一事实源，本模块只负责把它映射成收件箱响应。操作仍复用各业务端点。
"""
from __future__ import annotations

import sqlite3

from ..util import now_iso
from . import human_todo_sources

# 系统伪发送者：workflow 引擎/系统通知不是真实 Agent 角色。
SYSTEM_SENDERS = human_todo_sources.SYSTEM_SENDERS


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


def _todo_item(conn: sqlite3.Connection, todo) -> dict:
    """Map a HumanTodo onto the additive InboxItemOut shape.

    Source-specific ids, details, evidence, history and defaults come from the
    catalogue projection; this adapter only adds the generic envelope.
    """
    context = todo.context if isinstance(todo.context, dict) else {}
    projection = human_todo_sources.project(conn, todo)
    sender = projection.actor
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
    for key, value in projection.meta_extra.items():
        meta.setdefault(key, value)
    if projection.inbox_kind == "blocker":
        from . import blocker_escalation, durable_recovery
        # Capabilities come from the producer and live target, never card text.
        meta["can_dismiss"] = blocker_escalation.is_blocker_escalation(todo)
        meta["recovery_options"] = durable_recovery.inbox_options(conn, todo)
        if meta["recovery_options"]:
            meta["todo_updated_at"] = todo.updated_at
    return {
        "id": projection.item_id,
        "kind": projection.inbox_kind,
        "title": projection.title,
        "detail": projection.detail,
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
        "evidence_refs": list(projection.evidence),
        "recommended_default": projection.recommended_default,
        "history": list(projection.history),
    }


def _collect_from_todos(conn: sqlite3.Connection) -> dict:
    """Adapter: only decision items (L1+L2); L4 notices and L3 are excluded.

    v1.87.7: ``/inbox`` is the human decision surface only. L4 notices remain
    in ``human_todos`` / ``/human-todos`` / timeline / audit, but never appear
    here. ``notice_count`` stays in the response shape as 0 for compatibility.

    Read-only with respect to ``human_todos``: materialization happens at app
    startup and in the scheduler's ``reconcile.human_todo_sync`` phase, so a
    GET never writes, commits, or races a concurrent request.
    """
    from ..status_vocab import InboxBucket, inbox_bucket_of
    from . import human_todos

    todos = human_todos.list_open(conn, kinds=["l1_gate", "l2_request"])
    items = [_todo_item(conn, todo) for todo in todos]
    _attach_task_titles(conn, items)
    items.sort(key=lambda item: item["created_at"] or "", reverse=True)
    # ``count`` is the main decision count/badge: the separate board bucket
    # (finding / finding_board final confirmations) does not increment it.
    count = sum(1 for item in items
                if item["todo_kind"] in ("l1_gate", "l2_request")
                and item["blocking"]
                and inbox_bucket_of(item["kind"]) is not InboxBucket.board)
    return {"count": count, "notice_count": 0, "items": items}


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
            if human_todo_sources.project(conn, candidate).item_id == item_id:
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
        legacy_id = human_todo_sources.project(conn, todo).item_id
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
    """收件箱只读 HumanTodo：仅需要 human 决策的 L1/L2 条目。

    v1.87.7 起 L4 通知完全不进入 ``/inbox``；``notice_count`` 保留兼容值 0，
    L4 记录仍可在 ``/human-todos``、时间线与治理读模型中查看/已阅。
    """
    return _collect_from_todos(conn)
