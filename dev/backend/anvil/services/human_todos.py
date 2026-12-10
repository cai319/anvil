"""HumanTodo: the single authoritative "human needs to act" object (H3).

A todo is keyed by ``(object_type, object_id, action)``. One row per key; the
row carries its current state and moves in place. The module is the only writer
of ``human_todos`` and never commits: callers own the transaction.

Producers upsert event-driven todos; ``sync`` materializes the predicate-driven
ones at startup and on every reconcile tick. The inbox is an adapter over
``list_open`` — there is no second collector path.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Sequence

from .. import config
from ..util import jdumps, jloads, new_id, now_iso, seconds_since
from . import child_handoff, ledger

# --- kinds / states ---------------------------------------------------------


class HumanTodoKind(str, Enum):
    L1_GATE = "l1_gate"
    L2_REQUEST = "l2_request"
    L3_OPS = "l3_ops"
    L4_NOTICE = "l4_notice"


class HumanTodoState(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


# ``(kind, object_type, action)`` is the controlled vocabulary from spec §14.
# Producers declare the kind; an unknown or mismatched combination is rejected.
VOCABULARY: frozenset[tuple[str, str, str]] = frozenset({
    ("l1_gate", "workflow_step", "review"),
    ("l1_gate", "workflow_step", "approve_acceptance"),
    ("l1_gate", "workflow_step", "rework_escalation"),
    ("l1_gate", "decision_request", "answer"),
    ("l1_gate", "finding", "confirm"),
    ("l1_gate", "finding", "mark_false_positive"),
    ("l1_gate", "finding", "request_changes"),
    ("l1_gate", "finding_board", "confirm_board"),
    ("l1_gate", "board_draft", "approve"),
    ("l1_gate", "task", "review"),
    ("l1_gate", "task", "rework_escalation"),
    ("l1_gate", "clarification", "confirm_brief"),
    ("l1_gate", "clarification", "skip_brief"),
    # Human governance approvals (not task-scoped; blocking means the source
    # process cannot proceed).
    ("l1_gate", "lesson", "approve"),
    ("l1_gate", "proposal", "approve"),
    ("l1_gate", "action_card", "approve"),
    ("l1_gate", "sandbox_job", "approve"),
    # Governance follow-ups: human decisions that do not block a task.
    ("l1_gate", "rsi_candidate", "approve"),
    ("l1_gate", "runtime_proposal", "transition"),
    ("l2_request", "mention", "reply"),
    # #307: one escalation per blocker. The blocker is the object; L2 appears
    # in the human inbox, L3 stays on the governance surface.
    ("l2_request", "blocker", "escalate"),
    ("l3_ops", "blocker", "escalate"),
    ("l4_notice", "mention", "acknowledge_notice"),
    ("l4_notice", "task", "acknowledge_notice"),
    ("l3_ops", "run", "repair"),
    ("l3_ops", "workflow", "repair"),
    ("l3_ops", "task", "repair"),
    # v1.84 mention delivery outbox: retry budget exhausted.
    ("l3_ops", "mention_delivery", "repair"),
})


@dataclass(frozen=True)
class HumanTodo:
    id: str
    object_type: str
    object_id: str
    action: str
    kind: HumanTodoKind
    state: HumanTodoState
    blocking: bool
    title: str = ""
    context: Any = None
    expected_action: str = ""
    evidence_refs: tuple[dict, ...] = ()
    provenance: str = ""
    task_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    due_at: str | None = None
    resolved_at: str | None = None
    resolved_by: str | None = None
    superseded_by: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.object_type, self.object_id, self.action)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "object_type": self.object_type,
            "object_id": self.object_id,
            "action": self.action,
            "kind": self.kind.value,
            "state": self.state.value,
            "blocking": self.blocking,
            "title": self.title,
            "context": self.context,
            "expected_action": self.expected_action,
            "evidence_refs": list(self.evidence_refs),
            "provenance": self.provenance,
            "task_id": self.task_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "due_at": self.due_at,
            "resolved_at": self.resolved_at,
            "resolved_by": self.resolved_by,
            "superseded_by": self.superseded_by,
        }


# --- vocabulary helpers -----------------------------------------------------


def _normalize_kind(kind: str | HumanTodoKind) -> HumanTodoKind:
    try:
        return kind if isinstance(kind, HumanTodoKind) else HumanTodoKind(str(kind))
    except ValueError as exc:
        raise ValueError(
            f"unknown human todo kind {kind!r}; expected one of "
            f"{', '.join(k.value for k in HumanTodoKind)}") from exc


def validate_combination(kind: str | HumanTodoKind, object_type: str,
                         action: str) -> HumanTodoKind:
    """Return the validated kind or raise a clear vocabulary error."""
    normalized = _normalize_kind(kind)
    combo = (normalized.value, str(object_type), str(action))
    if combo not in VOCABULARY:
        allowed = sorted(
            f"{ot}:{act}" for k, ot, act in VOCABULARY if k == normalized.value)
        raise ValueError(
            f"human todo vocabulary violation: ({normalized.value!r}, "
            f"{object_type!r}, {action!r}) is not a declared combination; "
            f"allowed {normalized.value} object:action pairs: "
            f"{', '.join(allowed) or '<none>'}")
    return normalized


# --- row plumbing -----------------------------------------------------------


_SELECT = "SELECT * FROM human_todos "


def _row_to_todo(row: sqlite3.Row) -> HumanTodo:
    return HumanTodo(
        id=str(row["id"]),
        object_type=str(row["object_type"]),
        object_id=str(row["object_id"]),
        action=str(row["action"]),
        kind=HumanTodoKind(str(row["kind"])),
        state=HumanTodoState(str(row["state"])),
        blocking=bool(row["blocking"]),
        title=str(row["title"] or ""),
        context=jloads(row["context"], None),
        expected_action=str(row["expected_action"] or ""),
        evidence_refs=tuple(jloads(row["evidence_refs_json"], []) or []),
        provenance=str(row["provenance"] or ""),
        task_id=row["task_id"],
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
        due_at=row["due_at"],
        resolved_at=row["resolved_at"],
        resolved_by=row["resolved_by"],
        superseded_by=row["superseded_by"],
    )


def _by_key(conn: sqlite3.Connection, object_type: str, object_id: str,
            action: str) -> sqlite3.Row | None:
    return conn.execute(
        _SELECT + "WHERE object_type=? AND object_id=? AND action=?",
        (str(object_type), str(object_id), str(action))).fetchone()


def _by_id(conn: sqlite3.Connection, todo_id: str) -> sqlite3.Row | None:
    return conn.execute(_SELECT + "WHERE id=?", (str(todo_id),)).fetchone()


def _parse_key(ref: Any) -> tuple[str, str, str] | None:
    if isinstance(ref, (tuple, list)) and len(ref) == 3:
        return (str(ref[0]), str(ref[1]), str(ref[2]))
    if isinstance(ref, str) and "::" in ref:
        parts = ref.split("::")
        if len(parts) == 3:
            return (parts[0], parts[1], parts[2])
    return None


def _lookup(conn: sqlite3.Connection, key_or_id: Any) -> sqlite3.Row | None:
    """Resolve an id, a 3-tuple key or a canonical ``a::b::c`` key."""
    if isinstance(key_or_id, HumanTodo):
        return _by_id(conn, key_or_id.id)
    if isinstance(key_or_id, (tuple, list)):
        return _by_key(conn, *key_or_id)
    raw = str(key_or_id)
    row = _by_id(conn, raw)
    if row is not None:
        return row
    parsed = _parse_key(raw)
    return _by_key(conn, *parsed) if parsed is not None else None


def _canonical_key(object_type: str, object_id: str, action: str) -> str:
    return f"{object_type}::{object_id}::{action}"


def _audit(conn: sqlite3.Connection, action: str, todo: HumanTodo | sqlite3.Row,
           *, actor: str | None = None, now: str | None = None,
           extra: dict | None = None) -> None:
    row = todo if isinstance(todo, sqlite3.Row) else None
    task_id = row["task_id"] if row is not None else todo.task_id
    payload = {
        "id": str(row["id"] if row is not None else todo.id),
        "object_type": str(row["object_type"] if row is not None else todo.object_type),
        "object_id": str(row["object_id"] if row is not None else todo.object_id),
        "action": str(row["action"] if row is not None else todo.action),
        "kind": str(row["kind"] if row is not None else todo.kind.value),
        "state": str(row["state"] if row is not None else todo.state.value),
    }
    if extra:
        payload.update(extra)
    ledger.emit_audit(
        conn, role_slug=actor, task_id=task_id, action=action,
        payload=payload, now=now)


def _sla_due_at(kind: HumanTodoKind, action: str, context: Any,
                base: str) -> str | None:
    """Default ``due_at`` from the H11 SLA policy (lazy import, no cycle)."""
    from . import hitl_metrics

    return hitl_metrics.due_at_for(
        base, kind.value, action=str(action), context=context)


def _default_due_at(existing: sqlite3.Row) -> str | None:
    """SLA due for an open row that was created before due dates existed."""
    return _sla_due_at(
        HumanTodoKind(str(existing["kind"])), str(existing["action"]),
        jloads(existing["context"], None), str(existing["created_at"]))


def _default_blocking(kind: HumanTodoKind, blocking: bool | None) -> bool:
    if kind is HumanTodoKind.L4_NOTICE:
        return False
    if kind is HumanTodoKind.L3_OPS:
        return False if blocking is None else bool(blocking)
    return True if blocking is None else bool(blocking)


# --- lifecycle --------------------------------------------------------------


def upsert(conn: sqlite3.Connection, object_type: str, object_id: str,
           action: str, kind: str | HumanTodoKind, *,
           blocking: bool | None = None,
           title: str = "",
           context: Any = None,
           expected_action: str = "",
           evidence_refs: Iterable[dict] | None = None,
           provenance: str = "",
           task_id: str | None = None,
           due_at: str | None = None,
           reopen: bool = False,
           now: str | None = None) -> HumanTodo:
    """Create or update the todo for ``(object_type, object_id, action)``.

    Idempotent by key. Open rows have their fields refreshed. Resolved rows stay
    closed unless ``reopen=True``; expired/superseded rows are terminal and can
    never be reopened. The caller owns the transaction.
    """
    validated = validate_combination(kind, object_type, action)
    object_type = str(object_type)
    object_id = str(object_id)
    action = str(action)
    stamp = now or now_iso()
    refs = [dict(item) for item in (evidence_refs or [])]
    fields = {
        "kind": validated.value,
        "blocking": _default_blocking(validated, blocking),
        "title": str(title or ""),
        "context_json": jdumps(context),
        "expected_action": str(expected_action or ""),
        "evidence_refs_json": jdumps(refs),
        "provenance": str(provenance or ""),
        "task_id": task_id,
        "due_at": due_at,
    }

    existing = _by_key(conn, object_type, object_id, action)
    if existing is None:
        todo_id = new_id()
        effective_due = due_at
        if effective_due is None:
            effective_due = _sla_due_at(validated, action, context, stamp)
        conn.execute(
            "INSERT INTO human_todos (id, object_type, object_id, action, kind, "
            "state, blocking, title, context, expected_action, evidence_refs_json, "
            "provenance, task_id, created_at, updated_at, due_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (todo_id, object_type, object_id, action, validated.value,
             HumanTodoState.OPEN.value, int(fields["blocking"]),
             fields["title"], fields["context_json"], fields["expected_action"],
             fields["evidence_refs_json"], fields["provenance"], task_id,
             stamp, stamp, effective_due))
        created = _by_id(conn, todo_id)
        _audit(conn, "human_todo.created", created, now=stamp,
               extra={"provenance": fields["provenance"]})
        return _row_to_todo(created)

    state = HumanTodoState(str(existing["state"]))
    if state is HumanTodoState.OPEN:
        return _refresh_open(conn, existing, fields, stamp)
    if state is HumanTodoState.RESOLVED and reopen:
        kept_task_id = task_id if task_id is not None else existing["task_id"]
        effective_due = due_at
        if effective_due is None:
            effective_due = _sla_due_at(validated, action, context, stamp)
        conn.execute(
            "UPDATE human_todos SET state=?, kind=?, blocking=?, title=?, "
            "context=?, expected_action=?, evidence_refs_json=?, provenance=?, "
            "task_id=?, due_at=?, resolved_at=NULL, resolved_by=NULL, "
            "superseded_by=NULL, updated_at=? WHERE id=?",
            (HumanTodoState.OPEN.value, validated.value,
             int(fields["blocking"]), fields["title"], fields["context_json"],
             fields["expected_action"], fields["evidence_refs_json"],
             fields["provenance"], kept_task_id, effective_due, stamp,
             existing["id"]))
        reopened = _by_id(conn, existing["id"])
        _audit(conn, "human_todo.updated", reopened, now=stamp,
               extra={"reopened": True, "previous_state": state.value})
        return _row_to_todo(reopened)
    if reopen:
        raise ValueError(
            f"human todo {existing['id']} is {state.value} (terminal) and "
            "cannot be reopened; create a new key or use reopen on a resolved todo")
    # Closed by an explicit transition: never silently reopen or overwrite.
    return _row_to_todo(existing)


def _refresh_open(conn: sqlite3.Connection, existing: sqlite3.Row,
                  fields: dict, stamp: str) -> HumanTodo:
    current = {
        "kind": str(existing["kind"]),
        "blocking": bool(existing["blocking"]),
        "title": str(existing["title"] or ""),
        "context": str(existing["context"] or "null"),
        "expected_action": str(existing["expected_action"] or ""),
        "evidence_refs_json": str(existing["evidence_refs_json"] or "[]"),
        "provenance": str(existing["provenance"] or ""),
        "task_id": existing["task_id"],
        "due_at": existing["due_at"],
    }
    if fields["task_id"] is None and current["task_id"] is not None:
        # A producer retry that omits task_id must not detach the todo from its
        # task (task filters drive list_open and the inbox adapter).
        fields = dict(fields, task_id=current["task_id"])
    if fields.get("due_at") is None:
        # SLA due dates are set once and never slid by a producer retry. Rows
        # materialized before H11 get their default filled in from created_at.
        fields = dict(fields, due_at=current["due_at"] or _default_due_at(existing))
    # ``fields`` carries the insert-time helper key ``context_json``; the
    # materialized column is ``context``.
    changes = {}
    for key, value in fields.items():
        column = "context" if key == "context_json" else key
        if current.get(column) != value:
            changes[column] = value
    if not changes:
        return _row_to_todo(existing)
    assignments = ", ".join(f"{column}=?" for column in changes)
    conn.execute(
        f"UPDATE human_todos SET {assignments}, updated_at=? WHERE id=?",
        (*changes.values(), stamp, existing["id"]))
    updated = _by_id(conn, existing["id"])
    _audit(conn, "human_todo.updated", updated, now=stamp,
           extra={"changed": sorted(changes)})
    return _row_to_todo(updated)


def get(conn: sqlite3.Connection, key_or_id: Any) -> HumanTodo | None:
    row = _lookup(conn, key_or_id)
    return _row_to_todo(row) if row is not None else None


def resolve(conn: sqlite3.Connection, key_or_id: Any, *, by: str,
            note: str | None = None, now: str | None = None) -> HumanTodo:
    """Resolve an open todo through its business action. Idempotent."""
    row = _lookup(conn, key_or_id)
    if row is None:
        raise LookupError(key_or_id)
    if HumanTodoState(str(row["state"])) is not HumanTodoState.OPEN:
        return _row_to_todo(row)
    stamp = now or now_iso()
    conn.execute(
        "UPDATE human_todos SET state=?, resolved_at=?, resolved_by=?, "
        "updated_at=? WHERE id=? AND state=?",
        (HumanTodoState.RESOLVED.value, stamp, by, stamp, row["id"],
         HumanTodoState.OPEN.value))
    resolved = _by_id(conn, row["id"])
    _audit(conn, "human_todo.resolved", resolved, actor=by, now=stamp,
           extra={"note": note})
    return _row_to_todo(resolved)


def resolve_key(conn: sqlite3.Connection, object_type: str, object_id: str,
                action: str, *, by: str = "human", note: str | None = None,
                now: str | None = None) -> bool:
    """Resolve an open todo for a business action; no-op when absent.

    The caller owns the transaction, so the resolution commits together with
    the business write. Used by approval endpoints to close the inbox card
    immediately instead of waiting for the next scheduler sync.
    """
    todo = get(conn, (object_type, str(object_id), action))
    if todo is None or todo.state is not HumanTodoState.OPEN:
        return False
    resolve(conn, todo.id, by=by, note=note, now=now)
    return True


def ack(conn: sqlite3.Connection, todo_id: str, *, by: str,
        now: str | None = None) -> HumanTodo:
    """Acknowledge an ``l4_notice`` only; L1/L2/L3 must use their action."""
    row = _by_id(conn, todo_id)
    if row is None:
        raise LookupError(todo_id)
    if HumanTodoKind(str(row["kind"])) is not HumanTodoKind.L4_NOTICE:
        raise ValueError(
            f"human todo {todo_id} is {row['kind']}; only l4_notice todos can "
            "be acknowledged (l1_gate/l2_request/l3_ops resolve through their action)")
    return resolve(conn, todo_id, by=by, now=now)


def supersede(conn: sqlite3.Connection, todo_id: str, *, by_key: Any,
              now: str | None = None) -> HumanTodo:
    """Mark a todo superseded and point at the successor key."""
    row = _by_id(conn, todo_id)
    if row is None:
        raise LookupError(todo_id)
    if HumanTodoState(str(row["state"])) is HumanTodoState.SUPERSEDED:
        return _row_to_todo(row)
    if isinstance(by_key, HumanTodo):
        successor = _canonical_key(*by_key.key)
    else:
        parsed = _parse_key(by_key)
        successor = _canonical_key(*parsed) if parsed is not None else str(by_key)
    stamp = now or now_iso()
    conn.execute(
        "UPDATE human_todos SET state=?, superseded_by=?, resolved_at=?, "
        "updated_at=? WHERE id=?",
        (HumanTodoState.SUPERSEDED.value, successor, stamp, stamp, todo_id))
    superseded = _by_id(conn, todo_id)
    _audit(conn, "human_todo.superseded", superseded, now=stamp,
           extra={"superseded_by": successor})
    return _row_to_todo(superseded)


def expire(conn: sqlite3.Connection, key_or_id: Any = None, *, by: str | None = None,
           note: str | None = None, object_type: str | None = None,
           object_id: str | None = None, now: str | None = None) -> int:
    """Expire one todo or every open todo for an object graph.

    ``expire(conn, id_or_key, by=...)`` expires one; passing ``object_type``
    (and optional ``object_id``) expires all matching open rows. Returns the
    number of rows transitioned. Expired todos are terminal.
    """
    stamp = now or now_iso()
    if key_or_id is not None:
        row = _lookup(conn, key_or_id)
        if row is None:
            raise LookupError(key_or_id)
        rows = [row]
    else:
        if object_type is None:
            raise ValueError("expire requires a key/id or an object_type")
        sql = _SELECT + "WHERE state=? AND object_type=?"
        params: list = [HumanTodoState.OPEN.value, str(object_type)]
        if object_id is not None:
            sql += " AND object_id=?"
            params.append(str(object_id))
        rows = conn.execute(sql, params).fetchall()

    expired = 0
    for row in rows:
        if HumanTodoState(str(row["state"])) is not HumanTodoState.OPEN:
            continue
        conn.execute(
            "UPDATE human_todos SET state=?, resolved_at=?, updated_at=? "
            "WHERE id=? AND state=?",
            (HumanTodoState.EXPIRED.value, stamp, stamp, row["id"],
             HumanTodoState.OPEN.value))
        expired += 1
        changed = _by_id(conn, row["id"])
        _audit(conn, "human_todo.expired", changed, actor=by, now=stamp,
               extra={"note": note, "object_graph": object_id is None})
    return expired


def list_todos(conn: sqlite3.Connection, *,
               kinds: Sequence[str | HumanTodoKind] | None = None,
               states: Sequence[str | HumanTodoState] | None = None,
               task_id: str | None = None, overdue: bool = False,
               now: str | None = None) -> list[HumanTodo]:
    """Todos filtered by kind/state/task and SLA overdue state.

    ``states`` defaults to open so existing callers keep the ``list_open``
    semantics; the HTTP read model passes an explicit state filter.
    """
    sql = _SELECT + "WHERE 1=1"
    params: list = []
    if states:
        normalized_states = [
            state.value if isinstance(state, HumanTodoState)
            else HumanTodoState(str(state)).value for state in states]
        sql += " AND state IN (" + ",".join("?" for _ in normalized_states) + ")"
        params.extend(normalized_states)
    if kinds:
        normalized = [_normalize_kind(kind).value for kind in kinds]
        sql += " AND kind IN (" + ",".join("?" for _ in normalized) + ")"
        params.extend(normalized)
    if task_id is not None:
        sql += " AND task_id=?"
        params.append(str(task_id))
    if overdue:
        sql += " AND state=? AND due_at IS NOT NULL AND due_at < ?"
        params.extend([HumanTodoState.OPEN.value, now or now_iso()])
    sql += " ORDER BY due_at IS NULL, due_at, created_at, id"
    return [_row_to_todo(row) for row in conn.execute(sql, params).fetchall()]


def list_open(conn: sqlite3.Connection, *, kinds: Sequence[str | HumanTodoKind] | None = None,
              task_id: str | None = None, overdue: bool = False,
              now: str | None = None) -> list[HumanTodo]:
    """Open todos, optionally by kind, task and SLA overdue state."""
    return list_todos(conn, kinds=kinds, states=(HumanTodoState.OPEN,),
                      task_id=task_id, overdue=overdue, now=now)


# ---------------------------------------------------------------------------
# Shadow derivation (read-only; never persists)
# ---------------------------------------------------------------------------


def reconcile_shadow(conn: sqlite3.Connection) -> dict:
    """Compare predicate-derived todos with the persisted inbox adapter.

    Gated by ``HUMAN_TODO_SHADOW`` (default off). The report never writes a
    todo: differences are reported with counts and sample keys only. Run it
    after ``sync``; a non-empty difference means a source was missed.
    """
    enabled = bool(getattr(config, "HUMAN_TODO_SHADOW", False))
    if not enabled:
        return {
            "enabled": False,
            "shadow": True,
            "persisted": False,
            "derived_count": 0,
            "inbox_count": 0,
            "match_count": 0,
            "counts": {
                "derived_by_kind": {},
                "derived_by_source": {},
                "inbox_supported": 0,
                "l3_excluded": 0,
                "producer_owned": 0,
                "unmapped": 0,
            },
            "differences": {
                "missing_in_todos": {"count": 0, "samples": []},
                "missing_in_inbox": {"count": 0, "samples": []},
            },
        }

    derived = _derive_todos(conn)
    derived_keys = {(item["object_type"], item["object_id"], item["action"])
                    for item in derived}

    from . import inbox as inbox_service  # lazy: shadow must not affect startup

    # Producer-owned rows (rework escalation, L3 ops, SLA reminders) are closed
    # by their business action, not by sync's predicate pass; exclude them from
    # the parity comparison instead of reporting them as permanent drift.
    producer_keys = {
        (todo.object_type, todo.object_id, todo.action)
        for todo in list_open(conn) if not _sync_owned(todo)}

    inbox_keys: set[tuple[str, str, str]] = set()
    inbox_items = inbox_service.collect(conn).get("items", [])
    l3_excluded = 0
    producer_owned = 0
    unmapped = 0
    for item in inbox_items:
        key = _inbox_key(item)
        if key is not None and key in producer_keys:
            producer_owned += 1
        elif key is not None:
            inbox_keys.add(key)
        elif item.get("kind") in SHADOW_L3_SOURCES:
            l3_excluded += 1
        else:
            unmapped += 1

    missing_in_todos = sorted(inbox_keys - derived_keys)
    missing_in_inbox = sorted(derived_keys - inbox_keys)

    by_kind: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for item in derived:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        by_source[item["source"]] = by_source.get(item["source"], 0) + 1

    return {
        "enabled": True,
        "shadow": True,
        "persisted": False,
        "derived_count": len(derived_keys),
        "inbox_count": len(inbox_keys),
        "match_count": len(derived_keys & inbox_keys),
        "counts": {
            "derived_by_kind": by_kind,
            "derived_by_source": by_source,
            "inbox_supported": len(inbox_keys),
            "l3_excluded": l3_excluded,
            "producer_owned": producer_owned,
            "unmapped": unmapped,
        },
        "differences": {
            "missing_in_todos": {
                "count": len(missing_in_todos),
                "samples": [_key_text(key) for key in missing_in_todos[:20]],
            },
            "missing_in_inbox": {
                "count": len(missing_in_inbox),
                "samples": [_key_text(key) for key in missing_in_inbox[:20]],
            },
        },
    }


def _key_text(key: tuple[str, str, str]) -> str:
    return _canonical_key(*key)


# Legacy collectors that are intentionally not human todos (HITL L3):
# the parent step role consumes delegation requests, and task starvation is
# owned by ops/self-heal. Shadow parity reports them separately from drift.
SHADOW_L3_SOURCES = frozenset({"delegation_request", "governance_block"})


def _inbox_key(item: dict) -> tuple[str, str, str] | None:
    """Map an inbox item onto the HumanTodo key it represents.

    The adapter emits the key explicitly; the legacy kind mapping below only
    serves pre-cutover item shapes in tests. Sources outside the human todo
    model are counted under ``l3_excluded`` by ``reconcile_shadow``.
    """
    object_type = item.get("object_type")
    object_id = item.get("object_id")
    action = item.get("action")
    if object_type and object_id and action:
        return (str(object_type), str(object_id), str(action))
    kind = item.get("kind")
    meta = item.get("meta") or {}
    item_id = str(item.get("id") or "")
    if kind == "review" and item.get("task_id"):
        return ("task", str(item["task_id"]), "review")
    if kind == "delegation" and item.get("task_id"):
        return ("task", str(item["task_id"]), "review")
    if kind == "lesson" and meta.get("lesson_id"):
        return ("lesson", str(meta["lesson_id"]), "approve")
    if kind == "proposal" and item_id.startswith("proposal:"):
        return ("proposal", item_id.split(":", 1)[1], "approve")
    if kind == "action" and item_id.startswith("action:"):
        return ("action_card", item_id.split(":", 1)[1], "approve")
    if kind == "rsi_candidate" and meta.get("candidate_id"):
        return ("rsi_candidate", str(meta["candidate_id"]), "approve")
    if kind == "runtime_proposal" and meta.get("proposal_id"):
        return ("runtime_proposal", str(meta["proposal_id"]), "transition")
    if kind == "poc_job" and meta.get("job_id"):
        return ("sandbox_job", str(meta["job_id"]), "approve")
    if kind == "gate" and meta.get("workflow_id") and meta.get("step_id"):
        return ("workflow_step",
                f"{meta['workflow_id']}:{meta['step_id']}", "review")
    if kind == "decision" and meta.get("workflow_id") and meta.get("step_id"):
        action = ("approve_acceptance" if meta.get("accepts_task") else "review")
        return ("workflow_step",
                f"{meta['workflow_id']}:{meta['step_id']}", action)
    if kind == "slice_decision" and meta.get("decision_id"):
        return ("decision_request", str(meta["decision_id"]), "answer")
    if kind == "draft" and item_id.startswith("draft:"):
        return ("board_draft", item_id.split(":", 1)[1], "approve")
    if kind == "finding" and item.get("task_id"):
        return ("finding_board", str(item["task_id"]), "confirm_board")
    if kind == "mention" and meta.get("activity_id"):
        return ("mention", str(meta["activity_id"]), "reply")
    if kind == "notification" and meta.get("activity_id"):
        return ("mention", str(meta["activity_id"]), "acknowledge_notice")
    return None


def draft_todo_fields(conn: sqlite3.Connection, draft_id: str) -> dict | None:
    """The draft card's title/context, shared by the producer and sync.

    Mirrors the removed inbox draft collector: the card keeps its kind-specific
    title, detail and review metadata so the adapter is a display drop-in.
    """
    row = conn.execute(
        "SELECT d.id, d.goal, d.tree_json, d.created_by, d.source_task, "
        "       d.created_at, d.kind FROM board_drafts d WHERE d.id=?",
        (str(draft_id),)).fetchone()
    if row is None:
        return None
    from . import board as board_service
    from . import roles as roles_service

    tree = jloads(row["tree_json"], {})
    kind = row["kind"] or "tasks"
    context: dict = {"draft_kind": kind, "created_by": row["created_by"]}
    raw_repos = tree.get("knowledge_repos") or []
    context["tags"] = tree.get("tags") or []
    context["knowledge_repos"] = [
        {"repo": x.get("repo") or x.get("name") or str(x),
         "reason": x.get("reason") if isinstance(x, dict) else None}
        for x in raw_repos if isinstance(x, (str, dict))
    ]
    if row["source_task"]:
        task = conn.execute(
            "SELECT knowledge_repos_locked FROM tasks WHERE id=?",
            (row["source_task"],)).fetchone()
        context["binding_locked"] = bool(
            task and task["knowledge_repos_locked"])
        running = conn.execute(
            "SELECT id, execution_no FROM workflows "
            "WHERE task_id=? AND status='running' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (row["source_task"],)).fetchone()
        context["running_workflow"] = bool(running)
        context["running_workflow_id"] = running["id"] if running else None
        context["running_execution_no"] = (
            running["execution_no"] if running else None)

    if kind == "role_suggestion":
        roles = tree.get("suggested_roles") or tree.get("roles") or []
        missing = tree.get("missing_capabilities") or []
        mode = board_service.role_suggestion_apply_mode(tree)
        requested = tree.get("requested_assignees") or [
            x.get("slug") for x in roles if isinstance(x, dict) and x.get("slug")]
        requested = [str(x) for x in requested if str(x).strip()]
        bound = {x["role_slug"] for x in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?",
            (row["source_task"],))} if row["source_task"] else set()
        running_id, running_roles = (
            board_service.running_workflow_roles(conn, row["source_task"])
            if row["source_task"] else (None, set()))
        covered = (set(requested) <= running_roles) if running_id else None
        if mode == board_service.ROLE_SUGGESTION_AUTHORIZE:
            detail = (f"by {row['created_by']} · 授权制：请求 {len(requested)} 个角色"
                      " · 批准后由规划者创建/绑定")
            title = f"角色追加授权 — {row['goal']}"
        else:
            detail = f"by {row['created_by']} · 建议 {len(roles)} 个角色"
            title = f"角色建议 — {row['goal']}"
        if missing:
            detail += " · 缺失能力：" + "、".join(str(x) for x in missing[:6])
        context.update({
            "assessment": tree.get("assessment") or "",
            "missing_capabilities": missing,
            "apply_mode": mode,
            "requested_assignees": requested,
            "already_bound": [slug for slug in requested if slug in bound],
            "covered_by_running_workflow": covered,
            "suggested_roles": [
                {"slug": x.get("slug"), "display_name": x.get("display_name"),
                 "description": x.get("description"),
                 "exists": roles_service.get(
                     conn, str(x.get("slug") or "")) is not None,
                 "bound": str(x.get("slug") or "") in bound}
                for x in roles if isinstance(x, dict)
            ],
            "detail": detail,
        })
    elif kind == "workflow_revision":
        impact = tree.get("impact") or {}
        detail = f"by {row['created_by']} · {impact.get('summary') or '增量修订'}"
        context["workflow_revision"] = {
            "draft_id": row["id"],
            "base_workflow_id": tree.get("base_workflow_id"),
            "impact": impact,
        }
        if row["source_task"]:
            context["role_suggestion_blockers"] = (
                board_service.role_suggestion_blockers(
                    conn, row["source_task"], include_unconsumed=False))
        title = f"工作流修订 — {row['goal']}"
    elif kind == "workflow":
        n = len(tree.get("steps") or [])
        detail = (f"by {row['created_by']} · {n} 个步骤"
                  " · 批准后按依赖自动派发")
        context["step_count"] = n
        if row["source_task"]:
            context["role_suggestion_blockers"] = (
                board_service.role_suggestion_blockers(
                    conn, row["source_task"], include_unconsumed=True))
        title = f"工作流草案 — {row['goal']}"
    else:
        n = len(tree.get("children") or [])
        detail = (f"by {row['created_by']} · {n} 个子任务"
                  " · 批准后按依赖自动派发")
        title = f"工作流草案 — {row['goal']}"
    context["detail"] = detail
    return {"title": title, "context": context, "task_id": row["source_task"]}


def _waiting_seconds(stamp) -> int:
    if not stamp:
        return 0
    elapsed = seconds_since(stamp)
    return max(0, int(elapsed)) if elapsed is not None else 0


def _derive_todos(conn: sqlite3.Connection) -> list[dict]:
    """Build the todo set from the authoritative predicates."""
    out: list[dict] = []

    def add(*, object_type: str, object_id: str, action: str, kind: str,
            title: str, source: str, task_id: str | None = None,
            blocking: bool = True, expected_action: str = "",
            context: dict | None = None,
            evidence_refs: list[dict] | None = None,
            provenance: str | None = None) -> None:
        out.append({
            "object_type": object_type,
            "object_id": str(object_id),
            "action": action,
            "kind": kind,
            "blocking": blocking,
            "title": title,
            "task_id": task_id,
            "source": source,
            "expected_action": expected_action,
            "context": dict(context or {}, source=source),
            "evidence_refs": list(evidence_refs or []),
            "provenance": provenance or f"human_todo_sync:{source}",
            "due_at": None,
        })

    from . import human_wait, slice_decisions

    # S5: pending slice-level decisions.
    for decision in slice_decisions.list_pending(conn):
        questions = decision.get("questions") or []
        first = questions[0].get("text") if questions else ""
        detail = first or (f"{decision.get('role_slug') or '角色'} 已在该块发起"
                           "人工决策，等待你答复")
        add(object_type="decision_request", object_id=decision["id"],
            action="answer", kind="l1_gate",
            title=f"待决策：{decision.get('slice_title') or decision['slice_id']}",
            source="slice_decision", task_id=decision.get("task_id"),
            expected_action="答复该 slice 决策",
            context={"decision_id": decision["id"],
                     "workflow_id": decision.get("workflow_id"),
                     "slice_id": decision.get("slice_id"),
                     "cycle_key": decision.get("cycle_key"),
                     "loop_item_id": decision.get("loop_item_id"),
                     "group": (decision.get("loop_item_id")
                               or decision.get("cycle_key")
                               or decision["slice_id"]),
                     "role_slug": decision.get("role_slug"),
                     "question_count": len(questions),
                     "state": decision.get("state"),
                     "detail": detail})

    # S1/S3/S8: pending human decision packets (acceptance is its own action).
    for packet in human_wait.pending_decision_packets(conn):
        accepts = bool(packet.get("accepts_task"))
        action = "approve_acceptance" if accepts else "review"
        recommendation = packet.get("recommendation") or {}
        if accepts:
            title = (f"最终验收（通过即结项）："
                     f"{packet.get('title') or packet['step_id']}")
            detail = (
                "通过即结项：批准后任务直接完成，不再进行任务级最终评审。 "
                + (packet.get("question")
                   or f"{packet.get('role_slug')} 的最终验收等待人工确认"))
        else:
            title = f"待决策：{packet.get('title') or packet['step_id']}"
            detail = (packet.get("question")
                      or f"{packet.get('role_slug')} 的决策等待人工确认")
        if recommendation.get("decision"):
            detail += f" · AI 建议：{recommendation['decision']}"
            if recommendation.get("feedback"):
                detail += f"（{str(recommendation['feedback'])[:60]}）"
        add(object_type="workflow_step",
            object_id=f"{packet['workflow_id']}:{packet['step_id']}",
            action=action, kind="l1_gate",
            title=title,
            source="acceptance" if accepts else "decision",
            task_id=packet.get("task_id"),
            expected_action="通过或驳回该决策",
            context={"workflow_id": packet.get("workflow_id"),
                     "step_id": packet.get("step_id"),
                     "packet_id": packet.get("id"),
                     "role_slug": packet.get("role_slug"),
                     "question": packet.get("question") or "",
                     "accepts_task": accepts,
                     "authority": packet.get("authority") or "human",
                     "deadline_at": packet.get("deadline_at"),
                     "recommendation": recommendation,
                     "evidence_count": len(packet.get("evidence") or []),
                     "waiting_seconds": _waiting_seconds(
                         packet.get("created_at")),
                     "detail": detail})

    # S2: submitted gate steps.
    from . import reviews as review_service

    for step in human_wait.submitted_gate_steps(conn, kinds=("task", "plan_slices")):
        packet = review_service.latest_packet(
            conn, step["workflow_id"], step["step_id"])
        question = (packet or {}).get("question") or ""
        summary = step.get("summary") or ""
        detail = question or (
            f"{step.get('role_slug')} 已提交 · {step.get('task_title') or ''}"
            + (f" · {summary[:40]}" if summary else ""))
        add(object_type="workflow_step",
            object_id=f"{step['workflow_id']}:{step['step_id']}",
            action="review", kind="l1_gate",
            title=f"步骤审核：{step['title']}",
            source="gate", task_id=step.get("task_id"),
            expected_action="审核该步骤",
            context={"workflow_id": step.get("workflow_id"),
                     "step_id": step.get("step_id"),
                     "role_slug": step.get("role_slug"),
                     "summary": summary,
                     "packet_id": (packet or {}).get("id"),
                     "authority": (packet or {}).get("authority") or "human",
                     "question": question,
                     "evidence_count": len((packet or {}).get("evidence") or []),
                     "waiting_seconds": _waiting_seconds(
                         (packet or {}).get("created_at")),
                     "detail": detail})

    # Pending findings (individually confirmable) and completed boards.
    # H6: only gating findings produce a per-finding human todo; low/info
    # findings stay batch/board-coverable and must not become blockers. The
    # board signal is the gate: a board still in rework does not surface
    # per-finding confirmations yet.
    from . import findings as findings_service

    boards = human_wait.completed_boards_with_submitted_findings(
        conn, task_statuses=("in_review", "in_progress"))
    board_task_ids = {str(board["task_id"]) for board in boards}
    # A per-finding todo needs the board to be confirmable. With no board row
    # (unit fixtures / legacy tasks) the finding itself is the signal; with a
    # board, it must be completed and free of role rework.
    try:
        board_state = {
            str(row["task_id"]): str(row["status"])
            for row in conn.execute(
                "SELECT task_id, status FROM task_finding_boards").fetchall()}
        rework_tasks = {
            str(row["task_id"]) for row in conn.execute(
                "SELECT DISTINCT task_id FROM task_findings "
                "WHERE status='changes_requested'").fetchall()}
    except sqlite3.OperationalError:
        board_state, rework_tasks = {}, set()
    submitted_tasks = [str(row["task_id"]) for row in conn.execute(
        "SELECT DISTINCT f.task_id FROM task_findings f "
        "JOIN tasks t ON t.id=f.task_id "
        "WHERE f.status='submitted' AND t.status NOT IN ('done','closed') "
        "AND t.archived_at IS NULL").fetchall()]
    eligible_tasks = [
        task_id for task_id in submitted_tasks
        if task_id not in board_state
        or (board_state[task_id] == "completed"
            and task_id not in rework_tasks)]
    gating_by_task = findings_service.gating_pending_batch(
        conn, eligible_tasks, statuses=("submitted",))
    for task_id, findings in gating_by_task.items():
        for finding in findings:
            add(object_type="finding", object_id=finding["id"], action="confirm",
                kind="l1_gate",
                title=f"确认 finding：{finding.get('title') or finding['id']}",
                source="finding", task_id=task_id,
                expected_action="确认或标记误报",
                context={"finding_id": finding["id"],
                         "severity": finding.get("severity"),
                         "risk_type": finding.get("risk_type"),
                         "detail": f"{finding.get('severity') or ''} · "
                                   f"{finding.get('risk_type') or ''}"})
    reviewers_by_task: dict[str, list[str]] = {}
    if board_task_ids:
        marks = ",".join("?" for _ in board_task_ids)
        for row in conn.execute(
                f"SELECT task_id, role_slug FROM task_reviewers "
                f"WHERE task_id IN ({marks}) ORDER BY added_at",
                tuple(board_task_ids)).fetchall():
            reviewers_by_task.setdefault(str(row["task_id"]), []).append(
                str(row["role_slug"]))
    for board in boards:
        task_id = str(board["task_id"])
        reviewers = reviewers_by_task.get(task_id, [])
        pending = int(board.get("pending") or 0)
        detail = f"{pending} 条 finding 待确认" + (
            f" · reviewer: {', '.join(reviewers)}" if reviewers else "")
        add(object_type="finding_board", object_id=task_id,
            action="confirm_board", kind="l1_gate",
            title=f"问题板待确认 — {board['title']}",
            source="finding_board", task_id=task_id,
            expected_action="确认问题板",
            context={"pending": pending,
                     "confirmed": int(board.get("confirmed") or 0),
                     "false_positive": int(board.get("false_positive") or 0),
                     # Legacy inbox field names survive the adapter.
                     "finding_pending": pending,
                     "finding_confirmed": int(board.get("confirmed") or 0),
                     "finding_false_positive": int(
                         board.get("false_positive") or 0),
                     "finding_summary": board.get("summary") or "",
                     "reviewers": reviewers, "detail": detail})

    # Pending board drafts (mirrors inbox._drafts active-task filter). Only the
    # newest pending draft per ``(source task, kind)`` is actionable; an older
    # pending draft is superseded by the newer one (spec §6).
    draft_rows = conn.execute(
        "SELECT d.id, d.goal, d.source_task, d.kind FROM board_drafts d "
        "LEFT JOIN tasks t ON t.id=d.source_task "
        "WHERE d.status='pending' AND (d.source_task IS NULL OR "
        "(t.id IS NOT NULL AND t.status NOT IN ('done','closed') "
        "AND t.archived_at IS NULL)) ORDER BY d.created_at, d.rowid").fetchall()
    newest_drafts: dict[tuple[str, str], sqlite3.Row] = {}
    for row in draft_rows:
        group = (str(row["source_task"] or ""), str(row["kind"] or "tasks"))
        newest_drafts[group] = row
    for row in newest_drafts.values():
        fields = draft_todo_fields(conn, str(row["id"]))
        if fields is None:
            continue
        add(object_type="board_draft", object_id=row["id"], action="approve",
            kind="l1_gate", title=fields["title"],
            source="board_draft", task_id=fields["task_id"],
            expected_action="批准或驳回该草案",
            context=fields["context"])

    # Final task review (the inbox excludes tasks covered by a pending board).
    # H6: only gating submitted findings suppress the review card.
    # Delegation children are reviewed through the same key; their context is
    # enriched so the merged card still shows the parent step and artifact.
    for row in conn.execute(
            "SELECT t.id, t.title, t.type, t.parent_id, t.parent_step_id, "
            "       t.parent_workflow_id, t.artifact_step_id, t.blocking_step_id, "
            "       t.assignee, t.created_by, t.status, ws.title AS step_title "
            "FROM tasks t "
            "LEFT JOIN workflow_steps ws ON ws.workflow_id=t.parent_workflow_id "
            "     AND ws.step_id=t.parent_step_id "
            "WHERE t.status='in_review' "
            "ORDER BY t.updated_at").fetchall():
        if str(row["id"]) in board_task_ids:
            continue
        if str(row["type"] or "") == "delegation":
            handoff = child_handoff.route(conn, dict(row))
            # Agent-published delegations are accepted by the publisher in its
            # own slice context; the human only sees the parent slice gate.
            if not handoff.is_human:
                continue
            assignee = str(row["assignee"] or "负责人")
            step = row["step_title"] or row["parent_step_id"] or "-"
            add(object_type="task", object_id=row["id"], action="review",
                kind="l1_gate", title=f"委派待验收：{row['title']}",
                source="delegation", task_id=row["id"],
                expected_action="通过或打回委派",
                context={
                    "parent_id": row["parent_id"],
                    "parent_step_id": row["parent_step_id"],
                    "step_title": row["step_title"],
                    "artifact_step_id": row["artifact_step_id"],
                    "blocking_step_id": row["blocking_step_id"],
                    "assignee": row["assignee"],
                    "role_slug": row["assignee"],
                    "handoff_audience": handoff.audience,
                    "handoff_reason": handoff.reason,
                    "detail": f"父步骤 {step} · {assignee} 已提交 · 等你通过或打回",
                })
            continue
        add(object_type="task", object_id=row["id"], action="review",
            kind="l1_gate", title=f"最终评审：{row['title']}",
            source="task_review", task_id=row["id"],
            expected_action="通过或驳回任务")

    # Clarification in progress / stale.
    for row in conn.execute(
            "SELECT id, title FROM tasks WHERE clarification_status IN "
            "('in_progress','stale') AND status NOT IN ('done','closed') "
            "AND archived_at IS NULL ORDER BY updated_at").fetchall():
        add(object_type="clarification", object_id=row["id"],
            action="confirm_brief", kind="l1_gate",
            title=f"简报确认：{row['title']}", source="clarification",
            task_id=row["id"], expected_action="确认或跳过简报",
            context={})

    # Human governance approvals: lessons, role proposals, dangerous actions,
    # PoC jobs. These are L1 gates even when they are not task-scoped.
    from . import memory as memory_service

    try:
        lesson_rows = conn.execute(
            "SELECT * FROM lessons WHERE status='pending' "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        lesson_rows = []
    for row in lesson_rows:
        lesson = memory_service.lesson_view(row, conn)
        add(object_type="lesson", object_id=lesson["id"], action="approve",
            kind="l1_gate", blocking=True,
            title=lesson["title"] or "待审批共享经验", source="lesson",
            expected_action="批准或驳回该经验",
            context={"lesson_id": lesson["id"],
                     "tldr": lesson["tldr"],
                     "tags": lesson["tags"],
                     "repo": lesson["repo"],
                     "source_role": lesson["source_role"],
                     "source_task": lesson["source_task"],
                     "lesson": lesson,
                     "role_slug": lesson.get("source_role"),
                     "detail": lesson.get("tldr") or "知识库升格提案"})

    try:
        proposal_rows = conn.execute(
            "SELECT id, role_slug, field, rationale, created_at FROM proposals "
            "WHERE status='pending' AND COALESCE(kind,'')!='strategy' "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        proposal_rows = []
    for row in proposal_rows:
        detail = f"by {row['role_slug']} · 字段 {row['field']}"
        if row["rationale"]:
            detail += f" · 依据：{str(row['rationale'])[:40]}"
        add(object_type="proposal", object_id=row["id"], action="approve",
            kind="l1_gate", blocking=True,
            title=f"角色自改提案 — {row['field']}", source="proposal",
            expected_action="批准或驳回该提案",
            context={"role_slug": row["role_slug"], "field": row["field"],
                     "rationale": row["rationale"], "detail": detail})

    from . import actions as actions_service

    try:
        cards = actions_service.pending_for_inbox(conn)
    except sqlite3.OperationalError:
        cards = []
    for card in cards:
        detail = f"by {card['role_slug']} · 任务 {card['task_id']}"
        if card.get("reason"):
            detail += f" · {str(card['reason'])[:50]}"
        add(object_type="action_card", object_id=card["id"], action="approve",
            kind="l1_gate", blocking=True,
            title=f"操作申请：{card['label']}", source="action",
            task_id=card.get("task_id"), expected_action="执行或拒绝该操作",
            context={"role_slug": card.get("role_slug"),
                     "reason": card.get("reason"), "detail": detail})

    try:
        poc_rows = conn.execute(
            "SELECT j.id, j.task_id, j.finding_id, j.profile, "
            "       json_extract(j.spec_json, '$.network') AS network, "
            "       j.created_by, j.created_at, t.title "
            "FROM sandbox_jobs j LEFT JOIN tasks t ON t.id=j.task_id "
            "WHERE j.status='waiting_approval' ORDER BY j.created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        poc_rows = []
    for row in poc_rows:
        label = row["title"] or row["finding_id"] or row["id"]
        add(object_type="sandbox_job", object_id=row["id"], action="approve",
            kind="l1_gate", blocking=True,
            title=f"PoC 作业待批准 — {label}", source="poc_job",
            task_id=row["task_id"], expected_action="批准或拒绝该 PoC 作业",
            context={"job_id": row["id"], "finding_id": row["finding_id"],
                     "profile": row["profile"], "network": row["network"],
                     "created_by": row["created_by"],
                     "role_slug": row["created_by"],
                     "detail": (f"profile {row['profile']} · "
                                f"network {row['network']} · "
                                f"by {row['created_by']}")})

    # Governance follow-ups: human decisions that do not block a task. Only
    # human-actionable states are materialized; automated evaluation/queue
    # stages stay out of the inbox.
    try:
        rsi_rows = conn.execute(
            "SELECT id, role_slug, status, tier, created_at FROM proposals "
            "WHERE kind='strategy' AND tier='human_approval' "
            "AND status IN ('draft','pending') ORDER BY created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        rsi_rows = []
    for row in rsi_rows:
        add(object_type="rsi_candidate", object_id=row["id"], action="approve",
            kind="l1_gate", blocking=False,
            title=f"角色演化候选 — {row['role_slug']}",
            source="rsi_candidate", expected_action="批准或驳回角色演化",
            context={"candidate_id": row["id"], "role": row["role_slug"],
                     "status": row["status"], "tier": row["tier"],
                     "role_slug": row["role_slug"],
                     "detail": f"状态 {row['status']} · 层级 {row['tier']}"})

    try:
        runtime_rows = conn.execute(
            "SELECT id, component_type, component_key, title, severity, status, "
            "       origin, origin_role, summary, proposed_change_md, "
            "       evidence_count, runtime_id, created_at "
            "FROM runtime_proposals WHERE status IN ('draft','open','triaged') "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        runtime_rows = []
    evidence_by_id: dict[str, dict] = {}
    for row in runtime_rows:
        event = conn.execute(
            "SELECT payload_json FROM events "
            "WHERE event_type='runtime_proposal.evidence' AND correlation_id=? "
            "ORDER BY id DESC LIMIT 1", (str(row["id"]),)).fetchone()
        if event is not None:
            payload = jloads(event["payload_json"], {}) or {}
            evidence_by_id[str(row["id"])] = payload.get("evidence") or {}
    for row in runtime_rows:
        evidence = evidence_by_id.get(str(row["id"])) or {}
        audit = evidence.get("audit_row") or {}
        event_row = evidence.get("event_row") or {}
        related_task_id = (evidence.get("task_id") or audit.get("task_id")
                           or event_row.get("task_id"))
        related_task_title = (
            evidence.get("task_title") or (audit.get("payload") or {}).get("title")
            or (evidence.get("task") or {}).get("title"))
        related_task_deleted = False
        if related_task_id:
            task = conn.execute(
                "SELECT title FROM tasks WHERE id=?",
                (str(related_task_id),)).fetchone()
            if task is not None:
                related_task_title = task["title"]
            else:
                related_task_deleted = True
        add(object_type="runtime_proposal", object_id=row["id"],
            action="transition", kind="l1_gate", blocking=False,
            title=f"运行时提案 — {row['title']}", source="runtime_proposal",
            expected_action="分流、接受或驳回该提案",
            context={"proposal_id": row["id"],
                     "component_type": row["component_type"],
                     "component_key": row["component_key"],
                     "severity": row["severity"], "status": row["status"],
                     "origin": row["origin"], "origin_role": row["origin_role"],
                     "runtime_id": row["runtime_id"], "summary": row["summary"],
                     "proposed_change_md": row["proposed_change_md"],
                     "evidence_count": row["evidence_count"],
                     "related_task_id": (str(related_task_id)
                                         if related_task_id else None),
                     "related_task_title": (str(related_task_title)
                                            if related_task_title else None),
                     "related_task_deleted": related_task_deleted,
                     "role_slug": row["origin_role"],
                     "detail": (f"{row['component_type']} · "
                                f"{row['component_key']} · "
                                f"{row['severity']} · {row['status']}")})

    # Intentionally not human todos (HITL L3):
    # - delegation_request: the parent step role consumes it; the request
    #   already enqueues a wake note for that role.
    # - governance_block: a task_starvation alert owned by ops/self-heal.
    out.extend(_derive_mentions(conn))

    # De-duplicate by key, keeping the first (source order is deterministic).
    unique: dict[tuple[str, str, str], dict] = {}
    for item in out:
        unique.setdefault(
            (item["object_type"], item["object_id"], item["action"]), item)
    return sorted(unique.values(),
                  key=lambda i: (i["source"], i["object_type"],
                                 i["object_id"], i["action"]))


def _derive_mentions(conn: sqlite3.Connection) -> list[dict]:
    """Live reply-required human mentions (L2) and notices (L4).

    Keeps the inbox's latest-per-(task, sender) selection and lifecycle
    suppression in one derivation; there is no second read path.
    """
    from . import mention_intent, mention_lifecycle, slice_criteria
    from .inbox import SYSTEM_SENDERS

    def display(row, payload) -> tuple[str, str, str]:
        sender = str(row["role_slug"] or "human")
        who = SYSTEM_SENDERS.get(sender, sender)
        raw = str(payload.get("message") or "")
        shown = slice_criteria.strip_block(raw) or "（已记录本 slice 准则）"
        return sender, f"{who}：{shown}", shown

    rows = conn.execute(
        "SELECT a.id AS aid, a.task_id, a.role_slug, a.payload_json, "
        "       a.created_at, t.title, t.status AS task_status, "
        "       t.clarification_status, d.state AS delivery_state "
        "FROM activities a JOIN tasks t ON t.id=a.task_id "
        "LEFT JOIN mention_deliveries d "
        "       ON d.activity_id=a.id AND d.role_slug='human' "
        "WHERE a.kind='mention' "
        "  AND (d.id IS NOT NULL "
        "       OR json_extract(a.payload_json, '$.target')='human') "
        "ORDER BY a.id").fetchall()

    latest_reply: dict[tuple[str, str], sqlite3.Row] = {}
    latest_notice: dict[tuple[str, str], sqlite3.Row] = {}
    for row in rows:
        payload = jloads(row["payload_json"], {})
        if payload.get("decision_id"):
            continue
        message = str(payload.get("message") or "")
        key = (str(row["task_id"]), str(row["role_slug"] or ""))
        resolved = mention_intent.resolve(
            payload, message, clarification_status=row["clarification_status"])
        if resolved.reply_required:
            latest_reply[key] = row
        else:
            latest_notice[key] = row

    acked = _acknowledged_item_ids(conn)
    out: list[dict] = []

    for row in latest_reply.values():
        if row["task_status"] == "in_review" or row["task_status"] in ("done", "closed"):
            continue
        lifecycle = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(row["aid"]), task_scoped=True)
        if lifecycle.responded or lifecycle.state is mention_lifecycle.MentionState.SUPPRESSED:
            continue
        payload = jloads(row["payload_json"], {})
        sender, title, shown = display(row, payload)
        out.append({
            "object_type": "mention", "object_id": str(row["aid"]),
            "action": "reply", "kind": "l2_request", "blocking": True,
            "title": title,
            "task_id": row["task_id"], "source": "mention_reply",
            "expected_action": "回复该角色", "evidence_refs": [],
            "provenance": "human_todo_sync:mention_reply", "due_at": None,
            "context": {"source": "mention_reply",
                        "activity_id": str(row["aid"]),
                        "sender": sender,
                        "message": shown,
                        "event": payload.get("event")},
        })

    for row in latest_notice.values():
        if row["task_status"] == "in_review" or row["task_status"] in ("done", "closed"):
            continue
        item_id = f"notification:{row['task_id']}:{row['aid']}"
        if item_id in acked:
            continue
        lifecycle = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(row["aid"]), task_scoped=True)
        if lifecycle.responded or lifecycle.reason in (
                mention_lifecycle.WITHDRAWN, mention_lifecycle.TERMINAL,
                mention_lifecycle.ARCHIVED, mention_lifecycle.BRIEF_CONFIRMED):
            continue
        payload = jloads(row["payload_json"], {})
        sender, title, shown = display(row, payload)
        out.append({
            "object_type": "mention", "object_id": str(row["aid"]),
            "action": "acknowledge_notice", "kind": "l4_notice",
            "blocking": False,
            "title": title,
            "task_id": row["task_id"], "source": "notice",
            "expected_action": "已阅该通知", "evidence_refs": [],
            "provenance": "human_todo_sync:notice", "due_at": None,
            "context": {"source": "notice",
                        "activity_id": str(row["aid"]),
                        "sender": sender,
                        "message": shown,
                        "event": payload.get("event")},
        })
    return out


def _acknowledged_item_ids(conn: sqlite3.Connection) -> set[str]:
    try:
        return {str(row["item_id"]) for row in conn.execute(
            "SELECT item_id FROM inbox_acknowledgements")}
    except sqlite3.OperationalError:
        return set()


# ---------------------------------------------------------------------------
# H4: central sync adapter (predicates -> materialized todos)
# ---------------------------------------------------------------------------

_TERMINAL_TASK_STATUSES = frozenset({"done", "closed", "terminated"})
_TERMINAL_WORKFLOW_STATUSES = frozenset({"done", "terminated"})


def _task_is_terminal(conn: sqlite3.Connection, task_id: str) -> bool:
    row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (str(task_id),)
    ).fetchone()
    if row is None:
        return True
    return (str(row["status"]) in _TERMINAL_TASK_STATUSES
            or bool(row["archived_at"]))


def _workflow_is_terminal(conn: sqlite3.Connection, workflow_id: str) -> bool:
    row = conn.execute(
        "SELECT status FROM workflows WHERE id=?", (str(workflow_id),)
    ).fetchone()
    if row is None:
        return True
    return str(row["status"]) in _TERMINAL_WORKFLOW_STATUSES


def _terminal_reason(conn: sqlite3.Connection, object_type: str, object_id: str,
                     task_id: str | None) -> str | None:
    """Why the object graph behind a todo is terminal, if it is.

    Terminal objects expire their todos; a merely completed business action
    resolves them. Missing rows are treated as terminal so deleted objects do
    not leave orphan cards.
    """
    if task_id and _task_is_terminal(conn, task_id):
        return "task_terminal"

    if object_type == "workflow_step":
        workflow_id = str(object_id).split(":", 1)[0]
        if _workflow_is_terminal(conn, workflow_id):
            return "workflow_terminal"
        row = conn.execute(
            "SELECT task_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
        if row is not None and row["task_id"] and _task_is_terminal(
                conn, row["task_id"]):
            return "task_terminal"
    elif object_type == "decision_request":
        row = conn.execute(
            "SELECT task_id, workflow_id FROM decision_requests WHERE id=?",
            (str(object_id),)).fetchone()
        if row is None:
            return "object_missing"
        if row["workflow_id"] and _workflow_is_terminal(conn, row["workflow_id"]):
            return "workflow_terminal"
        if row["task_id"] and _task_is_terminal(conn, row["task_id"]):
            return "task_terminal"
    elif object_type == "board_draft":
        row = conn.execute(
            "SELECT source_task FROM board_drafts WHERE id=?",
            (str(object_id),)).fetchone()
        if row is None:
            return "object_missing"
        if row["source_task"] and _task_is_terminal(conn, row["source_task"]):
            return "task_terminal"
    elif object_type == "mention":
        row = conn.execute(
            "SELECT task_id FROM activities WHERE id=?",
            (str(object_id),)).fetchone()
        if row is None:
            return "object_missing"
        if row["task_id"] and _task_is_terminal(conn, row["task_id"]):
            return "task_terminal"
    elif object_type in ("finding", "finding_board"):
        row = conn.execute(
            "SELECT task_id FROM task_findings WHERE id=?",
            (str(object_id),)).fetchone() if object_type == "finding" else None
        if row is not None and row["task_id"] and _task_is_terminal(
                conn, row["task_id"]):
            return "task_terminal"
    elif object_type in ("clarification", "task"):
        if _task_is_terminal(conn, str(object_id)):
            return "task_terminal"
    elif object_type == "blocker":
        # #307: a blocker escalation dies with its task. The composite
        # object_id is not a task id, so use the todo's task_id column.
        if task_id and _task_is_terminal(conn, str(task_id)):
            return "task_terminal"
    elif object_type in ("lesson", "proposal", "rsi_candidate",
                         "runtime_proposal", "action_card", "sandbox_job"):
        table = {
            "lesson": "lessons",
            "proposal": "proposals",
            "rsi_candidate": "proposals",
            "runtime_proposal": "runtime_proposals",
            "action_card": "action_cards",
            "sandbox_job": "sandbox_jobs",
        }[object_type]
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE id=?", (str(object_id),)).fetchone()
        if row is None:
            return "object_missing"
    return None


def _supersede_successor(conn: sqlite3.Connection,
                         todo: HumanTodo) -> tuple[str, str, str] | None:
    """Successor key when a newer object/decision replaced this todo's object."""
    if todo.object_type == "board_draft":
        row = conn.execute(
            "SELECT source_task, kind, status FROM board_drafts WHERE id=?",
            (todo.object_id,)).fetchone()
        if row is None or str(row["status"]) != "pending":
            return None
        newest = conn.execute(
            "SELECT d.id FROM board_drafts d "
            "WHERE d.status='pending' AND d.id<>? "
            "AND COALESCE(d.source_task,'')=COALESCE(?, '') "
            "AND COALESCE(d.kind,'tasks')=COALESCE(?, 'tasks') "
            "ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1",
            (todo.object_id, row["source_task"] or "",
             row["kind"] or "tasks")).fetchone()
        if newest is not None:
            return ("board_draft", str(newest["id"]), "approve")
    elif todo.object_type == "decision_request":
        row = conn.execute(
            "SELECT state, superseded_by FROM decision_requests WHERE id=?",
            (todo.object_id,)).fetchone()
        if (row is not None and str(row["state"]) == "superseded"
                and row["superseded_by"]):
            return ("decision_request", str(row["superseded_by"]), "answer")
    return None


