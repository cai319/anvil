"""Task timeline, comments, mentions and HITL waiting queries (#190).

Append-only activity/timeline views plus the mention helpers the scheduler and
graph use to decide whether a role is still waiting on a human.
"""
from __future__ import annotations

import base64
import json
import sqlite3

from ...util import ConflictError, jdumps, jloads, now_iso
from .. import ledger, mention_intent
from .. import mention_lifecycle
from ._common import _audit
from .query import get
from .timeline_sql import _activity_after_sql, _mention_scope_sql


def _clarification_status(conn: sqlite3.Connection, tid: str) -> str | None:
    """Read the task's clarification stage once for legacy mention resolution."""
    row = conn.execute(
        "SELECT clarification_status FROM tasks WHERE id=?", (tid,)).fetchone()
    return row["clarification_status"] if row is not None else None


def _enrich_mention_payload(
        payload: dict, clarification_status: str | None, *,
        lifecycle: mention_lifecycle.MentionLifecycle | None = None,
        request_id: str | None = None) -> dict:
    """Shared read-model enrichment for one ``@human`` mention payload."""
    result = mention_intent.resolve(
        payload, clarification_status=clarification_status)
    enriched = mention_intent.build_payload(payload, result)
    enriched["intent"] = result.intent.value
    enriched["question_block"] = result.question_block.status.value
    if lifecycle is not None:
        enriched["mention_state"] = lifecycle.state.value
        enriched["mention_reason"] = lifecycle.reason
    if request_id is not None:
        # The UI replies with this id so exactly this request is settled.
        enriched["request_id"] = str(request_id)
    return enriched


def _resolve_mention_payload(payload: dict,
                             clarification_status: str | None,
                             conn: sqlite3.Connection | None = None,
                             activity_id: int | None = None) -> dict:
    """Add resolved intent/flags/question diagnostic and lifecycle to a payload.

    Persisted flags win; legacy rows are normalized through the single read-time
    resolver.  ``build_payload`` writes the persisted subset (``reply_required``,
    ``park_run``, ``invalid_question``); ``intent`` and the question-block status
    are read-model-only additions.  When ``conn``/``activity_id`` are supplied,
    ``mention_state``/``mention_reason`` come from :mod:`mention_lifecycle` in
    task scope so the UI never re-infers whether a mention is still answerable.
    Mentions carrying ``decision_id`` are skipped: they belong to ADR-0008's
    slice-decision state machine and are not resolved by the human lifecycle.
    """
    # ADR-0008 boundary: a decision mention is owned by the slice-decision state
    # machine, not the mention lifecycle.  Keep its intent/question enrichment,
    # but never resolve ``mention_state``/``mention_reason`` for it.
    if (conn is not None and activity_id is not None
            and not payload.get("decision_id")):
        lifecycle = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(activity_id), task_scoped=True)
        request = conn.execute(
            "SELECT id FROM mention_deliveries WHERE activity_id=? "
            "AND role_slug='human' AND reply_required=1 LIMIT 1",
            (int(activity_id),)).fetchone()
        return _enrich_mention_payload(
            payload, clarification_status, lifecycle=lifecycle,
            request_id=(str(request["id"]) if request is not None else None))
    return _enrich_mention_payload(payload, clarification_status)


def _delivery_states_by_activity(
        conn: sqlite3.Connection, tid: str) -> dict[int, dict[str, str]]:
    """每收件人投递状态（读模型），按 activity 分组、一次查询取回。

    会话卡片用它显示未送达标记；历史数据没有 delivery 行时返回空映射，
    前端因此保持旧渲染、不自行推断状态。
    """
    rows = conn.execute(
        "SELECT d.activity_id, d.role_slug, d.state "
        "FROM mention_deliveries d JOIN activities a ON a.id=d.activity_id "
        "WHERE a.task_id=? AND a.kind='mention'", (tid,)
    ).fetchall()
    grouped: dict[int, dict[str, str]] = {}
    for row in rows:
        grouped.setdefault(int(row["activity_id"]), {})[
            str(row["role_slug"])] = str(row["state"])
    return grouped


def _parse_reply_to(raw_parent) -> int | None:
    try:
        return int(str(raw_parent).strip()) if raw_parent is not None else None
    except (TypeError, ValueError):
        return None


