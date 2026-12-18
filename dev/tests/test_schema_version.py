"""Schema version metadata, startup guards, and fail-closed v4 handling.

v1.8x #242: online v4 -> v5 migration is intentionally disabled. An existing
``schema.version < 5`` database (including a legacy database without a version
key) must be converted offline with ``anvil migrate-1.8x`` first; startup must
refuse it without writing anything. New/empty databases initialize at v5.
"""
from __future__ import annotations

import hashlib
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


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_new_database_records_current_schema_version(tmp_path):
    path = tmp_path / "new.db"
    conn = db.connect(str(path))
    try:
        assert db.SCHEMA_VERSION == db.TARGET_SCHEMA_VERSION == 5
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


def test_legacy_database_without_version_fails_closed(tmp_path):
    """A non-empty pre-version database is refused, not migrated in place."""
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
    before = _sha(path)

    with pytest.raises(db.ConversionRequiredError) as exc:
        db.connect(str(path))
    assert exc.value.current_version is None
    assert "anvil migrate-1.8x" in str(exc.value)

    # Fail-closed means no schema writes, no backup, and no version stamp.
    assert _sha(path) == before
    assert _version(path) is None
    conn = _raw(path)
    try:
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.legacy'"
        ).fetchone()["value"] == "before"
    finally:
        conn.close()
    assert not (tmp_path / "backups").exists()


def test_v4_database_fails_closed_with_offline_conversion_instruction(tmp_path):
    path = tmp_path / "v4.db"
    db.connect(str(path)).close()
    _set_version(path, 4)
    before = _sha(path)

    with pytest.raises(db.ConversionRequiredError) as exc:
        db.connect(str(path))
    message = str(exc.value)
    assert exc.value.current_version == 4
    assert db.V18X_MIGRATE_COMMAND in message
    assert "v1.8x" in message and "offline" in message
    assert "1.7x" in message

    assert _sha(path) == before
    assert _version(path) == "4"
    assert not (tmp_path / "backups").exists()


def test_conversion_required_error_is_a_schema_version_error():
    err = db.ConversionRequiredError("convert", current_version=4, path="x.db")
    assert isinstance(err, db.SchemaVersionError)
    assert err.current_version == 4
    assert err.path == "x.db"


def test_failed_initialization_removes_half_created_database(tmp_path, monkeypatch):
    path = tmp_path / "broken.db"

    def _boom(_conn):
        raise RuntimeError("init boom")

    monkeypatch.setattr(db.schema, "init_schema", _boom)
    with pytest.raises(RuntimeError, match="init boom"):
        db.connect(str(path))
    # A brand-new database that failed to initialize is discarded, so a retry
    # does not see a half-built pre-v5 file.
    assert not path.exists() or path.stat().st_size == 0


def test_connect_logs_schema_version_and_migration_state(tmp_path, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="anvil.db")
    db.connect(str(tmp_path / "logged.db")).close()
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(
        "schema" in msg and "version=5" in msg and "migration_state=up_to_date" in msg
        for msg in messages), messages


def test_db_migration_state_helpers(tmp_path):
    path = tmp_path / "state.db"
    conn = db.connect(str(path))
    try:
        assert db.migration_state(conn) == "up_to_date"
        report = db.migration_report(conn)
        assert report["schema_version"] == db.SCHEMA_VERSION
        assert db.migration_state(path) == "up_to_date"
        assert db.pending_migrations(conn) == []
        assert "schema.base" in db.applied_migrations(conn)
    finally:
        conn.close()
