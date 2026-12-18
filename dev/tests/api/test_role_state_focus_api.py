"""#498: role-states API supports cycle/slice focus and busy_other_cycle."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.api.conftest import create_workflow, seed_runtime_role  # noqa: E402
from tests.conftest import API, task_payload  # noqa: E402


class _Proc:
    pid = 4343

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


def _definition(role: str) -> dict:
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": {"implement": role, "verify": role},
                "cycles": [
                    {"key": "A", "title": "A 迭代",
                     "delivers": ["A"], "acceptance": ["A"]},
                    {"key": "B", "title": "B 迭代",
                     "delivers": ["B"], "acceptance": ["B"]},
                ],
                "body": [
                    {"id": "implement", "role": role},
                    {"id": "verify", "role": role},
                ],
                "concurrency": "parallel",
            },
        }],
    }


async def test_role_states_focus_cycle_returns_busy_other_cycle(
        client, app, monkeypatch):
    await seed_runtime_role(client)
    role = "qa-role"
    created = await client.post(
        f"{API}/tasks", json=task_payload(id="T-RSF", assignees=[role]),
        headers={"X-Anvil-Role": "human", "X-Anvil-Session": "test-session"},
    )
    assert created.status_code in (200, 201), created.text
    task_id = created.json()["id"]
    wf = create_workflow(app, task_id, _definition(role))

    conn = open_conn(app.state.db_path)
    try:
        steps = [dict(r) for r in conn.execute(
            "SELECT step_id, cycle_key FROM workflow_steps WHERE workflow_id=?",
            (wf["id"],)).fetchall()]
        step_a = next(s["step_id"] for s in steps if s["cycle_key"] == "A")
        step_b = next(s["step_id"] for s in steps if s["cycle_key"] == "B")
        now = now_iso()
        conn.execute(
            "UPDATE workflow_steps SET status='running' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_a))
        conn.execute(
            "UPDATE workflow_steps SET status='pending' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_b))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, cycle_key, started_at) VALUES (?,?,?,?,?,?,?,?)",
            ("R-RSF", role, task_id, "running", wf["id"], step_a, "A", now))
        conn.commit()
    finally:
        conn.close()

    from anvil.services import daemon as daemon_service
    from anvil.services.daemon import DaemonManager

    mgr = DaemonManager(app.state.db_path, enabled=False)
    mgr.enabled = True
    runtime_role = mgr._role(role)
    runtime_role.proc = _Proc()
    runtime_role.busy = True
    runtime_role.current_run_id = "R-RSF"
    runtime_role.current_task_id = task_id
    runtime_role.current_step_id = step_a
    runtime_role.context_key = f"{task_id}::slice::{step_a}"
    runtime_role.current_slice_id = step_a
    runtime_role.current_slice_key = "A"
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)

    default = await client.get(f"{API}/tasks/{task_id}/role-states")
    assert default.status_code == 200, default.text
    row = next(r for r in default.json()["roles"] if r["role_slug"] == role)
    assert row["state"] == "working"
    assert row["busy_other_cycle"] is False
    assert row["working_cycle_key"] == "A"
    assert row["working_step_id"] == step_a

    focused_a = await client.get(
        f"{API}/tasks/{task_id}/role-states", params={"cycle_key": "A"})
    assert focused_a.status_code == 200, focused_a.text
    row_a = next(r for r in focused_a.json()["roles"] if r["role_slug"] == role)
    assert row_a["state"] == "working"

    focused_b = await client.get(
        f"{API}/tasks/{task_id}/role-states", params={"cycle_key": "B"})
    assert focused_b.status_code == 200, focused_b.text
    row_b = next(r for r in focused_b.json()["roles"] if r["role_slug"] == role)
    assert row_b["state"] == "busy_other_cycle"
    assert row_b["busy_other_cycle"] is True
    assert row_b["working_cycle_key"] == "A"
    assert row_b["working_step_id"] == step_a
    assert row_b["working_here"] is False

    focused_slice = await client.get(
        f"{API}/tasks/{task_id}/role-states", params={"slice_id": step_b})
    assert focused_slice.status_code == 200, focused_slice.text
    row_s = next(
        r for r in focused_slice.json()["roles"] if r["role_slug"] == role)
    assert row_s["state"] == "busy_other_cycle"


async def test_role_states_focus_without_runtime_does_not_fabricate_working(
        client, app, monkeypatch):
    await seed_runtime_role(client)
    role = "qa-role"
    created = await client.post(
        f"{API}/tasks", json=task_payload(id="T-RSF2", assignees=[role]),
        headers={"X-Anvil-Role": "human", "X-Anvil-Session": "test-session"},
    )
    assert created.status_code in (200, 201), created.text
    task_id = created.json()["id"]
    wf = create_workflow(app, task_id, _definition(role))
    conn = open_conn(app.state.db_path)
    try:
        steps = [dict(r) for r in conn.execute(
            "SELECT step_id, cycle_key FROM workflow_steps WHERE workflow_id=?",
            (wf["id"],)).fetchall()]
        step_a = next(s["step_id"] for s in steps if s["cycle_key"] == "A")
        step_b = next(s["step_id"] for s in steps if s["cycle_key"] == "B")
        conn.execute(
            "UPDATE workflow_steps SET status='running' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_a))
        conn.execute(
            "UPDATE workflow_steps SET status='pending' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_b))
        conn.commit()
    finally:
        conn.close()

    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)

    focused_b = await client.get(
        f"{API}/tasks/{task_id}/role-states", params={"cycle_key": "B"})
    assert focused_b.status_code == 200, focused_b.text
    row_b = next(
        r for r in focused_b.json()["roles"] if r["role_slug"] == role)
    assert row_b["state"] == "todo"
    assert row_b["working_here"] is False
    assert row_b["busy_other_cycle"] is False
    assert row_b["working_cycle_key"] is None

    focused_a = await client.get(
        f"{API}/tasks/{task_id}/role-states", params={"cycle_key": "A"})
    assert focused_a.status_code == 200, focused_a.text
    row_a = next(
        r for r in focused_a.json()["roles"] if r["role_slug"] == role)
    assert row_a["state"] in ("todo", "not_involved")
    assert row_a["state"] != "working"
    assert row_a["working_here"] is False
    assert row_a["busy_other_cycle"] is False