def _mention_thread_index_for(
        conn: sqlite3.Connection, tid: str,
        page_payloads: dict[int, dict]) -> dict[int, dict]:
    """Resolve page mention thread links without loading every mention row.

    New rows carry ``thread_id``/``reply_to`` directly.  Legacy rows only carry
    ``reply_to`` (sometimes a slice-decision id), so a reply is treated as a
    thread child only when ``reply_to`` names another mention activity in the
    same task; otherwise it keeps the legacy decision-answer semantics.

    Only direct parents and their ancestor chain are loaded (recursively, with
    UNION dedupe), so a page stays bounded even when the task has a long
    mention history.
    """
    payloads = dict(page_payloads)
    parent_ids: set[int] = set()
    for payload in page_payloads.values():
        parent_id = _parse_reply_to(payload.get("reply_to"))
        if parent_id is not None:
            parent_ids.add(parent_id)
    missing = sorted(pid for pid in parent_ids if pid not in payloads)
    if missing:
        rows = conn.execute(
            "WITH RECURSIVE wanted(id) AS ("
            "  SELECT CAST(value AS INTEGER) FROM json_each(?) "
            "  UNION "
            "  SELECT CAST(json_extract(a.payload_json, '$.reply_to') AS INTEGER) "
            "  FROM activities a JOIN wanted w ON a.id=w.id "
            "  WHERE a.task_id=? AND a.kind='mention' "
            "    AND json_type(a.payload_json, '$.reply_to') IS NOT NULL"
            ") SELECT a.id, a.payload_json FROM activities a "
            "JOIN wanted w ON a.id=w.id "
            "WHERE a.task_id=? AND a.kind='mention'",
            (json.dumps(missing), tid, tid)).fetchall()
        for row in rows:
            payloads[int(row["id"])] = jloads(row["payload_json"], {})

    memo: dict[int, str | None] = {}

    def effective(mention_id: int) -> str | None:
        if mention_id in memo:
            return memo[mention_id]
        payload = payloads.get(mention_id)
        if payload is None:
            memo[mention_id] = None
            return None
        own = str(payload.get("thread_id") or "") or None
        if own is not None:
            memo[mention_id] = own
            return own
        parent_id = _parse_reply_to(payload.get("reply_to"))
        result: str | None = None
        if parent_id is not None and parent_id in payloads:
            if parent_id < mention_id:
                inherited = effective(parent_id)
                result = inherited if inherited else str(
                    payloads[parent_id].get("thread_id") or parent_id)
            else:
                result = str(
                    payloads[parent_id].get("thread_id") or parent_id)
        memo[mention_id] = result
        return result

    index: dict[int, dict] = {}
    for activity_id in sorted(page_payloads):
        payload = page_payloads[activity_id]
        thread_id = str(payload.get("thread_id") or "") or None
        reply_to: str | None = None
        parent_id = _parse_reply_to(payload.get("reply_to"))
        if parent_id is not None and parent_id in payloads:
            reply_to = str(parent_id)
            if thread_id is None:
                if parent_id < activity_id:
                    inherited = effective(parent_id)
                    thread_id = inherited if inherited else str(
                        payloads[parent_id].get("thread_id") or parent_id)
                else:
                    thread_id = str(
                        payloads[parent_id].get("thread_id") or parent_id)
        index[activity_id] = {"thread_id": thread_id, "reply_to": reply_to}
    return index


def _mention_thread_index(conn: sqlite3.Connection, tid: str) -> dict[int, dict]:
    """Resolve every mention's thread link (compatibility/read helper)."""
    rows = conn.execute(
        "SELECT id, payload_json FROM activities "
        "WHERE task_id=? AND kind='mention'", (tid,)).fetchall()
    payloads = {int(r["id"]): jloads(r["payload_json"], {}) for r in rows}
    return _mention_thread_index_for(conn, tid, payloads)


def _mention_delivery_read_model(
        conn: sqlite3.Connection, mention_ids: list[int]
) -> tuple[dict[int, dict[str, str]], dict[int, str]]:
    """Batch per-recipient states and human request ids for page mentions."""
    ordered = sorted({int(aid) for aid in mention_ids})
    if not ordered:
        return {}, {}
    placeholders = ",".join("?" * len(ordered))
    rows = conn.execute(
        "SELECT activity_id, role_slug, state, id, reply_required "
        "FROM mention_deliveries "
        f"WHERE activity_id IN ({placeholders})", tuple(ordered)).fetchall()
    grouped: dict[int, dict[str, str]] = {}
    request_ids: dict[int, str] = {}
    for row in rows:
        aid = int(row["activity_id"])
        role = str(row["role_slug"])
        grouped.setdefault(aid, {})[role] = str(row["state"])
        if (role == "human" and int(row["reply_required"] or 0) == 1
                and aid not in request_ids):
            request_ids[aid] = str(row["id"])
    return grouped, request_ids


# #303: shadow dispatch decisions are internal governance traces, not
# conversation events; they stay queryable without crowding the timeline.
# HumanTodo lifecycle audits are inbox mechanics (sync refreshes can be
# frequent); the business decision/mention is already represented by its own
# audit/activity row, so keep the conversation free of them.
# Internal ordering key: fixed-width numeric id so Windows' coarse clock
# (multiple rows sharing one created_at) never orders id 10000 before id 9999.
# The public event key remains ``activity-<id>`` / ``audit-<id>`` for UI
# anchors and deep links.
_TIMELINE_ID_WIDTH = 12
_TIMELINE_ACTIVITY_SQL = (
    "SELECT 'activity' AS src, id, role_slug, task_id, run_id, kind, "
    "payload_json, created_at, event_id, workflow_id, step_id, cycle_key, "
    "execution_no, printf('activity-%012d', id) AS sort_key "
    "FROM activities WHERE task_id=?"
)
_TIMELINE_UNION_SQL = (
    "SELECT 'audit' AS src, id, role_slug, task_id, NULL AS run_id, "
    "action AS kind, payload_json, created_at, NULL AS event_id, "
    "NULL AS workflow_id, NULL AS step_id, NULL AS cycle_key, "
    "NULL AS execution_no, "
    "printf('audit-%012d', id) AS sort_key "
    "FROM audit WHERE task_id=? AND action!='dispatch.decision' "
    "AND action NOT LIKE 'human_todo.%' "
    "UNION ALL "
    + _TIMELINE_ACTIVITY_SQL
)


