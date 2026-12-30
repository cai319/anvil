"""Mention delivery: one message + one delivery row per recipient (Raft-style).

A mention is still a single ``activities`` row (the message, with the legacy
``target``/``message`` payload keys preserved).  Delivery, wake, unread and
retry state live in ``mention_deliveries``:

    pending -> notified/woken -> read/answered
                       \\-> undeliverable (retry budget exhausted)
                       \\-> suppressed    (withdrawn / terminal object)

This module owns the whole delivery vocabulary so callers never assemble SQL:
``send`` writes the message and its deliveries, ``pending`` is the agent-inbox
read surface, ``mark``/``suspend``/``suppress_for_activity`` drive the state
machine, and ``process_due`` is the scheduler outbox (wake + backoff + L3 ops).
"""
from __future__ import annotations

import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from ..db.constants import _set_setting, _setting
from ..util import jdumps, jloads, new_id, now_iso

PENDING = "pending"
NOTIFIED = "notified"
WOKEN = "woken"
READ = "read"
ANSWERED = "answered"
UNDELIVERABLE = "undeliverable"
SUPPRESSED = "suppressed"

STATES = frozenset({
    PENDING, NOTIFIED, WOKEN, READ, ANSWERED, UNDELIVERABLE, SUPPRESSED})
UNREAD_STATES = (PENDING, NOTIFIED, WOKEN)
TERMINAL_STATES = (READ, ANSWERED, UNDELIVERABLE, SUPPRESSED)
# A recipient has responded once they read or answer the message.  Either
# closes the author's edit/withdraw window for the whole message.
RESPONDED_STATES = (READ, ANSWERED)
HUMAN = "human"
PSEUDO_ROLES = frozenset({"system", "workflow"})
MAX_RECIPIENTS = 20

# Legal state-machine moves. Same-state is an idempotent no-op.
_TRANSITIONS: dict[str, frozenset[str]] = {
    PENDING: frozenset({PENDING, NOTIFIED, WOKEN, READ, ANSWERED,
                        UNDELIVERABLE, SUPPRESSED}),
    NOTIFIED: frozenset({NOTIFIED, WOKEN, READ, ANSWERED,
                         UNDELIVERABLE, SUPPRESSED}),
    WOKEN: frozenset({WOKEN, READ, ANSWERED, UNDELIVERABLE, SUPPRESSED}),
    READ: frozenset({READ, ANSWERED}),
    ANSWERED: frozenset({ANSWERED}),
    UNDELIVERABLE: frozenset({UNDELIVERABLE}),
    SUPPRESSED: frozenset({SUPPRESSED}),
}

_ALLOWED_INTENT_FLAGS = frozenset({
    "cycle_id", "slice_key", "decision_id", "reply_to", "step_id", "run_id",
    "clarify", "need_reply", "notify", "park", "decision", "context", "event",
    "question_block", "answers", "free_text",
})


# --- addressing -------------------------------------------------------------


def _strip_one(message: str, name: str) -> str:
    pattern = (
        rf"^@\s*{re.escape(name)}"
        rf"(?=$|[\s，,。；;：:、!！?？）)\]】])"
        rf"\s*(?:[，,。；;：:、!！?？]\s*)?")
    match = re.match(pattern, message, flags=re.IGNORECASE)
    return message[match.end():] if match else message


def strip_leading_mentions(conn: sqlite3.Connection, message: str,
                           targets: list[str]) -> str:
    """Strip a leading run of ``@target`` tokens (slug or display name).

    Generalises the old single-target helper: every recipient may appear, the
    longest name wins, and repeated tokens are consumed until the body starts
    with real text.  A bare ``@humanity`` never loses its ``@human`` prefix.
    """
    text = str(message or "")
    names: set[str] = set()
    for target in targets:
        if not target:
            continue
        names.add(str(target))
        row = conn.execute(
            "SELECT display_name FROM roles WHERE slug=?", (target,)).fetchone()
        if row is not None and row["display_name"]:
            names.add(str(row["display_name"]))
    ordered = sorted((name for name in names if name), key=len, reverse=True)
    while True:
        for name in ordered:
            stripped = _strip_one(text, name)
            if stripped != text:
                text = stripped
                break
        else:
            return text


def _normalize_targets(mentions) -> list[str]:
    if isinstance(mentions, str):
        mentions = [mentions]
    out: list[str] = []
    seen: set[str] = set()
    for raw in mentions or []:
        target = str(raw or "").strip()
        if not target or target in seen:
            continue
        seen.add(target)
        out.append(target)
    if not out:
        raise ValueError("at least one mention recipient is required")
    if len(out) > MAX_RECIPIENTS:
        raise ValueError(f"too many recipients (max {MAX_RECIPIENTS})")
    return out


# --- write path -------------------------------------------------------------


