"""v1.8x expand: explicit context slots (#210).

Additive shadow table beside ``role_task_sessions``. The old table remains the
authoritative read/write path; this module records the explicit address fields
needed by the v1.8x context model.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from .constants import _add_column

#: TTL for a recoverable session binding, measured from its last legal use
#: (spec §4.9): Slice bindings live 14 days, Task/global bindings 30 days.
SLOT_TTL_DAYS = {"slice": 14, "reply": 14, "task": 30, "global": 30, "aux": 1}


_CONTEXT_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS context_slots (
        slot_id TEXT PRIMARY KEY,
        role_slug TEXT NOT NULL,
        scope TEXT NOT NULL,                -- slice|task|global|reply
        task_id TEXT,
        workflow_id TEXT,
        slice_id TEXT,
        stage TEXT,
        cycle_id TEXT,
        cycle_key TEXT,
        loop_item_id TEXT,
        reply_run_id TEXT,
        session_id TEXT NOT NULL DEFAULT '',
        runtime_id TEXT,
        cwd TEXT,
        workspace_path TEXT,
        model_id TEXT,
        permissions_json TEXT,              -- canonical JSON array (resume predicate)
        status TEXT NOT NULL DEFAULT 'idle',
        context_tokens INTEGER,
        last_seen_activity_id INTEGER NOT NULL DEFAULT 0,
        last_active_at TEXT,
        last_used_at TEXT,
        expires_at TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_slots_task
        ON context_slots(role_slug, task_id, stage)
        WHERE scope='task'
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_slots_global
        ON context_slots(role_slug)
        WHERE scope='global'
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_slots_reply
        ON context_slots(reply_run_id)
        WHERE scope='reply'
    """,
)

# Slice identity is ``(workflow_id, slice_id, stage)`` (spec §4.9 / Appendix C):
# ``role_slug`` is a resume predicate, not part of the Slice key. The index is
# rebuilt because #210 shipped the older ``(role_slug, slice_id, stage)`` form.
_SLICE_SLOT_INDEX = """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_slots_slice
        ON context_slots(workflow_id, slice_id, stage)
        WHERE scope='slice'
"""


def ensure_context_expand(conn: sqlite3.Connection) -> None:
    for statement in _CONTEXT_SCHEMA:
        conn.execute(statement)
    # Additive column for databases created before #224.
    _add_column(conn, "context_slots", "permissions_json TEXT")
    # Rebuild the Slice index only when it still carries the #210 shape.
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' "
        "AND name='uq_context_slots_slice'").fetchone()
    if row is None or "workflow_id" not in (row["sql"] or ""):
        conn.execute("DROP INDEX IF EXISTS uq_context_slots_slice")
        conn.execute(_SLICE_SLOT_INDEX)


def slot_scope(*, reply_run_id: str | None = None,
               slice_id: str | None = None,
               task_id: str | None = None,
               stage: str | None = None) -> str:
    """Derive the slot scope from the available coordinates (spec §4.9).

    A staged no-task slot (``__global__::stage::<stage>``, e.g. the #364 aux
    slots) is independent of the shared ``__global__`` binding, so it gets its
    own ``aux`` scope; a stage-less no-task slot stays ``global``.
    """
    if reply_run_id:
        return "reply"
    if slice_id:
        return "slice"
    if task_id:
        return "task"
    if str(stage or "").strip():
        return "aux"
    return "global"


def slot_ttl_days(scope: str) -> int:
    return int(SLOT_TTL_DAYS.get(scope, SLOT_TTL_DAYS["global"]))


def slot_expiry(scope: str, now: str | datetime | None = None) -> str:
    """ISO expiry ``now + TTL(scope)``; ``now`` defaults to the current UTC."""
    if now is None:
        moment = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        moment = now
    else:
        moment = datetime.fromisoformat(str(now))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (moment + timedelta(days=slot_ttl_days(scope))).isoformat()


def permissions_json(permissions) -> str | None:
    """Canonical JSON array for the permission set (``None`` stays unknown)."""
    if permissions is None:
        return None
    return json.dumps(sorted({str(p) for p in permissions}))


