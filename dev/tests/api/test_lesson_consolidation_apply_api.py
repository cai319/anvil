"""Ticket #327 (L7): one-off backlog consolidation apply endpoint.

``POST /api/v1/lessons/consolidation/apply`` is the explicit human-only backlog
path: it runs ``consolidate_pool`` in ``enforce`` mode for the requested repo
slice. The domain rules live in ``lesson_consolidation``; this test pins the
HTTP shape, the forced enforce mode and the human-only boundary.
"""
from __future__ import annotations

import pytest

from anvil import config
from tests.conftest import API, auth_headers, human_headers
from tests.lesson_fixtures import LESSON_FIELDS


@pytest.mark.usefixtures("client")
async def test_apply_runs_enforce_mode_and_auto_approves_a_complete_card(
        client, monkeypatch):
    # Simulate a legacy backlog card submitted during shadow intake: the
    # production default is enforce, but this endpoint must still process an
    # existing pending row in enforce mode.
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    created = await client.post(f"{API}/lessons/pending", json={
        "title": "发布前演练回滚步骤", "content": "发布前演练数据库迁移的完整回滚步骤。",
        "tags": [], "repo": "repo-a", "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    lid = created.json()["id"]
    assert created.json()["status"] == "pending"

    response = await client.post(
        f"{API}/lessons/consolidation/apply",
        params={"repo": "repo-a", "limit": 50}, headers=human_headers())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "enforce"
    assert body["scanned"] >= 1

    detail = await client.get(f"{API}/lessons/{lid}", headers=human_headers())
    assert detail.json()["status"] == "approved"


@pytest.mark.usefixtures("client")
async def test_apply_is_human_only(client):
    response = await client.post(
        f"{API}/lessons/consolidation/apply",
        headers=auth_headers(role="dev-role"))

    assert response.status_code == 403, response.text
