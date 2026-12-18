"""v1.8x expand: Cycle Split Plan / Cycle / materials (#216)."""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column
from .v18x_edges import ensure_edge_expand


_SPLIT_PLAN_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS cycle_split_plans (
        plan_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        loop_item_id TEXT NOT NULL,
        producer_slice_id TEXT NOT NULL,
        plan_hash TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'planned',
        plan_json TEXT NOT NULL,
        created_by TEXT,
        created_at TEXT NOT NULL,
        validated_at TEXT,
        published_at TEXT,
        rejection_reason TEXT,
        UNIQUE(workflow_id, loop_item_id, plan_hash)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cycles (
        cycle_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        loop_item_id TEXT NOT NULL,
        cycle_key TEXT NOT NULL,
        title TEXT NOT NULL,
        delivers_json TEXT NOT NULL DEFAULT '[]',
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        entry_json TEXT NOT NULL DEFAULT '[]',
        blocked_by_json TEXT NOT NULL DEFAULT '[]',
        role_overrides_json TEXT NOT NULL DEFAULT '{}',
        state TEXT NOT NULL DEFAULT 'published',
        split_plan_id TEXT NOT NULL,
        entry_logical_step_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(loop_item_id, cycle_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cycle_materials (
        material_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL,
        cycle_id TEXT,
        kind TEXT NOT NULL,
        ref TEXT NOT NULL,
        digest TEXT,
        archived_path TEXT,
        must_read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE(cycle_id, ref, digest)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS loop_items (
        loop_item_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        parent_loop_item_id TEXT,
        containing_cycle_id TEXT,
        parent_slice_id TEXT,
        depth INTEGER NOT NULL,
        loop_key TEXT NOT NULL,
        loop_kind TEXT NOT NULL,
        path TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, path),
        UNIQUE(workflow_id, parent_loop_item_id, loop_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_split_plans_workflow "
    "ON cycle_split_plans(workflow_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_cycles_loop "
    "ON cycles(workflow_id, loop_item_id, cycle_key)",
    "CREATE INDEX IF NOT EXISTS idx_loop_items_workflow "
    "ON loop_items(workflow_id, path)",
)


def ensure_split_plan_expand(conn: sqlite3.Connection) -> None:
    for statement in _SPLIT_PLAN_SCHEMA:
        conn.execute(statement)
    if not _has_column(conn, "cycles", "role_overrides_json"):
        _add_column(conn, "cycles",
                    "role_overrides_json TEXT NOT NULL DEFAULT '{}'")
    ensure_edge_expand(conn)
