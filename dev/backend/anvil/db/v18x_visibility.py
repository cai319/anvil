"""v1.8x expand: unified context visibility (#222).

Adds the ``visibility`` column to the session projections that carry raw
messages (``activities``) and to runtime subagent observations
(``run_subagents``). The column is additive: legacy reads keep working and
the default is ``slice`` per spec §4.8 / Appendix A.

Backfill maps the pre-#222 coordinates onto the canonical vocabulary:

- a row with a concrete ``step_id`` is ``slice`` (only that Slice sees it);
- a cycle-scoped row without a Slice is ``cycle`` (shared only through an
  explicit authorization/structured record);
- a task-wide row is ``task``.

``visibility=cycle`` is *not* a credential. The projection service
(``anvil.services.visibility``) still gates raw messages; see spec Appendix J
finding 45.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column, _set_setting, _setting

_MARKER = "schema.visibility_v1"


def ensure_visibility_expand(conn: sqlite3.Connection) -> None:
    """Create/upgrade the additive visibility columns (idempotent)."""
    _add_column(conn, "activities", "visibility TEXT NOT NULL DEFAULT 'slice'")
    if _has_column(conn, "run_subagents", "run_id"):
        _add_column(conn, "run_subagents", "visibility TEXT NOT NULL DEFAULT 'slice'")
    if _has_column(conn, "activities", "visibility"):
        # Backfill once. A NULL/empty value only exists on databases upgraded
        # before this module ran; new writers set it explicitly.
        if _setting(conn, _MARKER) != "1":
            conn.execute(
                "UPDATE activities SET visibility='slice' WHERE step_id IS NOT NULL")
            conn.execute(
                "UPDATE activities SET visibility='cycle' "
                "WHERE step_id IS NULL AND COALESCE(cycle_key,'')<>'' "
                "AND (visibility IS NULL OR visibility IN ('', 'slice'))")
            conn.execute(
                "UPDATE activities SET visibility='task' "
                "WHERE step_id IS NULL AND COALESCE(cycle_key,'')='' "
                "AND (visibility IS NULL OR visibility IN ('', 'slice'))")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_activities_visibility "
                "ON activities(task_id, visibility, step_id, cycle_key)")
            _set_setting(conn, _MARKER, "1")
    conn.commit()