def _ensure_delivery(conn: sqlite3.Connection, activity_id: int, task_id: str | None,
                     role_slug: str, state: str, *, now: str | None = None,
                     request_required: bool = False,
                     source_address: str | None = None,
                     target_address: str | None = None,
                     reply_scope: str | None = None) -> str:
    """Insert the delivery row, or move an unread row to ``state``.

    One row is one *request*: a reply-required mention addressed to a recipient.
    The row carries the request's context address so a reply can be processed in
    the context where it was asked, not where the answer happens to be typed.
    Terminal rows are never resurrected: an answered/suppressed delivery is a
    settled fact even if the message is mentioned again.
    """
    stamp = now or now_iso()
    existing = conn.execute(
        "SELECT id, state FROM mention_deliveries "
        "WHERE activity_id=? AND role_slug=?",
        (int(activity_id), role_slug)).fetchone()
    if existing is None:
        delivery_id = new_id()
        conn.execute(
            "INSERT INTO mention_deliveries "
            "(id, activity_id, task_id, role_slug, state, attempts, "
            " created_at, updated_at, reply_required, source_context_address, "
            " target_context_address, reply_scope) "
            "VALUES (?,?,?,?,?,0,?,?,?,?,?,?)",
            (delivery_id, int(activity_id), task_id, role_slug, state,
             stamp, stamp, 1 if request_required else 0, source_address,
             target_address, reply_scope))
        return delivery_id
    delivery_id = str(existing["id"])
    if existing["state"] in UNREAD_STATES:
        conn.execute(
            "UPDATE mention_deliveries SET state=?, updated_at=?, "
            "reply_required=MAX(reply_required, ?), "
            "source_context_address=COALESCE(source_context_address, ?), "
            "target_context_address=COALESCE(target_context_address, ?), "
            "reply_scope=COALESCE(reply_scope, ?) WHERE id=?",
            (state, stamp, 1 if request_required else 0, source_address,
             target_address, reply_scope, delivery_id))
    return delivery_id


def record_delivery_for_activity(conn: sqlite3.Connection, activity_id: int,
                                 task_id: str | None, target: str, *,
                                 state: str | None = None,
                                 request_required: bool = False,
                                 source_address: str | None = None,
                                 target_address: str | None = None,
                                 reply_scope: str | None = None) -> str | None:
    """Create the delivery for one mention activity (used by the legacy writer).

    Direct ``tasks.mention`` callers (workflow transitions, dispatch notices
    …) keep their old behaviour: the mention is visible in the agent inbox but
    is not an outbox job, hence ``woken``.  ``mentions.send`` upgrades the row
    to ``pending`` so the scheduler owns the wake.
    """
    if not target or target in PSEUDO_ROLES:
        return None
    chosen = state or (PENDING if target == HUMAN else WOKEN)
    return _ensure_delivery(
        conn, int(activity_id), task_id, str(target), chosen,
        request_required=request_required, source_address=source_address,
        target_address=target_address, reply_scope=reply_scope)


def send(conn: sqlite3.Connection, *, task_id: str, sender: str, body: str,
         mentions, thread_id: str | None = None,
         reply_to: str | int | None = None,
         intent_flags: dict | None = None, commit: bool = True) -> dict:
    """Write one mention activity plus one delivery row per recipient.

    The legacy payload keys (``target``/``message``) are preserved; new rows
    additionally carry ``recipients`` (and ``thread_id``/``reply_to`` when
    replying in a thread).  This function only writes state — wake happens in
    the scheduler outbox (``process_due``) or the caller's explicit wake path.
    """
    from . import tasks as tasks_service

    recipients = _normalize_targets(mentions)
    message = strip_leading_mentions(conn, body, recipients)
    # A human recipient owns the intent classification; otherwise the first
    # recipient is the message's address for the legacy payload key.
    primary = HUMAN if HUMAN in recipients else recipients[0]
    flags = {key: value for key, value in (intent_flags or {}).items()
             if key in _ALLOWED_INTENT_FLAGS}
    # Canonical callers pass ``cycle_id``; tasks_service.mention keeps its
    # legacy ``slice_key`` keyword at this adapter boundary.
    if "cycle_id" in flags:
        cycle_id = flags.pop("cycle_id")
        if "slice_key" not in flags:
            flags["slice_key"] = cycle_id
    # A formal decision has exactly one human owner; fanning it out would
    # require several humans to answer the same gate.
    if flags.get("decision") and recipients != [HUMAN]:
        raise ValueError("decision requires a single human recipient")
    # The caller may own the transaction for a request-bound reply. Never
    # commit the activity separately from the delivery rows assembled below.
    tasks_service.mention(conn, task_id, sender, primary, message, commit=False, **flags)
    row = conn.execute(
        "SELECT id, payload_json FROM activities "
        "WHERE task_id=? AND kind='mention' ORDER BY id DESC LIMIT 1",
        (task_id,)).fetchone()
    if row is None:  # pragma: no cover - tasks.mention always mirrors
        raise RuntimeError("mention activity was not written")
    activity_id = int(row["id"])
    payload = jloads(row["payload_json"], {})
    payload["recipients"] = recipients
    if thread_id:
        payload["thread_id"] = str(thread_id)
    if reply_to is not None:
        # Thread replies point at the parent activity.  Decision answers keep
        # their own ``reply_to`` via ``intent_flags`` when no thread is used.
        payload["reply_to"] = str(reply_to)
    conn.execute("UPDATE activities SET payload_json=? WHERE id=?",
                 (jdumps(payload), activity_id))
    request_required = bool(payload.get("reply_required")
                            or payload.get("decision_id")
                            or flags.get("need_reply"))
    source_address = payload.get("source_context_address")
    target_address = payload.get("target_context_address")
    reply_scope = payload.get("reply_scope")
    for target in recipients:
        _ensure_delivery(
            conn, activity_id, task_id, target, PENDING,
            request_required=request_required,
            source_address=jdumps(source_address) if source_address else None,
            target_address=jdumps(target_address) if target_address else None,
            reply_scope=reply_scope)
    if commit:
        conn.commit()
    result = {
        "activity_id": activity_id,
        "recipients": recipients,
        "task": tasks_service.get(conn, task_id),
    }
    if thread_id:
        result["thread_id"] = str(thread_id)
    if reply_to is not None:
        result["reply_to"] = str(reply_to)
    return result