def _rework_escalation_still_holds(conn: sqlite3.Connection,
                                   todo: HumanTodo) -> bool:
    """Whether the escalated decision point is still waiting for a human.

    Mirrors the producer's state without refreshing the rich context the
    producer wrote (recent rejections, diff, recommendation).
    """
    if todo.object_type == "workflow_step":
        workflow_id, _, step_id = str(todo.object_id).partition(":")
        if not workflow_id or not step_id:
            return False
        row = conn.execute(
            "SELECT status, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?",
            (workflow_id, step_id)).fetchone()
        return (row is not None and str(row["status"]) == "failed"
                and str(row["failure_reason"] or "") == "rework_escalated")
    if todo.object_type == "task":
        row = conn.execute(
            "SELECT review_escalated_at FROM tasks WHERE id=?",
            (str(todo.object_id),)).fetchone()
        return row is not None and bool(row["review_escalated_at"])
    return False


def _sync_owned(todo: HumanTodo) -> bool:
    """Whether ``sync`` owns closing this row.

    Todos materialized from the authoritative predicates carry a
    ``human_todo_sync:`` provenance; producer-owned todos (rework escalation,
    L3 ops repair, SLA reminders) are resolved by their business action and
    must not be closed as "predicate cleared" by the generic pass.
    """
    return str(todo.provenance or "").startswith("human_todo_sync:")


