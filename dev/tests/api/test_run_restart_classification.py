"""Ticket #21：后端重启不是 agent 失败，run 详情暴露 system_restart。"""
from __future__ import annotations

import pytest

from tests.conftest import API, auth_headers

pytestmark = pytest.mark.usefixtures("client")


async def test_run_detail_exposes_system_restart(client, app, monkeypatch):
    from anvil.db import open_conn
    from anvil.services import runs as runs_service

    monkeypatch.setattr(
        "anvil.platform.factory.get_platform",
        lambda: (type("PM", (), {
            "terminate": staticmethod(lambda s: None),
            "probe": staticmethod(lambda s: type("P", (), {"alive": True})()),
        })(),),
    )

    conn = open_conn(app.state.db_path)
    try:
        run = runs_service.create_run(conn, "qa-role", task_id=None)
        conn.execute(
            "UPDATE runs SET status='running', native_session_id='pg:12345' "
            "WHERE id=?", (run["id"],))
        conn.commit()
        # 干净停机：活跃 run 统一转 suspended/system_restart，不写失败归因。
        assert runs_service.suspend_active(conn) == 1
    finally:
        conn.close()

    resp = await client.get(f"{API}/runs/{run['id']}", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "suspended"
    assert body["suspend_kind"] == "system_restart"
    assert body["failure_class"] is None
    assert body["ended_at"] is None
