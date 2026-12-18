"""#446: human-visible system performance metrics surface."""
from __future__ import annotations

import asyncio

import pytest

from anvil import db
from anvil.db import open_conn
from tests.conftest import API, auth_headers, human_headers

pytestmark = pytest.mark.usefixtures("client")


async def test_system_metrics_exposes_rss_pool_and_request_readings(client):
    r = await client.get(f"{API}/system/metrics", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["captured_at"]
    assert body["rss_bytes"] > 0
    assert body["rss_mib"] > 0

    pool = body["pool"]
    for key in ("enabled", "limit", "open", "active", "in_use", "idle",
                "waiters", "wait_count", "wait_ms", "oldest_lease_ms",
                "longest_hold_ms", "peak_active", "cache_size",
                "mmap_size_bytes"):
        assert key in pool, key
    assert pool["limit"] >= 1
    assert 0 <= pool["active"] <= pool["limit"]
    assert 0 <= pool["open"] <= pool["limit"]
    assert pool["idle"] >= 0
    assert pool["waiters"] >= 0

    assert body["pool_limit"] == pool["limit"]
    assert body["connections_open"] == pool["open"]
    assert body["connections_active"] == pool["active"]
    assert body["connections_idle"] == pool["idle"]
    assert body["connections_waiting"] == pool["waiters"]

    requests = body["requests"]
    assert requests["active"] >= 0
    assert requests["peak"] >= 1
    assert requests["total"] >= 1


async def test_system_metrics_reports_live_pool_leases(client, app):
    db.close_pool()
    held = open_conn(app.state.db_path)
    try:
        r = await client.get(f"{API}/system/metrics", headers=human_headers())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["pool"]["active"] >= 1
        assert body["pool"]["open"] >= 1
        assert body["connections_active"] >= 1
    finally:
        held.close()


async def test_system_metrics_is_human_only(client):
    denied = await client.get(
        f"{API}/system/metrics", headers=auth_headers("worker"))
    assert denied.status_code == 403, denied.text


async def test_system_metrics_exposes_delivery_queue_backpressure_readings(
        client, monkeypatch):
    from anvil import perf_metrics
    from anvil import config

    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 2)
    perf_metrics.reset_delivery_queue_stats()
    try:
        perf_metrics.note_delivery_queue_state(
            "dev", in_memory=2, persisted=5, max_depth=2, saturated=True)
        perf_metrics.note_delivery_backpressure(
            "dev", run_id="R-BP", task_id="T-BP", in_memory=2,
            persisted=5, max_depth=2, reason="queue_full")
        r = await client.get(f"{API}/system/metrics", headers=human_headers())
        assert r.status_code == 200, r.text
        dq = r.json()["delivery_queue"]
        assert dq["max_depth"] == 2
        assert dq["roles"]["dev"] == {
            "in_memory": 2, "persisted": 5, "max_depth": 2,
            "saturated": True,
        }
        assert dq["backpressure_total"] == 1
        assert dq["last_backpressure"]["run_id"] == "R-BP"
        assert dq["last_backpressure"]["reason"] == "queue_full"
    finally:
        perf_metrics.reset_delivery_queue_stats()


