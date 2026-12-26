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

from ..util import jdumps, jloads, new_id, now_iso
from . import ledger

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
# It is derived from the source catalogue's shape union (spec #311), so a
# source is described in exactly one place.
def _catalogue_vocabulary() -> frozenset[tuple[str, str, str]]:
    # Lazy: the catalogue may import derive/project bodies from this module in
    # later slices, so avoid a module-level cycle.
    from .human_todo_sources import VOCABULARY as catalogue_vocabulary

    return catalogue_vocabulary


VOCABULARY: frozenset[tuple[str, str, str]] = _catalogue_vocabulary()


@dataclass(frozen=True)
class HumanTodo:
    id: str
    object_type: str
    object_id: str
    action: str
    kind: HumanTodoKind
    source: str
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
            "source": self.source,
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
    from .human_todo_sources import VOCABULARY as catalogue_vocabulary

    normalized = _normalize_kind(kind)
    combo = (normalized.value, str(object_type), str(action))
    if combo not in catalogue_vocabulary:
        allowed = sorted(
            f"{ot}:{act}" for k, ot, act in catalogue_vocabulary
            if k == normalized.value)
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
        source=str(row["source"] or ""),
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
           action: str, kind: str | HumanTodoKind, *, source: str,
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

    ``source`` is the canonical catalogue id and is required: it must declare
    ``(kind, object_type, action)`` or the write is rejected (spec #311).
    """
    validated = validate_combination(kind, object_type, action)
    from . import human_todo_sources

    human_todo_sources.validate(
        source,
        human_todo_sources.TodoShape(
            validated.value, str(object_type), str(action)))
    definition = (human_todo_sources.get(source)
                  if isinstance(source, str) else source)
    source = definition.id
    object_type = str(object_type)
    object_id = str(object_id)
    action = str(action)
    stamp = now or now_iso()
    fields = _fields(validated, source, blocking, title, context, expected_action,
                     evidence_refs, provenance, task_id, due_at)

    existing = _by_key(conn, object_type, object_id, action)
    if existing is None:
        todo_id = new_id()
        effective_due = due_at
        if effective_due is None:
            effective_due = _sla_due_at(validated, action, context, stamp)
        conn.execute(
            "INSERT INTO human_todos (id, object_type, object_id, action, kind, "
            "source, state, blocking, title, context, expected_action, "
            "evidence_refs_json, provenance, task_id, created_at, updated_at, "
            "due_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (todo_id, object_type, object_id, action, validated.value,
             source, HumanTodoState.OPEN.value, int(fields["blocking"]),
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
            "UPDATE human_todos SET state=?, kind=?, source=?, blocking=?, "
            "title=?, context=?, expected_action=?, evidence_refs_json=?, "
            "provenance=?, task_id=?, due_at=?, resolved_at=NULL, "
            "resolved_by=NULL, superseded_by=NULL, updated_at=? WHERE id=?",
            (HumanTodoState.OPEN.value, validated.value, source,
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


def _fields(validated, source, blocking, title, context, expected_action,
            evidence_refs, provenance, task_id, due_at):
    refs = [dict(item) for item in (evidence_refs or [])]
    return {
        "kind": validated.value,
        "source": source,
        "blocking": _default_blocking(validated, blocking),
        "title": str(title or ""),
        "context_json": jdumps(context),
        "expected_action": str(expected_action or ""),
        "evidence_refs_json": jdumps(refs),
        "provenance": str(provenance or ""),
        "task_id": task_id,
        "due_at": due_at,
    }


def _open_changes(existing: sqlite3.Row, fields: dict) -> dict:
    current = {
        "kind": str(existing["kind"]),
        "source": str(existing["source"] or ""),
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
    return changes


def _refresh_open(conn: sqlite3.Connection, existing: sqlite3.Row,
                  fields: dict, stamp: str) -> HumanTodo:
    changes = _open_changes(existing, fields)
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


def expire_for_task(conn: sqlite3.Connection, task_id: str, *,
                    by: str = "system", note: str | None = None,
                    now: str | None = None) -> int:
    """Expire every open HumanTodo attached to a terminal task."""
    rows = conn.execute(
        _SELECT + "WHERE state=? AND task_id=? ORDER BY id",
        (HumanTodoState.OPEN.value, str(task_id))).fetchall()
    stamp = now or now_iso()
    expired = 0
    for row in rows:
        if expire(conn, row["id"], by=by, note=note, now=stamp):
            expired += 1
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
        from . import template_workflow
        template_mode = template_workflow.is_template_draft(tree)
        if template_mode:
            slots = [
                slot for slot in (tree.get("meeple_slots") or [])
                if isinstance(slot, dict)
            ]
            mapping = {
                str(key): str(value)
                for key, value in (tree.get("meeple_role_binding") or {}).items()
                if str(key).strip() and str(value).strip()
            }
            context["template_mode"] = True
            context["meeple_slots"] = slots
            context["meeple_role_binding"] = mapping
            detail = (f"by {row['created_by']} · {n} 个步骤"
                      f" · Meeple {len(slots)} · 已绑定 {len(mapping)}"
                      " · 批准后按依赖自动派发")
        else:
            detail = (f"by {row['created_by']} · {n} 个步骤"
                      " · 批准后按依赖自动派发")
        if tree.get("quality_review_plan"):
            context["quality_review_plan"] = [
                {"mode": item.get("mode")} for item in tree["quality_review_plan"] if isinstance(item, dict)]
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


def _live_graph(conn: sqlite3.Connection,
                references: Iterable[tuple[str, str, str | None]]
                ) -> tuple[set[str], dict[str, str | None]]:
    """Snapshot only referenced parents for one sync pass, including indirect tasks."""
    tasks, workflows = set(), set()
    for object_type, object_id, task_id in references:
        if task_id:
            tasks.add(str(task_id))
        if object_type in ("task", "clarification"):
            tasks.add(str(object_id))
        elif object_type == "workflow_step":
            workflows.add(str(object_id).split(":", 1)[0])
    parents = {}
    if workflows:
        for row in conn.execute(
                "SELECT id, status, task_id FROM workflows WHERE id IN "
                "(SELECT value FROM json_each(?))", (jdumps(sorted(workflows)),)):
            if row["status"] not in _TERMINAL_WORKFLOW_STATUSES:
                parents[row["id"]] = row["task_id"]
                if row["task_id"]:
                    tasks.add(row["task_id"])
    live = set()
    if tasks:
        live = {row["id"] for row in conn.execute(
            "SELECT id, status, archived_at FROM tasks WHERE id IN "
            "(SELECT value FROM json_each(?))", (jdumps(sorted(tasks)),))
            if row["status"] not in _TERMINAL_TASK_STATUSES and not row["archived_at"]}
    return live, parents


def _terminal_reason(conn: sqlite3.Connection, object_type: str, object_id: str,
                     task_id: str | None, *, source: str | None = None,
                     graph: tuple[set[str], dict[str, str | None]] | None = None
                     ) -> str | None:
    """Why the object graph behind a todo is terminal, if it is.

    The generic pass owns the task/workflow graph (a terminal or archived task,
    a terminal workflow, and the task behind a workflow step). A source then
    appends its own reason through the catalogue descriptor, so source-specific
    terminal semantics never live in this module (spec #311 / S7).

    Terminal objects expire their todos; a merely completed business action
    resolves them. Missing rows are treated as terminal so deleted objects do
    not leave orphan cards.
    """
    live, parents = graph or _live_graph(conn, [(object_type, object_id, task_id)])
    if task_id and str(task_id) not in live:
        return "task_terminal"
    if object_type in ("clarification", "task") and str(object_id) not in live:
        return "task_terminal"
    if object_type == "workflow_step":
        workflow_id = str(object_id).split(":", 1)[0]
        if workflow_id not in parents:
            return "workflow_terminal"
        if parents[workflow_id] and parents[workflow_id] not in live:
            return "task_terminal"
    if source:
        from . import human_todo_sources

        definition = human_todo_sources.get(source)
        if definition is not None and definition.terminal is not None:
            return definition.terminal(conn, object_type, object_id, task_id)
    return None


def sync(conn: sqlite3.Connection, *, now: str | None = None) -> dict:
    """Reconcile materialized todos against the authoritative predicates.

    Ownership comes from the source catalogue: swept sources are materialized
    here, producer-owned sources are left to their own business action. Per key:

    * derived predicates with no row are created;
    * open rows are refreshed in place;
    * resolved rows are reopened only while the predicate still holds (L4
      notices stay acknowledged -- a new notice is a new activity key);
    * open rows whose predicate no longer holds expire when the object graph is
      terminal (the generic graph check first, then the source descriptor's
      ``terminal`` override);
    * remaining swept rows supersede when the descriptor declares a
      ``successor`` and resolve otherwise;
    * producer-owned rows are never resolved or superseded here.

    The caller owns the transaction. Returns counts so operators and tests can
    see what the pass did.
    """
    from . import human_todo_sources

    stamp = now or now_iso()
    # Fold the catalogue derives into the sync item shape. De-duplicate by key,
    # keeping the first (catalogue order is deterministic).
    pending: dict[tuple[str, str, str], dict] = {}
    for definition, draft in human_todo_sources.derive_all(conn):
        declared = human_todo_sources.validate(definition, draft.shape)
        key = (declared.object_type, str(draft.object_id), declared.action)
        if key in pending:
            continue
        pending[key] = {
            "object_type": declared.object_type,
            "object_id": str(draft.object_id),
            "action": declared.action,
            "kind": declared.kind,
            "blocking": declared.blocking,
            "title": draft.title,
            "task_id": draft.task_id,
            "source": definition.id,
            "expected_action": draft.expected_action,
            "context": dict(draft.context or {}),
            "evidence_refs": [dict(item) for item in draft.evidence_refs],
            "provenance": f"human_todo_sync:{definition.id}",
            "due_at": draft.due_at,
        }

    open_rows = {(row["object_type"], row["object_id"], row["action"]): row
                 for row in conn.execute(_SELECT + "WHERE state=?", (HumanTodoState.OPEN.value,))}
    graph = _live_graph(conn, (
        (kind, oid, item["task_id"]) for group in (pending, open_rows)
        for (kind, oid, _), item in group.items()))
    derived_by_key: dict[tuple[str, str, str], dict] = {}
    for key, item in pending.items():
        # Belt-and-braces: even if a predicate query misses an archived filter,
        # a terminal object graph must never (re)open a todo.
        if _terminal_reason(
                conn, item["object_type"], item["object_id"],
                item.get("task_id"), source=item["source"], graph=graph) is not None:
            continue
        derived_by_key[key] = item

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
    for key, row in open_rows.items():
        if key in derived_by_key:
            continue
        todo = _row_to_todo(row)
        # Ownership and source-specific terminal semantics come from the
        # persisted column only. A legacy NULL row gets the generic graph check
        # and otherwise waits for its producer.
        source_id = todo.source
        reason = _terminal_reason(
            conn, todo.object_type, todo.object_id, todo.task_id,
            source=source_id or None, graph=graph)
        if reason is not None:
            expire(conn, todo.id, by="system", note=f"terminal:{reason}",
                   now=stamp)
            report["expired"] += 1
            continue
        definition = human_todo_sources.get(source_id)
        if definition is None or definition.ownership != human_todo_sources.SWEPT:
            # Producer-owned (and legacy unmapped) rows close through their own
            # action; the generic pass must not resolve them.
            report["unchanged"] += 1
            continue
        successor = None
        if callable(definition.successor):
            successor = definition.successor(conn, todo)
        elif definition.successor is not None:
            successor = definition.successor
        if successor is not None and tuple(successor) != todo.key:
            supersede(conn, todo.id, by_key=successor, now=stamp)
            report["superseded"] += 1
            continue
        resolve(conn, todo.id, by="system", note="predicate_cleared", now=stamp)
        report["resolved"] += 1

    # Materialize the predicates that currently hold.
    for key, item in derived_by_key.items():
        # Reuse the open snapshot only for a no-op. Mutations re-read by
        # key so a concurrent acknowledgement cannot be overwritten.
        previous = open_rows.get(key)
        if previous is not None:
            fields = _fields(HumanTodoKind(item["kind"]), item["source"], item["blocking"],
                             item["title"], item["context"], item["expected_action"],
                             item["evidence_refs"], item["provenance"], item["task_id"],
                             item["due_at"])
            if not _open_changes(previous, fields):
                report["unchanged"] += 1
                continue
        existing = _by_key(conn, *key)
        if existing is not None:
            state = HumanTodoState(str(existing["state"]))
            if state is HumanTodoState.OPEN:
                before = _row_to_todo(existing)
                after = upsert(conn, **item, now=stamp)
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
                upsert(conn, **item, reopen=True, now=stamp)
                report["reopened"] += 1
                continue
            # Expired/superseded rows are terminal: never silently recreate.
            report["unchanged"] += 1
            continue
        upsert(conn, **item, now=stamp)
        report["created"] += 1
    return report
