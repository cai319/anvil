"""Ticket #267: lessons lifecycle columns + one-time legacy archival migration.

Building a DB whose lifecycle columns are gone simulates the pre-#267 schema.
Reconnecting must add the columns, archive approved-but-incomplete legacy cards
as ``archived / needs_completion``, keep complete cards active, and delete
nothing.
"""
from __future__ import annotations

import json
import sqlite3

import httpx

from anvil import db
from anvil.services import memory
from anvil.util import now_iso
from tests.conftest import API, app_factory, human_headers

COMPLETE_FIELDS = {
    "use_when": "同类任务", "expected_effect": "减少返工", "evidence": "任务记录",
    "observation": "测试观察", "lesson": "测试经验", "applicability": "同类任务",
    "counterexamples": "暂无",
}

LIFECYCLE_COLUMNS = ("lifecycle", "lifecycle_reason", "superseded_by", "archived_at")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _drop_column(conn: sqlite3.Connection, table: str, column: str) -> None:
    if column in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def _insert_legacy(conn: sqlite3.Connection, lid: str, *,
                   complete: bool) -> None:
    now = now_iso()
    if complete:
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
            "repo, status, created_at, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (lid, f"{lid} 正文", f"经验 {lid}", "摘要",
             json.dumps(COMPLETE_FIELDS, ensure_ascii=False), "[]",
             "shared", "approved", now, now),
        )
    else:
        conn.execute(
            "INSERT INTO lessons (id, content, tags_json, repo, status, "
            "created_at, approved_at) VALUES (?,?,?,?,?,?,?)",
            (lid, f"{lid} 只有正文", "[]", "shared", "approved", now, now),
        )


def _simulate_pre_lifecycle_db(path: str) -> None:
    conn = db.connect(path)
    try:
        for column in LIFECYCLE_COLUMNS:
            _drop_column(conn, "lessons", column)
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lessons_lifecycle_v1'")
        _insert_legacy(conn, "L-LEGACY", complete=False)
        _insert_legacy(conn, "L-COMPLETE", complete=True)
        # Legacy alias spellings (scope / exclusions) must stay complete.
        alias_fields = {
            "scope": "同类任务", "expected_effect": "减少返工",
            "evidence": "任务记录", "observation": "测试观察",
            "lesson": "测试经验", "applicability": "同类任务",
            "exclusions": "暂无",
        }
        now = now_iso()
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
            "repo, status, created_at, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("L-ALIAS", "L-ALIAS 正文", "别名经验", "摘要",
             json.dumps(alias_fields, ensure_ascii=False), "[]",
             "shared", "approved", now, now),
        )
        conn.commit()
    finally:
        conn.close()


def test_migration_archives_incomplete_approved_legacy_only(tmp_path):
    path = str(tmp_path / "legacy.db")
    _simulate_pre_lifecycle_db(path)

    conn = db.connect(path)
    try:
        assert set(LIFECYCLE_COLUMNS) <= _columns(conn, "lessons")

        legacy = conn.execute(
            "SELECT lifecycle, lifecycle_reason, archived_at, content "
            "FROM lessons WHERE id='L-LEGACY'").fetchone()
        assert legacy["lifecycle"] == "archived"
        assert legacy["lifecycle_reason"] == "needs_completion"
        assert legacy["archived_at"]
        # Content is preserved, not rewritten.
        assert legacy["content"] == "L-LEGACY 只有正文"

        complete = conn.execute(
            "SELECT lifecycle, lifecycle_reason, archived_at "
            "FROM lessons WHERE id='L-COMPLETE'").fetchone()
        assert complete["lifecycle"] == "active"
        assert complete["lifecycle_reason"] is None
        assert complete["archived_at"] is None

        alias = conn.execute(
            "SELECT lifecycle FROM lessons WHERE id='L-ALIAS'").fetchone()
        assert alias["lifecycle"] == "active"

        assert conn.execute(
            "SELECT COUNT(*) AS n FROM lessons").fetchone()["n"] == 3
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.lessons_lifecycle_v1'"
        ).fetchone()
        assert marker is not None and marker["value"] == "1"

        health = memory.lesson_health(conn)
        shared = next(item for item in health["repos"] if item["repo"] == "shared")
        assert shared["active"] == 2
        assert shared["archived"] == 1
        assert shared["ready"] == 2
    finally:
        conn.close()


def test_migration_is_idempotent_and_never_archives_manually_archived_cards(tmp_path):
    path = str(tmp_path / "legacy.db")
    _simulate_pre_lifecycle_db(path)

    conn = db.connect(path)
    try:
        # A human archives the complete card manually after the first migration.
        conn.execute(
            "UPDATE lessons SET lifecycle='archived', lifecycle_reason='manual', "
            "archived_at=? WHERE id='L-COMPLETE'", (now_iso(),))
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lessons_lifecycle_v1'")
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        rows = {row["id"]: row for row in conn.execute(
            "SELECT id, lifecycle, lifecycle_reason FROM lessons").fetchall()}
        assert rows["L-LEGACY"]["lifecycle"] == "archived"
        assert rows["L-LEGACY"]["lifecycle_reason"] == "needs_completion"
        assert rows["L-COMPLETE"]["lifecycle"] == "archived"
        assert rows["L-COMPLETE"]["lifecycle_reason"] == "manual"
        assert rows["L-ALIAS"]["lifecycle"] == "active"
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM lessons").fetchone()["n"] == 3
    finally:
        conn.close()


async def test_health_api_reports_migrated_legacy_counts(tmp_path):
    """API behavior seam: a migrated legacy DB reports active/ready without the incomplete card."""
    path = str(tmp_path / "legacy-api.db")
    _simulate_pre_lifecycle_db(path)

    app = app_factory.create_app(
        {"db_url": f"sqlite+aiosqlite:///{path}", "test_auth": True})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(f"{API}/lessons/health", headers=human_headers())
    assert resp.status_code == 200, resp.text
    shared = next(
        item for item in resp.json()["repos"] if item["repo"] == "shared")
    assert shared["active"] == 2
    assert shared["archived"] == 1
    assert shared["ready"] == 2