async def test_system_metrics_exposes_scheduler_sse_db_and_queue_sections(
        client, app, monkeypatch):
    from anvil import config, perf_metrics
    from anvil.api import events

    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 3)
    perf_metrics.reset_scheduler_stats()
    perf_metrics.reset_delivery_queue_stats()
    try:
        perf_metrics.note_scheduler_tick(
            metrics={
                "total_ms": 12.5, "phases_run": 2, "phases_skipped": 1,
                "slow_phases": ["reconcile.self_heal"],
                "skipped_phases": ["maintenance.history_retention"],
                "dirty_phases": ["reconcile.human_todo_sync"],
                "changed": True,
            },
            phase_timings_ms={"governance.governance": 1.25},
            last_tick_ms=12.5,
        )
        perf_metrics.note_delivery_queue_state(
            "dev", in_memory=1, persisted=2, max_depth=3, saturated=False)
        perf_metrics.note_delivery_attempt(
            "dev", attempt=1, run_id="R-1", task_id="T-1")
        perf_metrics.note_delivery_attempt(
            "dev", attempt=2, run_id="R-1", task_id="T-1")
        live_sse = events.stats()

        r = await client.get(f"{API}/system/metrics", headers=human_headers())
        assert r.status_code == 200, r.text
        body = r.json()

        scheduler = body["scheduler"]
        assert scheduler["enabled"] is True
        assert scheduler["ticks_total"] == 1
        assert scheduler["last_tick_at"]
        assert scheduler["last_tick_ms"] == 12.5
        assert scheduler["total_ms"] == 12.5
        assert scheduler["phase_timings_ms"] == {"governance.governance": 1.25}
        assert scheduler["last_phase_timings_ms"] == {
            "governance.governance": 1.25}
        assert scheduler["phases_run"] == 2
        assert scheduler["phases_skipped"] == 1
        assert scheduler["slow_phases"] == ["reconcile.self_heal"]
        assert scheduler["skipped_phases"] == [
            "maintenance.history_retention"]
        assert scheduler["dirty_phases"] == ["reconcile.human_todo_sync"]
        assert scheduler["changed"] is True
        assert scheduler["metrics"]["total_ms"] == 12.5

        sse = body["sse"]
        for key in ("mode", "subscribers", "queue_depth", "capacity",
                    "dropped", "coalesced", "published"):
            assert key in sse, key
        assert sse["subscribers"] == live_sse["subscribers"]
        assert sse["published"] == live_sse["published"]

        dq = body["delivery_queue"]
        assert dq["totals"] == {
            "in_memory": 1, "persisted": 2, "saturated_roles": 0}
        assert dq["attempts_total"] == 2
        assert dq["retries_total"] == 1
        assert dq["retries_by_role"] == {"dev": 1}
        assert dq["last_retry"]["run_id"] == "R-1"
        assert dq["last_retry"]["attempt"] == 2
        assert dq["roles"]["dev"] == {
            "in_memory": 1, "persisted": 2, "max_depth": 3,
            "saturated": False,
        }

        database = body["database"]
        assert database["path"] == app.state.db_path
        assert database["exists"] is True
        assert database["size_bytes"] > 0
        assert database["wal_bytes"] >= 0
        assert database["total_bytes"] >= database["size_bytes"]
        graph = body["graph_database"]
        assert graph["path"] == app.state.graph_db_path
        assert graph["exists"] is True
        assert graph["size_bytes"] > 0
        assert graph["wal_bytes"] >= 0
        assert body["db_size_bytes"] == database["size_bytes"]
        assert body["db_wal_bytes"] == database["wal_bytes"]
        assert body["graph_db_size_bytes"] == graph["size_bytes"]
        assert body["graph_db_wal_bytes"] == graph["wal_bytes"]
    finally:
        perf_metrics.reset_scheduler_stats()
        perf_metrics.reset_delivery_queue_stats()


async def test_system_metrics_sse_section_matches_live_subscription(client):
    from anvil.api import events

    sub = events.subscribe(maxsize=4)
    try:
        for _ in range(3):
            events.publish("tick", {})
        for index in range(10):
            events.publish("task", {"id": f"T-SSE-{index}"})
        await asyncio.sleep(0)
        r = await client.get(f"{API}/system/metrics", headers=human_headers())
        assert r.status_code == 200, r.text
        sse = r.json()["sse"]
        live = events.stats()
        assert sse["subscribers"] == live["subscribers"] >= 1
        assert sse["queue_depth"] == live["queue_depth"] <= 4
        assert sse["capacity"] == live["capacity"] >= 4
        assert sse["dropped"] == live["dropped"]
        assert sse["coalesced"] == live["coalesced"]
        assert sse["published"] == live["published"]
    finally:
        sub.close()


async def test_system_metrics_is_documented_with_a_typed_response(app):
    spec = app.openapi()
    operation = spec["paths"][f"{API}/system/metrics"]["get"]
    ref = operation["responses"]["200"]["content"][
        "application/json"]["schema"]["$ref"]
    assert ref.rsplit("/", 1)[-1] == "SystemMetricsOut"