def thread_parent(conn: sqlite3.Connection, *, task_id: str,
                  activity_id) -> sqlite3.Row | None:
    """Resolve ``activity_id`` to a mention activity in ``task_id``.

    ``reply_to`` historically doubles as a decision-answer id.  Only an id that
    actually names a mention activity in the same task is a thread parent;
    everything else keeps the legacy decision-answer path.
    """
    try:
        parent_id = int(str(activity_id).strip())
    except (TypeError, ValueError):
        return None
    row = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, created_at "
        "FROM activities WHERE id=? AND kind='mention'",
        (parent_id,)).fetchone()
    if row is None or row["task_id"] != task_id:
        return None
    return row


def reply(conn: sqlite3.Connection, *, activity_id, sender: str, body: str,
          mentions=None, intent_flags: dict | None = None,
          commit: bool = True) -> dict:
    """Append a reply message to a mention thread and deliver it.

    A reply is a *new* activity (the parent is never mutated).  Its deliveries
    go to the explicit ``mentions`` when supplied, otherwise back to the
    parent's sender.  Thread participants who are not addressed get no
    delivery, so they are neither woken nor handed new unread state.
    """
    parent = conn.execute(
        "SELECT id, task_id, role_slug, payload_json FROM activities "
        "WHERE id=? AND kind='mention'", (int(activity_id),)).fetchone()
    if parent is None:
        raise LookupError(activity_id)
    if not parent["task_id"]:
        raise ValueError("mention activity has no task")

    parent_payload = jloads(parent["payload_json"], {})
    thread_id = str(parent_payload.get("thread_id") or parent["id"])
    if mentions is None:
        default = str(parent["role_slug"] or HUMAN)
        if default in PSEUDO_ROLES:
            default = HUMAN
        mentions = [default]
    flags = dict(intent_flags or {})
    # The thread link is the message's reply_to; never let a producer flag
    # overwrite it with an unrelated decision id.
    flags.pop("reply_to", None)
    return send(
        conn, task_id=str(parent["task_id"]), sender=sender, body=body,
        mentions=mentions, thread_id=thread_id, reply_to=int(parent["id"]),
        intent_flags=flags, commit=commit)


# --- read surface -----------------------------------------------------------


def pending(conn: sqlite3.Connection, role: str, *, task_id: str | None = None,
            cursor: int | None = None) -> list[dict]:
    """Unread deliveries addressed to ``role`` (agent-inbox read surface)."""
    clauses = [
        "d.role_slug=?",
        "d.state IN ('pending','notified','woken')",
        "a.kind='mention'",
        "(a.role_slug IS NULL OR a.role_slug<>?)",
    ]
    params: list = [role, role]
    if task_id:
        clauses.append("a.task_id=?")
        params.append(task_id)
    if cursor is not None:
        clauses.append("a.id>?")
        params.append(int(cursor))
    rows = conn.execute(
        "SELECT d.id AS delivery_id, d.activity_id, d.task_id, d.role_slug, "
        "       d.state, d.attempts, a.role_slug AS sender, a.payload_json, "
        "       a.created_at "
        "FROM mention_deliveries d JOIN activities a ON a.id=d.activity_id "
        "WHERE " + " AND ".join(clauses) + " ORDER BY a.id",
        tuple(params)).fetchall()
    out: list[dict] = []
    for r in rows:
        payload = jloads(r["payload_json"], {})
        out.append({
            "delivery_id": r["delivery_id"],
            "activity_id": r["activity_id"],
            "task_id": r["task_id"],
            "role_slug": r["role_slug"],
            "sender": r["sender"] or "system",
            "state": r["state"],
            "attempts": int(r["attempts"] or 0),
            "message": str(payload.get("message") or ""),
            "target": payload.get("target"),
            "recipients": payload.get("recipients"),
            "payload": payload,
            "created_at": r["created_at"],
        })
    return out


# --- human delivery state ---------------------------------------------------


def human_delivery(conn: sqlite3.Connection, activity_id: int):
    """The one human delivery row of a mention activity, if materialised."""
    return conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=? AND role_slug=?",
        (int(activity_id), HUMAN)).fetchone()


def human_state(conn: sqlite3.Connection, activity_id: int) -> str | None:
    row = human_delivery(conn, activity_id)
    return str(row["state"]) if row is not None else None


