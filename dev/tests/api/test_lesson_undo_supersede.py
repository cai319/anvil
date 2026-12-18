"""Ticket #325 (L4): the human rollback route for a consolidation supersede.

The service path (``lesson_consolidation.undo_supersede``) is covered by the
sync apply suite; this test pins the thin HTTP wrapper that a human uses from
the lesson API.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import open_conn
from anvil.services import lesson_consolidation
from anvil.util import now_iso
from tests.conftest import API, human_headers
from tests.lesson_fixtures import LESSON_FIELDS

pytestmark = pytest.mark.usefixtures("client")


def _seed(conn, lid, *, repo="shared") -> None:
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, lifecycle_reason, "
        "created_at, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, f"{lid} 正文", f"标题 {lid}", "摘要",
         json.dumps(LESSON_FIELDS, ensure_ascii=False), json.dumps([]),
         None, None, repo, "approved", "active", None,
         now_iso(), now_iso()),
    )
    conn.commit()


async def test_undo_supersede_route_restores_the_old_card(client, app):
    conn = open_conn(app.state.db_path)
    try:
        _seed(conn, "L-NEW")
        _seed(conn, "L-OLD")
        decision = lesson_consolidation.ConsolidationDecision(
            action="supersede", candidate_ids=("L-NEW",),
            supersede_ids=("L-OLD",), score=0.9, mode="enforce")
        lesson_consolidation.apply_decision(
            conn, decision,
            candidate={"id": "L-NEW", "repo": "shared", "title": "标题 L-NEW",
                       "tldr": "摘要", "content": "L-NEW 正文",
                       "fields": LESSON_FIELDS},
            commit=True)
    finally:
        conn.close()

    response = await client.post(
        f"{API}/lessons/L-NEW/undo-supersede", headers=human_headers())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["canonical_id"] == "L-NEW"
    assert body["restored_ids"] == ["L-OLD"]

    conn = open_conn(app.state.db_path)
    try:
        old = conn.execute(
            "SELECT lifecycle, superseded_by FROM lessons WHERE id='L-OLD'"
        ).fetchone()
        canonical = conn.execute(
            "SELECT lifecycle, lifecycle_reason FROM lessons WHERE id='L-NEW'"
        ).fetchone()
    finally:
        conn.close()
    assert old["lifecycle"] == "active"
    assert old["superseded_by"] is None
    assert canonical["lifecycle"] == "superseded"
    assert canonical["lifecycle_reason"] == "consolidation_rolled_back"
