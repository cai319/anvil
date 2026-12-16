"""上传/导入端点不得阻塞事件循环（v1.70 P1-5 / #158）。

行为断言：导入服务在后台 worker 中阻塞时，同一事件循环上的读接口仍能完成并返回。
若同步 DB/文件操作仍在事件循环内执行，读请求会被卡住，测试失败。
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from anvil.services import role_export, tool_import
from tests.conftest import API, human_headers

_BLOCK_TIMEOUT = 5.0


def _fake_blocking_service(expected: dict, started: threading.Event,
                           release: threading.Event):
    """替换导入服务：通知已进入，然后阻塞等待读请求完成。

    若端点仍在事件循环内调用同步服务，读请求无法执行，阻塞超时后抛错，
    导入返回 500，测试随即可失败（而不是永久挂起）。
    """
    def call(*_args, **_kwargs):
        started.set()
        if not release.wait(timeout=_BLOCK_TIMEOUT):
            raise AssertionError(
                "read endpoint could not run while the import was in progress "
                "(event loop is blocked)")
        return expected

    return call


async def _assert_read_completes_while_import_blocked(
    client, monkeypatch, service_module, attr, make_request, read_path,
    expected_status,
):
    started = threading.Event()
    release = threading.Event()
    expected = {"imported": [], "ok": True}
    monkeypatch.setattr(
        service_module, attr,
        _fake_blocking_service(expected, started, release))

    import_task = asyncio.create_task(make_request())
    for _ in range(500):
        if started.is_set():
            break
        await asyncio.sleep(0.01)
    assert started.is_set(), "import endpoint never reached the blocking service"

    read = await asyncio.wait_for(
        client.get(f"{API}{read_path}", headers=human_headers()), timeout=5.0)
    assert read.status_code == 200

    release.set()
    resp = await asyncio.wait_for(import_task, timeout=10.0)
    assert resp.status_code == expected_status, resp.text
    assert resp.json() == expected


@pytest.mark.asyncio
async def test_import_skills_does_not_block_read_endpoint(client, monkeypatch):
    async def make_request():
        return await client.post(
            f"{API}/tooling/import/skills",
            data={"runtime": "fake-runtime",
                  "paths": json.dumps(["s/SKILL.md"])},
            files=[("files", ("s/SKILL.md", b"# body\n", "text/markdown"))],
            headers=human_headers())

    await _assert_read_completes_while_import_blocked(
        client, monkeypatch, tool_import, "import_skills", make_request,
        "/skills", 201)


@pytest.mark.asyncio
async def test_import_mcp_does_not_block_read_endpoint(client, monkeypatch):
    async def make_request():
        return await client.post(
            f"{API}/tooling/import/mcp",
            data={"runtime": "fake-runtime",
                  "paths": json.dumps(["b/mcp.json"])},
            files=[("files", ("b/mcp.json", b"{}", "application/json"))],
            headers=human_headers())

    await _assert_read_completes_while_import_blocked(
        client, monkeypatch, tool_import, "import_mcp", make_request,
        "/skills", 201)


@pytest.mark.asyncio
async def test_import_role_preview_does_not_block_read_endpoint(
        client, monkeypatch):
    async def make_request():
        return await client.post(
            f"{API}/roles/import/preview",
            files={"file": ("role.anvil.zip", b"data", "application/zip")},
            headers=human_headers())

    await _assert_read_completes_while_import_blocked(
        client, monkeypatch, role_export, "preview_import", make_request,
        "/rsi/suite/status", 200)


@pytest.mark.asyncio
async def test_import_role_does_not_block_read_endpoint(client, monkeypatch):
    async def make_request():
        return await client.post(
            f"{API}/roles/import",
            data={"mode": "new_role"},
            files={"file": ("role.anvil.zip", b"data", "application/zip")},
            headers=human_headers())

    await _assert_read_completes_while_import_blocked(
        client, monkeypatch, role_export, "import_role", make_request,
        "/rsi/suite/status", 200)


@pytest.mark.asyncio
async def test_auth_pool_wait_does_not_block_event_loop(tmp_path, monkeypatch):
    """Token validation DB work runs in the threadpool, not the event loop."""
    import httpx
    from anvil import config, main as main_mod
    from anvil import db as db_mod

    monkeypatch.setenv("ANVIL_TEST_AUTH", "0")
    monkeypatch.setattr(config, "AUTH_TOKEN", "human-token-for-tests-123456")
    app = main_mod.create_app({
        "db_url": f"sqlite+aiosqlite:///{tmp_path}/auth-loop.db",
        "test_auth": False,
    })
    started = threading.Event()
    release = threading.Event()
    real_valid = main_mod.token_is_valid

    def slow_token_is_valid(request, token):
        started.set()
        release.wait(timeout=2.0)
        return real_valid(request, token)

    monkeypatch.setattr(main_mod, "token_is_valid", slow_token_is_valid)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            ticks = 0
            running = True

            async def ticker():
                nonlocal ticks
                while running:
                    ticks += 1
                    await asyncio.sleep(0.01)

            tick_task = asyncio.create_task(ticker())
            timer = threading.Timer(0.25, release.set)
            timer.start()
            try:
                response = await asyncio.wait_for(
                    c.get(f"{API}/me", headers={"X-Anvil-Session": "human-token-for-tests-123456",
                                                "X-Anvil-Role": "human"}),
                    timeout=5.0)
            finally:
                timer.cancel()
                running = False
                await tick_task
            assert started.is_set()
            assert response.status_code == 200, response.text
            assert ticks >= 5, "event loop was blocked while token validation waited"
    finally:
        db_mod.close_pool()