def mark_human(conn: sqlite3.Connection, activity_id: int, state: str, *,
               by: str | None = None, note: str | None = None,
               now: str | None = None) -> bool:
    """Move the human delivery of one mention (terminal rows stay settled).

    Human inbox actions (acknowledge/read, reply/decision=answered) write here;
    role deliveries are never touched by this helper.
    """
    row = human_delivery(conn, activity_id)
    if row is None or str(row["state"]) == state:
        return False
    try:
        mark(conn, str(row["id"]), state, by=by, note=note, now=now)
    except ValueError:  # terminal row -> not resurrected
        return False
    return True


def answer_human_deliveries(conn: sqlite3.Connection, *, task_id: str,
                            sender_role: str, state: str = ANSWERED,
                            by: str | None = None) -> int:
    """Answer the human deliveries addressed by ``sender_role`` on a task.

    This mirrors ``mention_lifecycle``'s "human replied to the sender" rule:
    only human deliveries whose mention was authored by ``sender_role`` move;
    role deliveries and mentions from other senders are untouched.
    """
    if state not in (READ, ANSWERED):
        raise ValueError("human delivery answer state must be read/answered")
    rows = conn.execute(
        "SELECT d.id FROM mention_deliveries d "
        "JOIN activities a ON a.id=d.activity_id "
        "WHERE d.task_id=? AND d.role_slug=? AND a.role_slug=? "
        "  AND d.state IN ('pending','notified','woken','read')",
        (str(task_id), HUMAN, str(sender_role))).fetchall()
    changed = 0
    for row in rows:
        try:
            mark(conn, str(row["id"]), state, by=by)
        except ValueError:
            continue
        changed += 1
    return changed


# --- reply requests (v1.86.1) -------------------------------------------------

#: States in which a reply request is still waiting for its recipient.
OPEN_REQUEST_STATES = (PENDING, NOTIFIED, WOKEN, READ)


def request_row(conn: sqlite3.Connection, request_id: str) -> sqlite3.Row | None:
    """One reply request (a ``mention_deliveries`` row) by id."""
    return conn.execute(
        "SELECT * FROM mention_deliveries WHERE id=?",
        (str(request_id),)).fetchone()


def human_request_id(conn: sqlite3.Connection, activity_id: int) -> str | None:
    """The human reply request of a mention (None when no reply was needed)."""
    row = conn.execute(
        "SELECT id FROM mention_deliveries WHERE activity_id=? "
        "AND role_slug=? AND reply_required=1 LIMIT 1",
        (int(activity_id), HUMAN)).fetchone()
    return str(row["id"]) if row else None


def open_requests(conn: sqlite3.Connection, *, task_id: str,
                  recipient: str, author: str | None = None) -> list[dict]:
    """Open reply requests addressed to ``recipient`` (optionally from author).

    Newest first. This is the fallback for legacy replies that do not name a
    request; callers must settle at most one and never broadcast.
    """
    placeholders = ",".join("?" for _ in OPEN_REQUEST_STATES)
    clauses = [
        "d.task_id=?",
        "d.role_slug=?",
        "d.reply_required=1",
        f"d.state IN ({placeholders})",
    ]
    params: list = [str(task_id), str(recipient), *OPEN_REQUEST_STATES]
    if author is not None:
        clauses.append("a.role_slug=?")
        params.append(str(author))
    rows = conn.execute(
        "SELECT d.* FROM mention_deliveries d "
        "JOIN activities a ON a.id=d.activity_id "
        "WHERE " + " AND ".join(clauses) + " ORDER BY d.rowid DESC", params
    ).fetchall()
    return [dict(row) for row in rows]


def settle_request(conn: sqlite3.Connection, request_id: str, *,
                   by: str | None = None, reply_activity_id: int | None = None,
                   handled_in: dict | None = None) -> dict | None:
    """Settle exactly one reply request; never a sibling request.

    ``READ`` and unread states may move to answered; terminal rows are left
    alone (idempotent None). The reply activity/handled-in address is recorded
    so the exchange is attributable in the timeline.
    """
    row = request_row(conn, request_id)
    if row is None or not int(row["reply_required"] or 0):
        return None
    if str(row["state"]) not in OPEN_REQUEST_STATES:
        return None
    try:
        mark(conn, str(request_id), ANSWERED, by=by)
    except ValueError:
        return None
    conn.execute(
        "UPDATE mention_deliveries SET answered_by_activity_id=?, "
        "handled_in_context_address=COALESCE(?, handled_in_context_address) "
        "WHERE id=?",
        (int(reply_activity_id) if reply_activity_id is not None else None,
         jdumps(handled_in) if handled_in is not None else None,
         str(request_id)))
    return dict(request_row(conn, request_id))


# --- state machine ----------------------------------------------------------


def _delivery(conn: sqlite3.Connection, delivery_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM mention_deliveries WHERE id=?",
                       (str(delivery_id),)).fetchone()
    if row is None:
        raise LookupError(delivery_id)
    return row


