"""#303: observable dispatch decision on the governance surface."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil import config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload,
)


def _seed(app, *, failures=(), task_id="T-DISP", role="qa-role"):
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO roles "
            "(slug,display_name,home_path,definition_json,created_at,updated_at,enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            (role, role, f"/tmp/{role}", json.dumps(role_payload(role)), stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'todo',?,?)", (task_id, "dispatch probe", stamp, stamp))
        for idx, failure_class in enumerate(failures):
            conn.execute(
                "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
                "started_at, ended_at) VALUES (?,?,?,'failed',?,?,?)",
                (f"{task_id}-R{idx}", role, task_id, failure_class, stamp, stamp))
        conn.commit()
    finally:
        conn.close()


async def test_dispatch_decision_reports_allow(client, app):
    _seed(app)
    r = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-DISP", "role": "qa-role"},
        headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "allow"
    assert body["shadow"] is True
    assert body["task_id"] == "T-DISP"
    assert body["role"] == "qa-role"
    assert "circuit" in body and "evidence" in body


async def test_dispatch_decision_exposes_quota_circuit(client, app):
    _seed(app, failures=("quota_exhausted",))
    r = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-DISP", "role": "qa-role"},
        headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "paused_by_quota"
    assert body["scope"] == "runtime"
    assert body["circuit"]["runtime"]["state"] == "open"
    assert body["evidence"]["provider_failure"]["failure_class"] == "quota_exhausted"


async def test_dispatch_decision_unknown_task_is_404(client):
    r = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-MISSING", "role": "qa-role"},
        headers=human_headers())
    assert r.status_code == 404


async def test_enforced_claim_returns_structured_dispatch_denial(
        client, app, monkeypatch):
    """#305: manual claim surfaces the circuit facts, not just prose."""
    _seed(app, failures=("agent_exit_1", "agent_exit_1", "agent_exit_1"))
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)

    r = await client.post(
        f"{API}/tasks/T-DISP/claim", json={},
        headers=auth_headers("qa-role"))

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, dict)
    assert detail["error"] == "dispatch_paused"
    assert detail["outcome"] == "circuit_open"
    assert detail["scope"] == "task_role"
    assert detail["consecutive_failures"] == 3
    assert detail["backoff_until"] is not None
    assert detail["reason"]
    assert detail["evidence"]["threshold"] == 3
    assert "dispatch paused (circuit_open)" in detail["message"]
