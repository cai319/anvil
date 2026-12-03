"""#165: split ``anvil.db`` into schema / migrations / queries / fts submodules.

The refactor keeps the existing ``anvil.db`` entry points as re-exports so
callers and tests do not have to change. These tests pin that contract and the
behaviour the entry points must preserve.
"""
from __future__ import annotations

from anvil import db
from anvil.db import connection, constants, fts, migrations, queries, schema


# Symbols that used to live on the flat ``anvil.db`` module and must still be
# reachable there, resolving to the same object as in their new submodule.
REEXPORTED = [
    (connection, "connect"),
    (connection, "open_conn"),
    (connection, "schema_version"),
    (connection, "backup_database"),
    (connection, "install_slow_sql_tracer"),
    (connection, "_raw_connect"),
    (schema, "init_schema"),
    (schema, "SCHEMA"),
    (schema, "FTS_SCHEMA"),
    (constants, "SCHEMA_VERSION"),
    (constants, "SCHEMA_VERSION_KEY"),
    (constants, "SchemaVersionError"),
    (constants, "_setting"),
    (constants, "_has_column"),
    (queries, "count_legacy_failed_workflows"),
    (queries, "backfill_slice_cycle_keys"),
    (queries, "missing_cycle_key_counts"),
    (queries, "warn_missing_cycle_keys"),
    (migrations, "_migrate_slice_cycle_v2"),
    (migrations, "_migrate_stage_slot_v1"),
    (migrations, "_ensure_notes_path_unique"),
    (fts, "_ensure_notes_fts"),
    (fts, "_rebuild_memory_fts_once"),
]


def test_old_entry_points_are_reexported():
    for module, name in REEXPORTED:
        assert hasattr(module, name), f"{module.__name__}.{name} missing"
        assert getattr(db, name) is getattr(module, name), (
            f"anvil.db.{name} must re-export {module.__name__}.{name}")


def test_fresh_database_still_initializes_through_public_entry(tmp_path):
    conn = db.connect(str(tmp_path / "fresh.db"))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        tables = {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"tasks", "runs", "workflow_steps", "settings"} <= tables
    finally:
        conn.close()


def test_cycle_backfill_query_helper_roundtrip(tmp_path):
    conn = db.connect(str(tmp_path / "cycle.db"))
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, slice_key, "
            "started_at) VALUES (?,?,?,?,?,?)",
            ("run-1", "qa-role", "task-1", "created", "slice-1",
             "2026-01-01T00:00:00+00:00"),
        )
        conn.execute("UPDATE runs SET cycle_key=NULL WHERE id='run-1'")
        conn.commit()
        assert db.missing_cycle_key_counts(conn).get("runs") == 1
        counts = db.backfill_slice_cycle_keys(conn)
        assert counts.get("runs") == 1
        assert db.missing_cycle_key_counts(conn).get("runs", 0) == 0
    finally:
        conn.close()


def test_query_helpers_are_importable_from_submodule():
    # #181 removed the read-fallback helpers; migrate/sentinel helpers remain.
    from anvil.db.queries import backfill_slice_cycle_keys, missing_cycle_key_counts

    assert callable(backfill_slice_cycle_keys)
    assert callable(missing_cycle_key_counts)
