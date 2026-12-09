"""Run reset 只能作用于可恢复状态：completed/abandoned 终态必须 409，不能复活。

failed run 的 restart 是既有的人工恢复路径（见 test_run_restart_step），保持可用；
本用例只锁住“已完成/已放弃”这类不应再被重新执行的终态。
"""
from __future__ import annotations

import pytest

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


@pytest.mark.parametrize("path", ["restart", "session-reset", "full-reset"])
@pytest.mark.parametrize("status", ["completed", "abandoned"])
async def test_reset_rejects_terminal_run(client, app, monkeypatch, path, status):
    from anvil.db import open_conn

    rid = await _created_run(client, app, monkeypatch)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE runs SET status=? WHERE id=?", (status, rid))
        conn.commit()
    finally:
        conn.close()

    resp = await client.post(f"{API}/runs/{rid}/{path}", headers=human_headers())
    assert resp.status_code == 409, resp.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()
        assert row["status"] == status  # 不能被重置成 created 复活
    finally:
        conn.close()
