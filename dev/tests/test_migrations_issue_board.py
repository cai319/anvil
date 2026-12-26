"""问题板（Issue Board）迁移：tabs 开关、reviewers/board/findings 表。"""
from __future__ import annotations

from contextlib import closing
import sqlite3

import pytest

from anvil import db


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_issue_board_schema_and_upgrade(tmp_path):
    path = str(tmp_path / "anvil.db")
    conn = db.connect(path)
    conn.close()

    # 模拟 v1.30.9：移除本次新增的列/表/标记。
    conn = db.open_conn(path)
    for table in ("task_findings", "task_finding_boards", "task_reviewers"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    try:
        conn.execute("ALTER TABLE tasks DROP COLUMN issue_board_enabled")
    except sqlite3.OperationalError:
        pass
    conn.execute("DELETE FROM settings WHERE key='schema.issue_board_v1'")
    conn.commit()
    conn.close()

    conn = db.connect(path)
    try:
        assert "issue_board_enabled" in _columns(conn, "tasks")
        assert _table_exists(conn, "task_reviewers")
        assert _table_exists(conn, "task_finding_boards")
        assert _table_exists(conn, "task_findings")
        assert {"status", "severity", "confidence", "poc_status", "decision_note"} <= _columns(
            conn, "task_findings")
        idx = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_task_findings_task_status'").fetchone()
        assert idx is not None
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.issue_board_v1'").fetchone()
        assert marker is not None and marker["value"] == "1"
    finally:
        conn.close()

    # 二次启动幂等
    conn = db.connect(path)
    try:
        assert _table_exists(conn, "task_findings")
    finally:
        conn.close()


def test_finding_evidence_migration_is_additive_and_idempotent(tmp_path):
    """H2: existing v5 databases gain evidence_json without a version bump."""
    path = str(tmp_path / "anvil.db")
    conn = db.connect(path)
    try:
        assert "evidence_json" in _columns(conn, "task_findings")
        conn.execute("DELETE FROM settings WHERE key='schema.finding_evidence_v1'")
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(path)  # reruns the additive migration, which is a no-op
    try:
        assert "evidence_json" in _columns(conn, "task_findings")
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.finding_evidence_v1'"
        ).fetchone()
        assert marker is not None and marker["value"] == "1"
    finally:
        conn.close()


def test_review_upgrade_preserves_data_and_repairs_partial_schema(tmp_path):
    path = str(tmp_path / "reviews.db")
    with closing(db.connect(path)) as conn, conn:
        conn.execute("INSERT INTO tasks(id,title,created_at,updated_at) VALUES('t','Test','a','a')")
        conn.execute(
            "INSERT INTO quality_reviews(id,task_id,title,scope,mode,owner_role,peer_roles,"
            "created_by,status,version,updated_at) VALUES "
            "('r','t','Review','all','delegated','pm','[]','human','proposed',1,'a')")
        conn.execute(
            "INSERT INTO quality_review_history(review_id,version,actor,action,note,at) "
            "VALUES('r',1,'human','create','keep','a')")
        # Early 1.89.1 installations have review data but no independent marker.
        conn.execute("DELETE FROM settings WHERE key='schema.quality_reviews_v1'")
        conn.execute("DELETE FROM schema_migrations WHERE migration_id='_migrate_quality_reviews_v1'")
        conn.execute("DROP TABLE workflow_quality_reviews")
        conn.execute("DROP INDEX idx_quality_link")

    for first_start in (True, False):
        with closing(db.connect(path)) as conn:
            assert db.schema_version(conn) == 5
            assert _table_exists(conn, "workflow_quality_reviews")
            indexes = {r["name"]: r["unique"] for r in conn.execute("PRAGMA index_list(quality_reviews)")}
            assert indexes["idx_quality_task"] == 0 and indexes["idx_quality_link"] == 1
            assert [tuple(r) for r in conn.execute(
                "SELECT q.id, h.note FROM quality_reviews q "
                "JOIN quality_review_history h ON q.id=h.review_id"
            )] == [("r", "keep")]
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            assert conn.execute(
                "SELECT value FROM settings WHERE key='schema.quality_reviews_v1'"
            ).fetchone()[0] == "1"
            assert tuple(conn.execute(
                "SELECT status,attempts FROM schema_migrations "
                "WHERE migration_id='_migrate_quality_reviews_v1'"
            ).fetchone()) == ("applied", 1)
            # The next startup must repair even when the marker is present.
            if first_start:
                conn.execute("DROP INDEX idx_quality_task")
                conn.commit()


def test_failed_review_upgrade_rolls_back_and_retries(tmp_path, monkeypatch):
    from anvil.db import migrations

    path = str(tmp_path / "retry.db")
    with closing(db.connect(path)) as conn, conn:
        conn.execute("DELETE FROM settings WHERE key='schema.quality_reviews_v1'")
        conn.execute("DELETE FROM schema_migrations WHERE migration_id='_migrate_quality_reviews_v1'")
        conn.execute("DROP TABLE workflow_quality_reviews")
        conn.execute("DROP TABLE quality_review_history")
        conn.execute("DROP TABLE quality_reviews")

    with monkeypatch.context() as patch:
        patch.setattr(migrations, "QUALITY_REVIEW_DDL",
                      (*migrations.QUALITY_REVIEW_DDL, "SELECT * FROM missing_review_dependency"))
        with pytest.raises(sqlite3.OperationalError, match="missing_review_dependency"):
            db.connect(path)

    with closing(sqlite3.connect(path)) as conn:
        assert not _table_exists(conn, "quality_reviews")
        assert not conn.execute(
            "SELECT 1 FROM settings WHERE key='schema.quality_reviews_v1'").fetchone()
        assert conn.execute(
            "SELECT status FROM schema_migrations WHERE migration_id='_migrate_quality_reviews_v1'"
        ).fetchone() == ("failed",)

    with closing(db.connect(path)) as conn:
        assert _table_exists(conn, "quality_reviews")
        assert tuple(conn.execute(
            "SELECT status,attempts,last_error FROM schema_migrations "
            "WHERE migration_id='_migrate_quality_reviews_v1'"
        ).fetchone()) == ("applied", 2, None)
