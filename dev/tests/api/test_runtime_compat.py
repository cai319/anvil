"""Runtime compatibility matrix API (#44)."""
from __future__ import annotations

import sqlite3

import pytest

from anvil.sandbox.policy import ENV_CONTRACT_VERSION
from tests.conftest import API

NOW = "2026-11-29T00:00:00+00:00"


@pytest.mark.asyncio
async def test_runtime_compatibility_api_returns_matrix_and_gate(client, app):
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runtimes (id, display_name, executable_path, "
            "detected_version, status, enabled, capabilities) "
            "VALUES ('rt-a','A','/bin/a','1.2.3','ready',1,'{\"streaming_output\":true}')")
        conn.execute(
            "INSERT INTO runtime_canaries (id, runtime_id, cli_version, "
            "policy_digest, os, sandbox_backend, env_contract, ok, skipped, "
            "detail, checked_at) "
            "VALUES ('c1','rt-a','1.2.3','sha','Darwin-25','seatbelt',?,1,0,'ok',?)",
            (ENV_CONTRACT_VERSION, NOW))
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/runtimes/compatibility")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["gate"]["ok"] is True
    item = next(x for x in body["runtimes"] if x["runtime_id"] == "rt-a")
    assert item["compatibility"] == "ok"
    assert item["canaries"][0]["sandbox_backend"] == "seatbelt"
    assert item["capabilities"]["streaming_output"] is True
