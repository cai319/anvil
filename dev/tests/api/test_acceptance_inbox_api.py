"""Acceptance baseline (#411): issue-board inbox card at the HTTP seam.

The service-level card matrix lives in ``tests/test_board_facts.py`` and
``tests/test_human_wait.py``; this pins the public inbox API exposes the same
``finding_board`` kind, legacy id prefix, and task-derived title.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from tests.conftest import (  # noqa: E402
    API,
    auth_headers,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)
from tests.inbox_support import sync_todos  # noqa: E402

STAMP = "2020-01-01T00:00:00+00:00"


async def _seed_task(client, app, *, task_id: str, title: str) -> None:
    created = await client.post(
        f"{API}/tasks",
        json=task_payload(id=task_id, title=title),
        headers=auth_headers(),
    )
    assert created.status_code in (200, 201), created.text
    patched = await client.patch(
        f"{API}/tasks/{task_id}",
        json={"status": "in_review"},
        headers=human_headers(),
    )
    assert patched.status_code == 200, patched.text
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO task_finding_boards (task_id, status, summary, "
            "created_at, updated_at, completed_at) VALUES (?,?,?,?,?,?)",
            (task_id, "completed", "待确认", STAMP, STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, status, "
            "severity, risk_type, created_at, updated_at) "
            "VALUES (?,?,'reviewer','submitted','high','injection',?,?)",
            (f"F-{task_id}", task_id, STAMP, STAMP),
        )
        conn.commit()
    finally:
        conn.close()


async def test_board_card_api_exposes_kind_title_and_task_title(client, app):
    await client.post(
        f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(
        f"{API}/roles", json=role_payload("reviewer"), headers=auth_headers())
    await _seed_task(client, app, task_id="T-ACC-BOARD", title="登录修复")

    sync_todos(client)
    inbox = (await client.get(
        f"{API}/inbox", headers=human_headers())).json()
    cards = [item for item in inbox["items"]
             if item["kind"] in ("finding", "finding_board")]

    assert len(cards) == 1
    card = cards[0]
    assert card["id"] == "finding:T-ACC-BOARD"
    assert card["kind"] == "finding_board"
    assert card["object_type"] == "finding_board"
    assert card["task_id"] == "T-ACC-BOARD"
    assert card["title"] == "问题板待确认 — 登录修复"
    assert card["task_title"] == "登录修复"
    assert card["meta"]["finding_pending"] == 1
    assert not any(item["object_type"] == "finding" for item in inbox["items"])
