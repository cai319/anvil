"""v1.8x expand: entry materials + Cycle Working Set (#223).

Additive tables beside ``cycle_materials``. A Cycle's first Slice receives
entry material deliveries, records what it actually read, and submits a
structured Working Set; the engine publishes an immutable version. Subsequent
Slices bind one published version explicitly and never follow the latest one.

The delivery/read receipt is keyed by ``material + slice + attempt`` and keeps
the delivery mode (inline vs reference) on both records.
"""
from __future__ import annotations

import sqlite3


_WORKING_SET_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS entry_material_deliveries (
        delivery_id TEXT PRIMARY KEY,
        material_id TEXT NOT NULL,
        cycle_id TEXT NOT NULL,
        workflow_id TEXT,
        slice_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        delivery_mode TEXT NOT NULL,        -- inline|reference
        ref TEXT,
        digest TEXT,
        content_json TEXT,
        delivered_by TEXT,
        delivered_at TEXT NOT NULL,
        UNIQUE(material_id, slice_id, attempt_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS entry_material_reads (
        read_id TEXT PRIMARY KEY,
        material_id TEXT NOT NULL,
        cycle_id TEXT NOT NULL,
        workflow_id TEXT,
        slice_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        delivery_id TEXT,
        delivery_mode TEXT NOT NULL,        -- inline|reference
        version TEXT,
        digest TEXT,
        read_by TEXT,
        read_at TEXT NOT NULL,
        UNIQUE(material_id, slice_id, attempt_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cycle_working_sets (
        working_set_id TEXT PRIMARY KEY,
        cycle_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'published',
        content_json TEXT NOT NULL DEFAULT '{}',
        content_digest TEXT,
        source_slice_id TEXT NOT NULL,
        submitter TEXT,
        reason TEXT,
        published_by TEXT NOT NULL,
        published_at TEXT,
        superseded_by TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(cycle_id, version)
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_cycle_working_sets_published
        ON cycle_working_sets(cycle_id)
        WHERE status='published'
    """,
    """
    CREATE TABLE IF NOT EXISTS working_set_bindings (
        binding_id TEXT PRIMARY KEY,
        workflow_id TEXT,
        cycle_id TEXT,
        slice_id TEXT NOT NULL,
        working_set_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        bound_by TEXT,
        bound_at TEXT NOT NULL,
        superseded_at TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_working_set_bindings_slice
        ON working_set_bindings(slice_id)
        WHERE superseded_at IS NULL
    """,
    "CREATE INDEX IF NOT EXISTS idx_entry_deliveries_slice "
    "ON entry_material_deliveries(slice_id, attempt_id)",
    "CREATE INDEX IF NOT EXISTS idx_entry_reads_slice "
    "ON entry_material_reads(slice_id, attempt_id)",
    "CREATE INDEX IF NOT EXISTS idx_cycle_working_sets_cycle "
    "ON cycle_working_sets(cycle_id, version)",
    "CREATE INDEX IF NOT EXISTS idx_working_set_bindings_ws "
    "ON working_set_bindings(working_set_id)",
)


def ensure_working_set_expand(conn: sqlite3.Connection) -> None:
    for statement in _WORKING_SET_SCHEMA:
        conn.execute(statement)
