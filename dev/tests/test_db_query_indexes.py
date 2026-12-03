"""v1.70 P1-1: hot-path DB indexes and query-plan verification (#150).

Scope: activities(run_id, created_at), audit(task_id, id),
token_usage(recorded_at).  The indexes are added by an idempotent migration so
existing databases gain them on the next start; these tests prove they exist
after migration and that the tick / audit-timeline / token-summary query shapes
use them instead of scanning the whole table.

The SQL shapes mirror the real hot paths:
- tick: scheduler.py  ``SELECT MAX(a.created_at) FROM activities a WHERE a.run_id=?``
- audit timeline: tasks.py  ``... FROM audit WHERE task_id=? ORDER BY created_at, id``
- token summary: tokens.py  ``... FROM token_usage WHERE recorded_at >= ?``
"""
from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

import pytest

from anvil import db

# index name -> (table, ordered columns)
HOT_PATH_INDEXES = {
    "idx_activities_run_created": ("activities", ("run_id", "created_at")),
    "idx_audit_task_id": ("audit", ("task_id", "id")),
    "idx_token_usage_recorded_at": ("token_usage", ("recorded_at",)),
}

FIXTURES = Path(__file__).parent / "fixtures" / "legacy-db"


def _index_columns(conn: sqlite3.Connection, name: str) -> tuple[str, ...]:
    return tuple(r["name"] for r in conn.execute(f"PRAGMA index_info({name})"))


def _index_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)
    ).fetchone() is not None


def _plan(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[str]:
    return [r["detail"] for r in conn.execute(
        "EXPLAIN QUERY PLAN " + sql, params)]


def _assert_uses_index(plan: list[str], index: str, table: str) -> None:
    assert any(
        line.startswith("SEARCH") and index in line for line in plan
    ), f"expected SEARCH using {index}; plan={plan}"
    assert not any(
        line.startswith("SCAN ") and table in line for line in plan
    ), f"expected no full scan of {table}; plan={plan}"


def _seed_many(conn: sqlite3.Connection, rows: int = 400) -> None:
    for i in range(rows):
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, "
            "payload_json, created_at) VALUES (?,?,?,?,?,?)",
            (f"task-{i % 7}", "qa-role", f"run-{i % 13}", "run", "{}",
             f"2026-01-01T{i % 24:02d}:{i % 60:02d}:00+00:00"),
        )
        conn.execute(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("qa-role", f"task-{i % 7}", "submit", "{}",
             f"2026-01-01T{i % 24:02d}:{i % 60:02d}:00+00:00"),
        )
        conn.execute(
            "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
            "output_tokens, recorded_at) VALUES (?,?,?,?,?,?)",
            ("qa-role", f"task-{i % 7}", f"run-{i}", 10, 5,
             f"2026-01-{1 + (i % 28):02d}T00:00:00+00:00"),
        )
    conn.commit()
    # Deterministic planner input regardless of interpreter SQLite version.
    conn.execute("ANALYZE")
    conn.commit()


def test_fresh_database_has_hot_path_indexes(tmp_path):
    conn = db.connect(str(tmp_path / "fresh.db"))
    try:
        for name, (table, columns) in HOT_PATH_INDEXES.items():
            assert _index_exists(conn, name), name
            assert _index_columns(conn, name) == columns, name
    finally:
        conn.close()


def test_existing_database_gains_indexes_on_restart_without_version_bump(tmp_path):
    path = tmp_path / "existing.db"
    conn = db.connect(str(path))
    try:
        version = db.schema_version(conn)
        assert version == db.SCHEMA_VERSION
        for name in HOT_PATH_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        conn.commit()
        assert not any(_index_exists(conn, n) for n in HOT_PATH_INDEXES)
    finally:
        conn.close()

    backups_before = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))

    conn = db.connect(str(path))
    try:
        # Migration is additive: same schema version, indexes back, no data loss.
        assert db.schema_version(conn) == version
        for name, (_, columns) in HOT_PATH_INDEXES.items():
            assert _index_exists(conn, name), name
            assert _index_columns(conn, name) == columns, name
    finally:
        conn.close()

    # Index-only migration is not a schema-version upgrade, so no new backup.
    assert list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db")) == backups_before


@pytest.mark.parametrize("name", ["v1.51", "v1.60", "v1.62"])
def test_legacy_snapshot_gains_hot_path_indexes(tmp_path, name):
    target = tmp_path / f"{name}.db"
    with gzip.open(FIXTURES / f"{name}.db.gz", "rb") as src:
        target.write_bytes(src.read())
    # v1.8x #242: pre-v5 snapshots are fail-closed; init_schema (including the
    # hot-path indexes) still runs idempotently for a database declared as v5.
    raw = sqlite3.connect(str(target))
    try:
        raw.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('schema.version','5','2026-01-01T00:00:00+00:00') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at")
        raw.commit()
    finally:
        raw.close()

    conn = db.connect(str(target))
    try:
        for index, (_, columns) in HOT_PATH_INDEXES.items():
            assert _index_exists(conn, index), index
            assert _index_columns(conn, index) == columns, index
    finally:
        conn.close()


def test_tick_activity_lookup_uses_index_not_scan(tmp_path):
    conn = db.connect(str(tmp_path / "tick.db"))
    try:
        _seed_many(conn)
        sql = "SELECT MAX(a.created_at) FROM activities a WHERE a.run_id=?"
        plan = _plan(conn, sql, ("run-3",))
        _assert_uses_index(plan, "idx_activities_run_created", "activities")
    finally:
        conn.close()


def test_audit_timeline_query_uses_index_not_scan(tmp_path):
    conn = db.connect(str(tmp_path / "audit.db"))
    try:
        _seed_many(conn)
        sql = ("SELECT id, role_slug, task_id, action AS kind, payload_json, "
               "created_at FROM audit WHERE task_id=? ORDER BY created_at, id")
        plan = _plan(conn, sql, ("task-3",))
        _assert_uses_index(plan, "idx_audit_task_id", "audit")
    finally:
        conn.close()


def test_token_usage_time_range_uses_index_not_scan(tmp_path):
    conn = db.connect(str(tmp_path / "tokens.db"))
    try:
        _seed_many(conn)
        # Selective window (last two days of the seeded range) so the planner
        # has a reason to use the recorded_at index, like a fresh daily budget.
        sql = ("SELECT role_slug, SUM(input_tokens) AS input FROM token_usage "
               "WHERE recorded_at >= ? GROUP BY role_slug")
        plan = _plan(conn, sql, ("2026-01-27",))
        _assert_uses_index(plan, "idx_token_usage_recorded_at", "token_usage")
    finally:
        conn.close()
