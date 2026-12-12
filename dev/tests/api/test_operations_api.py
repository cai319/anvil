"""#343: operator-facing kill-switch API.

The four operations are individually callable. Global switches are independent
of each other and of per-workflow pause/terminate and snapshot rollback.
"""
from __future__ import annotations

from tests.conftest import API, auth_headers, human_headers


async def test_operator_switches_are_independent_and_human_only(client):
    # Agents cannot flip operator kill switches.
    denied = await client.post(
        f"{API}/operations/cycles/stop",
        headers=auth_headers("dev"), json={"reason": "not allowed"})
    assert denied.status_code == 403

    stopped = await client.post(
        f"{API}/operations/cycles/stop",
        headers=human_headers(), json={"reason": "contain a bad cycle"})
    assert stopped.status_code == 200
    assert stopped.json()["operation"] == "cycles"
    assert stopped.json()["stopped"] is True

    state = await client.get(
        f"{API}/operations/status", headers=human_headers())
    body = state.json()
    assert body["cycles"]["stopped"] is True
    assert body["publishing"]["stopped"] is False

    published_stop = await client.post(
        f"{API}/operations/publishing/stop",
        headers=human_headers(), json={"reason": "freeze release"})
    assert published_stop.status_code == 200
    assert published_stop.json()["stopped"] is True

    # Resuming cycles leaves publishing stopped.
    resumed = await client.post(
        f"{API}/operations/cycles/resume", headers=human_headers(), json={})
    assert resumed.status_code == 200
    body = (await client.get(
        f"{API}/operations/status", headers=human_headers())).json()
    assert body["cycles"]["stopped"] is False
    assert body["publishing"]["stopped"] is True

    resumed_pub = await client.post(
        f"{API}/operations/publishing/resume", headers=human_headers(), json={})
    assert resumed_pub.status_code == 200
    body = (await client.get(
        f"{API}/operations/status", headers=human_headers())).json()
    assert body["publishing"]["stopped"] is False


async def test_workflow_and_rollback_operations_are_scoped(client):
    missing = await client.post(
        f"{API}/operations/workflows/does-not-exist/pause",
        headers=human_headers(), json={"reason": "x"})
    assert missing.status_code == 404
    missing_term = await client.post(
        f"{API}/operations/workflows/does-not-exist/terminate",
        headers=human_headers(), json={"reason": "x"})
    assert missing_term.status_code == 404

    missing_role = await client.post(
        f"{API}/operations/roles/does-not-exist/rollback/1",
        headers=human_headers(), json={"reason": "x"})
    assert missing_role.status_code in (404, 422)