def resolve_workflow_id(conn: sqlite3.Connection,
                        slice_id: str | None) -> str | None:
    """Resolve a Slice's workflow from the canonical ``workflow_slices`` row."""
    if not slice_id:
        return None
    try:
        row = conn.execute(
            "SELECT workflow_id FROM workflow_slices WHERE slice_id=? "
            "ORDER BY created_at DESC LIMIT 1", (slice_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is not None and row["workflow_id"]:
        return row["workflow_id"]
    return None


def _slot_id(role_slug: str, task_id: str | None, slice_id: str | None,
             stage: str | None, reply_run_id: str | None,
             workflow_id: str | None = None) -> str:
    if reply_run_id:
        raw = f"reply|{reply_run_id}"
    elif slice_id:
        raw = f"slice|{workflow_id or ''}|{slice_id}|{stage or 'work'}"
    elif task_id:
        raw = f"task|{role_slug}|{task_id}|{stage or ''}"
    elif str(stage or "").strip():
        raw = f"aux|{role_slug}|{stage}"
    else:
        raw = f"global|{role_slug}"
    return "ctx_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def shadow_context_slot(conn: sqlite3.Connection, *,
                        role_slug: str,
                        task_id: str | None = None,
                        workflow_id: str | None = None,
                        slice_id: str | None = None,
                        stage: str | None = None,
                        cycle_id: str | None = None,
                        cycle_key: str | None = None,
                        loop_item_id: str | None = None,
                        reply_run_id: str | None = None,
                        session_id: str = "",
                        runtime_id: str | None = None,
                        cwd: str | None = None,
                        workspace_path: str | None = None,
                        model_id: str | None = None,
                        permissions_json: str | None = None,
                        status: str = "idle",
                        context_tokens: int | None = None,
                        last_seen_activity_id: int = 0,
                        last_active_at: str | None = None,
                        last_used_at: str | None = None,
                        expires_at: str | None = None,
                        last_error: str | None = None,
                        created_at: str,
                        updated_at: str) -> str:
    """Upsert the additive explicit slot row.

    Scope is derived from the available coordinates: reply > slice > task >
    global. The caller must still write ``role_task_sessions``; this helper is
    shadow-only.

    ``last_used_at``/``expires_at`` carry the #224 TTL window; when omitted the
    last legal use defaults to ``updated_at`` and the previous expiry (if any)
    is preserved rather than cleared.
    """
    ensure_context_expand(conn)
    scope = slot_scope(reply_run_id=reply_run_id, slice_id=slice_id,
                       task_id=task_id, stage=stage)
    if scope == "slice":
        # Business Slices only use stage=work (spec §4.9).
        stage = "work"
    last_used_at = last_used_at or updated_at
    slot_id = _slot_id(role_slug, task_id, slice_id, stage, reply_run_id,
                       workflow_id)
    conn.execute(
        """
        INSERT INTO context_slots (
            slot_id, role_slug, scope, task_id, workflow_id, slice_id, stage,
            cycle_id, cycle_key, loop_item_id, reply_run_id, session_id,
            runtime_id, cwd, workspace_path, model_id, permissions_json,
            status, context_tokens,
            last_seen_activity_id, last_active_at, last_used_at, expires_at,
            last_error, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(slot_id) DO UPDATE SET
            task_id=excluded.task_id,
            workflow_id=COALESCE(excluded.workflow_id, context_slots.workflow_id),
            slice_id=excluded.slice_id,
            stage=excluded.stage,
            cycle_id=COALESCE(excluded.cycle_id, context_slots.cycle_id),
            cycle_key=COALESCE(excluded.cycle_key, context_slots.cycle_key),
            loop_item_id=COALESCE(excluded.loop_item_id, context_slots.loop_item_id),
            reply_run_id=COALESCE(excluded.reply_run_id, context_slots.reply_run_id),
            session_id=excluded.session_id,
            runtime_id=COALESCE(excluded.runtime_id, context_slots.runtime_id),
            cwd=COALESCE(excluded.cwd, context_slots.cwd),
            workspace_path=COALESCE(excluded.workspace_path, context_slots.workspace_path),
            model_id=COALESCE(excluded.model_id, context_slots.model_id),
            permissions_json=COALESCE(excluded.permissions_json,
                                      context_slots.permissions_json),
            status=excluded.status,
            context_tokens=excluded.context_tokens,
            last_seen_activity_id=CASE
                WHEN excluded.last_seen_activity_id > 0
                THEN excluded.last_seen_activity_id
                ELSE context_slots.last_seen_activity_id END,
            last_active_at=excluded.last_active_at,
            last_used_at=excluded.last_used_at,
            expires_at=COALESCE(excluded.expires_at, context_slots.expires_at),
            last_error=excluded.last_error,
            updated_at=excluded.updated_at
        """,
        (slot_id, role_slug, scope, task_id, workflow_id, slice_id, stage,
         cycle_id, cycle_key, loop_item_id, reply_run_id, session_id,
         runtime_id, cwd, workspace_path, model_id, permissions_json,
         status, context_tokens,
         last_seen_activity_id, last_active_at, last_used_at, expires_at,
         last_error, created_at, updated_at),
    )
    return slot_id


def shadow_context_clear(conn: sqlite3.Connection, *, role_slug: str,
                         task_id: str | None = None,
                         slice_id: str | None = None,
                         stage: str | None = None,
                         all_slots: bool = False,
                         all_slices: bool = False,
                         slices_only: bool = False) -> None:
    """Mirror a slot clear/delete into the additive table."""
    ensure_context_expand(conn)
    if all_slots:
        conn.execute("DELETE FROM context_slots WHERE role_slug=?", (role_slug,))
        return
    if all_slices and task_id:
        conn.execute(
            "DELETE FROM context_slots WHERE role_slug=? AND task_id=?",
            (role_slug, task_id))
        return
    clauses = ["role_slug=?"]
    params: list[object] = [role_slug]
    if slice_id is not None:
        clauses.append("slice_id=?")
        params.append(slice_id)
    if task_id is not None:
        clauses.append("task_id=?")
        params.append(task_id)
    if stage is not None:
        clauses.append("stage=?")
        # Slice slots are always stored at stage=work; a clear for the same
        # Slice must match regardless of the stage label the caller parsed.
        params.append("work" if slice_id is not None else stage)
    if slices_only:
        clauses.append("slice_id IS NOT NULL")
    conn.execute(
        "DELETE FROM context_slots WHERE " + " AND ".join(clauses),
        tuple(params),
    )
