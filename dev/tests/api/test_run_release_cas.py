"""#138 DELETE /runs/{id} 的 CAS 先行与终态不可逆。

取消（abandoned）必须先赢得状态迁移，再终止进程；已完成/失败/已放弃的 run
不会被 DELETE 改写。投影/唤醒与删除并发由 spawn 投递前的 CAS 兜底。
"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from tests.conftest import API, human_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")


async def _created_run(client, app, monkeypatch):
    from anvil.services import daemon as daemon_service

    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    app.state.orchestrator = None
    await client.post(f"{API}/runtimes", json=runtime_payload())
    created = await client.post(f"{API}/roles", json=role_payload())
    assert created.status_code == 201, created.text
    run = (await client.post(f"{API}/runs", json={"role_slug": "qa-role"},
                             headers=human_headers())).json()
    return run["id"]


def _force_status(app, rid, status, sid=None):
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE runs SET status=?, native_session_id=? WHERE id=?",
                     (status, sid, rid))
        conn.commit()
    finally:
        conn.close()


def _status(app, rid):
    conn = open_conn(app.state.db_path)
    try:
        return conn.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()["status"]
    finally:
        conn.close()


@pytest.mark.parametrize("status", ["completed", "failed", "abandoned"])
async def test_release_does_not_revive_terminal_run(client, app, monkeypatch, status):
    rid = await _created_run(client, app, monkeypatch)
    _force_status(app, rid, status)

    resp = await client.delete(f"{API}/runs/{rid}", headers=human_headers())
    assert resp.status_code == 204, resp.text

    assert _status(app, rid) == status  # 终态不可逆


async def test_release_abandons_active_run(client, app, monkeypatch):
    rid = await _created_run(client, app, monkeypatch)
    _force_status(app, rid, "running", sid="pg:123")

    resp = await client.delete(f"{API}/runs/{rid}", headers=human_headers())
    assert resp.status_code == 204, resp.text

    assert _status(app, rid) == "abandoned"
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute("SELECT native_session_id FROM runs WHERE id=?", (rid,)).fetchone()
        assert not row["native_session_id"]  # 赢得取消后清 session
    finally:
        conn.close()
