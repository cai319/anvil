"""L2 API 测试共享 helper。

这些是本轮测试治理下沉下来的公共 helper（原本在多个 ``tests/api`` 文件里
各有一份完全相同的实现）。沿用 ``tests.conftest`` 的约定以普通函数暴露，
测试通过 ``from tests.api.conftest import ...`` 复用，避免 body 漂移。

刻意只收拢“完全相同的 body”；带不同默认参数或不同前置条件的 helper
（例如各文件自己的 ``_task_rows``/``_workspace``）留在原文件。
"""
from __future__ import annotations

import os
import sqlite3

import pytest

from anvil.db import open_conn
from anvil.services import workflow as wf_service
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload)


# API suites written before #484 assert pending-intake semantics (inbox items,
# pending-lesson edits, manual approval). They exercise those seams in shadow
# mode; #484 default-enforce behavior is covered by test_rsi_scope_defaults.py.
_LEGACY_SHADOW_CONSOLIDATION_MODULES = frozenset({
    "test_inbox.py",
    "test_lesson_detail.py",
    "test_lesson_similar_supersede.py",
    "test_lesson_undo_supersede.py",
    "test_m4_completion.py",
    "test_memory.py",
})


@pytest.fixture(autouse=True)
def _legacy_shadow_consolidation(request, monkeypatch, _reset_feature_flags):
    if os.path.basename(str(request.fspath)) not in _LEGACY_SHADOW_CONSOLIDATION_MODULES:
        return
    # ``app`` startup reapplies persisted feature overrides, so apply the
    # legacy shadow mode only after the app fixture has been built.
    request.getfixturevalue("app")
    from anvil import config as app_config
    monkeypatch.setattr(app_config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(app_config, "LESSON_CONSOLIDATION_ENFORCE", False)


# ---- 种子数据 -------------------------------------------------------------


async def _publish_for_runs(client, slug: str) -> None:
    """#484: execution tests seed roles that must be runnable under default
    published-snapshot pinning; publish the initial snapshot explicitly."""
    pub = await client.post(f"{API}/roles/{slug}/publish",
                            headers=human_headers())
    assert pub.status_code == 200, pub.text


async def seed_runtime_role(client) -> None:
    """注册默认 runtime + role（x5 组，无鉴权头）。"""
    await client.post(f"{API}/runtimes", json=runtime_payload())
    created = await client.post(f"{API}/roles", json=role_payload())
    await _publish_for_runs(client, created.json()["slug"])


async def seed_runtime_roles(client, slugs: tuple[str, ...]) -> None:
    """注册 runtime + 一组 role（x4/x3 组，带鉴权头）。"""
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in slugs:
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
        await _publish_for_runs(client, slug)


async def seed_echo_runtime_role(client) -> None:
    """注册 /bin/echo runtime + 默认 role（x2 组）。"""
    await client.post(
        f"{API}/runtimes",
        json=runtime_payload(executable_path="/bin/echo"),
        headers=auth_headers(),
    )
    created = await client.post(f"{API}/roles", json=role_payload(), headers=auth_headers())
    await _publish_for_runs(client, created.json()["slug"])


# ---- workflow / slices ----------------------------------------------------


def create_workflow(app, tid: str, definition: dict) -> dict:
    """在 app 的临时库里创建工作流并提交（x6 组）。"""
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, tid, definition)
        conn.commit()
        return wf
    finally:
        conn.close()


async def list_slices(client, wid: str) -> dict:
    """读取 workflow slices 读模型（x5 组）。"""
    r = await client.get(f"{API}/workflows/{wid}/slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()


# ---- 鉴权 -----------------------------------------------------------------


def agent_headers(app, role: str, token: str) -> dict:
    """为 agent token 写入一条长期有效的 session 行（x7 组）。"""
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (token, role, None, None, "2026-01-01T00:00:00+00:00",
             "2999-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}
