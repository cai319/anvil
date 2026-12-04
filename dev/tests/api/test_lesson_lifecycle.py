"""Shared lesson lifecycle: soft cap, health read model, migration legacy handling.

Ticket #267. These tests drive the API/service seams a human approver observes:
approval is never blocked by the number of approved lessons, and the health read
model counts only approved + active + ready shared lessons.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers
from tests.lesson_fixtures import LESSON_FIELDS

pytestmark = pytest.mark.usefixtures("client")


def _insert_approved(app, lid: str, *, repo: str = "shared",
                     lifecycle: str = "active",
                     lifecycle_reason: str | None = None,
                     complete: bool = True) -> None:
    """Seed an approved lesson directly; the API seam is exercised afterwards."""
    now = now_iso()
    fields = LESSON_FIELDS if complete else {}
    title = f"经验 {lid}" if complete else ""
    tldr = "摘要" if complete else ""
    content = f"{lid} 正文"
    columns = [("id", lid), ("content", content), ("title", title),
               ("tldr", tldr), ("fields_json", json.dumps(fields, ensure_ascii=False)),
               ("tags_json", "[]"), ("repo", repo), ("status", "approved"),
               ("created_at", now), ("approved_at", now)]
    conn = open_conn(app.state.db_path)
    try:
        # Tolerate the pre-migration schema so the first red fails on approval, not INSERT.
        names = {row["name"] for row in conn.execute("PRAGMA table_info(lessons)")}
        if "lifecycle" in names:
            columns.append(("lifecycle", lifecycle))
        if "lifecycle_reason" in names:
            columns.append(("lifecycle_reason", lifecycle_reason))
        sql = (f"INSERT INTO lessons ({', '.join(name for name, _ in columns)}) "
               f"VALUES ({', '.join('?' for _ in columns)})")
        conn.execute(sql, tuple(value for _, value in columns))
        conn.commit()
    finally:
        conn.close()


async def test_approving_81st_shared_active_lesson_succeeds(client, app):
    """Hitting the old 80 hard cap must not turn approval into a 409."""
    for index in range(80):
        _insert_approved(app, f"L-{index:02d}")

    created = await client.post(f"{API}/lessons/pending", json={
        "title": "第 81 条共享经验",
        "content": "第 81 条共享经验",
        "tags": ["backend"],
        "repo": "shared",
        "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    lid = created.json()["id"]

    approved = await client.post(
        f"{API}/lessons/{lid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "approved"
    assert body["lifecycle"] == "active"


async def test_lesson_health_counts_only_active_ready_for_soft_cap(
        client, app, monkeypatch):
    """Health separates lifecycle states and counts only active+ready toward the cap."""
    _insert_approved(app, "S-ACTIVE-1")
    _insert_approved(app, "S-ACTIVE-2")
    _insert_approved(app, "S-INCOMPLETE", complete=False)
    _insert_approved(app, "S-ARCHIVED", lifecycle="archived",
                     lifecycle_reason="needs_completion")
    _insert_approved(app, "S-SUPERSEDED", lifecycle="superseded",
                     lifecycle_reason="superseded")
    _insert_approved(app, "R-ACTIVE", repo="repo-a")
    _insert_approved(app, "R-ARCHIVED", repo="repo-a", lifecycle="archived",
                     lifecycle_reason="manual")

    resp = await client.get(f"{API}/lessons/health", headers=human_headers())
    assert resp.status_code == 200, resp.text
    health = resp.json()
    assert health["soft_cap"] == 80
    by_repo = {item["repo"]: item for item in health["repos"]}

    shared = by_repo["shared"]
    assert shared["active"] == 3
    assert shared["archived"] == 1
    assert shared["superseded"] == 1
    assert shared["ready"] == 2
    assert shared["over_threshold"] is False

    repo_a = by_repo["repo-a"]
    assert repo_a["active"] == 1
    assert repo_a["archived"] == 1
    assert repo_a["superseded"] == 0
    assert repo_a["ready"] == 1
    assert repo_a["over_threshold"] is False

    monkeypatch.setattr(config, "SHARED_LESSON_SOFT_CAP", 2)
    over = (await client.get(
        f"{API}/lessons/health", headers=human_headers())).json()
    over_by_repo = {item["repo"]: item for item in over["repos"]}
    assert over["soft_cap"] == 2
    assert over_by_repo["shared"]["over_threshold"] is True
    assert over_by_repo["repo-a"]["over_threshold"] is False


async def test_list_lessons_filters_by_lifecycle(client, app):
    """Maintainers can review archived / superseded cards separately (#267)."""
    _insert_approved(app, "L-ACTIVE")
    _insert_approved(app, "L-ARCHIVED", lifecycle="archived",
                     lifecycle_reason="manual")
    _insert_approved(app, "L-SUPERSEDED", lifecycle="superseded",
                     lifecycle_reason="superseded")

    resp = await client.get(
        f"{API}/lessons", params={"status": "approved", "lifecycle": "archived"},
        headers=human_headers())
    assert resp.status_code == 200, resp.text
    assert [item["id"] for item in resp.json()] == ["L-ARCHIVED"]

    superseded = await client.get(
        f"{API}/lessons",
        params={"status": "approved", "lifecycle": "superseded"},
        headers=human_headers())
    assert [item["id"] for item in superseded.json()] == ["L-SUPERSEDED"]

    active = await client.get(
        f"{API}/lessons", params={"status": "approved", "lifecycle": "active"},
        headers=human_headers())
    assert [item["id"] for item in active.json()] == ["L-ACTIVE"]
