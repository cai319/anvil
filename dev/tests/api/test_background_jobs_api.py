"""#453 API seam: fast-return background jobs, status/idempotency/permissions."""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

pytest.importorskip("anvil.main")
from tests.api.conftest import agent_headers  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

COMPLETE = {
    "working_mode": "自主推进",
    "skill_description": "擅长测试",
    "responsibilities": ["职责一"],
    "system_prompt": "你是测试角色。",
}


async def _wait_job(client, job_id: str, *, headers=None, timeout: float = 5.0):
    headers = headers or human_headers()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"{API}/jobs/{job_id}", headers=headers)
        assert r.status_code == 200, r.text
        job = r.json()
        if job["status"] in ("succeeded", "failed", "timed_out", "canceled"):
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish in time")


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"),
                      headers=auth_headers())
    published = await client.post(f"{API}/roles/dev/publish",
                                  headers=human_headers())
    assert published.status_code == 200, published.text


async def test_role_generate_async_returns_fast_and_reports_progress(
        client, app, monkeypatch):
    await _seed(client)
    gate = threading.Event()
    entered = threading.Event()
    calls = {"n": 0}

    def slow_generate(conn, prompt, **kwargs):
        calls["n"] += 1
        entered.set()
        gate.wait(5)
        return json.dumps(COMPLETE, ensure_ascii=False)

    monkeypatch.setattr("anvil.api.roles.utility.generate", slow_generate)
    started = time.monotonic()
    r = await client.post(
        f"{API}/roles/dev/generate?async=true",
        headers=human_headers(),
        json={"brief": "负责任务审查"},
    )
    elapsed = time.monotonic() - started
    assert r.status_code == 202, r.text
    assert elapsed < 1.5
    job = r.json()
    assert job["id"] and job["job_id"] == job["id"]
    assert job["kind"] == "role.generate"
    assert job["status"] in ("queued", "running")
    assert job["status_url"] == f"/api/v1/jobs/{job['id']}"
    assert entered.wait(2)
    in_progress = (await client.get(
        f"{API}/jobs/{job['id']}", headers=human_headers())).json()
    assert in_progress["status"] == "running"
    assert in_progress["result"] is None

    # Ordinary reads are not blocked while the background worker waits.
    t0 = time.monotonic()
    read = await client.get(f"{API}/tasks", headers=human_headers())
    assert read.status_code == 200
    assert time.monotonic() - t0 < 1.0

    # A real agent session cannot read a human-owned job.
    agent = agent_headers(app, "dev", "bg-agent-token")
    denied = await client.get(f"{API}/jobs/{job['id']}", headers=agent)
    assert denied.status_code == 403
    denied_other = await client.get(
        f"{API}/jobs/{job['id']}", headers=auth_headers("pm"))
    assert denied_other.status_code == 403

    gate.set()
    done = await _wait_job(client, job["id"])
    assert done["status"] == "succeeded", done
    assert done["result"] == COMPLETE
    assert calls["n"] == 1


async def test_issue_tracker_async_job_is_idempotent_and_human_only(
        client, monkeypatch):
    calls = {"n": 0}

    class FakeResponse:
        status_code = 200
        text = "{}"

        def json(self):
            return {"code": 0, "msg": "ok"}

    def fake_post(endpoint, payload, timeout=15):
        calls["n"] += 1
        return FakeResponse()

    monkeypatch.setattr(
        "anvil.services.issue_tracker._post_request", fake_post)
    headers = {**human_headers(), "Idempotency-Key": "tracker-test-1"}
    body = {"server_url": "http://127.0.0.1:9/api"}
    first = await client.post(
        f"{API}/tooling/issue-tracker/test?async=true",
        json=body, headers=headers)
    second = await client.post(
        f"{API}/tooling/issue-tracker/test", json=body, headers=headers,
        params={"async": "true"})
    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["reused"] is True

    # Existing synchronous call shape stays intact.
    sync = await client.post(
        f"{API}/tooling/issue-tracker/test", json=body, headers=human_headers())
    assert sync.status_code == 200, sync.text
    assert sync.json()["ok"] is True

    done = await _wait_job(client, first.json()["id"])
    assert done["status"] == "succeeded", done
    assert done["result"]["ok"] is True
    assert calls["n"] == 2  # one async (deduped) + one explicit sync call

    denied = await client.post(
        f"{API}/tooling/issue-tracker/test?async=true",
        json=body, headers=auth_headers("pm"))
    assert denied.status_code == 403


