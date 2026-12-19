"""Schema bootstrap entry point (delegates to the single migration registry).

Historical entry points remain importable here: ``SCHEMA``/``FTS_SCHEMA``
(DDL constants) and ``init_schema``. Schema creation and every ordered schema
version migration are declared and executed by :mod:`anvil.db.registry`.
"""
from __future__ import annotations

import sqlite3

from .ddl import FTS_SCHEMA, SCHEMA
from .registry import (
    DEFAULT_PHASES,
    MIGRATION_REGISTRY,
    PHASES,
    REGISTRY,
    SCHEMA_REGISTRY,
    Migration,
    MigrationRegistry,
    apply_all,
    apply_migrations,
    applied_migrations,
    get_registry,
    migration_report,
    migration_state,
    migration_status,
    pending_migrations,
)

__all__ = [
    "DEFAULT_PHASES",
    "FTS_SCHEMA",
    "MIGRATION_REGISTRY",
    "PHASES",
    "REGISTRY",
    "SCHEMA",
    "SCHEMA_REGISTRY",
    "Migration",
    "MigrationRegistry",
    "apply_all",
    "apply_migrations",
    "applied_migrations",
    "get_registry",
    "init_schema",
    "migration_report",
    "migration_state",
    "migration_status",
    "pending_migrations",
]


def init_schema(conn: sqlite3.Connection) -> dict:
    """Create/upgrade the schema through the declared registry (idempotent)."""
    return MIGRATION_REGISTRY.apply(conn)
