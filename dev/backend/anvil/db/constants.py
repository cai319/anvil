"""Low-level primitives shared by the SQLite schema, migrations and queries."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

logger = logging.getLogger("anvil.db")

# v1.72 aggregate schema step: `task_deliverables.finding_id` links an explicit
# deliverable to a single finding. Bumping to 4 makes the pre-upgrade backup fire
# for a v1.71 (`schema.version=3`) database before the column/index migration.
SCHEMA_VERSION = 4

# v1.8x #227: target on-disk model written by the offline v4 -> v5 converter
# (#238). The online build still reads/writes v4 until the conversion runs, but
# `anvil upgrade --check` and `/system/meta` must report conversion state.
TARGET_SCHEMA_VERSION = 5
V18X_CONVERSION_STATUS = "requires-1.8x-conversion"
V18X_CONVERSION_UP_TO_DATE = "up-to-date"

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
