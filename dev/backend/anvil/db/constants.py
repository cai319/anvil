"""Low-level primitives shared by the SQLite schema, migrations and queries."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

logger = logging.getLogger("anvil.db")

# v1.70 aggregate schema step: additive indexes/columns that used to ride on a
# stable version. Bumping to 3 makes the pre-upgrade backup fire for a v1.70
# (`schema.version=2`) database when v1.71 backfills every legacy `slice_key`
# row into `cycle_key` (and re-runs the v1.70 additive step for older databases).
SCHEMA_VERSION = 3

SCHEMA_VERSION_KEY = "schema.version"


class SchemaVersionError(RuntimeError):
    """数据库 schema 版本高于当前代码可理解的版本。"""


def _setting(conn: sqlite3.Connection, key: str) -> str | None:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None
    except sqlite3.OperationalError:
        return None


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, datetime.now(timezone.utc).isoformat()),
    )


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _add_column(conn: sqlite3.Connection, table: str, ddl: str) -> None:
    """Idempotent ALTER TABLE ADD COLUMN; SQLite has no IF NOT EXISTS here."""
    column = ddl.split()[0]
    if not _has_column(conn, table, column):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
