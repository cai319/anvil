"""#454: role runtime memory metrics visibility and permission boundary."""
from __future__ import annotations

import pytest

from anvil.services import daemon as daemon_service
from anvil.services.daemon import DaemonManager
from anvil.services.daemon_common import _Queued
from tests.api.conftest import agent_headers
from tests.conftest import API, human_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")


class _AliveProc:
    pid = 4321

    def poll(self):
        return None


async def _seed(client, slugs=("dev",)):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=human_headers())
    for slug in slugs:
        response = await client.post(
            f"{API}/roles", json=role_payload(slug), headers=human_headers())
        assert response.status_code in (200, 201), response.text


def _manager(app, monkeypatch):
    mgr = DaemonManager(
        app.state.db_path, enabled=False, max_consecutive_turns=25,
        rss_budget_mib=512)
    mgr.enabled = True
    r = mgr._role("dev")
    r.proc = _AliveProc()
    r.context_tokens = 321
    r.queue = [_Queued(run_id="R1", task_id="T1")]
    r.active_subagents = {
        "tu-1": {"tool_use_id": "tu-1", "status": "running",
                 "subagent_type": "Explore"},
    }
    r.consecutive_turns = 4
    r.total_turns = 9
    r.recycle_count = 2
    r.last_recycle_reason = "idle_timeout"
    r.last_recycle_at = "2026-01-01T00:00:00+00:00"
    monkeypatch.setattr(
        mgr, "_sample_role_rss", lambda role: 180 * 1024 * 1024)
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)
    return mgr


async def test_role_runtime_exposes_memory_metrics_to_human(
        client, app, monkeypatch):
    await _seed(client)
    _manager(app, monkeypatch)

    response = await client.get(
        f"{API}/roles/dev/runtime", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rss_bytes"] == 180 * 1024 * 1024
    assert body["rss_mib"] == 180.0
    assert body["rss_budget_mib"] == 512
    assert body["context_tokens"] == 321
    assert body["queue_len"] == 1
    assert body["active_subagents"][0]["tool_use_id"] == "tu-1"
    assert body["consecutive_turns"] == 4
    assert body["total_turns"] == 9
    assert body["max_consecutive_turns"] == 25
    assert body["recycle_count"] == 2
    assert body["last_recycle_reason"] == "idle_timeout"
    assert body["last_recycle_at"] == "2026-01-01T00:00:00+00:00"

    listed = await client.get(f"{API}/roles/runtime", headers=human_headers())
    assert listed.status_code == 200, listed.text
    dev = next(row for row in listed.json() if row["role_slug"] == "dev")
    assert dev["rss_bytes"] == 180 * 1024 * 1024
    assert dev["rss_mib"] == 180.0
    assert dev["context_tokens"] == 321
    assert dev["queue_len"] == 1
    assert dev["active_subagents"][0]["tool_use_id"] == "tu-1"


async def test_role_runtime_memory_metrics_are_human_only_and_self_scoped(
        client, app, monkeypatch):
    await _seed(client, slugs=("dev", "other"))
    _manager(app, monkeypatch)
    dev_agent = agent_headers(app, "dev", "agent-token-dev")

    own = await client.get(f"{API}/roles/dev/runtime", headers=dev_agent)
    assert own.status_code == 200, own.text
    body = own.json()
    # Process-level RSS/recycle telemetry is human-only; existing self runtime
    # fields (context tokens, queue depth, active subagents) stay readable.
    assert body["rss_bytes"] is None
    assert body["rss_mib"] is None
    assert body["rss_peak_bytes"] is None
    assert body["consecutive_turns"] is None
    assert body["recycle_count"] is None
    assert body["last_recycle_reason"] is None
    assert body["context_tokens"] == 321
    assert body["queue_len"] == 1
    assert body["active_subagents"][0]["tool_use_id"] == "tu-1"

    denied = await client.get(f"{API}/roles/other/runtime", headers=dev_agent)
    assert denied.status_code == 403, denied.text

    listed = await client.get(f"{API}/roles/runtime", headers=dev_agent)
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    assert [row["role_slug"] for row in rows] == ["dev"]
    assert rows[0]["rss_bytes"] is None


async def test_role_runtime_memory_fields_are_documented(app):
    props = app.openapi()["components"]["schemas"]["RoleRuntimeStatusOut"][
        "properties"]
    for key in (
        "rss_bytes", "rss_mib", "rss_peak_bytes", "rss_budget_mib",
        "consecutive_turns", "total_turns", "max_consecutive_turns",
        "recycle_count", "last_recycle_reason", "last_recycle_at",
        "last_recycle_turns", "last_recycle_rss_bytes",
    ):
        assert key in props, key
