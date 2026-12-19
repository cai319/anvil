"""Local `anvil upgrade` command: check/backup/migrate/doctor (#40)."""
from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from anvil import db
from anvil_cli.main import app

runner = CliRunner()


def _new_db(tmp_path: Path) -> Path:
    path = tmp_path / "anvil.db"
    db.connect(str(path)).close()
    return path


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "legacy-db"


def _restore_snapshot(tmp_path: Path, name: str = "v1.68.6") -> Path:
    target = tmp_path / f"{name}.db"
    with gzip.open(FIXTURES / f"{name}.db.gz", "rb") as src:
        target.write_bytes(src.read())
    return target


def _set_version(path: Path, value: int) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (db.SCHEMA_VERSION_KEY, str(value), "2026-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()


def _invoke(*args: str):
    return runner.invoke(app, ["upgrade", *args])


def _output(result) -> str:
    return result.output + getattr(result, "stderr", "")


def test_check_current_database(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    assert payload["current_version"] == db.SCHEMA_VERSION == 5
    assert payload["expected_version"] == db.SCHEMA_VERSION
    assert payload["pending"] is False
    assert payload["conversion_required"] is False
    assert payload["conversion_status"] == "up-to-date"


def test_check_reports_v4_to_v5_conversion_required(tmp_path):
    """v1.8x #242: v4 data needs the offline v4 -> v5 converter; no online path."""
    path = _new_db(tmp_path)
    _set_version(path, 4)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 3, _output(result)
    payload = json.loads(result.output)
    assert payload["current_version"] == 4
    assert payload["target_version"] == db.TARGET_SCHEMA_VERSION == 5
    assert payload["pending"] is True
    assert payload["conversion_required"] is True
    assert payload["conversion_status"] == "requires-1.8x-conversion"

    human = _invoke("--check", "--db", str(path))
    assert "requires-1.8x-conversion" in _output(human)


def test_check_reports_conversion_up_to_date_for_v5_database(tmp_path):
    path = _new_db(tmp_path)
    _set_version(path, db.TARGET_SCHEMA_VERSION)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    assert payload["conversion_required"] is False
    assert payload["conversion_status"] == "up-to-date"


def test_check_pending_database_exits_conflict(tmp_path):
    path = _new_db(tmp_path)
    _set_version(path, 0)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 3, _output(result)
    payload = json.loads(result.output)
    assert payload["current_version"] == 0
    assert payload["pending"] is True


def test_check_newer_database_exits_conflict(tmp_path):
    path = _new_db(tmp_path)
    _set_version(path, db.SCHEMA_VERSION + 1)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 3, _output(result)
    payload = json.loads(result.output)
    assert payload["newer"] is True


def test_backup_creates_openable_database(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--backup", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    backup = Path(payload["backup"])
    assert backup.exists()
    conn = sqlite3.connect(str(backup))
    try:
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone() is not None
    finally:
        conn.close()


def test_migrate_fails_closed_for_a_v4_database(tmp_path):
    """`--migrate` must not migrate in place; the offline converter is the path."""
    path = _new_db(tmp_path)
    _set_version(path, 4)
    result = _invoke("--migrate", "--db", str(path))
    assert result.exit_code == 3, _output(result)
    assert "anvil migrate-1.8x" in _output(result)
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (db.SCHEMA_VERSION_KEY,)).fetchone()
        assert row[0] == "4"
    finally:
        conn.close()
    assert not list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))


def test_doctor_reports_integrity_and_version(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--doctor", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["integrity"] == "ok"
    assert payload["current_version"] == db.SCHEMA_VERSION


def test_doctor_reports_reconciliation_issues(tmp_path):
    from datetime import datetime, timedelta, timezone

    path = _new_db(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, status, started_at) "
            "VALUES ('R-old','worker','running',?)", (old,))
        conn.commit()
    finally:
        conn.close()
    result = _invoke("--doctor", "--db", str(path), "--json")
    assert result.exit_code == 3, _output(result)
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["reconciliation"]["counts"]["stale_runs"] == 1
    assert any(c["name"] == "reconciliation" and not c["ok"]
               for c in payload["checks"])


def test_actions_are_mutually_exclusive(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--check", "--backup", "--db", str(path))
    assert result.exit_code == 2
    assert "一次只能" in _output(result)


def test_migrate_requires_existing_database(tmp_path):
    result = _invoke("--migrate", "--db", str(tmp_path / "missing.db"))
    assert result.exit_code == 2
    assert "不存在" in _output(result)


def test_v1686_snapshot_reports_conversion_and_refuses_online_migrate(tmp_path):
    """A real v1.68.6 DB is fail-closed: --check points at the converter and
    --migrate exits 3 without touching the source database."""
    path = _restore_snapshot(tmp_path)

    check = _invoke("--check", "--db", str(path), "--json")
    assert check.exit_code == 3, _output(check)
    check_payload = json.loads(check.output)
    assert check_payload["current_version"] == 1
    assert check_payload["expected_version"] == db.SCHEMA_VERSION == 5
    assert check_payload["pending"] is True
    assert check_payload["conversion_required"] is True
    assert check_payload["conversion_status"] == "requires-1.8x-conversion"

    backup = _invoke("--backup", "--db", str(path), "--json")
    assert backup.exit_code == 0, _output(backup)
    assert Path(json.loads(backup.output)["backup"]).exists()

    migrated = _invoke("--migrate", "--db", str(path))
    assert migrated.exit_code == 3, _output(migrated)
    assert "anvil migrate-1.8x" in _output(migrated)

    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (db.SCHEMA_VERSION_KEY,)).fetchone()[0] == "1"
    finally:
        conn.close()


def test_check_reports_schema_migration_state(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    assert payload["migration_state"] == "up_to_date"
    migration = payload["migration"]
    assert migration["state"] == "up_to_date"
    assert migration["schema_version"] == db.SCHEMA_VERSION
    assert migration["pending"] == []
    assert migration["failed"] == []
    assert "schema.base" in migration["applied"]

    human = _invoke("--check", "--db", str(path))
    assert "up_to_date" in _output(human)


def test_check_reports_conversion_required_migration_state(tmp_path):
    path = _new_db(tmp_path)
    _set_version(path, 4)
    result = _invoke("--check", "--db", str(path), "--json")
    assert result.exit_code == 3, _output(result)
    payload = json.loads(result.output)
    assert payload["migration_state"] == "requires_conversion"


def test_doctor_reports_migration_state(tmp_path):
    path = _new_db(tmp_path)
    result = _invoke("--doctor", "--db", str(path), "--json")
    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.output)
    assert payload["migration_state"] == "up_to_date"
    assert payload["migration"]["state"] == "up_to_date"
    assert any(c["name"] == "migrations" and c["ok"]
               for c in payload["checks"])
