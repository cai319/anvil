"""v1.70 P1-1: one identity lookup and one DB connection per request (#151).

Acceptance:
- every authenticated request resolves the session row once and reuses it;
- the middleware token check and the ``get_auth`` dependency share that lookup;
- the request's DB connection is reused by ``get_db`` instead of opening more;
- auth/error semantics are unchanged.

The counters are acceptance instrumentation, not implementation coupling: they
observe the SQLite connection opens and ``sessions`` queries caused by a real
HTTP request through the public API.
"""
from __future__ import annotations

import httpx
import pytest

pytest.importorskip("anvil.main")
from anvil import config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.main import create_app  # noqa: E402

API = "/api/v1"


def _insert_session(app, token: str, role: str,
                    expires_at: str = "2099-01-01T00:00:00+00:00") -> dict:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (token, role, None, None, "2026-01-01T00:00:00+00:00", expires_at),
        )
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


@pytest.fixture
def secure_app(tmp_path, monkeypatch):
    """Real (non-test-auth) app so the auth middleware path is exercised."""
    monkeypatch.delenv("ANVIL_TEST_AUTH", raising=False)
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    (data / "repos").mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "REPOS_DIR", data / "repos")
    monkeypatch.setattr(config, "AUTH_TOKEN", "")
    return create_app(
        {"db_url": f"sqlite+aiosqlite:///{tmp_path}/secure.db",
         "test_auth": False})


def _instrument(monkeypatch):
    """Count request-path connections opened and ``sessions`` SELECTs run."""
    import anvil.deps as deps

    counts = {"opens": 0, "session_selects": 0}
    real_open = deps.open_conn

    def opener(path):
        counts["opens"] += 1
        conn = real_open(path)

        def trace(sql):
            if "FROM sessions" in sql:
                counts["session_selects"] += 1

        conn.set_trace_callback(trace)
        return conn

    monkeypatch.setattr(deps, "open_conn", opener)
    return counts


async def _get(app, path: str, headers: dict | None = None):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


async def test_session_request_uses_one_connection_and_one_lookup(
        secure_app, monkeypatch):
    headers = _insert_session(secure_app, "agent-me", "qa-role")
    counts = _instrument(monkeypatch)

    r = await _get(secure_app, f"{API}/me", headers)

    assert r.status_code == 200, r.text
    assert r.json()["role_slug"] == "qa-role"
    assert counts == {"opens": 1, "session_selects": 1}


async def test_shared_human_token_uses_one_connection_and_one_lookup(
        secure_app, monkeypatch):
    counts = _instrument(monkeypatch)
    headers = {"X-Anvil-Session": secure_app.state.auth_token}

    r = await _get(secure_app, f"{API}/me", headers)

    assert r.status_code == 200, r.text
    assert r.json()["role_slug"] == "human"
    assert counts == {"opens": 1, "session_selects": 1}


async def test_missing_token_is_rejected_without_opening_db(secure_app, monkeypatch):
    counts = _instrument(monkeypatch)

    r = await _get(secure_app, f"{API}/me")

    assert r.status_code == 401
    assert r.json()["detail"] == "missing X-Anvil-Session"
    assert counts == {"opens": 0, "session_selects": 0}


async def test_invalid_token_is_rejected_after_one_lookup(secure_app, monkeypatch):
    counts = _instrument(monkeypatch)

    r = await _get(secure_app, f"{API}/me", {"X-Anvil-Session": "bogus"})

    assert r.status_code == 401
    assert r.json()["detail"] == "invalid X-Anvil-Session"
    assert counts == {"opens": 1, "session_selects": 1}


async def test_expired_session_is_rejected_after_one_lookup(secure_app, monkeypatch):
    headers = _insert_session(
        secure_app, "expired-token", "qa-role",
        expires_at="2000-01-01T00:00:00+00:00")
    counts = _instrument(monkeypatch)

    r = await _get(secure_app, f"{API}/me", headers)

    assert r.status_code == 401
    assert r.json()["detail"] == "invalid X-Anvil-Session"
    assert counts == {"opens": 1, "session_selects": 1}


async def test_shared_token_cannot_impersonate_agent(secure_app, monkeypatch):
    counts = _instrument(monkeypatch)
    headers = {
        "X-Anvil-Session": secure_app.state.auth_token,
        "X-Anvil-Role": "cindy",
    }

    r = await _get(secure_app, f"{API}/me", headers)

    assert r.status_code == 403
    assert "cannot impersonate" in r.json()["detail"]
    # The shared token misses the sessions table once; the dependency reuses it.
    assert counts == {"opens": 1, "session_selects": 1}


async def test_each_request_gets_its_own_single_connection(secure_app, monkeypatch):
    headers = _insert_session(secure_app, "agent-seq", "qa-role")
    counts = _instrument(monkeypatch)

    for _ in range(2):
        r = await _get(secure_app, f"{API}/me", headers)
        assert r.status_code == 200, r.text

    # No connection or auth row is shared across requests.
    assert counts == {"opens": 2, "session_selects": 2}


async def test_concurrent_requests_do_not_share_connections(secure_app, monkeypatch):
    import asyncio

    headers_a = _insert_session(secure_app, "agent-a", "qa-role")
    headers_b = _insert_session(secure_app, "agent-b", "qa-role")
    counts = _instrument(monkeypatch)

    transport = httpx.ASGITransport(app=secure_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        a, b = await asyncio.gather(
            c.get(f"{API}/me", headers=headers_a),
            c.get(f"{API}/me", headers=headers_b),
        )

    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text
    assert counts == {"opens": 2, "session_selects": 2}


async def test_test_auth_bypass_request_also_uses_one_connection(client, monkeypatch):
    from tests.conftest import auth_headers

    counts = _instrument(monkeypatch)
    r = await client.get(f"{API}/me", headers=auth_headers())

    assert r.status_code == 200, r.text
    assert counts == {"opens": 1, "session_selects": 1}
