"""#344: snapshot GC operator endpoint is explicit and human-only."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.services import role_space
from tests.conftest import (
    API, app_factory, auth_headers, human_headers, role_payload,
    runtime_payload,
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    data = tmp_path / "data"
    agents = data / "agents"
    repos = data / "repos"
    runtimes = data / "runtimes"
    for d in (agents, repos, runtimes):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "REPOS_DIR", repos)
    monkeypatch.setattr(config, "USER_RUNTIMES_DIR", runtimes)
    return app_factory.create_app(
        {"db_url": f"sqlite:///{tmp_path}/test.db", "test_auth": True}
    )


async def _seed(client):
    await client.post(f"{API}/runtimes",
                      json=runtime_payload(executable_path="/bin/echo"),
                      headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(),
                      headers=auth_headers())
    home = config.AGENTS_DIR / "qa-role"
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text("charter v1\n", encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("principles v1\n", encoding="utf-8")


async def test_human_gc_reclaims_unreferenced_snapshot(client):
    await _seed(client)
    conn = open_conn(client.app.state.db_path)
    try:
        orphan = role_space.snapshot(
            conn, "qa-role", kind=role_space.PUBLISHED_KIND, source="test",
            status="published",
            file_overrides={"PRINCIPLES.md": b"orphan\n"}, force=True)
        conn.commit()
    finally:
        conn.close()

    resp = await client.post(f"{API}/roles/qa-role/versions/gc",
                             json={"retention_days": 0},
                             headers=human_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted"] == [orphan["version"]]
    assert body["counts"]["deleted"] == 1
    assert body["dry_run"] is False


async def test_agent_cannot_run_snapshot_gc(client):
    await _seed(client)
    resp = await client.post(f"{API}/roles/qa-role/versions/gc",
                             json={"retention_days": 0},
                             headers=auth_headers(role="dev-role"))
    assert resp.status_code == 403, resp.text
