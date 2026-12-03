"""v1.8x expand: explicit context slots (#210).

Additive shadow table beside ``role_task_sessions``. The old table remains the
authoritative read/write path; this module records the explicit address fields
needed by the v1.8x context model.
"""
from __future__ import annotations

import hashlib
import sqlite3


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
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_slots_slice
        ON context_slots(role_slug, slice_id, stage)
        WHERE scope='slice'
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


def ensure_context_expand(conn: sqlite3.Connection) -> None:
    for statement in _CONTEXT_SCHEMA:
        conn.execute(statement)


def _slot_id(role_slug: str, task_id: str | None, slice_id: str | None,
             stage: str | None, reply_run_id: str | None) -> str:
    if reply_run_id:
        raw = f"reply|{role_slug}|{reply_run_id}"
    elif slice_id:
        raw = f"slice|{role_slug}|{task_id or ''}|{slice_id}|{stage or ''}"
    elif task_id:
        raw = f"task|{role_slug}|{task_id}|{stage or ''}"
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
                        status: str = "idle",
                        context_tokens: int | None = None,
                        last_seen_activity_id: int = 0,
                        last_active_at: str | None = None,
                        last_error: str | None = None,
                        created_at: str,
                        updated_at: str) -> str:
    """Upsert the additive explicit slot row.

    Scope is derived from the available coordinates: reply > slice > task >
    global. The caller must still write ``role_task_sessions``; this helper is
    shadow-only.
    """
    ensure_context_expand(conn)
    if reply_run_id:
        scope = "reply"
    elif slice_id:
        scope = "slice"
    elif task_id:
        scope = "task"
    else:
        scope = "global"
    slot_id = _slot_id(role_slug, task_id, slice_id, stage, reply_run_id)
    conn.execute(
        """
        INSERT INTO context_slots (
            slot_id, role_slug, scope, task_id, workflow_id, slice_id, stage,
            cycle_id, cycle_key, loop_item_id, reply_run_id, session_id,
            runtime_id, cwd, workspace_path, model_id, status, context_tokens,
            last_seen_activity_id, last_active_at, last_used_at, expires_at,
            last_error, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
            status=excluded.status,
            context_tokens=excluded.context_tokens,
            last_seen_activity_id=CASE
                WHEN excluded.last_seen_activity_id > 0
                THEN excluded.last_seen_activity_id
                ELSE context_slots.last_seen_activity_id END,
            last_active_at=excluded.last_active_at,
            last_used_at=excluded.last_used_at,
            last_error=excluded.last_error,
            updated_at=excluded.updated_at
        """,
        (slot_id, role_slug, scope, task_id, workflow_id, slice_id, stage,
         cycle_id, cycle_key, loop_item_id, reply_run_id, session_id,
         runtime_id, cwd, workspace_path, model_id, status, context_tokens,
         last_seen_activity_id, last_active_at, updated_at, None,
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
        params.append(stage)
    if slices_only:
        clauses.append("slice_id IS NOT NULL")
    conn.execute(
        "DELETE FROM context_slots WHERE " + " AND ".join(clauses),
        tuple(params),
    )
