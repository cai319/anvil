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
