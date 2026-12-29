"""Negative safety evidence only. Never grants a wait, wake or retry."""
from __future__ import annotations

import sqlite3

from ..db import open_conn
from ..util import ConflictError

UNCONFIRMED = "cleanup_unconfirmed"
REVIEW = "先确认旧执行已停止并核查工作区完整性，避免重复写入。"


def observe(db_path: str, reader: str, run_id: str | None, event: dict) -> None:
    """Record unmatched starts without storing commands, output or process IDs.

    A reader belongs to exactly one process. An idle terminal receipt may
    clear its own marker but cannot clear another process's marker.
    """
    if event.get("type") != "system":
        return
    key = event.get("task_id")
    if not isinstance(key, str) or not key.strip():
        return
    kind = event.get("subtype")
    if (kind == "task_started" and run_id and
            event.get("task_type") in ("local_bash", "monitor")):
        sql = ("INSERT OR IGNORE INTO run_cleanup_pending(run_id,reader,job) "
               "SELECT id,?,? FROM runs WHERE id=?")
        args = (reader, key, run_id)
    elif kind == "task_notification" and event.get("status") in (
            "completed", "failed", "stopped", "cancelled", "canceled"):
        sql = ("DELETE FROM run_cleanup_pending WHERE reader=? AND job=? "
               "AND (? IS NULL OR run_id=?) AND 1=(SELECT count(*) "
               "FROM run_cleanup_pending WHERE reader=? AND job=?)")
        args = (reader, key, run_id, run_id, reader, key)
    else:
        return
    conn = open_conn(db_path)
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def unresolved(conn: sqlite3.Connection, run_id: str | None) -> bool:
    return bool(run_id and conn.execute(
        "SELECT 1 FROM run_cleanup_pending WHERE run_id=? LIMIT 1",
        (run_id,)).fetchone())


def require_stopped(conn: sqlite3.Connection, run_id: str | None) -> None:
    """Manual retry and process restart must observe the same writer fence."""
    if unresolved(conn, run_id):
        raise ConflictError(f"{UNCONFIRMED}: {REVIEW}")