async def test_sandbox_self_check_async_job_records_audit_and_result(
        client, monkeypatch):
    from anvil.db import open_conn
    from anvil.services import sandbox as sandbox_service

    gate = threading.Event()
    monkeypatch.setattr(
        sandbox_service, "self_check",
        lambda conn, force=False, runtime_id=None: (
            gate.wait(5), {"ok": True, "checks": {"fake": force},
                           "warnings": []})[1])
    r = await client.post(
        f"{API}/sandbox/self-check?async=true",
        headers=human_headers(), json={"force": True})
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    denied = await client.post(
        f"{API}/sandbox/self-check?async=true",
        headers=auth_headers("pm"), json={"force": True})
    assert denied.status_code == 403
    gate.set()
    done = await _wait_job(client, job_id)
    assert done["status"] == "succeeded", done
    assert done["result"]["ok"] is True
    assert done["result"]["checks"]["fake"] is True

    conn = open_conn(client.app.state.db_path)
    try:
        audit = conn.execute(
            "SELECT action FROM audit WHERE action='sandbox.self_check'"
        ).fetchall()
        assert len(audit) == 1
    finally:
        conn.close()


async def test_dispatch_preparation_runs_as_background_job(client, app, monkeypatch):
    await _seed(client)
    task = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-BG-DISPATCH", assignees=["dev"]),
        headers=human_headers())
    assert task.status_code == 201, task.text

    class SlowOrch:
        def __init__(self):
            self.pumped = []
            self.gate = threading.Event()
            self.entered = threading.Event()

        def pump(self, db_path, run_id, event, payload=None):
            self.entered.set()
            self.gate.wait(5)
            self.pumped.append((run_id, event))

    orch = SlowOrch()
    app.state.orchestrator = orch
    started = time.monotonic()
    r = await client.post(
        f"{API}/tasks/T-BG-DISPATCH/dispatch", headers=human_headers())
    assert r.status_code == 201, r.text
    assert time.monotonic() - started < 1.5
    body = r.json()
    assert body["mode"] == "direct"
    run_id = body["runs"][0]["id"]
    job_id = r.headers.get("X-Anvil-Job-Id")
    assert job_id
    assert orch.entered.wait(3)

    job = (await client.get(f"{API}/jobs/{job_id}", headers=human_headers())).json()
    assert job["kind"] == "dispatch.prepare"
    assert job["status"] == "running"
    assert job["payload"]["run_id"] == run_id

    orch.gate.set()
    done = await _wait_job(client, job_id)
    assert done["status"] == "succeeded", done
    assert orch.pumped == [(run_id, "wake")]
    assert done["result"] == {"pumped": True, "run_id": run_id, "event": "wake"}


async def test_jobs_list_filters_by_visibility(client, app):
    await _seed(client)
    gate = threading.Event()
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            "anvil.services.utility.generate",
            lambda conn, prompt, **kwargs: (gate.wait(5), json.dumps(COMPLETE))[1])
        r = await client.post(
            f"{API}/roles/dev/generate?async=true", headers=human_headers(),
            json={"brief": "x", "idempotency_key": "list-1"})
        assert r.status_code == 202
        job_id = r.json()["id"]
        human_list = (await client.get(f"{API}/jobs", headers=human_headers())).json()
        assert any(j["id"] == job_id for j in human_list)
        agent = agent_headers(app, "dev", "bg-list-agent")
        agent_list = (await client.get(f"{API}/jobs", headers=agent)).json()
        assert all(j["id"] != job_id for j in agent_list)
        gate.set()
        await _wait_job(client, job_id)
    finally:
        gate.set()
        monkeypatch.undo()


async def test_generic_job_submit_whitelist_idempotency_and_permissions(
        client, monkeypatch):
    await _seed(client)
    monkeypatch.setattr(
        "anvil.services.utility.generate",
        lambda conn, prompt, **kwargs: json.dumps(COMPLETE, ensure_ascii=False),
    )
    body = {
        "kind": "role.generate",
        "payload": {"slug": "dev", "brief": "负责任务审查"},
        "idempotency_key": "generic-role-1",
    }
    first = await client.post(f"{API}/jobs", json=body, headers=human_headers())
    second = await client.post(f"{API}/jobs", json=body, headers=human_headers())
    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["status_url"].endswith(first.json()["id"])
    done = await _wait_job(client, first.json()["id"])
    assert done["status"] == "succeeded", done
    assert done["result"] == COMPLETE

    blocked = await client.post(
        f"{API}/jobs",
        json={"kind": "task.delete_cleanup",
              "payload": {"task_id": "T1", "workspace_paths": ["/"]}},
        headers=human_headers())
    assert blocked.status_code == 422

    denied = await client.post(f"{API}/jobs", json=body, headers=auth_headers("pm"))
    assert denied.status_code == 403