async def test_parallel_http_requests_are_bounded_by_the_pool(
        client, app, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "2")
    monkeypatch.setenv("ANVIL_DB_POOL_TIMEOUT_SECONDS", "5")
    db.close_pool()

    async def _hit():
        response = await client.get(f"{API}/me", headers=human_headers())
        assert response.status_code == 200, response.text
        return response.json()

    await asyncio.gather(*[_hit() for _ in range(6)])
    stats = db.pool_stats()
    assert stats["limit"] == 2
    assert stats["peak_active"] <= 2
    assert stats["open"] <= 2
    assert stats["acquired_total"] >= 6
    assert stats["active"] == 0


async def test_sequential_http_requests_reuse_one_pooled_connection(client, app):
    db.close_pool()
    path = app.state.db_path

    first = await client.get(f"{API}/me", headers=human_headers())
    assert first.status_code == 200, first.text
    after_first = db.pool_stats()
    assert after_first["active"] == 0
    assert after_first["open"] == 1

    second = await client.get(f"{API}/me", headers=human_headers())
    assert second.status_code == 200, second.text
    after_second = db.pool_stats()
    assert after_second["active"] == 0
    assert after_second["open"] == 1
    assert after_second["acquired_total"] - after_first["acquired_total"] == 1
    assert path


async def test_system_metrics_exposes_slo_sections_and_alerts(client, app):
    from anvil import slo_metrics

    slo_metrics.reset()
    try:
        slo_metrics.note_scheduler_phase(
            "governance", "governance", duration_ms=12.0, failed=False)
        slo_metrics.note_scheduler_tick(
            duration_ms=13.0, phases_run=1, phases_skipped=0)
        slo_metrics.note_lease("acquired", resource_type="step",
                               resource_key="W:S")
        r = await client.get(f"{API}/system/metrics", headers=human_headers())
        assert r.status_code == 200, r.text
        body = r.json()
        slo = body["slo"]
        for key in ("captured_at", "reset_semantics", "scheduler", "recovery",
                    "retry_backoff", "lease", "human_wait", "context_packet",
                    "workflow", "queue", "frontend_chain", "thresholds",
                    "alerts"):
            assert key in slo, key
        assert slo["reset_semantics"]["resets_on_restart"] is True
        assert slo["scheduler"]["phases"]["governance.governance"]["runs"] == 1
        assert slo["lease"]["acquired_total"] == 1
        assert isinstance(slo["alerts"], list)

        # Existing process/database sections stay backward compatible.
        for key in ("rss_bytes", "pool", "requests", "scheduler", "sse",
                    "delivery_queue", "database", "graph_database"):
            assert key in body, key
    finally:
        slo_metrics.reset()


async def test_frontend_chain_metrics_endpoint_reports_into_system_metrics(
        client, app):
    from anvil import slo_metrics

    slo_metrics.reset()
    try:
        denied = await client.post(
            f"{API}/system/frontend-metrics",
            headers=auth_headers("worker"),
            json={"requests_total": 1})
        assert denied.status_code == 403, denied.text

        report = {
            "client_id": "browser-test",
            "requests_total": 2,
            "errors_total": 1,
            "latencies_ms": [12.0, 300.0],
            "first_load_ms": 180.0,
            "by_path": {"/api/v1/tasks": 2},
            "samples": [{
                "request_id": "req-front-1",
                "method": "GET",
                "path": "/api/v1/tasks",
                "status": 500,
                "duration_ms": 300.0,
                "ok": False,
            }],
        }
        r = await client.post(
            f"{API}/system/frontend-metrics",
            headers=human_headers(), json=report)
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True

        metrics = await client.get(
            f"{API}/system/metrics", headers=human_headers())
        assert metrics.status_code == 200, metrics.text
        chain = metrics.json()["slo"]["frontend_chain"]
        assert chain["reports"] == 1
        assert chain["requests_total"] == 2
        assert chain["errors_total"] == 1
        assert chain["first_load_ms"] == 180.0
        assert chain["by_path"]["/api/v1/tasks"] == 2
        assert "req-front-1" in chain["recent_request_ids"]

        invalid = await client.post(
            f"{API}/system/frontend-metrics",
            headers=human_headers(), json={"requests_total": -1})
        assert invalid.status_code == 422, invalid.text
    finally:
        slo_metrics.reset()
