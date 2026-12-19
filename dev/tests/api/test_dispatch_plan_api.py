"""#478: dispatch plan explain API + CLI."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow_state  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
)
from tests.api.conftest import create_workflow as _create_workflow  # noqa: E402


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(id="T-PLAN-API"),
                      headers=auth_headers())


@pytest.mark.asyncio
async def test_dispatch_plan_explain_api_is_read_only_and_explicit(
        client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-PLAN-API", {"steps": [
        {"id": "S1", "title": "实现", "role": "developer"},
        {"id": "S2", "title": "验证", "role": "tester", "depends_on": ["S1"]},
    ]})
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        workflow_state.update_step_fields(conn, wid, "S2", {
            "recovery_count": 1,
            "failure_reason": "agent_exit_1",
            "next_retry_at": "2999-01-01T00:00:00+00:00",
        })
        conn.commit()
    finally:
        conn.close()
    for path in (f"{API}/workflows/{wid}/dispatch-plan",
                 f"{API}/workflows/{wid}/explain"):
        r = await client.get(path, headers=auth_headers())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["workflow_id"] == wid
        assert body["mode"] == "plan"
        assert body["summary"]["dispatch_count"] == 1
        pending = {item["slice_id"]: item for item in body["pending"]}
        assert pending["S1"]["action"] == "dispatch"
        assert pending["S1"]["ready"] is True
        assert pending["S2"]["blocked_reason"] == "retry_backoff"
        assert body["dispatches"][0]["slice_id"] == "S1"
        assert body["resources"]["roles"]["developer"]["limit"] == 2
        # Read-only: no Slice was started by the explain call.
        steps = {step["step_id"]: step for step in body["pending"]}
        assert steps["S1"]["status"] == "pending"

    # The workflow detail dispatch field uses the same plan decisions.
    detail = (await client.get(f"{API}/workflows/{wid}",
                               headers=auth_headers())).json()
    diag = {item["slice_id"]: item for item in detail["dispatch"]["pending"]}
    assert diag["S2"]["blocked_reason"] == "retry_backoff"


def test_cli_workflow_explain_renders_dispatch_and_blocked(monkeypatch):
    from typer.testing import CliRunner

    import anvil_cli.main as cli

    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "params": params})
        return {
            "workflow_id": "WF-1",
            "workflow_status": "running",
            "mode": "plan",
            "summary": {"pending_count": 2, "dispatch_count": 1,
                        "blocked_count": 1},
            "dispatches": [{
                "slice_id": "S1", "role_slug": "developer",
                "resource": {"capacity_slot": 1, "role_limit": 1,
                             "runtime_id": "fake-runtime"},
            }],
            "pending": [
                {"slice_id": "S1", "action": "dispatch", "ready": True,
                 "blocked_reason": None},
                {"slice_id": "S2", "action": "defer", "ready": False,
                 "blocked_reason": "lane_barrier",
                 "blocked": {"object_id": "S1"}},
            ],
        }

    monkeypatch.setattr(cli, "_call", fake_call)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["workflow", "explain", "WF-1"])
    assert result.exit_code == 0, result.output
    assert calls[-1]["path"] == "/api/v1/workflows/WF-1/dispatch-plan"
    assert "DISPATCH S1" in result.output
    assert "lane_barrier" in result.output
    assert "object=S1" in result.output

    result_json = runner.invoke(
        cli.app, ["workflow", "explain", "WF-1", "--json"])
    assert result_json.exit_code == 0, result_json.output
    assert '"workflow_id": "WF-1"' in result_json.output
