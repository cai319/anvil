"""Shared mention/transcript scope and ordering predicates stay in sync."""
from __future__ import annotations

import sqlite3

from anvil.services.tasks.timeline_sql import (
    _activity_after_sql,
    _mention_scope_sql,
    activity_after_key,
    activity_scope_matches,
    cycle_scope_sql,
)
from anvil.graph import nodes


def _scope_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE activities (id INTEGER PRIMARY KEY, "
                 "step_id TEXT, cycle_key TEXT)")
    rows = [
        (1, "S1", "C1"),
        (2, "S1", "C2"),
        (3, "S1", None),
        (4, None, "C2"),
        (5, None, None),
        (6, "S2", "C2"),
    ]
    conn.executemany(
        "INSERT INTO activities (id, step_id, cycle_key) VALUES (?,?,?)",
        rows)
    return conn


def test_sql_and_python_mention_scope_predicates_agree_for_every_scope():
    conn = _scope_db()
    try:
        all_rows = [dict(r) for r in conn.execute(
            "SELECT id, step_id, cycle_key FROM activities ORDER BY id")]
        for slice_key in (None, "C1", "C2"):
            for step_id in (None, "S1", "S2"):
                clauses, params = _mention_scope_sql(slice_key, step_id)
                where = " AND ".join(clauses) if clauses else "1=1"
                sql_ids = [r["id"] for r in conn.execute(
                    f"SELECT id FROM activities WHERE {where} ORDER BY id",
                    params)]
                py_ids = [
                    row["id"] for row in all_rows
                    if activity_scope_matches(
                        row["cycle_key"], row["step_id"],
                        slice_key=slice_key, step_id_filter=step_id)]
                assert sql_ids == py_ids, (slice_key, step_id)
    finally:
        conn.close()


def test_cycle_scope_sql_matches_python_for_transcript_and_wait_scope():
    conn = _scope_db()
    try:
        all_rows = [dict(r) for r in conn.execute(
            "SELECT id, step_id, cycle_key FROM activities ORDER BY id")]
        for slice_key in (None, "C1", "C2"):
            for task_wide in (False, True):
                clauses, params = cycle_scope_sql(
                    slice_key, task_wide=task_wide)
                where = " AND ".join(clauses) if clauses else "1=1"
                sql_ids = [r["id"] for r in conn.execute(
                    f"SELECT id FROM activities WHERE {where} ORDER BY id",
                    params)]
                py_ids = [
                    row["id"] for row in all_rows
                    if activity_scope_matches(
                        row["cycle_key"], row["step_id"],
                        slice_key=slice_key, task_wide=task_wide)]
                assert sql_ids == py_ids, (slice_key, task_wide)
                entry_ids = [
                    row["id"] for row in all_rows
                    if nodes._timeline_in_scope(
                        {"cycle_key": row["cycle_key"],
                         "step_id": row["step_id"]},
                        slice_key, task_wide=task_wide)]
                assert entry_ids == py_ids, (slice_key, task_wide)
    finally:
        conn.close()


def test_activity_after_order_sql_matches_python_predicate():
    conn = _scope_db()
    try:
        conn.execute("ALTER TABLE activities ADD COLUMN created_at TEXT")
        conn.executemany(
            "UPDATE activities SET created_at=? WHERE id=?",
            [("2026-01-01T00:00:00+00:00", 1),
             ("2026-01-01T00:00:00+00:00", 2),
             ("2026-01-01T00:00:01+00:00", 3),
             ("2026-01-01T00:00:00+00:00", 4),
             ("2026-01-01T00:00:00+00:00", 5),
             ("2026-01-01T00:00:00+00:00", 6)])
        anchor_ts = "2026-01-01T00:00:00+00:00"
        anchor_key = "activity-2"
        sql_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM activities WHERE "
            + _activity_after_sql() + " ORDER BY id",
            (anchor_ts, anchor_ts, anchor_key))]
        py_ids = [
            row["id"] for row in conn.execute(
                "SELECT id, created_at FROM activities ORDER BY id").fetchall()
            if activity_after_key(
                anchor_ts, anchor_key, row["created_at"],
                f"activity-{row['id']}")]
        assert sql_ids == py_ids == [3, 4, 5, 6]
    finally:
        conn.close()