def mark(conn: sqlite3.Connection, delivery_id: str, state: str, *,
         by: str | None = None, note: str | None = None,
         now: str | None = None) -> dict:
    """Move one delivery through the state machine (idempotent same-state)."""
    state = str(state)
    if state not in STATES:
        raise ValueError(f"unknown delivery state {state!r}")
    row = _delivery(conn, delivery_id)
    current = str(row["state"])
    if state not in _TRANSITIONS.get(current, frozenset()):
        raise ValueError(
            f"illegal mention delivery transition {current!r} -> {state!r}")
    stamp = now or now_iso()
    resolved_at = stamp if state in TERMINAL_STATES else None
    resolved_by = (by or "system") if state in TERMINAL_STATES else None
    conn.execute(
        "UPDATE mention_deliveries SET state=?, updated_at=?, "
        "next_attempt_at=CASE WHEN ? THEN NULL ELSE next_attempt_at END, "
        "resolved_at=COALESCE(?, resolved_at), "
        "resolved_by=COALESCE(?, resolved_by), "
        "last_error=COALESCE(?, last_error) WHERE id=?",
        (state, stamp, state not in (PENDING, NOTIFIED), resolved_at,
         resolved_by, note, str(delivery_id)))
    if state in (WOKEN, READ, ANSWERED, SUPPRESSED):
        resolve_delivery_ops(
            conn, task_id=row["task_id"], role_slug=str(row["role_slug"]),
            delivery_id=str(row["id"]), by=by or "system",
            note=note or f"delivery {state}")
    return dict(_delivery(conn, delivery_id))


def mark_activity(conn: sqlite3.Connection, activity_id: int, state: str, *,
                  by: str | None = None) -> int:
    """Mark every unread delivery of one activity (used after a synchronous wake)."""
    rows = conn.execute(
        "SELECT id FROM mention_deliveries WHERE activity_id=? "
        "AND state IN ('pending','notified','woken')",
        (int(activity_id),)).fetchall()
    for row in rows:
        mark(conn, row["id"], state, by=by)
    return len(rows)


def responded_recipients(conn: sqlite3.Connection,
                         activity_id: int) -> list[str]:
    """Recipients of one message that already read or answered it.

    Edit/withdraw are message-level: the first response by *any* recipient
    settles the whole message, so the author may no longer change it.
    """
    placeholders = ",".join("?" for _ in RESPONDED_STATES)
    rows = conn.execute(
        "SELECT role_slug FROM mention_deliveries WHERE activity_id=? "
        f"AND state IN ({placeholders}) ORDER BY role_slug",
        (int(activity_id), *RESPONDED_STATES)).fetchall()
    return [str(row["role_slug"]) for row in rows]


def suppress_for_activity(conn: sqlite3.Connection, activity_id: int, *,
                          note: str | None = None, by: str | None = None) -> int:
    """Suppress every still-unresponded delivery of a withdrawn message.

    Read/answered deliveries are settled responses and are left untouched; a
    retry-exhausted ``undeliverable`` delivery is still unresponded, so a
    withdrawal suppresses it too.  Each recipient target's L3 ops card is
    resolved with the cancellation (idempotent).
    """
    stamp = now_iso()
    targets = conn.execute(
        "SELECT DISTINCT task_id, role_slug FROM mention_deliveries "
        "WHERE activity_id=?", (int(activity_id),)).fetchall()
    cur = conn.execute(
        "UPDATE mention_deliveries SET state=?, updated_at=?, resolved_at=?, "
        "resolved_by=?, next_attempt_at=NULL, last_error=COALESCE(?, last_error) "
        "WHERE activity_id=? AND state IN "
        "('pending','notified','woken','undeliverable')",
        (SUPPRESSED, stamp, stamp, "suppress", note, int(activity_id)))
    for target in targets:
        resolve_delivery_ops(
            conn, task_id=target["task_id"], role_slug=str(target["role_slug"]),
            by=by or "system", note=note or "mention withdrawn")
    return cur.rowcount


def ops_target_id(task_id: str | None, role_slug: str) -> str:
    """Stable HumanTodo object id aggregating L3 delivery cards per target."""
    return f"{task_id or '-'}:{role_slug}"


def _delivery_todo_matches_target(todo_row, task_id: str | None,
                                  role_slug: str) -> bool:
    context = jloads(todo_row["context"], {}) or {}
    return (
        str(context.get("task_id") or "-") == str(task_id or "-")
        and str(context.get("role_slug") or "") == str(role_slug))


def _resolve_open_delivery_ops(conn: sqlite3.Connection, *, task_id: str | None,
                               role_slug: str, delivery_id: str | None = None,
                               by: str = "system", note: str | None = None,
                               exclude_object_ids: tuple[str, ...] = ()) -> int:
    from . import human_todos

    try:
        rows = conn.execute(
            "SELECT id, object_id, context FROM human_todos "
            "WHERE object_type='mention_delivery' AND action='repair' "
            "AND state='open'").fetchall()
    except sqlite3.OperationalError:  # pragma: no cover - pre-H3 schema
        return 0
    target_key = ops_target_id(task_id, role_slug)
    excluded = {str(item) for item in exclude_object_ids}
    changed = 0
    for row in rows:
        object_id = str(row["object_id"])
        if object_id in excluded:
            continue
        matches = (
            object_id == target_key
            or _delivery_todo_matches_target(row, task_id, role_slug)
            or (delivery_id is not None and object_id == str(delivery_id)))
        if not matches:
            continue
        human_todos.resolve(conn, str(row["id"]), by=by, note=note)
        changed += 1
    return changed


