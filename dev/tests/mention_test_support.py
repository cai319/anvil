"""Shared assertions for persisted mention-intent payloads in service tests.

Non-collected module (no ``test_`` prefix).  Domain tests that act as mention
producers all observe the same write-path contract: the latest mention carries
the resolved target + ``reply_required``/``park_run`` flags, and the producer
``context`` never leaks into the persisted payload.
"""
from __future__ import annotations

import json


def last_mention_payload(conn, task_id: str) -> dict:
    """Return the most recent persisted mention payload for ``task_id``."""
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id=? AND kind='mention' "
        "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    assert row is not None
    return json.loads(row["payload_json"])


def assert_mention_intent(payload: dict, *, target: str = "human",
                          reply_required: bool, park_run: bool,
                          event: str | None = None,
                          context_absent: bool = True) -> None:
    """Assert the persisted intent flags for one mention payload."""
    assert payload["target"] == target
    assert payload["reply_required"] is reply_required
    assert payload["park_run"] is park_run
    if event is not None:
        assert payload["event"] == event
    if context_absent:
        assert "context" not in payload