def _upsert_args(item: dict) -> dict:
    return {
        "object_type": item["object_type"],
        "object_id": item["object_id"],
        "action": item["action"],
        "kind": item["kind"],
        "blocking": item.get("blocking"),
        "title": item.get("title", ""),
        "context": item.get("context"),
        "expected_action": item.get("expected_action", ""),
        "evidence_refs": item.get("evidence_refs") or [],
        "provenance": item.get("provenance", ""),
        "task_id": item.get("task_id"),
        "due_at": item.get("due_at"),
    }


def sync(conn: sqlite3.Connection, *, now: str | None = None) -> dict:
    """Reconcile materialized todos against the authoritative predicates.

    Idempotent by key:

    * derived predicates with no row are created;
    * open rows are refreshed in place;
    * resolved rows are reopened only while the predicate still holds (L4
      notices stay acknowledged -- a new notice is a new activity key);
    * open rows whose predicate no longer holds are superseded when a newer
      object/decision exists, expired when the object graph is terminal, and
      resolved otherwise.

    The caller owns the transaction. Returns counts so operators and tests can
    see what the pass did.
    """
    stamp = now or now_iso()
    derived = _derive_todos(conn)
    derived_by_key = {}
    for item in derived:
        # Belt-and-braces: even if a predicate query misses an archived filter,
        # a terminal object graph must never (re)open a todo.
        if _terminal_reason(conn, item["object_type"], item["object_id"],
                            item.get("task_id")) is not None:
            continue
        derived_by_key[
            (item["object_type"], item["object_id"], item["action"])] = item
    report = {
        "enabled": True,
        "persisted": True,
        "derived": len(derived_by_key),
        "created": 0,
        "updated": 0,
        "reopened": 0,
        "resolved": 0,
        "expired": 0,
        "superseded": 0,
        "unchanged": 0,
    }

    # Close open todos whose predicate cleared.
    open_rows = conn.execute(
        _SELECT + "WHERE state=?", (HumanTodoState.OPEN.value,)).fetchall()
    for row in open_rows:
        todo = _row_to_todo(row)
        if todo.key in derived_by_key:
            continue
        reason = _terminal_reason(
            conn, todo.object_type, todo.object_id, todo.task_id)
        if reason is not None:
            expire(conn, todo.id, by="system", note=f"terminal:{reason}",
                   now=stamp)
            report["expired"] += 1
            continue
        if todo.action == "rework_escalation":
            # H9: the producer owns this decision record, so it is not in the
            # generic derived set. It stays open while the escalated state
            # still holds and resolves once a business action clears it.
            if _rework_escalation_still_holds(conn, todo):
                report["unchanged"] += 1
            else:
                resolve(conn, todo.id, by="system",
                        note="escalation_cleared", now=stamp)
                report["resolved"] += 1
            continue
        if not _sync_owned(todo):
            # Producer-owned rows (L3 ops repairs, SLA reminders) only close
            # through their own action; the generic pass never resolves them.
            report["unchanged"] += 1
            continue
        successor = _supersede_successor(conn, todo)
        if successor is not None and successor != todo.key:
            supersede(conn, todo.id, by_key=successor, now=stamp)
            report["superseded"] += 1
            continue
        resolve(conn, todo.id, by="system", note="predicate_cleared", now=stamp)
        report["resolved"] += 1

    # Materialize the predicates that currently hold.
    for key, item in derived_by_key.items():
        existing = _by_key(conn, *key)
        if existing is not None:
            state = HumanTodoState(str(existing["state"]))
            if state is HumanTodoState.OPEN:
                before = _row_to_todo(existing)
                after = upsert(conn, **_upsert_args(item), now=stamp)
                if after.updated_at != before.updated_at:
                    report["updated"] += 1
                else:
                    report["unchanged"] += 1
                continue
            if state is HumanTodoState.RESOLVED:
                if item["kind"] == HumanTodoKind.L4_NOTICE.value:
                    # Acknowledged notices are not re-raised by the same
                    # activity; a new notice arrives under a new key.
                    report["unchanged"] += 1
                    continue
                todo = upsert(conn, **_upsert_args(item), reopen=True, now=stamp)
                report["reopened"] += 1
                continue
            # Expired/superseded rows are terminal: never silently recreate.
            report["unchanged"] += 1
            continue
        upsert(conn, **_upsert_args(item), now=stamp)
        report["created"] += 1
    return report
