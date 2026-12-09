"""Schema version metadata, startup guard, and pre-migration backup (#39)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from anvil import db


def _raw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _set_version(path: Path, value: str | int) -> None:
    conn = _raw(path)
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (db.SCHEMA_VERSION_KEY, str(value), "2026-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()


def _version(path: Path) -> str | None:
    conn = _raw(path)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (db.SCHEMA_VERSION_KEY,)).fetchone()
        return row["value"] if row else None
    finally:
        conn.close()


def test_new_database_records_current_schema_version(tmp_path):
    path = tmp_path / "new.db"
    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
    finally:
        conn.close()
    assert _version(path) == str(db.SCHEMA_VERSION)


def test_reopen_is_idempotent_and_creates_no_backup(tmp_path):
    path = tmp_path / "idem.db"
    db.connect(str(path)).close()
    db.connect(str(path)).close()
    assert not (tmp_path / "backups").exists() or not list(
        (tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))


def test_deprecated_columns_and_tables_are_kept(tmp_path):
    """T40：死列/死表只停止读写并标 DEPRECATED，不做破坏性迁移。"""
    conn = db.connect(str(tmp_path / "deprecated.db"))
    try:
        task_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
        assert {"cost_budget_usd", "cost_used_usd"} <= task_cols
        packet_cols = {r["name"] for r in conn.execute("PRAGMA table_info(gate_packets)")}
        assert "sla_notified_at" in packet_cols
        tables = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "role_principles" in tables
    finally:
        conn.close()


def test_legacy_database_without_version_is_migrated_and_backed_up(tmp_path):
    path = tmp_path / "legacy.db"
    db.connect(str(path)).close()
    conn = _raw(path)
    try:
        conn.execute("DELETE FROM settings WHERE key=?", (db.SCHEMA_VERSION_KEY,))
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
            ("test.legacy", "before", "2026-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.legacy'"
        ).fetchone()["value"] == "before"
    finally:
        conn.close()
    backups = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    assert len(backups) == 1
    backup = _raw(backups[0])
    try:
        assert backup.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone() is not None
    finally:
        backup.close()


def test_newer_database_version_refuses_startup_without_schema_writes(tmp_path):
    path = tmp_path / "future.db"
    db.connect(str(path)).close()
    _set_version(path, db.SCHEMA_VERSION + 1)
    conn = _raw(path)
    try:
        conn.execute("DROP TABLE task_deps")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(db.SchemaVersionError) as exc:
        db.connect(str(path))
    assert "newer" in str(exc.value).lower()

    conn = _raw(path)
    try:
        assert _version(path) == str(db.SCHEMA_VERSION + 1)
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_deps'"
        ).fetchone() is None
    finally:
        conn.close()


_NOW = "2026-01-01T00:00:00+00:00"

# slice_key -> cycle_key compat tables that the v1.71 backfill must cover.
_CYCLE_TARGETS = (
    ("runs", "slice_key", "cycle_key"),
    ("activities", "slice_key", "cycle_key"),
    ("notes", "slice_key", "cycle_key"),
    ("context_manifests", "slice_key", "cycle_key"),
    ("role_inbox_cursors", "slice_key", "cycle_key"),
    ("run_subagents", "slice_key", "cycle_key"),
    ("tasks", "source_slice_key", "source_cycle_key"),
    ("task_dispatches", "source_slice_key", "source_cycle_key"),
    ("workflow_steps", "slice_key", "cycle_key"),
    ("role_task_sessions", "slice_key", "cycle_key"),
)


def _seed_v170_compat_rows(path: Path) -> None:
    """Insert a minimal old task/run/workflow plus one row per compat table.

    Rows carry only the legacy ``slice_key`` (``source_slice_key`` for
    lineage), matching a v1.70 database that still needs the backfill.
    """
    conn = _raw(path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, created_at, updated_at, source_slice_key) "
            "VALUES ('T-legacy','legacy',?,?, 'cycle-a')", (_NOW, _NOW))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, created_at, updated_at) "
            "VALUES ('W-legacy','T-legacy','{}',?,?)", (_NOW, _NOW))
        conn.execute(
            "INSERT INTO workflow_steps "
            "(workflow_id, step_id, title, role_slug, slice_key, updated_at) "
            "VALUES ('W-legacy','S-legacy','slice','dev','cycle-a',?)", (_NOW,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, slice_key) "
            "VALUES ('R-legacy','dev','T-legacy','cycle-a')")
        # Already dual-written: backfill must not overwrite it.
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, slice_key, cycle_key) "
            "VALUES ('R-explicit','dev','T-legacy','cycle-a','cycle-explicit')")
        conn.execute(
            "INSERT INTO activities (task_id, kind, created_at, slice_key) "
            "VALUES ('T-legacy','comment',?,'cycle-a')", (_NOW,))
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at, slice_key) "
            "VALUES ('N-legacy','dev','notes/legacy.md','body',?,'cycle-a')", (_NOW,))
        conn.execute(
            "INSERT INTO context_manifests "
            "(run_id, role_slug, task_id, kind, budget_chars, total_chars, "
            " created_at, slice_key) "
            "VALUES ('R-legacy','dev','T-legacy','cic',100,10,?,'cycle-a')", (_NOW,))
        conn.execute(
            "INSERT INTO role_inbox_cursors "
            "(role_slug, task_id, slice_key, last_activity_id, updated_at) "
            "VALUES ('dev','T-legacy','cycle-a',0,?)", (_NOW,))
        conn.execute(
            "INSERT INTO run_subagents "
            "(id, run_id, role_slug, tool_use_id, started_at, updated_at, slice_key) "
            "VALUES ('SUB-legacy','R-legacy','dev','tool-1',?,?,'cycle-a')",
            (_NOW, _NOW))
        conn.execute(
            "INSERT INTO task_dispatches "
            "(id, source_task_id, target_task_id, reason_code, reason_json, "
            " created_at, updated_at, source_slice_key) "
            "VALUES ('D-legacy','T-legacy','T-child','manual','{}',?,?,'cycle-a')",
            (_NOW, _NOW))
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug, task_key, created_at, updated_at, task_id, slice_key) "
            "VALUES ('dev','T-legacy',?,?,'T-legacy','cycle-a')", (_NOW, _NOW))
        conn.commit()
    finally:
        conn.close()


def _clear_legacy_cycle_keys(path: Path) -> None:
    """Simulate rows that never dual-wrote ``cycle_key``."""
    conn = _raw(path)
    try:
        conn.execute("UPDATE runs SET cycle_key=NULL WHERE id='R-legacy'")
        # v1.71 contract: cursor identity is cycle_key NOT NULL; '' = missing.
        conn.execute("UPDATE role_inbox_cursors SET cycle_key=''")
        for table in ("activities", "notes", "context_manifests",
                      "run_subagents", "workflow_steps", "role_task_sessions"):
            conn.execute(f"UPDATE {table} SET cycle_key=NULL")
        conn.execute("UPDATE tasks SET source_cycle_key=NULL")
        conn.execute("UPDATE task_dispatches SET source_cycle_key=NULL")
        conn.commit()
    finally:
        conn.close()


def test_v170_database_upgrade_backs_up_and_backfills_cycle_keys(tmp_path):
    """A ``schema.version=2`` database triggers backup and cycle_key backfill.

    The v1.71 bump to ``SCHEMA_VERSION=3`` makes ``db.connect`` treat a v1.70
    database as a pending upgrade: back up first, then fill every legacy
    ``slice_key`` row into ``cycle_key`` without touching dual-written values.
    """
    path = tmp_path / "v170.db"
    db.connect(str(path)).close()
    _seed_v170_compat_rows(path)
    _clear_legacy_cycle_keys(path)
    _set_version(path, 2)

    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        for table, source, target in _CYCLE_TARGETS:
            missing = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {source} IS NOT NULL "
                f"AND {source}<>'' AND ({target} IS NULL OR {target}='')"
            ).fetchone()[0]
            assert missing == 0, f"{table} still missing {target}"
        assert conn.execute(
            "SELECT cycle_key FROM runs WHERE id='R-legacy'"
        ).fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM runs WHERE id='R-explicit'"
        ).fetchone()[0] == "cycle-explicit"
        assert db.missing_cycle_key_counts(conn) == {}
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.v171'"
        ).fetchone()[0] == "1"

        # Old tasks, runs and workflows stay readable after the upgrade.
        assert conn.execute(
            "SELECT title FROM tasks WHERE id='T-legacy'").fetchone()[0] == "legacy"
        assert conn.execute(
            "SELECT task_id FROM runs WHERE id='R-legacy'").fetchone()[0] == "T-legacy"
        assert conn.execute(
            "SELECT task_id FROM workflows WHERE id='W-legacy'"
        ).fetchone()[0] == "T-legacy"
        assert conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id='W-legacy'"
        ).fetchone()[0] == "S-legacy"

        # Legacy columns are kept in place and readable for rollback.
        assert conn.execute(
            "SELECT slice_key FROM runs WHERE id='R-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT source_slice_key FROM tasks WHERE id='T-legacy'"
        ).fetchone()[0] == "cycle-a"

        # A second backfill pass updates zero rows.
        assert db.backfill_slice_cycle_keys(conn) == {}
    finally:
        conn.close()

    backups = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    assert len(backups) == 1
    assert _version(backups[0]) == "2"

    # Same-version restart is idempotent and creates no further backup.
    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
    finally:
        conn.close()
    assert len(list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))) == 1


def _downgrade_task_deliverables_to_v171(path: Path) -> None:
    """Rebuild ``task_deliverables`` without ``finding_id`` to mimic v1.71."""
    conn = _raw(path)
    try:
        conn.executescript(
            """
            DROP INDEX IF EXISTS idx_task_deliverables_finding;
            ALTER TABLE task_deliverables RENAME TO task_deliverables_v171;
            CREATE TABLE task_deliverables (
                id          TEXT PRIMARY KEY,
                task_id     TEXT NOT NULL,
                step_id     TEXT,
                kind        TEXT NOT NULL,
                title       TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                ref         TEXT NOT NULL,
                digest      TEXT,
                created_by  TEXT,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            );
            INSERT INTO task_deliverables
                (id, task_id, step_id, kind, title, description, ref, digest,
                 created_by, created_at, updated_at)
            SELECT id, task_id, step_id, kind, title, description, ref, digest,
                   created_by, created_at, updated_at
            FROM task_deliverables_v171;
            DROP TABLE task_deliverables_v171;
            CREATE INDEX IF NOT EXISTS idx_task_deliverables_task
                ON task_deliverables(task_id, created_at);
            DELETE FROM settings
            WHERE key IN ('schema.task_deliverables_v2', 'schema.v172');
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_v171_database_upgrade_adds_finding_link_and_backs_up(tmp_path):
    """A v1.71 (``schema.version=3``) DB backs up and gains ``finding_id``."""
    path = tmp_path / "v171.db"
    db.connect(str(path)).close()
    conn = _raw(path)
    try:
        conn.execute(
            "INSERT INTO task_deliverables "
            "(id, task_id, kind, title, ref, created_at, updated_at) "
            "VALUES ('dlv_old','T-old','file','旧交付件','work/old.txt',?,?)",
            (_NOW, _NOW))
        conn.commit()
    finally:
        conn.close()
    _downgrade_task_deliverables_to_v171(path)
    _set_version(path, 3)

    conn = _raw(path)
    try:
        assert "finding_id" not in {
            row["name"] for row in conn.execute("PRAGMA table_info(task_deliverables)")}
    finally:
        conn.close()

    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert "finding_id" in {
            row["name"] for row in conn.execute(
                "PRAGMA table_info(task_deliverables)")}
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_task_deliverables_finding'").fetchone() is not None
        assert conn.execute(
            "SELECT finding_id FROM task_deliverables WHERE id='dlv_old'"
        ).fetchone()[0] is None
        assert conn.execute(
            "SELECT title FROM task_deliverables WHERE id='dlv_old'"
        ).fetchone()[0] == "旧交付件"
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.v172'"
        ).fetchone()[0] == "1"
    finally:
        conn.close()

    backups = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    assert len(backups) == 1
    assert _version(backups[0]) == "3"

    # Same-version restart is idempotent and creates no further backup.
    db.connect(str(path)).close()
    assert len(list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))) == 1


def test_migration_failure_restores_pre_migration_backup(tmp_path, monkeypatch):
    path = tmp_path / "rollback.db"
    db.connect(str(path)).close()
    _set_version(path, 0)
    conn = _raw(path)
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
            ("test.rollback", "before", "2026-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()

    def _boom(_conn):
        raise RuntimeError("migration boom")

    monkeypatch.setattr(db.schema, "init_schema", _boom)
    with pytest.raises(RuntimeError, match="migration boom"):
        db.connect(str(path))

    assert _version(path) == "0"
    conn = _raw(path)
    try:
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.rollback'"
        ).fetchone()["value"] == "before"
    finally:
        conn.close()
    assert len(list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))) == 1
