"""Human exception-resolution endpoint.

``POST /api/v1/lessons/consolidation/review`` closes the inbox exception card:
merge the cluster or keep the submission separate. The domain rules are covered
by ``tests/test_lesson_consolidation_resolve.py``; this test pins the HTTP
shape and the human-only boundary.
"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from anvil.services import lesson_consolidation, memory
from tests.conftest import API, auth_headers, human_headers
from tests.lesson_fixtures import LESSON_FIELDS

CLUSTER = "repo-a:OLD"


def _seed_exception(app, *, submission: str, candidate: str) -> None:
    conn = open_conn(app.state.db_path)
    try:
        memory.set_lesson_consolidation_state(conn, submission, "needs_review")
        lesson_consolidation.record_review_todo(
            conn, cluster_id=CLUSTER, reason="ambiguous similarity", score=0.72,
            candidate_ids=(candidate,), submission_id=submission,
            submission_title="新卡", repo="repo-a")
        conn.commit()
    finally:
        conn.close()


async def _create(client, title: str, content: str) -> str:
    created = await client.post(f"{API}/lessons/pending", json={
        "title": title, "content": content, "tags": [],
        "repo": "repo-a", "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    return created.json()["id"]


@pytest.mark.usefixtures("client")
async def test_review_merges_the_cluster_and_closes_the_card(client, app):
    candidate = await _create(
        client, "旧卡", "先核对 OpenSSL 版本与编译选项，再判断漏洞。")
    approved = await client.post(
        f"{API}/lessons/{candidate}/approve", json={}, headers=human_headers())
    assert approved.status_code == 200, approved.text
    submission = await _create(
        client, "新卡", "先核对发行版 OpenSSL 版本与编译选项，再判断漏洞。")
    _seed_exception(app, submission=submission, candidate=candidate)

    response = await client.post(
        f"{API}/lessons/consolidation/review",
        json={"cluster_id": CLUSTER, "verdict": "merge"},
        headers=human_headers())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["resolved"] is True
    assert body["canonical_id"] == candidate
    assert body["merged_from"] == [submission]

    detail = await client.get(
        f"{API}/lessons/{submission}", headers=human_headers())
    assert detail.json()["lifecycle"] == "superseded"


@pytest.mark.usefixtures("client")
async def test_review_is_human_only(client):
    response = await client.post(
        f"{API}/lessons/consolidation/review",
        json={"cluster_id": CLUSTER, "verdict": "merge"},
        headers=auth_headers(role="dev-role"))

    assert response.status_code == 403, response.text


@pytest.mark.usefixtures("client")
async def test_review_unknown_cluster_is_404(client):
    response = await client.post(
        f"{API}/lessons/consolidation/review",
        json={"cluster_id": "missing", "verdict": "merge"},
        headers=human_headers())

    assert response.status_code == 404, response.text
