"""#475: single schema/migration registry (idempotent, ordered, stateful).

The registry declares schema creation and every ordered migration in one
place and executes them idempotently. These tests drive the public registry
seam directly and through ``db.connect``.
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil import db
from anvil.db import registry as registry_module
from anvil.db.registry import Migration, MigrationRegistry


def test_default_registry_declares_base_schema_and_version_migrations():
    reg = registry_module.MIGRATION_REGISTRY
    assert isinstance(reg, MigrationRegistry)
    ids = reg.ids()
    assert ids[0] == "schema.base"
    assert "ensure_execution_expand" in ids
    assert "ensure_context_expand" in ids
    assert "_migrate_slice_cycle_v2" in ids
    assert len(ids) == len(set(ids))


def test_connect_executes_registry_and_reports_up_to_date_state(tmp_path):
    path = tmp_path / "registry.db"
    conn = db.connect(str(path))
    try:
        report = registry_module.migration_report(conn)
        assert report["state"] == report["migration_state"] == "up_to_date"
        assert report["schema_version"] == db.SCHEMA_VERSION == 5
        assert report["current_version"] == 5
        assert report["pending"] == []
        assert report["failed"] == []
        assert "schema.base" in report["applied"]
        assert "_migrate_slice_cycle_v2" in report["applied"]
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "schema_migrations" in tables
    finally:
        conn.close()


def test_repeated_init_schema_is_idempotent(tmp_path):
    path = tmp_path / "idem.db"
    db.connect(str(path)).close()

    def _snapshot(db_path):
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            tables = [r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            counts = {
                table: conn.execute(
                    f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in tables
            }
            return tables, counts
        finally:
            conn.close()

    before = _snapshot(path)
    conn = sqlite3.connect(str(path))
    try:
        state_before = conn.execute(
            "SELECT migration_id, sequence, checksum, status, attempts, "
            "first_applied_at, last_applied_at FROM schema_migrations "
            "ORDER BY migration_id").fetchall()
    finally:
        conn.close()
    for _ in range(2):
        conn = db.connect(str(path))
        try:
            report = registry_module.migration_report(conn)
            assert report["state"] == "up_to_date"
        finally:
            conn.close()
    assert _snapshot(path) == before
    conn = sqlite3.connect(str(path))
    try:
        state_after = conn.execute(
            "SELECT migration_id, sequence, checksum, status, attempts, "
            "first_applied_at, last_applied_at FROM schema_migrations "
            "ORDER BY migration_id").fetchall()
    finally:
        conn.close()
    assert state_after == state_before


def test_custom_registry_is_ordered_and_skips_applied_migrations():
    calls: list[str] = []

    def first(conn):
        calls.append("first")
        conn.execute("CREATE TABLE IF NOT EXISTS reg_probe (id INTEGER)")
        conn.execute("INSERT INTO reg_probe (id) VALUES (1)")

    def second(conn):
        calls.append("second")
        conn.execute("INSERT INTO reg_probe (id) VALUES (2)")

    reg = MigrationRegistry([
        Migration("m.first", first, phase="expand", description="first"),
        Migration("m.second", second, phase="migrate", description="second"),
    ])
    conn = sqlite3.connect(":memory:")
    try:
        report = reg.apply(conn)
        assert report["state"] == "up_to_date"
        assert report["applied"] == ["m.first", "m.second"]
        assert calls == ["first", "second"]
        assert [r[0] for r in conn.execute(
            "SELECT id FROM reg_probe ORDER BY id")] == [1, 2]

        report = reg.apply(conn)
        assert report["state"] == "up_to_date"
        assert calls == ["first", "second"]
        assert conn.execute("SELECT COUNT(*) FROM reg_probe").fetchone()[0] == 2
    finally:
        conn.close()


def test_custom_registry_records_failure_and_rolls_back_partial_work():
    def boom(conn):
        conn.execute("CREATE TABLE reg_partial (id INTEGER)")
        raise RuntimeError("migration boom")

    reg = MigrationRegistry([
        Migration("m.boom", boom, phase="expand"),
    ])
    conn = sqlite3.connect(":memory:")
    try:
        with pytest.raises(RuntimeError, match="migration boom"):
            reg.apply(conn)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "reg_partial" not in tables
        report = reg.report(conn)
        assert report["state"] == "failed"
        assert [item["id"] for item in report["failed"]] == ["m.boom"]
        assert "migration boom" in report["failed"][0]["error"]
        assert report["applied"] == []
    finally:
        conn.close()


def test_contract_phase_is_not_applied_by_default():
    calls: list[str] = []

    def contract(conn):
        calls.append("contract")

    reg = MigrationRegistry([
        Migration("m.contract", contract, phase="contract"),
    ])
    conn = sqlite3.connect(":memory:")
    try:
        report = reg.apply(conn)
        assert calls == []
        assert report["state"] == "pending"
        assert report["pending"] == ["m.contract"]

        report = reg.apply(conn, phases=("contract",))
        assert calls == ["contract"]
        assert report["state"] == "up_to_date"
    finally:
        conn.close()


def test_registry_rejects_duplicate_ids_and_unknown_phases():
    with pytest.raises(ValueError, match="duplicate"):
        MigrationRegistry([
            Migration("dup", lambda conn: None),
            Migration("dup", lambda conn: None),
        ])
    with pytest.raises(ValueError, match="phase"):
        Migration("bad", lambda conn: None, phase="nope")


def test_legacy_v4_report_is_read_only_requires_conversion(tmp_path):
    path = tmp_path / "v4.db"
    db.connect(str(path)).close()
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "UPDATE settings SET value='4' WHERE key='schema.version'")
        conn.commit()
    finally:
        conn.close()
    before = path.read_bytes()
    report = registry_module.migration_report(path)
    assert report["state"] == "requires_conversion"
    assert report["conversion_required"] is True
    assert report["current_version"] == 4
    assert path.read_bytes() == before


def test_marker_deletion_makes_migration_pending_and_reruns(tmp_path):
    path = tmp_path / "marker.db"
    conn = db.connect(str(path))
    try:
        conn.execute(
            "DELETE FROM settings WHERE key='schema.human_todos_source_v1'")
        conn.commit()
        report = registry_module.migration_report(conn)
        assert report["state"] == "pending"
        assert "_migrate_human_todos_source_v1" in report["pending"]
    finally:
        conn.close()

    conn = db.connect(str(path))
    try:
        report = registry_module.migration_report(conn)
        assert report["state"] == "up_to_date"
        assert "_migrate_human_todos_source_v1" in report["applied"]
    finally:
        conn.close()
