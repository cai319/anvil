"""Legacy v1.51 / v1.60 / v1.62 DB snapshots migrate to the current schema (#41)."""
from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

import pytest

from anvil import db

FIXTURES = Path(__file__).parent / "fixtures" / "legacy-db"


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


@pytest.mark.parametrize("name", ["v1.51", "v1.60", "v1.62"])
def test_legacy_snapshot_migrates_to_current_schema(tmp_path, name):
    path = _restore(tmp_path, name)
    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert conn.execute(
            "SELECT value FROM settings WHERE key='test.snapshot'"
        ).fetchone()["value"] == name
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks").fetchone()[0] >= 0
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_steps").fetchone()[0] >= 0
        for table in ("delegation_requests", "task_starvation"):
            assert conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone() is not None
        cols = {r[1] for r in conn.execute("PRAGMA table_info(workflow_steps)")}
        assert {"artifact_json", "artifact_verify_json"} <= cols
    finally:
        conn.close()

    backups = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    assert len(backups) == 1

    conn = sqlite3.connect(str(path))
    try:
        schema_before = conn.execute(
            "SELECT group_concat(sql, '\n') FROM "
            "(SELECT sql FROM sqlite_master ORDER BY name)").fetchone()[0]
    finally:
        conn.close()

    # 同一版本再次启动：幂等，schema 不变，且不再新增备份。
    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
    finally:
        conn.close()
    conn = sqlite3.connect(str(path))
    try:
        schema_after = conn.execute(
            "SELECT group_concat(sql, '\n') FROM "
            "(SELECT sql FROM sqlite_master ORDER BY name)").fetchone()[0]
    finally:
        conn.close()
    assert schema_after == schema_before
    assert len(list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))) == 1
