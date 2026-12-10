"""Read the inbox the way production does: materialize, then adapt.

Unit tests seed business rows directly, so they must run the same reconcile
pass the scheduler runs before reading ``human_todos``.
"""
from __future__ import annotations

import sqlite3

from anvil.services import human_todos, inbox


def collect_inbox(conn: sqlite3.Connection) -> dict:
    human_todos.sync(conn)
    return inbox.collect(conn)


def sync_todos(client_or_app) -> None:
    """Run the scheduler's materialization pass before an HTTP inbox read."""
    from anvil.db import open_conn

    app = getattr(client_or_app, "app", client_or_app)
    conn = open_conn(app.state.db_path)
    try:
        human_todos.sync(conn)
        conn.commit()
    finally:
        conn.close()
