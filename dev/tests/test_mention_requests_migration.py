"""v1.86.1 migration: existing deliveries become reply requests.

The migration is additive and must run before the later activities-coordinate
migrations, so the backfill only relies on the base activity columns.
"""
from __future__ import annotations

import json
import sqlite3

from anvil.db.migrations import _migrate_mention_requests_v1


def test_existing_reply_required_delivery_becomes_a_request(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "legacy.db"))
    try:
        conn.executescript(
            """
            CREATE TABLE activities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, role_slug TEXT, run_id TEXT,
                kind TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE mention_deliveries (
                id TEXT PRIMARY KEY,
                activity_id INTEGER NOT NULL,
                task_id TEXT, role_slug TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT, last_error TEXT, wake_ref TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                resolved_at TEXT, resolved_by TEXT
            );
            CREATE TABLE settings (
                key TEXT PRIMARY KEY, value TEXT, updated_at TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES ('T1','pm','mention',?,'2020-01-01')",
            (json.dumps({"target": "human", "reply_required": True}),))
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at) "
            "VALUES ('req-1',1,'T1','human','pending','2020-01-01','2020-01-01')")
        conn.commit()

        _migrate_mention_requests_v1(conn)

        cols = {row[1] for row in conn.execute(
            "PRAGMA table_info(mention_deliveries)")}
        assert {"reply_required", "target_context_address", "reply_scope",
                "answered_by_activity_id",
                "handled_in_context_address"} <= cols
        row = conn.execute(
            "SELECT * FROM mention_deliveries WHERE id='req-1'").fetchone()
        data = dict(zip([d[0] for d in conn.execute(
            "SELECT * FROM mention_deliveries LIMIT 0").description], row))
        assert data["reply_required"] == 1
        assert json.loads(data["target_context_address"]) == {"task_id": "T1"}
        assert data["reply_scope"] == "task"
    finally:
        conn.close()
