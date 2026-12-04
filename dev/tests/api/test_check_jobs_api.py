"""检查作业 API：任务绑定、不要求 finding、标准档不依赖严格档（v1.62 #2）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import open_conn
from anvil.services import sandbox
from tests.conftest import API, human_headers, task_payload

CHECK = {
    "task_id": "T-CHK",
    "network": "none",
    "check": {
        "id": "c1",
        "kind": "test",
        "cmd": "pytest -q --junit-xml=/out/junit.xml",
        "junit": ["junit.xml"],
    },
}


@pytest.fixture
def pm_headers(app):
    now = datetime.now(timezone.utc)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            ("pm-token", "pm", None, None, now.isoformat(),
             (now + timedelta(days=1)).isoformat()))
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": "pm-token", "X-Anvil-Role": "pm"}


@pytest.fixture
async def task(client, app):
    from anvil.services import roles as roles_service
    conn = open_conn(app.state.db_path)
    try:
        roles_service.create(conn, slug="pm", display_name="pm", definition={})
    finally:
        conn.close()
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-CHK", assignees=["pm"]),
        headers=human_headers())
    assert r.status_code == 201
    return r.json()


@pytest.mark.asyncio
async def test_human_create_check_without_finding(client, task):
    r = await client.post(
        f"{API}/check-jobs", json=CHECK, headers=human_headers())
    assert r.status_code == 201
    job = r.json()
    # kind/finding_id/tier 的领域不变量由 tests/test_sandbox_check_jobs_service.py
    # 拥有；API 层只保留状态码与最小响应 smoke。
    assert job["status"] == "queued"

    listing = await client.get(
        f"{API}/check-jobs?task_id=T-CHK", headers=human_headers())
    assert listing.status_code == 200
    assert listing.json()[0]["id"] == job["id"]

    detail = await client.get(
        f"{API}/check-jobs/{job['id']}", headers=human_headers())
    assert detail.status_code == 200
    body = detail.json()
    assert body["phases"] == []
    assert body["check_result"] is None


@pytest.mark.asyncio
async def test_check_job_does_not_require_strict_backend(client, task, monkeypatch):
    monkeypatch.setattr(
        sandbox, "strict_available", lambda: (False, "no docker"))
    r = await client.post(
        f"{API}/check-jobs", json=CHECK, headers=human_headers())
    assert r.status_code == 201


@pytest.mark.asyncio
async def test_agent_check_requires_bound_task(client, task, pm_headers):
    unbound = {k: v for k, v in CHECK.items() if k != "task_id"}
    denied = await client.post(
        f"{API}/check-jobs", json=unbound, headers=pm_headers)
    assert denied.status_code == 403

    allowed = await client.post(
        f"{API}/check-jobs", json=CHECK, headers=pm_headers)
    assert allowed.status_code == 201
    assert allowed.json()["status"] == "queued"

    relaxed = await client.post(
        f"{API}/check-jobs", json={**CHECK, "network": "bridge"},
        headers=pm_headers)
    assert relaxed.status_code == 201
    assert relaxed.json()["status"] == "waiting_approval"


@pytest.mark.asyncio
async def test_invalid_check_spec_returns_400(client, task):
    r = await client.post(
        f"{API}/check-jobs",
        json={"task_id": "T-CHK", "check": {"kind": "test", "cmd": "x",
                                           "junit": ["../x"]}},
        headers=human_headers())
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_command_check_requires_declared_exit_code(client, task):
    missing = await client.post(
        f"{API}/check-jobs",
        json={"task_id": "T-CHK",
              "check": {"kind": "command", "cmd": "python -m app --check"}},
        headers=human_headers())
    assert missing.status_code == 400

    ok = await client.post(
        f"{API}/check-jobs",
        json={"task_id": "T-CHK",
              "check": {"kind": "command", "cmd": "python -m app --check",
                        "exit_code": 1}},
        headers=human_headers())
    assert ok.status_code == 201
    assert ok.json()["spec"]["check"]["red_exit_code"] == 1


@pytest.mark.asyncio
async def test_file_assert_check_is_accepted_native(client, task):
    r = await client.post(
        f"{API}/check-jobs",
        json={"task_id": "T-CHK",
              "check": {"kind": "file_assert", "path": "reports/out.md",
                        "contains": "PASS"}},
        headers=human_headers())
    assert r.status_code == 201
    check = r.json()["spec"]["check"]
    assert check["kind"] == "file_assert"
    assert check["path"] == "reports/out.md"
    assert r.json()["spec"]["phases"]["run"] == []


@pytest.mark.asyncio
async def test_manual_check_is_rejected_as_not_executed(client, task):
    r = await client.post(
        f"{API}/check-jobs",
        json={"task_id": "T-CHK",
              "check": {"kind": "manual", "judge": "human",
                        "method": "read the diff"}},
        headers=human_headers())
    assert r.status_code == 400