def resolve_delivery_ops(conn: sqlite3.Connection, *, task_id: str | None,
                         role_slug: str, delivery_id: str | None = None,
                         by: str = "system", note: str | None = None) -> int:
    """Resolve the aggregated L3 card (and legacy per-delivery cards) for one target."""
    return _resolve_open_delivery_ops(
        conn, task_id=task_id, role_slug=role_slug, delivery_id=delivery_id,
        by=by, note=note)


def resolve_activity_delivery_ops(conn: sqlite3.Connection, activity_id: int, *,
                                  by: str = "system",
                                  note: str | None = None) -> int:
    """Resolve L3 cards for every recipient target of one mention activity."""
    rows = conn.execute(
        "SELECT DISTINCT task_id, role_slug FROM mention_deliveries "
        "WHERE activity_id=?", (int(activity_id),)).fetchall()
    changed = 0
    for row in rows:
        changed += resolve_delivery_ops(
            conn, task_id=row["task_id"], role_slug=str(row["role_slug"]),
            by=by, note=note)
    return changed


def undeliverable_ops(conn: sqlite3.Connection, delivery_id: str):
    """Float retry-exhausted deliveries as one L3 card per target (idempotent)."""
    from . import human_todos

    row = conn.execute(
        "SELECT d.*, a.payload_json, a.role_slug AS sender FROM mention_deliveries d "
        "LEFT JOIN activities a ON a.id=d.activity_id WHERE d.id=?",
        (str(delivery_id),)).fetchone()
    if row is None:
        return None
    target_key = ops_target_id(row["task_id"], row["role_slug"])
    # Older rows created one card per delivery_id; fold them into the target card.
    _resolve_open_delivery_ops(
        conn, task_id=row["task_id"], role_slug=str(row["role_slug"]),
        delivery_id=str(row["id"]), by="system",
        note="aggregated into target delivery ops card",
        exclude_object_ids=(target_key,))
    failed_rows = conn.execute(
        "SELECT id, activity_id FROM mention_deliveries WHERE task_id IS ? "
        "AND role_slug=? AND state=? ORDER BY updated_at, id",
        (row["task_id"], row["role_slug"], UNDELIVERABLE)).fetchall()
    delivery_ids = [str(item["id"]) for item in failed_rows] or [str(row["id"])]
    activity_ids: list[int] = []
    for item in failed_rows:
        activity_id = int(item["activity_id"])
        if activity_id not in activity_ids:
            activity_ids.append(activity_id)
    payload = jloads(row["payload_json"], {})
    message = str(payload.get("message") or "")
    title = f"提及投递失败：@{row['role_slug']}（任务 {row['task_id'] or '-'}）"
    context = {
        "delivery_id": str(row["id"]),
        "activity_id": int(row["activity_id"]),
        "delivery_ids": delivery_ids,
        "activity_ids": activity_ids,
        "failed_count": len(failed_rows) or 1,
        "task_id": row["task_id"],
        "role_slug": row["role_slug"],
        "sender": row["sender"],
        "message": message,
        "attempts": int(row["attempts"] or 0),
        "last_error": row["last_error"],
    }
    existing = human_todos.get(conn, ("mention_delivery", target_key, "repair"))
    reopen = (existing is not None
              and existing.state is human_todos.HumanTodoState.RESOLVED)
    todo = human_todos.upsert(
        conn, "mention_delivery", target_key, "repair", "l3_ops",
        source="mention_delivery", blocking=False,
        title=title,
        context=context,
        expected_action=("请在「决策与复核」中核对责任人和角色权限，必要时改派"
                         if payload.get("review_request")
                         else "检查收件角色运行状态，必要时重试或人工转达"),
        evidence_refs=[
            {"type": "mention_delivery", "id": item}
            for item in delivery_ids],
        provenance="mention_delivery",
        task_id=row["task_id"],
        reopen=reopen)
    conn.execute(
        "UPDATE mention_deliveries SET wake_ref=COALESCE(wake_ref, ?) WHERE id=?",
        (todo.id, str(row["id"])))
    return todo


# --- scheduler outbox -------------------------------------------------------


def _add_seconds(stamp: str, seconds: int) -> str:
    text = str(stamp)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    base = datetime.fromisoformat(text)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return (base + timedelta(seconds=int(seconds))).isoformat()


def claim_wake(conn: sqlite3.Connection, delivery_id: str, now: str, *,
               attempts: int = 0, next_at: str | None = None) -> str | None:
    """Reserve one pending delivery across the commit before an external pump.

    Use the same two-minute crash recovery window as review dispatch. A stale
    batch cannot reclaim a row that another sender has already rescheduled.
    """
    if next_at is not None and next_at > now:
        return None
    lease = _add_seconds(now, 120)
    claimed = conn.execute(
        "UPDATE mention_deliveries SET next_attempt_at=? WHERE id=? "
        "AND state IN ('pending','notified') AND attempts=? AND next_attempt_at IS ?",
        (lease, delivery_id, attempts, next_at))
    return lease if claimed.rowcount else None


def release_wake(conn: sqlite3.Connection, delivery_id: str, lease: str) -> bool:
    """Only the current owner may settle a still pending delivery."""
    owned = conn.execute(
        "UPDATE mention_deliveries SET next_attempt_at=NULL WHERE id=? "
        "AND state IN ('pending','notified') AND next_attempt_at=?",
        (delivery_id, lease))
    return bool(owned.rowcount)


