"""v1.8x #236 API regression: public Cycle identity (R1)."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


class _Proc:
    pid = 4242

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


async def test_r1_runtime_reports_cycle_identity_not_step_id(
        client, app, monkeypatch):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    created = await client.post(
        f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    assert created.status_code in (200, 201), created.text
    task = await client.post(
        f"{API}/tasks", json=task_payload(id="T-R1", assignee="dev"),
        headers=auth_headers())
    assert task.status_code in (200, 201), task.text

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, cycle_key, stage, started_at) VALUES "
            "('R-R1','dev','T-R1','running','W-R1','A.execute','A','work',?)",
            (now,))
        conn.commit()
    finally:
        conn.close()

    from anvil.services import daemon as daemon_service
    from anvil.services.daemon import DaemonManager

    mgr = DaemonManager(app.state.db_path, enabled=False)
    mgr.enabled = True
    role = mgr._role("dev")
    role.proc = _Proc()
    role.current_run_id = "R-R1"
    role.current_task_id = "T-R1"
    role.current_step_id = "A.execute"
    role.context_key = "T-R1::slice::A.execute"
    role.current_slice_id = "A.execute"
    role.current_slice_key = "A"
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)

    response = await client.get(
        f"{API}/roles/dev/runtime", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()

    run = {"cycle_key": "A", "step_id": "A.execute"}
    assert body["current_cycle_key"] == run["cycle_key"] == "A"
    assert body["context_cycle_key"] == run["cycle_key"]
    assert body["current_step_id"] == run["step_id"] == "A.execute"
    # Legacy names are never exposed; the step id is never a Cycle.
    assert "current_slice_key" not in body
    assert "context_slice_key" not in body
