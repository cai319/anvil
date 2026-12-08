"""v1.8x expand: explicit inbox cursors (#211).

Additive shadow table beside ``role_inbox_cursors``. The old cycle-keyed table
remains authoritative until the v1.8x slice-scoped switch.
"""
from __future__ import annotations

import hashlib
import sqlite3


_INBOX_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS context_inbox_cursors (
        cursor_id TEXT PRIMARY KEY,
        role_slug TEXT NOT NULL,
        scope TEXT NOT NULL,                -- task|slice|cycle
        task_id TEXT NOT NULL,
        workflow_id TEXT,
        slice_id TEXT,
        cycle_id TEXT,
        cycle_key TEXT,
        last_activity_id INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_inbox_task
        ON context_inbox_cursors(role_slug, task_id)
        WHERE scope='task'
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_inbox_slice
        ON context_inbox_cursors(role_slug, slice_id)
        WHERE scope='slice'
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_context_inbox_cycle
        ON context_inbox_cursors(role_slug, task_id, cycle_key)
        WHERE scope='cycle'
    """,
)


def ensure_inbox_expand(conn: sqlite3.Connection) -> None:
    for statement in _INBOX_SCHEMA:
        conn.execute(statement)


_INBOX_ACK_SCHEMA = """
    CREATE TABLE IF NOT EXISTS inbox_acknowledgements (
        item_id TEXT PRIMARY KEY,
        acknowledged_by TEXT NOT NULL,
        acknowledged_at TEXT NOT NULL
    )
"""


def ensure_inbox_ack(conn: sqlite3.Connection) -> None:
    """Human inbox acknowledgement for notification-only items (v1.82)."""
    conn.execute(_INBOX_ACK_SCHEMA)


def shadow_inbox_cursor(conn: sqlite3.Connection, *,
                        role_slug: str,
                        task_id: str,
                        last_activity_id: int,
                        updated_at: str,
                        workflow_id: str | None = None,
                        slice_id: str | None = None,
                        cycle_id: str | None = None,
                        cycle_key: str | None = None) -> str:
    """Upsert the additive cursor row.

    Scope precedence: slice > cycle > task. The caller still writes
    ``role_inbox_cursors``.
    """
    ensure_inbox_expand(conn)
    if slice_id:
        scope = "slice"
        raw = f"slice|{role_slug}|{slice_id}"
    elif cycle_key:
        scope = "cycle"
        raw = f"cycle|{role_slug}|{task_id}|{cycle_key}"
    else:
        scope = "task"
        raw = f"task|{role_slug}|{task_id}"
    cursor_id = "cur_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    conn.execute(
        """
        INSERT INTO context_inbox_cursors (
            cursor_id, role_slug, scope, task_id, workflow_id, slice_id,
            cycle_id, cycle_key, last_activity_id, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(cursor_id) DO UPDATE SET
            workflow_id=COALESCE(excluded.workflow_id, context_inbox_cursors.workflow_id),
            slice_id=excluded.slice_id,
            cycle_id=COALESCE(excluded.cycle_id, context_inbox_cursors.cycle_id),
            cycle_key=excluded.cycle_key,
            last_activity_id=CASE
                WHEN excluded.last_activity_id > context_inbox_cursors.last_activity_id
                THEN excluded.last_activity_id
                ELSE context_inbox_cursors.last_activity_id END,
            updated_at=excluded.updated_at
        """,
        (cursor_id, role_slug, scope, task_id, workflow_id, slice_id,
         cycle_id, cycle_key, int(last_activity_id), updated_at),
    )
    return cursor_id