def _normalize_timeline_key(key: str) -> str:
    if not isinstance(key, str) or not key.startswith(("activity-", "audit-")):
        raise ValueError("invalid timeline key")
    src, raw_id = key.split("-", 1)
    if not raw_id.isdigit():
        raise ValueError("invalid timeline key")
    return f"{src}-{int(raw_id):0{_TIMELINE_ID_WIDTH}d}"


def _encode_timeline_cursor(ts: str, key: str) -> str:
    raw = json.dumps(
        {"ts": ts, "key": key}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_timeline_cursor(cursor: str) -> tuple[str, str]:
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("invalid timeline cursor")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(
            padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - malformed client input
        raise ValueError("invalid timeline cursor") from exc
    if not isinstance(data, dict):
        raise ValueError("invalid timeline cursor")
    ts = data.get("ts")
    key = data.get("key")
    if not isinstance(ts, str) or not isinstance(key, str):
        raise ValueError("invalid timeline cursor")
    try:
        return ts, _normalize_timeline_key(key)
    except ValueError as exc:
        raise ValueError("invalid timeline cursor") from exc


def _timeline_entries(conn: sqlite3.Connection, tid: str,
                      rows) -> list[dict]:
    """Render a page (or full history) of raw timeline rows in one batch."""
    if not rows:
        return []
    clarification_status = _clarification_status(conn, tid)
    mention_rows = [
        r for r in rows
        if r["src"] == "activity" and r["kind"] == "mention"]
    mention_payloads = {
        int(r["id"]): jloads(r["payload_json"], {}) for r in mention_rows}
    delivery_states, request_ids = _mention_delivery_read_model(
        conn, list(mention_payloads))
    thread_index = _mention_thread_index_for(conn, tid, mention_payloads)
    lifecycle_ids = [
        aid for aid, payload in mention_payloads.items()
        if payload.get("target") == "human"
        and not payload.get("decision_id")]
    lifecycles = (
        mention_lifecycle.resolve_mention_lifecycles(
            conn, lifecycle_ids, task_scoped=True)
        if lifecycle_ids else {})
    out: list[dict] = []
    for r in rows:
        src = r["src"]
        if src == "activity" and r["kind"] == "mention":
            aid = int(r["id"])
            out.append(_timeline_row(
                "activity", r, clarification_status=clarification_status,
                conn=conn, delivery_states=delivery_states.get(aid),
                thread=thread_index.get(aid), batch=True,
                lifecycle=lifecycles.get(aid),
                request_id=request_ids.get(aid)))
        else:
            out.append(_timeline_row(
                src, r, clarification_status=clarification_status))
    return out


def timeline(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """任务会话时间线：合并 audit（任务动作）与 activities（评论 + 运行事件），按时间排序。

    这是「任务即会话」视图的数据源——多角色围绕一个任务的认领/处理/评论/交接/运行全记录。
    ``@human`` 提及在读取时统一解析意图与 parking 标志，前端不再自行推断。
    """
    rows = conn.execute(
        f"SELECT * FROM ({_TIMELINE_UNION_SQL}) "
        "ORDER BY created_at, sort_key", (tid, tid)).fetchall()
    return _timeline_entries(conn, tid, rows)


def _resolve_after_cursor(conn: sqlite3.Connection, tid: str,
                          after_id: str) -> tuple[str, str, bool]:
    """Resolve an incremental anchor into ``(created_at, sort_key, cursor)``.

    ``after_id`` may be the opaque continuation cursor returned by a previous
    incremental page or the raw timeline row key (``activity-<id>`` /
    ``audit-<id>``).  Unknown keys are rejected so a typo cannot silently
    re-fetch the full history.  ``cursor`` tells whether the strict
    continuation predicate or the raw-anchor same-timestamp predicate applies.
    """
    if not isinstance(after_id, str) or not after_id:
        raise ValueError("invalid timeline after_id")
    try:
        ts, key = _decode_timeline_cursor(after_id)
        return ts, key, True
    except ValueError:
        pass
    try:
        key = _normalize_timeline_key(after_id)
    except ValueError as exc:
        raise ValueError("invalid timeline after_id") from exc
    src, raw_id = after_id.split("-", 1)
    table = "activities" if src == "activity" else "audit"
    row = conn.execute(
        f"SELECT created_at FROM {table} WHERE id=? AND task_id=?",
        (int(raw_id), tid)).fetchone()
    if row is None:
        raise ValueError("unknown timeline after_id")
    return str(row["created_at"]), key, False


def _replacement_ids(rows) -> set[int]:
    """Only persisted edit/withdraw audits on this page may name old rows."""
    ids = set()
    for row in rows:
        if row["src"] != "audit" or row["kind"] not in ("mention.edit", "mention.withdraw"):
            continue
        payload = jloads(row["payload_json"], {})
        if not isinstance(payload, dict):
            continue
        raw = str(payload.get("mention_id"))
        if len(raw) <= 19 and raw.isascii() and raw.isdecimal() and 0 < int(raw) < 2**63:
            ids.add(int(raw))
    ids.difference_update(r["id"] for r in rows if r["src"] == "activity")
    return ids


def _delta_page(conn: sqlite3.Connection, tid: str, sql: str, params: tuple,
                size: int) -> dict:
    rows = conn.execute(sql, params).fetchall()
    ids = _replacement_ids(rows[:size])
    # The usual unchanged poll pays no extra SQL. Only on a mutation, pin a
    # snapshot and re-read the page so its audits, originals and lifecycle
    # evidence cannot straddle a concurrent edit. Respect an outer transaction.
    own_snapshot = bool(ids) and not conn.in_transaction
    if own_snapshot:
        conn.execute("BEGIN")
    try:
        if own_snapshot:
            rows = conn.execute(sql, params).fetchall()
            ids = _replacement_ids(rows[:size])
        page = rows[:size]
        extra = []
        if ids:
            extra = conn.execute(
                _TIMELINE_ACTIVITY_SQL + " AND kind='mention' "
                f"AND id IN ({','.join('?' * len(ids))}) ORDER BY id",
                (tid, *sorted(ids))).fetchall()
        rendered = _timeline_entries(conn, tid, page + extra)
        more = len(rows) > size
        result = {
            "items": rendered[:len(page)],
            "next_cursor": (_encode_timeline_cursor(
                str(page[-1]["created_at"]), str(page[-1]["sort_key"])) if more else None),
            "has_more": more,
        }
        if extra:
            result["replacements"] = rendered[len(page):]
        return result
    finally:
        if own_snapshot:
            conn.rollback()


def timeline_page(conn: sqlite3.Connection, tid: str, *,
                  limit: int = 50,
                  cursor: str | None = None,
                  after_id: str | None = None) -> dict:
    """Cursor-paginated task timeline (#447) with incremental ``after_id`` (#450).

    Without a cursor or ``after_id`` returns the most recent ``limit`` rows in
    chronological order; ``next_cursor`` loads strictly older rows, so paging
    never repeats or skips a row.  With ``after_id`` the query returns rows
    strictly newer than the anchor in chronological order, so a chat refresh
    only transfers the delta; if more than ``limit`` rows are pending,
    ``next_cursor`` continues forward from the newest returned row.
    Ordering and field/thread/mention-lifecycle semantics are identical to
    :func:`timeline`.
    """
    if cursor is not None and after_id is not None:
        raise ValueError("cursor and after_id cannot be combined")
    size = max(1, min(int(limit or 50), 200))
    if after_id is not None:
        after_ts, after_key, from_cursor = _resolve_after_cursor(
            conn, tid, after_id)
        if from_cursor:
            where_sql = (
                "(created_at > ? OR (created_at = ? AND sort_key > ?))")
        else:
            # Raw UI anchor: include every sibling sharing the anchor's
            # timestamp except the anchor itself. Windows' ~15.6ms clock can
            # put a newly appended row (even of the other source type or with
            # a shorter lexical id) before the old anchor; the client merges
            # duplicates by key, so nothing is missed.
            where_sql = (
                "(created_at > ? OR (created_at = ? AND sort_key <> ?))")
        return _delta_page(
            conn, tid, f"SELECT * FROM ({_TIMELINE_UNION_SQL}) "
            f"WHERE {where_sql} ORDER BY created_at ASC, sort_key ASC LIMIT ?",
            (tid, tid, after_ts, after_ts, after_key, size + 1), size)
    cursor_ts: str | None = None
    cursor_key: str | None = None
    if cursor is not None:
        cursor_ts, cursor_key = _decode_timeline_cursor(cursor)
    rows = conn.execute(
        f"SELECT * FROM ({_TIMELINE_UNION_SQL}) "
        "WHERE (created_at < ? OR (created_at = ? AND sort_key < ?)) "
        "OR ? IS NULL "
        "ORDER BY created_at DESC, sort_key DESC LIMIT ?",
        (tid, tid, cursor_ts, cursor_ts, cursor_key, cursor_ts,
         size + 1)).fetchall()
    has_more = len(rows) > size
    page_rows = list(reversed(rows[:size]))
    items = _timeline_entries(conn, tid, page_rows)
    next_cursor = None
    if has_more and page_rows:
        oldest = page_rows[0]
        next_cursor = _encode_timeline_cursor(
            str(oldest["created_at"]), str(oldest["sort_key"]))
    return {
        "items": items,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def _timeline_row(src: str, r, clarification_status: str | None = None,
                  conn: sqlite3.Connection | None = None,
                  delivery_states: dict[str, str] | None = None,
                  thread: dict | None = None, *,
                  batch: bool = False,
                  lifecycle: mention_lifecycle.MentionLifecycle | None = None,
                  request_id: str | None = None) -> dict:
    payload = jloads(r["payload_json"], {})
    if (src == "activity" and r["kind"] == "mention"
            and payload.get("target") == "human"):
        if batch:
            is_decision = bool(payload.get("decision_id"))
            payload = _enrich_mention_payload(
                payload, clarification_status,
                lifecycle=None if is_decision else lifecycle,
                request_id=None if is_decision else request_id)
        else:
            # Internal callers such as ``last_mention`` pass ``conn=None`` and
            # do not need the read-model lifecycle fields, so the evidence
            # queries are skipped there.
            payload = _resolve_mention_payload(
                payload, clarification_status, conn,
                r["id"] if conn is not None else None)
    if src == "activity" and r["kind"] == "mention" and delivery_states:
        # Additive read-model field for the chat card's per-recipient state.
        payload["delivery_states"] = delivery_states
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
        # Additive read-model link: a reply joins its thread without the
        # frontend parsing payload JSON itself.  Non-thread rows stay null.
        "thread_id": thread.get("thread_id") if thread else None,
        "reply_to": thread.get("reply_to") if thread else None,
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
            payload = _resolve_mention_payload(
                payload, clarification_status, conn, d["id"])
        d["payload"] = payload
        out.append(d)
    return out

def _close_settled_mention_todos(conn: sqlite3.Connection, tid: str, *,
                                  by: str, note: str) -> int:
    """Close reply cards whose mention lifecycle is no longer live (#477)."""
    try:
        from .. import human_todo_sources, wait_catalog
        live = {
            str(entry.object_id)
            for entry in wait_catalog.entries_for_source(
                conn, "mention_reply", task_ids=[tid])
            if entry.signal
        }
        rows = conn.execute(
            "SELECT object_id FROM human_todos WHERE state='open' "
            "AND object_type='mention' AND action='reply' AND task_id=?",
            (str(tid),)).fetchall()
        closed = 0
        for row in rows:
            if str(row["object_id"]) in live:
                continue
            closed += human_todo_sources.close_open(
                conn, object_type="mention", object_id=row["object_id"],
                actions=("reply",), by=by, note=note)
        return closed
    except sqlite3.OperationalError:  # pragma: no cover - pre-H3 schema
        return 0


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
    if role == "human":
        _close_settled_mention_todos(
            conn, tid, by=role, note="human_comment")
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
            enqueue_delivery: bool = False,
            park: bool = False,
            decision: bool = False,
            context: mention_intent.MentionContext | str | None = None,
            event: str | None = None,
            question_block: mention_intent.QuestionBlock | None = None,
            answers: list[dict] | None = None,
            free_text: str | None = None) -> dict:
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
    """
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
    # Clarification question blocks carry the required lifecycle schema (#461).
    question_lifecycle = bool(clarify)
    if (not question_lifecycle and target == "human"
            and role and role != "human"):
        task_row = conn.execute(
            "SELECT clarification_status, planner FROM tasks WHERE id=?",
            (tid,)).fetchone()
        if (task_row is not None
                and str(task_row["clarification_status"] or "none")
                in ("in_progress", "stale")):
            planner = str(task_row["planner"] or "cindy")
            if role == planner:
                question_lifecycle = True
            else:
                from .. import roles as roles_service
                question_lifecycle = roles_service.is_onboarding(conn, role)
    result = mention_intent.classify(
        target=target, message=message, context=context, event=event,
        need_reply=need_reply, notify=notify, park=park, decision=decision,
        decision_id=decision_id, question_block=question_block,
        lifecycle=question_lifecycle, sender=role)
    payload = mention_intent.build_payload(payload, result)
    # v1.86.1: persist the routing envelope on the message/request. The request
    # carries the context the sender asked from; a reply must be processed
    # there, not wherever the replier happens to be. Human senders have no run
    # context, so their target is the task-level address.
    source_address: dict = {"task_id": tid}
    if slice_key:
        source_address["cycle_id"] = slice_key
    if step_id:
        source_address["slice_id"] = step_id
    if run_id:
        run_row = conn.execute(
            "SELECT workflow_id FROM runs WHERE id=?", (run_id,)).fetchone()
        if run_row is not None and run_row["workflow_id"]:
            source_address["workflow_id"] = str(run_row["workflow_id"])
    scope = "slice" if step_id else ("cycle" if slice_key else "task")
    target_address = (source_address if role != "human"
                      else {"task_id": tid})
    payload["source_context_address"] = source_address
    payload["target_context_address"] = target_address
    payload["reply_scope"] = scope
    payload["target_role_slug"] = target
    event_id = ledger.emit(
        conn, "message.mention", task_id=tid, slice_key=slice_key,
        step_id=step_id, run_id=run_id,
        actor_type="human" if role == "human" else "role", actor=role,
        payload=payload,
        mirror_activity=True, activity_kind="mention", activity_role=role,
    )
    # Every mention gets a delivery row. Direct callers keep legacy behaviour
    # (visible in the agent inbox, not an outbox job -> woken); mentions.send
    # upgrades the row to pending. An explicit enqueue_delivery schedules
    # the wake in the original transaction (e.g. a Cindy revision request).
    from .. import mentions as mentions_service
    activity = conn.execute(
        "SELECT id FROM activities WHERE event_id=? AND kind='mention' "
        "ORDER BY id DESC LIMIT 1", (event_id,)).fetchone()
    if activity is not None:
        mentions_service.record_delivery_for_activity(
            conn, int(activity["id"]), tid, target,
            state=mentions_service.PENDING if enqueue_delivery else None,
            request_required=bool(payload.get("reply_required")
                                  or payload.get("decision_id")
                                  or need_reply),
            source_address=jdumps(source_address),
            target_address=jdumps(target_address),
            reply_scope=scope)
        # #348: 合法问题批次与 mention 在同一个事务内写入澄清记录；写入失败
        # 则整条 mention 回滚（Cindy 可重试），不出现「聊天有、记录没有」。
        if target == "human" and role and role != "human":
            from .. import clarification as clarification_service
            clarification_service.record_question_round(
                conn, tid, actor=role, message=message, run_id=run_id,
                source_activity_id=int(activity["id"]))
        # #349: human 的澄清回答与 mention 同一事务落库；结构化回答按题关联，
        # 纯文本标 unlinked。澄清不在进行中时 wrapper 直接跳过。
        elif role == "human" and target != "human":
            from .. import clarification as clarification_service
            clarification_service.record_human_answers(
                conn, tid, target=target, answers=answers, free_text=free_text,
                message=message, source_activity_id=int(activity["id"]))
    if role == "human" and target != "human":
        _close_settled_mention_todos(
            conn, tid, by=role, note="human_mention_reply")
    from ... import scheduler_dirty  # lazy: keeps import graph flat
    scheduler_dirty.mark_human_todo_sync(conn)
    conn.commit()
    return get(conn, tid)

# --- mention edit / withdraw (H8) ------------------------------------------


def _mention_activity(conn: sqlite3.Connection, mention_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, created_at "
        "FROM activities WHERE id=? AND kind='mention'", (int(mention_id),)
    ).fetchone()
    if row is None:
        raise LookupError(mention_id)
    return row


def _permission_actor(conn: sqlite3.Connection, task_id: str,
                      actor: str | None) -> "permissions.Actor":
    from .. import permissions

    slug = str(actor or "").strip()
    if slug in ("", "human"):
        return permissions.Actor(kind="human", role="human")
    if slug == "system":
        return permissions.Actor(kind="system", role="system")
    is_assignee = conn.execute(
        "SELECT 1 FROM task_assignees WHERE task_id=? AND role_slug=? LIMIT 1",
        (task_id, slug)).fetchone() is not None
    if not is_assignee:
        is_assignee = conn.execute(
            "SELECT 1 FROM tasks WHERE id=? AND assignee=? LIMIT 1",
            (task_id, slug)).fetchone() is not None
    is_reviewer = conn.execute(
        "SELECT 1 FROM task_reviewers WHERE task_id=? AND role_slug=? LIMIT 1",
        (task_id, slug)).fetchone() is not None
    return permissions.Actor(
        kind="role", role=slug,
        is_assignee=is_assignee, is_reviewer=is_reviewer)


def _permission_stage(conn: sqlite3.Connection,
                      task_id: str) -> "permissions.Stage":
    from .. import permissions

    row = conn.execute(
        "SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    return permissions.Stage(
        task_id=task_id, task_status=str(row["status"]) if row is not None else None)


def _authorize_mention_mutation(conn: sqlite3.Connection, row: sqlite3.Row,
                                actor: str | None, action: str) -> dict:
    """Apply the H10 mention matrix; return the current payload on success.

    Edit/withdraw are message-level: the window closes when *any* recipient
    delivery is read/answered (``mentions.responded_recipients``) as well as
    when the human lifecycle or a prior withdrawal says the message is settled.

    Legacy rows written by direct ``tasks.mention`` callers (no ``recipients``)
    keep the original restriction: only ``@human`` mentions were mutable.  New
    messages (``mentions.send`` always writes ``recipients``) are handled
    transparently regardless of how many recipients they address.
    """
    from .. import permissions
    from .. import mentions as mentions_service

    payload = jloads(row["payload_json"], {})
    modern_message = isinstance(payload.get("recipients"), list)
    if not modern_message and payload.get("target") != "human":
        raise ConflictError(
            "only @human mentions can be edited or withdrawn")
    lifecycle = mention_lifecycle.resolve_mention_lifecycle(
        conn, int(row["id"]), task_scoped=True)
    responded = mentions_service.responded_recipients(conn, int(row["id"]))
    live = (
        lifecycle.state is mention_lifecycle.MentionState.LIVE
        and not payload.get("withdrawn_at")
        and not responded)
    decision = permissions.can(
        _permission_actor(conn, row["task_id"], actor), action,
        permissions.Target(
            type="mention", id=str(row["id"]), state=lifecycle.state.value,
            author_role=row["role_slug"], role_slug=row["role_slug"],
            task_id=row["task_id"], live=live),
        _permission_stage(conn, row["task_id"]))
    if not decision.allowed:
        if decision.kind == permissions.CONFLICT:
            raise ConflictError(decision.reason)
        raise PermissionError(decision.reason)
    return payload


def _mention_todo_fields(action: str, sender: str | None, message: str,
                         mention_id: int) -> dict:
    """The producer-shaped title/context for a mention's HumanTodo."""
    who = sender or "角色"
    if action == "acknowledge_notice":
        return {
            "kind": "l4_notice",
            "source": "notice",
            "blocking": False,
            "title": f"{who}：{message[:80]}",
            "context": {"activity_id": str(mention_id),
                        "sender": sender, "message": message,
                        "reply_required": False, "notification": True},
            "expected_action": "已阅该通知",
        }
    return {
        "kind": "l2_request",
        "source": "mention_reply",
        "blocking": True,
        "title": f"{who} 请求回复：{message[:80]}",
        "context": {"activity_id": str(mention_id),
                    "sender": sender, "message": message,
                    "reply_required": True},
        "expected_action": "回复该角色",
    }


def _refresh_mention_todos(conn: sqlite3.Connection, row: sqlite3.Row,
                           message: str) -> None:
    """Refresh the title/context of the mention's open todo in place."""
    from .. import human_todos

    try:
        todos = conn.execute(
            "SELECT id, action, kind, provenance FROM human_todos "
            "WHERE object_type='mention' AND object_id=? AND state='open'",
            (str(row["id"]),)).fetchall()
    except sqlite3.OperationalError:  # pragma: no cover - pre-H3 schema
        return
    for todo in todos:
        fields = _mention_todo_fields(
            str(todo["action"]), row["role_slug"], message, int(row["id"]))
        human_todos.upsert(
            conn, "mention", str(row["id"]), str(todo["action"]),
            str(todo["kind"]), source=fields["source"], blocking=fields["blocking"],
            title=fields["title"], context=fields["context"],
            expected_action=fields["expected_action"],
            task_id=row["task_id"],
            provenance=str(todo["provenance"] or ""))


def _resolve_mention_todos(conn: sqlite3.Connection, row: sqlite3.Row,
                           actor: str) -> None:
    """A withdrawal makes the related todo disappear, not just stale."""
    from .. import human_todo_sources
    from .. import mentions as mentions_service

    human_todo_sources.close_open(
        conn, object_type="mention", object_id=str(row["id"]),
        by=actor, note="mention withdrawn")
    # L3 delivery-ops cards are aggregated per (task_id, role_slug); resolve
    # every recipient target's card for this withdrawn/cancelled mention.
    mentions_service.resolve_activity_delivery_ops(
        conn, int(row["id"]), by=actor, note="mention withdrawn")


def edit_mention(conn: sqlite3.Connection, mention_id: int, *,
                 actor: str | None, message: str) -> dict:
    """Author edits a still-live mention message in place (message-level).

    The activity id is preserved (history is not rewritten as a new message).
    Because every delivery reads its content from this one activity payload,
    updating it is what refreshes the context every recipient sees; the related
    human todo's title/context are refreshed too.  The edit window closes as
    soon as *any* recipient delivery is read/answered (see
    ``_authorize_mention_mutation``).
    """
    row = _mention_activity(conn, mention_id)
    current = _authorize_mention_mutation(conn, row, actor, "mention.edit")
    message = str(message or "")
    if not message.strip():
        raise ConflictError("mention message is required")
    target = str(current.get("target") or "human")
    result = mention_intent.classify(
        target=target, message=message,
        need_reply=bool(current.get("reply_required")),
        park=bool(current.get("park_run")),
        decision_id=current.get("decision_id"),
        event=current.get("event"),
        sender=str(row["role_slug"] or ""))
    updated = mention_intent.build_payload(
        {**current, "message": message}, result)
    conn.execute(
        "UPDATE activities SET payload_json=? WHERE id=?",
        (jdumps(updated), int(row["id"])))
    _refresh_mention_todos(conn, row, message)
    _audit(conn, actor, row["task_id"], "mention.edit",
           {"mention_id": str(row["id"]), "message": message})
    from ... import scheduler_dirty  # lazy: keeps import graph flat
    scheduler_dirty.mark_human_todo_sync(conn)
    conn.commit()
    return {"id": int(row["id"]), "task_id": row["task_id"],
            "role_slug": row["role_slug"], "payload": updated}


def withdraw_mention(conn: sqlite3.Connection, mention_id: int, *,
                     actor: str | None) -> dict:
    """Author withdraws a still-live mention message (message-level).

    The activity stays readable with ``withdrawn_at``/``withdrawn_by``;
    ``mention_lifecycle`` reports ``suppressed(withdrawn)`` and the related
    human todo is resolved.  Every still-unresponded delivery of the message is
    suppressed, so it leaves each recipient's inbox and the scheduler no longer
    wakes it.  A message with any read/answered delivery cannot be withdrawn
    (the caller gets ``ConflictError``).
    """
    row = _mention_activity(conn, mention_id)
    current = _authorize_mention_mutation(conn, row, actor, "mention.withdraw")
    actor = str(actor or "human")
    updated = {**current, "withdrawn_at": now_iso(), "withdrawn_by": actor}
    conn.execute(
        "UPDATE activities SET payload_json=? WHERE id=?",
        (jdumps(updated), int(row["id"])))
    _resolve_mention_todos(conn, row, actor)
    from .. import mentions as mentions_service
    mentions_service.suppress_for_activity(
        conn, int(row["id"]), note="mention withdrawn")
    _audit(conn, actor, row["task_id"], "mention.withdraw",
           {"mention_id": str(row["id"])})
    from ... import scheduler_dirty  # lazy: keeps import graph flat
    scheduler_dirty.mark_human_todo_sync(conn)
    conn.commit()
    return {"id": int(row["id"]), "task_id": row["task_id"],
            "role_slug": row["role_slug"], "payload": updated}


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

def has_mention_after(conn: sqlite3.Connection, task_id: str, entry: dict,
                      *, target: str, from_role: str | None = None,
                      slice_key: str | None = None,
                      step_id: str | None = None) -> bool:
    """mention 之后是否有指向 ``target`` 的 @提及（可选限定发送者）。

    角色→角色的忙等辅助：``scheduler_phases/advance.py::_waiting_for_busy_role``
    用它判断目标角色是否已经 @ 回来。它不回答“这条 @human 提醒还要不要处理”，
    因此刻意留在 :mod:`mention_lifecycle` 之外，由本模块直接按时间线顺序查询。
    """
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

def _waiting_human_base_clauses() -> list[str]:
    return [
        "task_id=?", "kind='mention'",
        f"{mention_intent.parked_sql()} != 0",
        "json_extract(payload_json, '$.target')='human'",
    ]


def _waiting_human_candidates(conn: sqlite3.Connection, task_id: str,
                              role: str, slice_key: str | None,
                              step_id: str | None) -> list[sqlite3.Row]:
    """Parked ``@human`` mentions authored by ``role``, newest first.

    The anchor is the mention identity/``created_at``, never ``run.started_at``:
    a resume/spawn rotates ``started_at`` and must not move an unanswered wait.
    Only human-target mentions qualify so a newer role-to-role mention from the
    same role cannot clear a blocking human wait.
    """
    clauses = _waiting_human_base_clauses()
    clauses.insert(2, "role_slug=?")
    params: list = [task_id, role]
    scope, scope_params = _mention_scope_sql(slice_key, step_id)
    clauses.extend(scope)
    params.extend(scope_params)
    return conn.execute(
        "SELECT id, role_slug, task_id, run_id, kind, payload_json, created_at, "
        "event_id, workflow_id, step_id, cycle_key, execution_no "
        "FROM activities WHERE " + " AND ".join(clauses) +
        " ORDER BY created_at DESC, id DESC",
        tuple(params),
    ).fetchall()


def waiting_human_mention_coords(conn: sqlite3.Connection,
                                 task_id: str | None) -> list[dict]:
    """Distinct ``(role_slug, step_id, cycle_key)`` of parked @human mentions.

    Used by batched read models to skip per-step mention lookups for idle
    steps without duplicating the parked/target predicate.
    """
    if not task_id:
        return []
    clauses = _waiting_human_base_clauses()
    return [dict(row) for row in conn.execute(
        "SELECT DISTINCT role_slug, step_id, cycle_key FROM activities "
        "WHERE " + " AND ".join(clauses), (task_id,)).fetchall()]


def pending_human_mention(conn: sqlite3.Connection, task_id: str | None,
                          role: str, slice_key: str | None = None, *,
                          step_id: str | None = None) -> dict | None:
    """Resolve the newest unresolved parked @human mention for one scope.

    Returns ``{id, created_at, step_id, cycle_key}`` for the live anchor, or
    ``None`` when settled/absent.  Delegates the lifecycle predicate to
    :mod:`anvil.services.mention_lifecycle`; the anchor is the mention row,
    never the mutable ``run.started_at``.
    """
    if not task_id:
        return None
    for row in _waiting_human_candidates(
            conn, task_id, role, slice_key, step_id):
        entry = _timeline_row("activity", row)
        payload = entry.get("payload") or {}
        # 新 slice 级决策路径优先：决策提及不参与旧启发式，也不回退到更早的等待。
        if payload.get("decision_id"):
            return None
        lc = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(row["id"]), slice_key=slice_key, step_id=step_id)
        settled = (
            lc.responded
            or lc.human_activity
            or lc.state is mention_lifecycle.MentionState.SUPERSEDED
            or lc.reason == mention_lifecycle.WITHDRAWN)
        if not settled:
            return {
                "id": int(row["id"]),
                "role_slug": row["role_slug"],
                "created_at": row["created_at"],
                "step_id": row["step_id"],
                "cycle_key": row["cycle_key"],
            }
    return None


def waiting_for_human(conn: sqlite3.Connection, task_id: str | None,
                      role: str, slice_key: str | None = None, *,
                      step_id: str | None = None,
                      since: str | None = None) -> bool:
    """该角色最新未结算 parked @human 的生命周期仍为 live → 合法 HITL 等待。

    判定统一委托 :func:`anvil.services.mention_lifecycle.resolve_mention_lifecycle`；
    本函数只保留调度器专属的收窄条件：

    - ``slice_key``/``step_id``：传给 lifecycle 作为证据作用域（与 timeline 一致）。
      没有 step 坐标的旧事件仍按 ``slice_key``（旧 cycle）归属，避免跨 cycle 误判。
    - 等待锚点是最新一条**未结算** parked ``@human`` mention 的身份/创建时间，
      不再由可变 ``run.started_at`` 推导：``mark_spawned``/resume/session reset
      重置 ``started_at`` 不会把未回答的旧等待推走；人类回复后已结算的旧锚点
      保持已结算，新的 ``@human`` mention 自然推进锚点。``since`` 仅为兼容既有
      调用签名保留，不再用于过滤——旧数据（无持久化标志的 legacy mention）也会
      保守地按 parked 可见，避免升级后看不见已有等待。
    - 带 ``decision_id`` 的提及由新决策路径的状态决定（pending 阻塞、answered/
      cancelled 放行），不进入旧启发式；遇到决策提及即停止回退，新路径优先。

    lifecycle 的两个事实在这里这样用：``responded``（人类直接回应）与
    ``human_activity``（作用域内任何后续人类活动）都会放行；``superseded``
    （角色 @ 回本角色，形成新的工作请求）同样放行；作者主动撤回
    （``suppressed(withdrawn)``）也放行——请求已被取消，不应无限等待。
    其它 ``suppressed`` 事件清除（step 恢复 / 简报确认 / 角色绑定）不释放 run，
    保持旧看门狗行为。
    """
    del since  # compatibility parameter; the anchor is the mention, not started_at
    return pending_human_mention(
        conn, task_id, role, slice_key, step_id=step_id) is not None

def timeline_events(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """timeline 的别名；避免调用方为了一个判断反复拼 audit/activities。"""
    return timeline(conn, tid)
