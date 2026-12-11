"""Ticket #326 (L6): read-only consolidation dry-run endpoint.

The endpoint owns HTTP shape/permission; the zero-write domain rule is covered
by ``tests/test_lesson_consolidation_pool.py``.
"""
from __future__ import annotations

from tests.conftest import API, auth_headers, human_headers
from tests.lesson_fixtures import LESSON_FIELDS


async def _seed_pending(client, title: str) -> str:
    created = await client.post(f"{API}/lessons/pending", json={
        "title": title, "content": title + "。", "tags": [],
        "repo": "repo-a", "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def test_dry_run_report_returns_repo_clusters(client):
    lid = await _seed_pending(client, "发布前演练回滚步骤")

    resp = await client.get(
        f"{API}/lessons/consolidation/dry-run", headers=human_headers())

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["dry_run"] is True
    assert body["writes"] == 0
    assert body["scanned"] >= 1
    repo_a = next(item for item in body["repos"] if item["repo"] == "repo-a")
    assert any(row["candidate_id"] == lid for row in repo_a["clusters"])


async def test_dry_run_report_accepts_repo_and_limit_filters(client):
    await _seed_pending(client, "过滤器测试经验")

    resp = await client.get(
        f"{API}/lessons/consolidation/dry-run",
        params={"repo": "repo-a", "limit": 5}, headers=human_headers())

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["limit"] == 5
    assert {item["repo"] for item in body["repos"]} <= {"repo-a"}
