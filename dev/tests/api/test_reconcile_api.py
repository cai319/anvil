"""System reconciliation read/repair API (#43)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers

OLD = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()


def _seed(app) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
            "VALUES ('tok-old','worker',?,?)", (OLD, OLD))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-old','worker','T-old','running',?)", (OLD,))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W-old','T-old','{}','running',?,?)",
            (OLD, OLD))
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
            "runtime_id, status, created_at, updated_at, slice_key) "
            "VALUES ('worker','T-old::slice::A','s-old','rt-missing','idle',?,?,'A')",
            (OLD, OLD))
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_reconcile_read_and_stale_run_repair(client, app):
    _seed(app)
    read = await client.get(f"{API}/system/reconcile")
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["counts"]["expired_role_tokens"] == 1
    assert body["counts"]["stale_runs"] == 1
    assert body["counts"]["stale_workflows"] == 1
    assert body["counts"]["legacy_context_slots"] == 1

    denied = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=auth_headers("worker"))
    assert denied.status_code == 403, denied.text

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=human_headers())
    assert repaired.status_code == 200, repaired.text
    payload = repaired.json()
    assert payload["changed"] == 1
    assert payload["after"]["counts"]["stale_runs"] == 0

    conn = sqlite3.connect(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT status FROM runs WHERE id='R-old'").fetchone()[0] == "abandoned"
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='reconcile.repair'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_reconcile_read_denied_for_agent_token(client, app):
    """P0-6: 运行态对账读接口仅 human 可读，agent token 跨任务读取返回 403。"""
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at) "
            "VALUES ('tok-agent','worker','T-any',?)", (now_iso(),))
        conn.commit()
    finally:
        conn.close()

    denied = await client.get(
        f"{API}/system/reconcile", headers={"X-Anvil-Session": "tok-agent"})
    assert denied.status_code == 403, denied.text

    allowed = await client.get(f"{API}/system/reconcile", headers=human_headers())
    assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
async def test_reconcile_repairs_tokens_workflows_and_legacy_slots(client, app):
    _seed(app)
    for action, expected in (
            ("expired_tokens", "expired_role_tokens"),
            ("stale_workflows", "stale_workflows"),
            ("legacy_context_slots", "legacy_context_slots")):
        result = await client.post(
            f"{API}/system/reconcile/repair",
            json={"action": action}, headers=human_headers())
        assert result.status_code == 200, result.text
        assert result.json()["after"]["counts"][expected] == 0

    bad = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "missing_runtimes"}, headers=human_headers())
    assert bad.status_code == 422
