"""Low-level primitives shared by the SQLite schema, migrations and queries."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

logger = logging.getLogger("anvil.db")

# v1.72 aggregate schema step: `task_deliverables.finding_id` links an explicit
# deliverable to a single finding.
#
# v1.8x #242: the execution model moved to the explicit v5 schema written by the
# offline v4 -> v5 converter (#238). An existing v4 (or older) database is NOT
# upgraded in place: startup and `anvil upgrade --migrate` fail closed and point
# the operator at `anvil migrate-1.8x`. New/empty databases initialize at v5.
#
# v1.8x shared-lessons exception: the lessons lifecycle/retrieval columns
# (`lifecycle`, `lifecycle_reason`, `superseded_by`, `archived_at`,
# `recall_count`, `last_recall_at`) and the `lesson_retrieval_events` table are
# added by idempotent online migrations, but SCHEMA_VERSION deliberately STAYS 5.
# Bumping it would make `connect()` reject every existing v5 database and force
# an offline `anvil migrate-1.8x` conversion for no on-disk structural change.
# Keep the version at 5 for the whole v1.8x line.
SCHEMA_VERSION = 5

# v1.8x #227: target on-disk model written by the offline v4 -> v5 converter.
# Online builds only open databases that already carry this version.
TARGET_SCHEMA_VERSION = 5
V18X_CONVERSION_STATUS = "requires-1.8x-conversion"
V18X_CONVERSION_UP_TO_DATE = "up-to-date"
V18X_MIGRATE_COMMAND = "anvil migrate-1.8x --from <v4.db> --to <v5.db>"

SCHEMA_VERSION_KEY = "schema.version"


class SchemaVersionError(RuntimeError):
    """数据库 schema 版本高于当前代码可理解的版本。"""


class ConversionRequiredError(SchemaVersionError):
    """An existing pre-v5 database must be converted offline before startup.

    Carries the on-disk version (``None`` for a legacy database without a
    ``schema.version`` key) so callers/CLI can render the exact commands.
    """

    def __init__(self, message: str, *, current_version: int | None = None,
                 path: str | None = None):
        super().__init__(message)
        self.current_version = current_version
        self.path = path


def _setting(conn: sqlite3.Connection, key: str) -> str | None:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None
    except sqlite3.OperationalError:
        return None


def set_setting(conn: sqlite3.Connection, key: str, value: str, *,
                updated_at: str | None = None) -> None:
    """Canonical settings KV upsert (explicit timestamp for injected clocks)."""
    stamp = updated_at or datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, stamp),
    )


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    set_setting(conn, key, value)


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _add_column(conn: sqlite3.Connection, table: str, ddl: str) -> None:
    """Idempotent ALTER TABLE ADD COLUMN; SQLite has no IF NOT EXISTS here."""
    column = ddl.split()[0]
    if not _has_column(conn, table, column):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
