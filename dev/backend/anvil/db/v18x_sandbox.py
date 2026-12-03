"""v1.8x expand: sandbox job canonical tier and execution coordinates (#234).

Additive only. ``sandbox_jobs.tier`` stays readable for the v1.7x compatibility
window; ``sandbox_tier`` is the canonical field. Jobs also gain explicit
workflow/slice/cycle/loop/run/attempt coordinates (nullable where not
applicable). ``poc_job_id`` is not a column: it is a typed view of a PoC job
exposed by the service/API layer.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column

_SANDBOX_COLUMNS = (
    "sandbox_tier TEXT NOT NULL DEFAULT ''",
    "workflow_id TEXT",
    "slice_id TEXT",
    "cycle_id TEXT",
    "loop_item_id TEXT",
    "run_id TEXT",
    "attempt_id TEXT",
)

_SANDBOX_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_workflow "
    "ON sandbox_jobs(workflow_id, slice_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_cycle "
    "ON sandbox_jobs(cycle_id, created_at DESC)",
)


def ensure_sandbox_expand(conn: sqlite3.Connection) -> None:
    """Add canonical tier/coordinate columns and backfill ``sandbox_tier``.

    Idempotent: safe on every startup. The backfill only fills rows whose
    canonical value is still empty, so legacy rows keep working while newly
    written rows are untouched.
    """
    # The sandbox_jobs table is created by an earlier v1.60 migration. Guard so
    # importing/using this helper on a partial schema cannot crash startup.
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sandbox_jobs'"
    ).fetchone()
    if not exists:
        return
    for ddl in _SANDBOX_COLUMNS:
        _add_column(conn, "sandbox_jobs", ddl)
    if _has_column(conn, "sandbox_jobs", "tier"):
        conn.execute(
            "UPDATE sandbox_jobs SET sandbox_tier=tier "
            "WHERE (sandbox_tier IS NULL OR sandbox_tier='') "
            "AND tier IS NOT NULL AND tier<>''")
    for statement in _SANDBOX_INDEXES:
        conn.execute(statement)