def _target_available(conn: sqlite3.Connection, target: str) -> bool:
    from . import roles

    if not target or target in PSEUDO_ROLES or target == HUMAN:
        return False
    if target == roles.ONBOARDING_SLUG:
        return True
    role = roles.get(conn, target)
    return role is not None and bool(role.get("enabled", True))


def _fail_delivery(conn: sqlite3.Connection, row: sqlite3.Row, error: str,
                   now: str, *, permanent: bool = False) -> str:
    from .. import config

    attempts = int(row["attempts"] or 0) + 1
    max_attempts = max(1, int(getattr(
        config, "MENTION_DELIVERY_MAX_ATTEMPTS", 3) or 3))
    if permanent or attempts >= max_attempts:
        conn.execute(
            "UPDATE mention_deliveries SET state=?, attempts=?, last_error=?, "
            "next_attempt_at=NULL, resolved_at=?, resolved_by=?, updated_at=? "
            "WHERE id=?",
            (UNDELIVERABLE, attempts, error, now, "scheduler", now,
             str(row["id"])))
        undeliverable_ops(conn, str(row["id"]))
        return UNDELIVERABLE
    backoff = tuple(getattr(
        config, "MENTION_DELIVERY_BACKOFF", (30, 120, 600)) or (30,))
    next_at = _add_seconds(now, backoff[min(attempts - 1, len(backoff) - 1)])
    conn.execute(
        "UPDATE mention_deliveries SET state=?, attempts=?, last_error=?, "
        "next_attempt_at=?, updated_at=? WHERE id=?",
        (NOTIFIED, attempts, error, next_at, now, str(row["id"])))
    return NOTIFIED


DEFERRED_OUTCOME = "deferred"


def _capacity_blocked(outcome: dict) -> bool:
    """Only an occupied, positive-capacity pool can free a slot on its own."""
    if (outcome.get("status") != "blocked"
            or outcome.get("blocked_by") != "governance"):
        return False
    facts = outcome.get("facts") or {}
    limit, current = facts.get("limit"), facts.get("current")
    return (facts.get("pool") in ("role", "runtime", "system")
            and isinstance(limit, int) and isinstance(current, int)
            and 0 < limit <= current)


def _defer_delivery(conn: sqlite3.Connection, row: sqlite3.Row,
                    reason: str, now: str, *, capacity: bool = False) -> str:
    """Keep a temporarily undeliverable delivery pending without spending retry."""
    from .. import config

    delay = max(1, int(getattr(
        config, "MENTION_DELIVERY_DEFER_SECONDS", 300) or 300))
    if capacity:
        delay = min(delay, max(1, math.ceil(config.SCHEDULER_INTERVAL)))
    next_at = _add_seconds(now, delay)
    conn.execute(
        "UPDATE mention_deliveries SET last_error=?, next_attempt_at=?, "
        "updated_at=? WHERE id=?",
        (f"deferred: {reason}", next_at, now, str(row["id"])))
    return DEFERRED_OUTCOME


def _attempt_delivery(conn: sqlite3.Connection, row: sqlite3.Row, *,
                      orchestrator, db_path, now: str) -> str:
    from . import mention_wake

    activity = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, run_id, step_id, cycle_key "
        "FROM activities WHERE id=?", (int(row["activity_id"]),)).fetchone()
    if activity is None:
        return _fail_delivery(conn, row, "mention activity missing", now)
    payload = jloads(activity["payload_json"], {})
    if payload.get("review_request"):
        from . import finding_delivery

        try:
            return finding_delivery.dispatch(
                conn, row, payload, orchestrator=orchestrator, db_path=db_path, now=now)
        except Exception as exc:  # isolate an unavailable review from the outbox batch
            return _fail_delivery(conn, row, type(exc).__name__, now)
    lease = claim_wake(conn, row["id"], now, attempts=row["attempts"],
                       next_at=row["next_attempt_at"])
    if not lease:
        return DEFERRED_OUTCOME
    target = str(row["role_slug"])
    from . import tasks as tasks_service
    from . import workflow as workflow_service

    task = tasks_service.get(conn, activity["task_id"])
    if task is None:
        return _fail_delivery(conn, row, "task missing", now)
    if task.get("archived_at") or task["status"] in tasks_service.TERMINAL_TASK_STATUSES:
        # Capacity may return after the handoff was completed another way.
        mark(conn, row["id"], SUPPRESSED, by="scheduler",
             note="task finished or archived", now=now)
        return SUPPRESSED
    if not _target_available(conn, target):
        return _fail_delivery(conn, row, f"role {target!r} missing or disabled", now)
    message = str(payload.get("message") or "")
    sender = activity["role_slug"] or HUMAN
    wf = workflow_service.get_for_task(conn, activity["task_id"])
    conn.commit()  # publish ownership before waking outside the write lock
    outcome: dict = {}
    error = None
    try:
        woke = mention_wake.wake_mentioned_role(
            conn, orchestrator, db_path, task, target, message, sender, wf,
            source_slice_key=activity["cycle_key"],
            source_run_id=activity["run_id"],
            source_step_id=activity["step_id"],
            request_id=str(row["id"]) if int(row["reply_required"] or 0) else None,
            delivery_id=str(row["id"]), outcome=outcome)
    except Exception as exc:  # noqa: BLE001 - one delivery must not stop the batch
        error = f"{type(exc).__name__}: {exc}"
    if not release_wake(conn, row["id"], lease):
        return DEFERRED_OUTCOME
    if error:
        return _fail_delivery(conn, row, error, now)
    if not woke:
        reason = str(outcome.get("reason") or "").strip()
        capacity = _capacity_blocked(outcome)
        if outcome.get("status") == DEFERRED_OUTCOME or capacity:
            # A busy target or a full pool has not attempted delivery yet.
            return _defer_delivery(conn, row, reason or "target busy", now,
                                   capacity=capacity)
        detail = (f"wake blocked: {reason}" if reason else "wake produced no run")
        return _fail_delivery(conn, row, detail, now)
    conn.execute(
        "UPDATE mention_deliveries SET state=?, attempts=?, last_error=NULL, "
        "next_attempt_at=NULL, updated_at=? WHERE id=?",
        (WOKEN, int(row["attempts"] or 0) + 1, now, str(row["id"])))
    resolve_delivery_ops(
        conn, task_id=row["task_id"], role_slug=target,
        delivery_id=str(row["id"]), by="system", note="delivery succeeded")
    return WOKEN


