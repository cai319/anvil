"""#475: rollback boundary and offline export/import path.

The offline converter is a one-way export v4 -> import v5: the v4 source is
never mutated, the v5 target is reconciled before it is committed, and the
rollback boundary (v5 accepts new facts that never flow back to v4) is
explicit and tested.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from anvil import db
from scripts import upgrade_to_v1_8x as up

NOW = "2026-01-01T00:00:00+00:00"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_v4(path: Path) -> Path:
    conn = db.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (db.SCHEMA_VERSION_KEY, "4", NOW))
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1','回滚边界任务','todo',?,?)", (NOW, NOW))
        conn.commit()
    finally:
        conn.close()
    return path


def _rows(path: Path, table: str) -> list[tuple]:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f'SELECT id FROM "{table}" ORDER BY id').fetchall()
    finally:
        conn.close()


def test_offline_export_import_roundtrip_opens_as_current_v5(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    target = tmp_path / "offline-export" / "v5.db"
    report = tmp_path / "offline-export" / "report.json"
    source_before = _sha(source)

    summary = db.migrate_offline(
        str(source), str(target), report_path=str(report))
    assert summary["ok"] is True
    assert summary["migration_state"]["status"] == "applied"
    assert _sha(source) == source_before
    assert db.offline_migration_state(target)["state"] == "applied"

    # The imported v5 file is immediately openable by the v1.8x runtime.
    conn = db.connect(str(target))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION == 5
        assert db.migration_state(conn) == "up_to_date"
        task = conn.execute(
            "SELECT title FROM tasks WHERE id='T1'").fetchone()
        assert task["title"] == "回滚边界任务"
    finally:
        conn.close()
    # The exported v4 source remains fail-closed for 1.8x startup.
    with pytest.raises(db.ConversionRequiredError):
        db.connect(str(source))


def test_rollback_boundary_v5_new_facts_never_flow_back_to_v4(tmp_path):
    source = _seed_v4(tmp_path / "anvil.db")
    backup = tmp_path / "anvil-v4-backup.db"
    up.backup_database(source, backup)
    target = tmp_path / "v5.db"

    db.migrate_offline(str(source), str(target))
    assert up.schema_version(backup) == 4
    assert _rows(backup, "tasks") == [("T1",)]
    assert _sha(source) == _sha(backup) or _rows(source, "tasks") == [("T1",)]

    # v5 accepts a new fact after the switch.
    conn = db.connect(str(target))
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T2','仅 v5 新事实','todo',?,?)", (NOW, NOW))
        conn.commit()
    finally:
        conn.close()
    assert _rows(target, "tasks") == [("T1",), ("T2",)]

    # The untouched v4 source/backup is still a valid rollback target and does
    # not contain the v5-only fact.
    assert up.schema_version(source) == 4
    assert _rows(source, "tasks") == [("T1",)]
    assert _rows(backup, "tasks") == [("T1",)]
    with pytest.raises(db.ConversionRequiredError):
        db.connect(str(source))


def test_failed_switch_restores_original_v4_and_discards_new_target(tmp_path):
    source = _seed_v4(tmp_path / "anvil.db")
    work = tmp_path / "work"
    work.mkdir()
    bad_target = _seed_v4(work / "temporary.db")  # still v4: verification fails
    before = _sha(source)

    with pytest.raises(up.UpgradeError):
        up.install_target(source, bad_target, work)

    assert source.is_file()
    assert up.schema_version(source) == 4
    assert _sha(source) == before
    assert _rows(source, "tasks") == [("T1",)]


def test_migrate_cli_reports_migration_state_and_reconcile(tmp_path):
    from typer.testing import CliRunner
    from anvil_cli.main import app

    runner = CliRunner()
    source = _seed_v4(tmp_path / "v4.db")
    target = tmp_path / "v5.db"
    result = runner.invoke(app, [
        "migrate-1.8x", "--from", str(source), "--to", str(target),
        "--json"])
    assert result.exit_code == 0, result.output
    import json
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["migration_state"]["status"] == "applied"
    assert payload["reconciliation"]["target_schema_version"] == 5
    assert payload["reconciliation"]["migration_state"] == "applied"
    assert payload["reconciliation"]["ok"] is True
