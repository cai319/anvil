"""Full-text-search index helpers for the SQLite state layer."""
from __future__ import annotations

import sqlite3

from .constants import _set_setting, _setting


def _ensure_workspace_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """频道知识 FTS（trigram 优先）+ 同步触发器；失败则回退 LIKE。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS workspace_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, workspace_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS workspace_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, workspace_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("workspace_knowledge_fts_ai", "workspace_knowledge_fts_ad", "workspace_knowledge_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_ai AFTER INSERT ON workspace_knowledge BEGIN "
        "INSERT INTO workspace_knowledge_fts(rowid, knowledge_id, workspace_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.workspace_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_ad AFTER DELETE ON workspace_knowledge BEGIN "
        "DELETE FROM workspace_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_au AFTER UPDATE ON workspace_knowledge BEGIN "
        "DELETE FROM workspace_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO workspace_knowledge_fts(rowid, knowledge_id, workspace_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.workspace_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _ensure_task_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """任务共享知识 FTS（trigram 优先）+ 同步触发器。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS task_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, task_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS task_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, task_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("task_knowledge_fts_ai", "task_knowledge_fts_ad", "task_knowledge_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_ai AFTER INSERT ON task_knowledge BEGIN "
        "INSERT INTO task_knowledge_fts(rowid, knowledge_id, task_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.task_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_ad AFTER DELETE ON task_knowledge BEGIN "
        "DELETE FROM task_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_au AFTER UPDATE ON task_knowledge BEGIN "
        "DELETE FROM task_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO task_knowledge_fts(rowid, knowledge_id, task_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.task_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _ensure_repo_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """主题知识库 FTS（trigram 优先）+ 同步触发器；失败回退 LIKE。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS repo_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, repo_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS repo_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, repo_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_ai AFTER INSERT ON repo_knowledge BEGIN "
        "INSERT INTO repo_knowledge_fts(rowid, knowledge_id, repo_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.repo_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_ad AFTER DELETE ON repo_knowledge BEGIN "
        "DELETE FROM repo_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_au AFTER UPDATE ON repo_knowledge BEGIN "
        "DELETE FROM repo_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO repo_knowledge_fts(rowid, knowledge_id, repo_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.repo_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _ensure_notes_fts(conn: sqlite3.Connection) -> bool:
    """创建独立 notes_fts（trigram 优先）+ 同步触发器；失败则回退 LIKE。"""
    table = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5("
        "note_id UNINDEXED, role_slug UNINDEXED, kind UNINDEXED, tags, content, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(table)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5("
                "note_id UNINDEXED, role_slug UNINDEXED, kind UNINDEXED, tags, content, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("notes_fts_ai", "notes_fts_ad", "notes_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS notes_fts_ai AFTER INSERT ON notes BEGIN "
        "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
        "VALUES (new.rowid, new.id, new.role_slug, new.kind, new.tags_json, new.content); END",
        "CREATE TRIGGER IF NOT EXISTS notes_fts_ad AFTER DELETE ON notes BEGIN "
        "DELETE FROM notes_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS notes_fts_au AFTER UPDATE ON notes BEGIN "
        "DELETE FROM notes_fts WHERE rowid = old.rowid; "
        "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
        "VALUES (new.rowid, new.id, new.role_slug, new.kind, new.tags_json, new.content); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _rebuild_notes_fts_once(conn: sqlite3.Connection) -> None:
    """Rebuild notes_fts from the notes table once (v1.85 repair).

    Legacy rows (including role-scoped personal lessons) could be missing from
    the FTS index while still present in ``notes``. Retrieval only falls back to
    LIKE when the FTS query returns zero rows, so a partially indexed corpus can
    hide cards whenever another row matches. The rebuild is idempotent.
    """
    if _setting(conn, "schema.notes_fts_rebuild_v1"):
        return
    try:
        conn.execute("DELETE FROM notes_fts")
        conn.execute(
            "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
            "SELECT rowid, id, role_slug, kind, tags_json, content FROM notes")
        _set_setting(conn, "schema.notes_fts_rebuild_v1", "1")
    except sqlite3.OperationalError:
        # FTS5 unavailable: keep the LIKE fallback, do not block startup.
        pass
    conn.commit()


def _rebuild_memory_fts_once(conn: sqlite3.Connection) -> None:
    """旧版 memory_fts 同时索引 notes；重建为仅 memories，避免跨任务泄漏。"""
    if _setting(conn, "schema.memory_fts_memories_only_v1"):
        return
    try:
        conn.execute("DROP TABLE IF EXISTS memory_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE memory_fts USING fts5("
            "role_slug, content, tokenize='porter')")
        conn.execute(
            "INSERT INTO memory_fts(role_slug, content) "
            "SELECT role_slug, content FROM memories")
        _set_setting(conn, "schema.memory_fts_memories_only_v1", "1")
    except sqlite3.OperationalError:
        # FTS5 不可用：保持 LIKE 回退，不阻断启动。
        pass
    conn.commit()
