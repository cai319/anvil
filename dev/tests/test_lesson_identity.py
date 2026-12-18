"""Ticket #321 (L1): deterministic lesson identity.

``fingerprint`` hashes normalized content plus the canonical structured fields;
``dedup_key`` scopes that fingerprint to a repo. The identity is an internal
seam: tests drive the public ``memory.create_lesson`` / ``update_lesson``
writers and observe the stored columns, plus the schema/migration behaviour.

Legacy rows are the compatibility promise: the migration computes a
fingerprint but leaves ``dedup_key`` NULL so historical duplicates cannot fail
the upgrade, and the partial unique index never treats NULL as a conflict.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from anvil import config, db, lesson_identity
from anvil.services import memory
from anvil.util import ConflictError
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()

IDENTITY_COLUMNS = ("fingerprint", "dedup_key")


def _columns(conn: sqlite3.Connection, table: str = "lessons") -> dict[str, str]:
    return {
        row["name"]: row["type"]
        for row in conn.execute(f"PRAGMA table_info({table})")
    }


def _indexes(conn: sqlite3.Connection, table: str = "lessons") -> dict[str, tuple]:
    out = {}
    for row in conn.execute(f"PRAGMA index_list({table})"):
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
            (row["name"],),
        ).fetchone()
        out[row["name"]] = (row["unique"], row["partial"], sql["sql"] if sql else "")
    return out


def _create(conn: sqlite3.Connection, content: str, *, title: str,
            repo: str = "repo-a", fields: dict | None = None) -> dict:
    return memory.create_lesson(
        conn, content, [], repo=repo, title=title, tldr="摘要",
        fields=fields or FIELDS)


def _simulate_pre_identity_db(path: str, legacy: list[tuple[str, str, dict]]) -> None:
    """Build a DB without the identity columns/index/marker, plus legacy rows."""
    conn = db.connect(path)
    try:
        for name in _indexes(conn):
            if name in ("uq_lessons_repo_dedup_key",
                        "idx_lessons_repo_fingerprint"):
                conn.execute(f"DROP INDEX {name}")
        for column in IDENTITY_COLUMNS:
            if column in _columns(conn):
                conn.execute(f"ALTER TABLE lessons DROP COLUMN {column}")
        conn.execute("DROP TABLE IF EXISTS lesson_tokens")
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lesson_identity_v1'")
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lesson_tokens_v1'")
        for lid, content, fields in legacy:
            conn.execute(
                "INSERT INTO lessons (id, content, title, tldr, fields_json, "
                "tags_json, repo, status, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (lid, content, f"旧卡 {lid}", "摘要",
                 json.dumps(fields, ensure_ascii=False), "[]", "repo-a",
                 "approved", "2026-01-01T00:00:00+00:00"),
            )
        conn.commit()
    finally:
        conn.close()


def test_fingerprint_normalizes_content_and_ignores_field_order():
    a = lesson_identity.fingerprint("  先验证  算法白名单 ", {"lesson": "先验证", "use_when": "同类"})
    b = lesson_identity.fingerprint("先验证 算法白名单", {"use_when": "同类", "lesson": "先验证"})
    assert a == b


def test_create_writes_fingerprint_and_repo_scoped_dedup_key(tmp_path):
    conn = db.connect(str(tmp_path / "identity.db"))
    try:
        created = _create(conn, "同一条经验", title="标题 A", repo="repo-a")
        row = conn.execute(
            "SELECT fingerprint, dedup_key FROM lessons WHERE id=?",
            (created["id"],)).fetchone()

        expected_fp = lesson_identity.fingerprint("同一条经验", FIELDS)
        assert row["fingerprint"] == expected_fp
        assert row["dedup_key"] == f"repo-a:{expected_fp}"
    finally:
        conn.close()


def test_title_is_not_part_of_the_exact_key(tmp_path):
    conn = db.connect(str(tmp_path / "titles.db"))
    try:
        first = _create(conn, "同一条经验", title="标题 A", repo="repo-a")
        # A different repo lets the same content coexist; fingerprints must match
        # because the title is not hashed.
        second = _create(conn, "同一条经验", title="完全不同的标题", repo="repo-b")

        rows = {
            row["id"]: row
            for row in conn.execute(
                "SELECT id, fingerprint, dedup_key FROM lessons")
        }
        assert rows[first["id"]]["fingerprint"] == rows[second["id"]]["fingerprint"]
        assert rows[first["id"]]["dedup_key"] == (
            "repo-a:" + rows[first["id"]]["fingerprint"])
        assert rows[second["id"]]["dedup_key"] == (
            "repo-b:" + rows[second["id"]]["fingerprint"])
    finally:
        conn.close()


def test_duplicate_identity_in_same_repo_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    conn = db.connect(str(tmp_path / "dup.db"))
    try:
        _create(conn, "同一条经验", title="标题 A")
        with pytest.raises(ConflictError):
            _create(conn, "同一条经验", title="另一个标题")
        assert conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0] == 1
    finally:
        conn.close()


def test_update_recomputes_identity_and_title_only_keeps_it(tmp_path):
    conn = db.connect(str(tmp_path / "update.db"))
    try:
        created = _create(conn, "原始正文", title="标题 A")
        before = conn.execute(
            "SELECT fingerprint, dedup_key FROM lessons WHERE id=?",
            (created["id"],)).fetchone()

        memory.update_lesson(conn, created["id"], title="改名不换内容")
        after_title = conn.execute(
            "SELECT fingerprint, dedup_key FROM lessons WHERE id=?",
            (created["id"],)).fetchone()
        assert tuple(after_title) == tuple(before)

        memory.update_lesson(conn, created["id"], content="更新后的正文")
        after_content = conn.execute(
            "SELECT fingerprint, dedup_key FROM lessons WHERE id=?",
            (created["id"],)).fetchone()
        assert after_content["fingerprint"] != before["fingerprint"]
        assert after_content["dedup_key"] == (
            "repo-a:" + after_content["fingerprint"])
    finally:
        conn.close()


def test_legacy_duplicates_backfill_fingerprint_but_keep_null_dedup_key(tmp_path):
    path = str(tmp_path / "legacy.db")
    _simulate_pre_identity_db(path, [
        ("L-1", "历史重复经验", FIELDS),
        ("L-2", "历史重复经验", FIELDS),
    ])

    conn = db.connect(path)
    try:
        assert set(IDENTITY_COLUMNS) <= set(_columns(conn))
        assert _indexes(conn)["uq_lessons_repo_dedup_key"][:2] == (1, 1)

        rows = conn.execute(
            "SELECT fingerprint, dedup_key FROM lessons ORDER BY id").fetchall()
        assert len(rows) == 2
        expected = lesson_identity.fingerprint("历史重复经验", FIELDS)
        assert [row["fingerprint"] for row in rows] == [expected, expected]
        # Legacy rows are never promoted to the exact-key namespace.
        assert [row["dedup_key"] for row in rows] == [None, None]

        report = conn.execute(
            "SELECT value FROM settings "
            "WHERE key='schema.lesson_identity_v1.backfill'").fetchone()
        assert report is not None and int(report["value"]) == 2
    finally:
        conn.close()

    # Reconnecting is idempotent and does not rewrite the legacy rows.
    conn = db.connect(path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM lessons").fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM lessons WHERE dedup_key IS NULL"
        ).fetchone()[0] == 2
    finally:
        conn.close()


def test_fresh_and_upgraded_schema_have_the_same_lesson_identity_shape(tmp_path):
    fresh = db.connect(str(tmp_path / "fresh.db"))
    try:
        fresh_columns = _columns(fresh)
        fresh_indexes = _indexes(fresh)
    finally:
        fresh.close()

    upgraded_path = str(tmp_path / "upgraded.db")
    _simulate_pre_identity_db(upgraded_path, [
        ("L-1", "历史经验", FIELDS),
    ])
    upgraded = db.connect(upgraded_path)
    try:
        assert _columns(upgraded) == fresh_columns
        assert set(_indexes(upgraded)) == set(fresh_indexes)
        assert _indexes(upgraded)["uq_lessons_repo_dedup_key"][:2] == (1, 1)
    finally:
        upgraded.close()
