"""Persistent dirty markers for low-frequency scheduler phases (#451).

Slow maintenance phases (HumanTodo full derive, self-heal, SLA, cleanup) run on
a cadence. Relevant write paths can additionally increment a lightweight
``settings`` generation so the scheduler runs the phase on the next tick
without waiting for the cadence window.

The caller owns the transaction: marking participates in the business write,
so a rolled-back write never leaves a spurious dirty marker. The scheduler only
reads generations and never writes them back, which avoids racing a mark made
while a phase is running.
"""
from __future__ import annotations

import sqlite3

from .util import now_iso

DIRTY_PREFIX = "scheduler.dirty."
HUMAN_TODO_SYNC_PHASE = "reconcile.human_todo_sync"


def _key(phase_key: str) -> str:
    return f"{DIRTY_PREFIX}{phase_key}"


def _parse_generation(raw: object) -> int:
    try:
        return max(0, int(str(raw)))
    except (TypeError, ValueError):
        return 0


def mark(conn: sqlite3.Connection, phase_key: str) -> None:
    """Increment the phase dirty generation inside the caller's transaction."""
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET "
        "value=CAST(COALESCE(CAST(settings.value AS INTEGER), 0) + 1 AS TEXT), "
        "updated_at=excluded.updated_at",
        (_key(phase_key), "1", now_iso()))


def generation(conn: sqlite3.Connection, phase_key: str) -> int:
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", (_key(phase_key),)).fetchone()
    return _parse_generation(row["value"] if row is not None else None)


def generations(conn: sqlite3.Connection,
                phase_keys: list[str] | tuple[str, ...]) -> dict[str, int]:
    """Read all tracked phase generations with one bounded settings query."""
    keys = [str(key) for key in phase_keys]
    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
        [_key(key) for key in keys]).fetchall()
    found = {
        str(row["key"])[len(DIRTY_PREFIX):]: _parse_generation(row["value"])
        for row in rows
    }
    return {key: found.get(key, 0) for key in keys}


def mark_human_todo_sync(conn: sqlite3.Connection) -> None:
    """Mark the HumanTodo reconciliation phase dirty from a business write."""
    mark(conn, HUMAN_TODO_SYNC_PHASE)
