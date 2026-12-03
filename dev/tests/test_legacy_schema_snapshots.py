"""Legacy DB snapshots are fail-closed; the offline converter is the only path.

v1.8x #242: ``db.connect`` no longer upgrades pre-v5 databases in place. Every
legacy snapshot must be refused without writes; converting a copy with
``db.migrate_offline`` produces a v5 database that v1.8x can open.
"""
from __future__ import annotations

import gzip
import hashlib
import sqlite3
from pathlib import Path

import pytest

from anvil import db

FIXTURES = Path(__file__).parent / "fixtures" / "legacy-db"
SNAPSHOTS = ["v1.51", "v1.60", "v1.62", "v1.68.6"]


def _restore(tmp_path: Path, name: str) -> Path:
    target = tmp_path / f"{name}.db"
    with gzip.open(FIXTURES / f"{name}.db.gz", "rb") as src:
        target.write_bytes(src.read())
    conn = sqlite3.connect(str(target))
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            ("test.snapshot", name, "2026-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()
    return target


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", SNAPSHOTS)
def test_legacy_snapshot_is_refused_without_writes(tmp_path, name):
    path = _restore(tmp_path, name)
    before = _sha(path)

    with pytest.raises(db.ConversionRequiredError) as exc:
        db.connect(str(path))
    assert "anvil migrate-1.8x" in str(exc.value)

    # The legacy database is untouched: same bytes, no version stamp, no
    # pre-upgrade backup, no schema additions.
    assert _sha(path) == before
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (db.SCHEMA_VERSION_KEY,)).fetchone()
        assert row is None or int(row[0]) < db.SCHEMA_VERSION
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.snapshot'"
        ).fetchone()[0] == name
    finally:
        conn.close()
    assert not (tmp_path / "backups").exists()


def test_v1686_snapshot_converts_offline_to_v5_and_then_opens(tmp_path):
    """A converted copy is a v5 database; the source snapshot stays readable."""
    source = _restore(tmp_path, "v1.68.6")
    source_before = _sha(source)
    target = tmp_path / "v5.db"

    summary = db.migrate_offline(str(source), str(target))
    assert summary["target_version"] == 5
    assert summary["ok"] is True or summary.get("reconciliation", {}).get("ok")
    # The converter is read-only against the source.
    assert _sha(source) == source_before

    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (db.SCHEMA_VERSION_KEY,)).fetchone()[0] == "5"
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.snapshot'"
        ).fetchone()[0] == "v1.68.6"
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"workflow_slices", "workflow_nodes", "cycles"} <= tables
    finally:
        conn.close()

    # 1.7x-style callers cannot treat the source as migrated: it still has its
    # original pre-v5 version and is still refused by db.connect.
    with pytest.raises(db.ConversionRequiredError):
        db.connect(str(source))
