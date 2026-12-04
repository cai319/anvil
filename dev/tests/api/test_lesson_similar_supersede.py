"""Ticket #270: similar cards and approve-as-replacement for shared lessons.

Behavior seam: the lesson API a human approver drives. A pending lesson can list
up to three similar approved-active cards from its own repo or ``shared``; the
approver can then approve it as a new card or as a replacement that atomically
supersedes the selected card. Replacement never crosses repo boundaries and
never touches a non-approved or self target.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers

pytestmark = pytest.mark.usefixtures("client")


LESSON_FIELDS = {
    "use_when": "JWT 算法校验任务", "expected_effect": "避免算法混淆",
    "evidence": "任务记录", "observation": "未校验算法白名单",
    "lesson": "先验证算法白名单", "applicability": "JWT 校验",
    "counterexamples": "暂无",
}


def _lesson_file(repo: str = "shared") -> Path:
    if repo in ("", None, "shared"):
        return Path(config.DATA_DIR) / "shared" / "lessons.md"
    return Path(config.REPOS_DIR) / repo / ".anvil" / "shared" / "lessons.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _insert_approved(app, lid: str, *, repo: str = "shared",
                     lifecycle: str = "active", title: str | None = None,
                     lesson: str | None = None,
                     tags: list[str] | None = None) -> None:
    """Seed an approved row directly; the API seam is exercised afterwards."""
    now = now_iso()
    fields = {**LESSON_FIELDS, "lesson": lesson or f"{lid} 先验证算法白名单"}
    title = title or f"{lid} JWT 算法白名单校验"
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
            "source_task, source_role, repo, status, lifecycle, created_at, "
            "approved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (lid, f"{lid} 正文", title, title,
             json.dumps(fields, ensure_ascii=False),
             json.dumps(tags or ["jwt"]), None, None, repo, "approved",
             lifecycle, now, now),
        )
        conn.commit()
    finally:
        conn.close()


async def _create_pending(client, title: str, *, repo: str = "repo-a",
                          tags: list[str] | None = None) -> str:
    created = await client.post(f"{API}/lessons/pending", json={
        "title": title, "content": title, "tags": tags or ["jwt"],
        "repo": repo, "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def test_similar_returns_same_repo_and_shared_active_only(client, app):
    """The read model uses the runtime scorer's repo boundary: own repo + shared."""
    pending = await _create_pending(
        client, "JWT 算法白名单校验待审", repo="repo-a", tags=["jwt"])
    _insert_approved(app, "SAME-REPO", repo="repo-a",
                     title="JWT 算法白名单校验本仓")
    _insert_approved(app, "SHARED--", repo="shared",
                     title="JWT 算法白名单校验共享")
    _insert_approved(app, "OTHER---", repo="repo-b",
                     title="JWT 算法白名单校验外仓")
    _insert_approved(app, "ARCHIVED", repo="repo-a",
                     title="JWT 算法白名单校验归档", lifecycle="archived")

    resp = await client.get(
        f"{API}/lessons/{pending}/similar", headers=human_headers())
    assert resp.status_code == 200, resp.text
    ids = [item["id"] for item in resp.json()]
    assert "SAME-REPO" in ids
    assert "SHARED--" in ids
    assert "OTHER---" not in ids
    assert "ARCHIVED" not in ids
    # Own repo beats shared at a similar score, using the same scorer as runtime.
    assert ids.index("SAME-REPO") < ids.index("SHARED--")


async def test_similar_is_limited_to_three(client, app):
    pending = await _create_pending(client, "JWT 算法白名单校验待审")
    for index in range(5):
        _insert_approved(app, f"SIM-{index}", repo="shared",
                         title=f"JWT 算法白名单校验共享 {index}")

    resp = await client.get(
        f"{API}/lessons/{pending}/similar", headers=human_headers())
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 3


async def test_approve_replacement_supersedes_old_atomically(client, app):
    """One approval makes the new card active and the old card superseded."""
    _insert_approved(app, "OLD-CARD", repo="repo-a",
                     title="JWT 算法白名单校验旧版")
    pending = await _create_pending(
        client, "JWT 算法白名单校验新版", repo="repo-a")

    resp = await client.post(
        f"{API}/lessons/{pending}/approve",
        json={"replaces_lesson_id": "OLD-CARD"}, headers=human_headers())
    assert resp.status_code == 200, resp.text
    new = resp.json()
    assert new["id"] == pending
    assert new["status"] == "approved"
    assert new["lifecycle"] == "active"

    old = (await client.get(
        f"{API}/lessons/OLD-CARD", headers=human_headers())).json()
    assert old["status"] == "approved"
    assert old["lifecycle"] == "superseded"
    assert old["lifecycle_reason"] == "superseded"
    assert old["superseded_by"] == pending
    # Old card keeps its body and audit fields.
    assert old["content"] == "OLD-CARD 正文"
    assert old["approved_at"]
    assert old["title"]

    # Projection exports approved-active only: new in, old out.
    text = _read(_lesson_file("repo-a"))
    assert "JWT 算法白名单校验新版" in text
    assert "JWT 算法白名单校验旧版" not in text


async def test_approve_replacement_rejects_cross_repo_target(client, app):
    _insert_approved(app, "OTHER-REPO", repo="repo-b",
                     title="JWT 算法白名单校验外仓")
    pending = await _create_pending(
        client, "JWT 算法白名单校验新版", repo="repo-a")

    resp = await client.post(
        f"{API}/lessons/{pending}/approve",
        json={"replaces_lesson_id": "OTHER-REPO"}, headers=human_headers())
    assert resp.status_code == 409, resp.text

    new = (await client.get(f"{API}/lessons/{pending}", headers=human_headers())).json()
    assert new["status"] == "pending"
    old = (await client.get(
        f"{API}/lessons/OTHER-REPO", headers=human_headers())).json()
    assert old["lifecycle"] == "active"


async def test_approve_replacement_rejects_non_approved_target(client):
    other_pending = await _create_pending(client, "JWT 算法白名单另一待审")
    pending = await _create_pending(client, "JWT 算法白名单校验新版")

    resp = await client.post(
        f"{API}/lessons/{pending}/approve",
        json={"replaces_lesson_id": other_pending}, headers=human_headers())
    assert resp.status_code == 409, resp.text

    new = (await client.get(f"{API}/lessons/{pending}", headers=human_headers())).json()
    assert new["status"] == "pending"


async def test_approve_replacement_rejects_self(client):
    pending = await _create_pending(client, "JWT 算法白名单校验新版")

    resp = await client.post(
        f"{API}/lessons/{pending}/approve",
        json={"replaces_lesson_id": pending}, headers=human_headers())
    assert resp.status_code == 409, resp.text

    new = (await client.get(f"{API}/lessons/{pending}", headers=human_headers())).json()
    assert new["status"] == "pending"