def process_due(conn: sqlite3.Connection, *, orchestrator=None, db_path=None,
                now: str | None = None, limit: int | None = None) -> dict:
    """Wake due role deliveries; retry with backoff, float L3 ops when exhausted.

    The scheduler phase calls this once per tick; tests pass a fake ``now`` so
    the retry clock is deterministic.  Human deliveries are left to the human
    inbox, never woken here.
    """
    from .. import config

    stamp = now or now_iso()
    batch = int(limit or getattr(config, "MENTION_DELIVERY_BATCH", 50) or 50)
    rows = conn.execute(
        "SELECT * FROM mention_deliveries "
        "WHERE state IN ('pending','notified') "
        "  AND role_slug NOT IN ('human','system','workflow') "
        "  AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
        "ORDER BY COALESCE(next_attempt_at, created_at), activity_id, id LIMIT ?",
        (stamp, batch)).fetchall()
    report = {"attempted": len(rows), "woken": 0, "retried": 0,
              "undeliverable": 0, "deferred": 0}
    for row in rows:
        outcome = _attempt_delivery(
            conn, row, orchestrator=orchestrator, db_path=db_path, now=stamp)
        if outcome == WOKEN:
            report["woken"] += 1
        elif outcome == UNDELIVERABLE:
            report["undeliverable"] += 1
        elif outcome == SUPPRESSED:
            report["suppressed"] = report.get("suppressed", 0) + 1
        elif outcome == DEFERRED_OUTCOME:
            report["deferred"] += 1
        else:
            report["retried"] += 1
    return report


# --- legacy backfill --------------------------------------------------------


def _backfill_state(conn: sqlite3.Connection, activity_id: int,
                    target: str) -> str:
    if target != HUMAN:
        return READ  # historical role mentions count as already seen
    from . import mention_lifecycle

    lifecycle = mention_lifecycle.resolve_mention_lifecycle(
        conn, int(activity_id), task_scoped=True)
    state = lifecycle.state.value
    if state == "answered":
        return ANSWERED
    if state == "suppressed":
        return SUPPRESSED
    return READ


def backfill(conn: sqlite3.Connection) -> int:
    """Idempotently materialise deliveries for legacy mention activities.

    Human targets derive answered/read/suppressed from ``mention_lifecycle``;
    historical role targets are read (they were never outbox jobs).  A marker
    keeps startup cheap; the unique key makes a forced re-run a no-op.
    """
    if _setting(conn, "schema.mention_deliveries_backfill_v1"):
        return 0
    rows = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, created_at "
        "FROM activities WHERE kind='mention' ORDER BY id").fetchall()
    created = 0
    for row in rows:
        payload = jloads(row["payload_json"], {})
        raw = payload.get("recipients")
        targets = list(raw) if isinstance(raw, list) else [payload.get("target")]
        seen: set[str] = set()
        for raw_target in targets:
            target = str(raw_target or "").strip()
            if not target or target in seen or target in PSEUDO_ROLES:
                continue
            seen.add(target)
            exists = conn.execute(
                "SELECT 1 FROM mention_deliveries WHERE activity_id=? "
                "AND role_slug=?", (int(row["id"]), target)).fetchone()
            if exists is not None:
                continue
            state = _backfill_state(conn, int(row["id"]), target)
            stamp = row["created_at"] or now_iso()
            conn.execute(
                "INSERT INTO mention_deliveries "
                "(id, activity_id, task_id, role_slug, state, attempts, "
                " created_at, updated_at, resolved_at, resolved_by) "
                "VALUES (?,?,?,?,?,0,?,?,?,?)",
                (new_id(), int(row["id"]), row["task_id"], target, state,
                 stamp, stamp,
                 stamp if state in TERMINAL_STATES else None,
                 "migration" if state in TERMINAL_STATES else None))
            created += 1
    _set_setting(conn, "schema.mention_deliveries_backfill_v1", "1")
    conn.commit()
    return created
