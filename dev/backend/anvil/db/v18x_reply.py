"""v1.8x #225 expand: reply-run fields on ``runs`` (spec §4.10).

Additive columns only. Existing runs default to ``run_kind='work'``; a reply
run carries explicit source/target/handled addresses and is never a work
Attempt.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column

#: ``runs`` columns added for Mention / Reply Run. ``message`` is the reply
#: body the context packet renders; ``candidate_version_id`` is the optional
#: authorized candidate the reply is allowed to reference.
RUN_REPLY_COLUMNS = (
    "run_kind TEXT NOT NULL DEFAULT 'work'",
    "source_context_address TEXT",
    "target_context_address TEXT",
    "target_role_slug TEXT",
    "handled_in_context_address TEXT",
    "reply_scope TEXT",
    "reply_to TEXT",
    "message TEXT",
    "candidate_version_id TEXT",
)


def ensure_reply_expand(conn: sqlite3.Connection) -> None:
    """Add the reply-run columns to ``runs`` idempotently."""
    for spec in RUN_REPLY_COLUMNS:
        _add_column(conn, "runs", spec)
    # Existing rows predate run_kind and are all work runs.
    if not _has_column(conn, "runs", "run_kind"):
        conn.execute("ALTER TABLE runs ADD COLUMN run_kind TEXT NOT NULL "
                     "DEFAULT 'work'")
