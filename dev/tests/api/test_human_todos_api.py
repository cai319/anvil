"""HumanTodo HTTP read/act surface (H3/H4)."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.services import human_todos as human_todos_service  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, task_payload,
)

TODOS = "/api/v1/human-todos"


async def _seed_todo(app, *, object_type: str, object_id: str, action: str,
                     kind: str, title: str = "t", **kwargs) -> str:
    conn = open_conn(app.state.db_path)
    try:
        if "source" not in kwargs:
            from anvil.services import human_todo_sources
            kwargs["source"] = next(
                (definition.id
                 for definition in human_todo_sources.sources()
                 if any(shape.key == (kind, object_type, action)
                        for shape in definition.shapes)),
                "task_review")
        todo = human_todos_service.upsert(
            conn, object_type, object_id, action, kind, title=title, **kwargs)
        conn.commit()
        return todo.id
    finally:
        conn.close()


async def _seed_task(client, tid: str) -> None:
    await client.post(f"{API}/tasks", json=task_payload(id=tid),
                      headers=auth_headers())


async def test_list_get_and_filters(client, app):
    await _seed_task(client, "T-HT")
    gate = await _seed_todo(
        app, object_type="task", object_id="T-HT", action="review",
        kind="l1_gate", title="最终评审", task_id="T-HT")
    ops = await _seed_todo(
        app, object_type="run", object_id="R-1", action="repair",
        kind="l3_ops", title="修复孤儿 run")
    notice = await _seed_todo(
        app, object_type="task", object_id="T-HT", action="acknowledge_notice",
        kind="l4_notice", title="通知", task_id="T-HT")

    listed = await client.get(TODOS, headers=human_headers())
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["count"] == 3
    assert {item["id"] for item in body["items"]} == {gate, ops, notice}

    only_ops = await client.get(
        f"{TODOS}?kind=l3_ops", headers=human_headers())
    assert [item["id"] for item in only_ops.json()["items"]] == [ops]

    by_task = await client.get(
        f"{TODOS}?task_id=T-HT&state=open", headers=human_headers())
    assert {item["id"] for item in by_task.json()["items"]} == {gate, notice}

    one = await client.get(f"{TODOS}/{gate}", headers=human_headers())
    assert one.status_code == 200
    assert one.json()["object_type"] == "task"
    assert one.json()["expected_action"] == ""

    missing = await client.get(f"{TODOS}/nope", headers=human_headers())
    assert missing.status_code == 404

    bad = await client.get(f"{TODOS}?kind=bogus", headers=human_headers())
    assert bad.status_code == 400


async def test_read_path_never_materializes_todos(client, app, monkeypatch):
    """GET /human-todos and /inbox must not sync or commit."""
    await _seed_task(client, "T-NOWRITE")

    conn = open_conn(app.state.db_path)
    try:
        before = conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"]
    finally:
        conn.close()

    assert (await client.get(TODOS, headers=human_headers())).status_code == 200
    assert (await client.get(f"{API}/inbox",
                             headers=human_headers())).status_code == 200

    conn = open_conn(app.state.db_path)
    try:
        after = conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"]
    finally:
        conn.close()
    assert after == before


async def test_resolve_only_l3_and_ack_only_l4(client, app):
    ops = await _seed_todo(
        app, object_type="workflow", object_id="W-1", action="repair",
        kind="l3_ops")
    gate = await _seed_todo(
        app, object_type="task", object_id="T-X", action="review",
        kind="l1_gate")
    ask = await _seed_todo(
        app, object_type="mention", object_id="M-1", action="reply",
        kind="l2_request")
    notice = await _seed_todo(
        app, object_type="task", object_id="T-X", action="acknowledge_notice",
        kind="l4_notice")

    l1 = await client.post(f"{TODOS}/{gate}/resolve", json={},
                           headers=human_headers())
    assert l1.status_code == 409
    assert "business action" in l1.json()["detail"]
    l2 = await client.post(f"{TODOS}/{ask}/resolve", json={},
                           headers=human_headers())
    assert l2.status_code == 409
    l4 = await client.post(f"{TODOS}/{notice}/resolve", json={},
                           headers=human_headers())
    assert l4.status_code == 409
    assert "ack" in l4.json()["detail"]

    resolved = await client.post(f"{TODOS}/{ops}/resolve",
                                 json={"note": "fixed"}, headers=human_headers())
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["state"] == "resolved"
    assert resolved.json()["resolved_by"] == "human"

    ack_l1 = await client.post(f"{TODOS}/{gate}/ack", headers=human_headers())
    assert ack_l1.status_code == 409
    acked = await client.post(f"{TODOS}/{notice}/ack", headers=human_headers())
    assert acked.status_code == 200, acked.text
    assert acked.json()["state"] == "resolved"


async def test_dismiss_only_blocker_escalation_todos(client, app):
    blocker = await _seed_todo(
        app, object_type="blocker", object_id="T-HT::-:provider_limit:old",
        action="escalate", kind="l2_request", title="阻塞升级：配额",
        source="blocker_escalation", task_id="T-HT",
        context={"runtime_quota_incident": {"runtime_id": "rt-1"}})
    gate = await _seed_todo(
        app, object_type="task", object_id="T-HT", action="review",
        kind="l1_gate")

    rejected = await client.post(
        f"{TODOS}/{gate}/dismiss", json={}, headers=human_headers())
    assert rejected.status_code == 409

    dismissed = await client.post(
        f"{TODOS}/{blocker}/dismiss", json={"note": "stale card"},
        headers=human_headers())
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["state"] == "resolved"
    assert dismissed.json()["resolved_by"] == "human"


async def test_endpoints_are_human_only(client, app):
    todo = await _seed_todo(
        app, object_type="run", object_id="R-2", action="repair", kind="l3_ops")

    for method, path in (
            ("get", TODOS),
            ("get", f"{TODOS}/{todo}"),
            ("post", f"{TODOS}/{todo}/resolve"),
            ("post", f"{TODOS}/{todo}/dismiss"),
            ("post", f"{TODOS}/{todo}/ack")):
        response = await getattr(client, method)(
            path, headers=auth_headers("pm"),
            **({"json": {}} if method == "post" else {}))
        assert response.status_code == 403, (method, path, response.text)
