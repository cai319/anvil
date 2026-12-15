"""#447: run list compact summaries vs full single-run detail contract."""
from __future__ import annotations

import sqlite3

import pytest

from tests.conftest import API, auth_headers, human_headers

pytestmark = [pytest.mark.usefixtures("client")]

HEAVY_KEYS = (
    "prompt", "profile_snapshot", "worktree_path", "native_session_id",
    "sandbox_instance_id", "log_path", "wake_note",
    "context_return_context_key", "context_return_run_id",
    "context_return_after_turn", "context_returned_at",
)


def _seed(app):
    conn = sqlite3.connect(app.state.db_path)
    try:
        for slug in ("dev", "qa"):
            conn.execute(
                "INSERT INTO roles (slug, display_name, home_path, created_at, "
                "updated_at) VALUES (?,?,?,?,?)",
                (slug, slug, f"/tmp/{slug}",
                 "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, "
            "profile_snapshot, worktree_path, native_session_id, log_path, "
            "wake_note, context_return_context_key, context_return_after_turn, "
            "started_at, failure_class, origin, cycle_key) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("R-SUM-A", "dev", "T-SUM", "completed", "PROMPT-" * 100,
             "snap-A", "/tmp/wt-A", "pg:100", "/tmp/log-A", "wake-A",
             "ctx-A", 1, "2026-01-01T00:00:00+00:00", None, "task",
             "cycle-1"))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, "
            "profile_snapshot, started_at, failure_class, failure_message, "
            "failure_log_tail_ref) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("R-SUM-B", "qa", "T-SUM", "failed", "OTHER-PROMPT",
             "snap-B", "2026-01-01T00:01:00+00:00", "quota_exhausted",
             "quota exhausted", '{"kind":"run_log","url":"/runs/R-SUM-B/log"}'))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, "
            "profile_snapshot, started_at) VALUES (?,?,?,?,?,?,?)",
            ("R-SUM-C", "dev", "T-OTHER", "running", "THIRD-PROMPT",
             "snap-C", "2026-01-01T00:02:00+00:00"))
        conn.commit()
    finally:
        conn.close()


async def test_run_lists_return_compact_summaries_without_heavy_fields(
        client, app):
    _seed(app)

    for path in ("/runs", "/runs?task_id=T-SUM", "/runs?active=true"):
        resp = await client.get(f"{API}{path}", headers=human_headers())
        assert resp.status_code == 200, resp.text
        rows = resp.json()
        assert rows
        for row in rows:
            for key in HEAVY_KEYS:
                assert key not in row, (path, key)
            for key in ("id", "role_slug", "task_id", "status",
                        "started_at", "cycle_key", "origin"):
                assert key in row, (path, key)

    by_task = (await client.get(
        f"{API}/runs?task_id=T-SUM", headers=human_headers())).json()
    assert {r["id"] for r in by_task} == {"R-SUM-A", "R-SUM-B"}
    failed = next(r for r in by_task if r["id"] == "R-SUM-B")
    assert failed["failure_class"] == "quota_exhausted"
    assert failed["failure_log_tail_ref"]["url"] == "/runs/R-SUM-B/log"

    active = (await client.get(
        f"{API}/runs?active=true", headers=human_headers())).json()
    assert [r["id"] for r in active] == ["R-SUM-C"]


async def test_run_detail_retains_full_fields(client, app):
    _seed(app)
    resp = await client.get(f"{API}/runs/R-SUM-A", headers=human_headers())
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    assert detail["prompt"] == "PROMPT-" * 100
    assert detail["profile_snapshot"] == "snap-A"
    assert detail["worktree_path"] == "/tmp/wt-A"
    assert detail["native_session_id"] == "pg:100"
    assert detail["log_path"] == "/tmp/log-A"
    assert detail["wake_note"] == "wake-A"
    assert detail["context_return_context_key"] == "ctx-A"
    assert detail["context_return_after_turn"] == 1
    assert detail["cycle_key"] == "cycle-1"
    assert detail["status"] == "completed"
