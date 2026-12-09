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


@pytest.mark.parametrize("name", ["v1.51", "v1.60", "v1.62", "v1.68.6"])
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
        deliverable_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(task_deliverables)")}
        assert "finding_id" in deliverable_cols
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_task_deliverables_finding'").fetchone() is not None
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.v172'"
        ).fetchone()[0] == "1"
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


def test_v1686_snapshot_backfills_cycle_keys_and_keeps_old_rows_readable(tmp_path):
    """A real v1.68.6 database with old rows upgrades to v1.71 and stays usable.

    The old task/run/workflow must remain readable, legacy ``slice_key`` rows
    gain ``cycle_key`` across the compat tables, and the startup sentinel sees
    zero rows with ``slice_key`` but no ``cycle_key``.
    """
    path = _restore(tmp_path, "v1.68.6")
    conn = sqlite3.connect(str(path))
    try:
        now = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO tasks (id, title, created_at, updated_at, source_slice_key) "
            "VALUES ('T-old','old task',?,?,'cycle-old')", (now, now))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, created_at, updated_at) "
            "VALUES ('W-old','T-old','{}',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflow_steps "
            "(workflow_id, step_id, title, role_slug, slice_key, updated_at) "
            "VALUES ('W-old','S-old','slice','dev','cycle-old',?)", (now,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, slice_key) "
            "VALUES ('R-old','dev','T-old','cycle-old')")
        conn.execute(
            "INSERT INTO activities (task_id, kind, created_at, slice_key) "
            "VALUES ('T-old','comment',?,'cycle-old')", (now,))
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert db.missing_cycle_key_counts(conn) == {}
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.v171'"
        ).fetchone()[0] == "1"
        # Old rows remain readable and executable after the upgrade.
        assert conn.execute(
            "SELECT title FROM tasks WHERE id='T-old'").fetchone()[0] == "old task"
        assert conn.execute(
            "SELECT cycle_key FROM runs WHERE id='R-old'"
        ).fetchone()[0] == "cycle-old"
        assert conn.execute(
            "SELECT cycle_key FROM activities WHERE task_id='T-old'"
        ).fetchone()[0] == "cycle-old"
        assert conn.execute(
            "SELECT status FROM workflows WHERE id='W-old'").fetchone()[0] == "running"
        assert conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id='W-old'"
        ).fetchone()[0] == "pending"
        # A second backfill pass updates zero rows.
        assert db.backfill_slice_cycle_keys(conn) == {}
    finally:
        conn.close()

    assert len(list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))) == 1


def test_v1686_snapshot_backs_up_and_applies_v170_schema(tmp_path):
    """#review-B7: the v1.70 additive changes bump SCHEMA_VERSION, so a genuine
    v1.68.6 database gets an automatic pre-upgrade backup and gains the v1.70
    indexes/column."""
    path = _restore(tmp_path, "v1.68.6")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        assert db.schema_version(conn) == 1
        assert not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_activities_run_created'").fetchone()
        assert "overrun_chars" not in {
            r["name"] for r in conn.execute("PRAGMA table_info(context_manifests)")}
    finally:
        conn.close()

    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        for index in ("idx_activities_run_created", "idx_audit_task_id",
                      "idx_token_usage_recorded_at"):
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (index,)).fetchone() is not None, index
        assert "overrun_chars" in {
            r["name"] for r in conn.execute("PRAGMA table_info(context_manifests)")}
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.v170'").fetchone()[0] == "1"
    finally:
        conn.close()

    backups = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    assert len(backups) == 1
    backup = sqlite3.connect(str(backups[0]))
    try:
        # The backup is a pre-upgrade copy: still schema.version=1.
        row = backup.execute(
            "SELECT value FROM settings WHERE key=?", (db.SCHEMA_VERSION_KEY,)
        ).fetchone()
        assert row is not None and row[0] == "1"
    finally:
        backup.close()
