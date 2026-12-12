"""#331: publish API — human publishes; drafts never move the pointer."""
from __future__ import annotations

import pytest

from anvil import config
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
    # Publishing is gated by #333; enable it through the real feature API so
    # it survives app startup's default reapplication.
    await client.put(f"{API}/features/role_rsi_strategy_publishing",
                     json={"value": True}, headers=human_headers())
    await client.post(f"{API}/runtimes",
                      json=runtime_payload(executable_path="/bin/echo"),
                      headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(),
                      headers=auth_headers())
    home = config.AGENTS_DIR / "qa-role"
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text("charter v1\n", encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("principles v1\n", encoding="utf-8")


async def test_human_publish_moves_pointer_and_summary_shows_it(client):
    await _seed(client)
    resp = await client.post(f"{API}/roles/qa-role/publish",
                             headers=human_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["role"] == "qa-role"
    assert body["version"] > 0
    assert body["manifest_digest"].startswith("sha256:")

    summary = await client.get(f"{API}/roles/qa-role/versions/summary",
                               headers=human_headers())
    assert summary.status_code == 200, summary.text
    published = summary.json()["published"]
    assert published["version"] == body["version"]
    assert published["manifest_digest"] == body["manifest_digest"]


async def test_draft_save_keeps_published_pointer(client):
    await _seed(client)
    published = (await client.post(f"{API}/roles/qa-role/publish",
                                   headers=human_headers())).json()
    resp = await client.put(
        f"{API}/roles/qa-role/profile",
        json={"system_prompt": "draft prompt", "responsibilities": ["draft"]},
        headers=human_headers())
    assert resp.status_code == 200, resp.text

    summary = (await client.get(
        f"{API}/roles/qa-role/versions/summary",
        headers=human_headers())).json()
    assert summary["published"]["version"] == published["version"]
    assert summary["draft"] is not None
    assert summary["draft"]["version"] != published["version"]


async def test_agent_cannot_publish(client):
    await _seed(client)
    # ``qa-role`` is the test-auth bypass identity; any other declared role is
    # treated as an agent and must not pass the human publish boundary.
    resp = await client.post(f"{API}/roles/qa-role/publish",
                             headers=auth_headers(role="dev-role"))
    assert resp.status_code == 403, resp.text


async def test_stale_publish_conflicts_with_409(client):
    await _seed(client)
    first = (await client.post(f"{API}/roles/qa-role/publish",
                               headers=human_headers())).json()
    home = config.AGENTS_DIR / "qa-role"
    (home / "PRINCIPLES.md").write_text("principles v2\n", encoding="utf-8")
    second = (await client.post(f"{API}/roles/qa-role/publish",
                                headers=human_headers())).json()
    assert second["version"] != first["version"]

    # New content that differs from the current pointer's snapshot: a caller
    # holding the stale v1 expectation must lose the CAS.
    (home / "PRINCIPLES.md").write_text("principles v3\n", encoding="utf-8")
    resp = await client.post(
        f"{API}/roles/qa-role/publish",
        json={"expected_version": first["version"]},
        headers=human_headers())
    assert resp.status_code == 409, resp.text
    summary = (await client.get(
        f"{API}/roles/qa-role/versions/summary",
        headers=human_headers())).json()
    assert summary["published"]["version"] == second["version"]


async def test_publish_appears_in_audit(client):
    await _seed(client)
    published = (await client.post(f"{API}/roles/qa-role/publish",
                                   headers=human_headers())).json()
    resp = await client.get(f"{API}/audit?role=qa-role",
                            headers=human_headers())
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert any(row["action"] == "role.publish"
               and row["payload"].get("version") == published["version"]
               for row in rows)
