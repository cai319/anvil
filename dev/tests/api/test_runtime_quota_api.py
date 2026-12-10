"""#308: runtime quota circuit status + manual resume HTTP surface."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload,
)

RUNTIME = "rt-quota-api"
ROLE = "quota-role"


def _seed(app, *, failure_class="quota_exhausted", task_id="T-QUOTA"):
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO roles "
            "(slug,display_name,home_path,definition_json,created_at,updated_at,enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            (ROLE, ROLE, f"/tmp/{ROLE}",
             json.dumps(role_payload(ROLE, runtime={"id": RUNTIME})),
             stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'todo',?,?)", (task_id, "quota probe", stamp, stamp))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "failure_log_tail_ref, started_at, ended_at) "
            "VALUES (?,?,?,'failed',?,?,?,?)",
            (f"{task_id}-R0", ROLE, task_id, failure_class,
             json.dumps({"kind": "run_log", "run_id": f"{task_id}-R0",
                         "url": f"/runs/{task_id}-R0/log"}),
             stamp, stamp))
        conn.commit()
    finally:
        conn.close()


async def test_runtime_circuit_status_and_manual_resume(client, app):
    _seed(app)

    r = await client.get(
        f"{API}/control/runtime-circuits", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enforced"] is False
    entry = next(c for c in body["circuits"] if c["scope_key"] == RUNTIME)
    assert entry["state"] == "open"
    assert entry["scope"] == "runtime"
    assert entry["failure_class"] == "quota_exhausted"
    assert entry["opened_at"] and entry["open_until"]
    assert entry["log_tail_ref"]["run_id"] == "T-QUOTA-R0"

    # The existing decision surface stays additive/working.
    decision = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-QUOTA", "role": ROLE},
        headers=human_headers())
    assert decision.status_code == 200, decision.text
    assert decision.json()["outcome"] == "paused_by_quota"

    resume = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "provider recovered"}, headers=human_headers())
    assert resume.status_code == 200, resume.text
    reset = resume.json()
    assert reset["scope"] == "runtime"
    assert reset["scope_key"] == RUNTIME
    assert reset["resumed"] is True
    assert reset["cleared_by"] == "human"
    assert reset["reason"] == "provider recovered"

    after = await client.get(
        f"{API}/control/runtime-circuits", headers=human_headers())
    entry = next(c for c in after.json()["circuits"]
                 if c["scope_key"] == RUNTIME)
    assert entry["state"] == "closed"

    decision = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-QUOTA", "role": ROLE},
        headers=human_headers())
    assert decision.json()["outcome"] == "allow"


async def test_manual_resume_unknown_runtime_is_404(client):
    r = await client.post(
        f"{API}/control/runtime-circuits/no-such-runtime/resume",
        json={}, headers=human_headers())
    assert r.status_code == 404


async def test_manual_resume_requires_human(client, app):
    _seed(app)
    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={}, headers=auth_headers("dev-role"))
    assert r.status_code == 403
