"""v1.86.1: one mention delivery row is one reply request.

The reply must settle exactly the request it answers and return to the context
the requester asked from. These tests run through the public API seam.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload,
    task_payload,
)


class _Orch:
    def __init__(self):
        self.pumped = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event, payload or {}))

    def resume_review(self, db_path, run_id, approve):
        return False


@pytest.fixture
async def seeded(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "qa", "dev"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    app.state.orchestrator = _Orch()
    return app.state.orchestrator


async def _task(client, tid: str = "T-REQ") -> None:
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id=tid, assignee="pm"))
    assert r.status_code == 201, r.text


async def _ask(client, tid: str, body: dict, *, sender: str = "pm"):
    r = await client.post(f"{API}/tasks/{tid}/mention",
                          headers=auth_headers(sender), json=body)
    assert r.status_code == 200, r.text
    return r


def _activity(conn, tid: str) -> dict:
    row = conn.execute(
        "SELECT id, payload_json FROM activities WHERE task_id=? "
        "AND kind='mention' ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    assert row is not None
    return {"id": int(row["id"]), "payload": json.loads(row["payload_json"])}


def _request(conn, activity_id: int, role_slug: str = "human") -> dict:
    row = conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=? AND role_slug=?",
        (activity_id, role_slug)).fetchone()
    assert row is not None
    return dict(row)


async def test_reply_request_settles_exactly_one_of_two_open_requests(
        client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "human", "message": "问题一",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}})
    conn = open_conn(app.state.db_path)
    try:
        first = _activity(conn, "T-REQ")
        first_req = _request(conn, first["id"])
    finally:
        conn.close()
    await _ask(client, "T-REQ", {"target": "human", "message": "问题二",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}})

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=human_headers(),
        json={"target": "pm", "message": "选 A", "request_id": first_req["id"]})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        latest = _activity(conn, "T-REQ")
        assert latest["payload"]["request_id"] == first_req["id"]
        assert latest["payload"]["reply_to"] == str(first["id"])
        settled = _request(conn, first["id"])
        assert settled["state"] == "answered"
        assert settled["answered_by_activity_id"] == latest["id"]
        # The sibling request was never answered.
        second_activity = conn.execute(
            "SELECT id FROM activities WHERE task_id='T-REQ' "
            "AND kind='mention' ORDER BY id DESC LIMIT 1 OFFSET 1").fetchone()
        second = _request(conn, int(second_activity["id"]))
        assert second["state"] == "pending"
    finally:
        conn.close()


async def test_reply_without_request_id_does_not_guess_between_open_requests(
        client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "human", "message": "问题一",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}})
    await _ask(client, "T-REQ", {"target": "human", "message": "问题二",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}})

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=human_headers(),
        json={"target": "pm", "message": "都同意"})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        states = [row["state"] for row in conn.execute(
            "SELECT state FROM mention_deliveries "
            "WHERE task_id='T-REQ' AND role_slug='human' "
            "AND reply_required=1 ORDER BY rowid")]
        assert states == ["pending", "pending"]
        audit = conn.execute(
            "SELECT 1 FROM audit WHERE task_id='T-REQ' "
            "AND action='mention.reply.ambiguous'").fetchone()
        assert audit is not None
    finally:
        conn.close()


async def test_request_reply_returns_to_the_asking_slice(client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {
        "target": "human", "message": "S1 的问题", "need_reply": True, "interrupt_hints": {"irreversible": True},
        "slice_id": "S1", "workflow_id": "W1"})
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"])
        assert request["reply_scope"] == "slice"
        assert json.loads(request["target_context_address"])["slice_id"] == "S1"
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=human_headers(),
        json={"target": "pm", "message": "同意", "request_id": request["id"]})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        run = conn.execute(
            "SELECT * FROM runs WHERE task_id='T-REQ' AND role_slug='pm' "
            "AND run_kind='reply' ORDER BY rowid DESC LIMIT 1").fetchone()
        assert run is not None
        address = json.loads(run["target_context_address"])
        assert address["slice_id"] == "S1"
        assert run["reply_scope"] == "slice"
        assert run["reply_to"] == str(request["activity_id"])
    finally:
        conn.close()


async def test_role_reply_settles_the_role_delivery(client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "qa", "message": "请确认接口",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}}, sender="pm")
    conn = open_conn(app.state.db_path)
    try:
        asked = _activity(conn, "T-REQ")
        request = _request(conn, asked["id"], role_slug="qa")
        assert request["state"] == "woken"
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=auth_headers("qa"),
        json={"target": "pm", "message": "确认", "request_id": request["id"]})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        settled = _request(conn, asked["id"], role_slug="qa")
        assert settled["state"] == "answered"
        assert settled["answered_by_activity_id"] is not None
    finally:
        conn.close()


async def test_pending_decision_blocks_a_request_reply_before_writing(
        client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {
        "target": "human", "message": "S1 的问题", "need_reply": True, "interrupt_hints": {"irreversible": True},
        "slice_id": "S1"})
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"])
        conn.execute(
            "INSERT INTO decision_requests (id, task_id, workflow_id, "
            "execution_no, slice_id, questions_json, state, created_at) "
            "VALUES ('D1','T-REQ','W1',1,'S1','[]','pending',?)",
            (now_iso(),))
        conn.commit()
        before = conn.execute(
            "SELECT COUNT(*) FROM activities WHERE task_id='T-REQ' "
            "AND kind='mention'").fetchone()[0]
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=human_headers(),
        json={"target": "pm", "message": "同意", "request_id": request["id"]})
    assert r.status_code == 409, r.text

    conn = open_conn(app.state.db_path)
    try:
        after = conn.execute(
            "SELECT COUNT(*) FROM activities WHERE task_id='T-REQ' "
            "AND kind='mention'").fetchone()[0]
        assert after == before  # nothing half-written
        assert _request(conn, request["activity_id"])["state"] == "pending"
    finally:
        conn.close()


async def test_only_the_request_recipient_can_answer(client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "qa", "message": "请确认接口",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}}, sender="pm")
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"], role_slug="qa")
    finally:
        conn.close()

    # dev was not the recipient of pm's request; it cannot answer as qa.
    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=auth_headers("dev"),
        json={"target": "pm", "message": "冒充答复", "request_id": request["id"]})
    assert r.status_code == 403, r.text

    conn = open_conn(app.state.db_path)
    try:
        assert _request(conn, request["activity_id"], role_slug="qa")[
            "state"] == "woken"
    finally:
        conn.close()


async def test_reply_must_address_the_request_author(client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "qa", "message": "请确认接口",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}}, sender="pm")
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"], role_slug="qa")
    finally:
        conn.close()

    # qa answering someone other than the author (pm) is rejected.
    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=auth_headers("qa"),
        json={"target": "dev", "message": "答复错人", "request_id": request["id"]})
    assert r.status_code == 400, r.text
    conn = open_conn(app.state.db_path)
    try:
        assert _request(conn, request["activity_id"], role_slug="qa")[
            "state"] == "woken"
    finally:
        conn.close()


async def test_unique_legacy_reply_settles_the_only_open_request(
        client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {"target": "human", "message": "只有一个问题",
                                 "need_reply": True, "interrupt_hints": {"irreversible": True}})
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"])
    finally:
        conn.close()

    # Legacy clients do not send request_id; a unique open request is safe.
    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=human_headers(),
        json={"target": "pm", "message": "同意"})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        assert _request(conn, request["activity_id"])["state"] == "answered"
    finally:
        conn.close()


async def test_multi_at_role_reply_keeps_the_human_request_open(
        client, app, seeded):
    await _task(client)
    await _ask(client, "T-REQ", {
        "mentions": ["human", "qa"], "message": "请会签", "need_reply": True, "interrupt_hints": {"irreversible": True}})
    conn = open_conn(app.state.db_path)
    try:
        asked = _activity(conn, "T-REQ")
        human_request = _request(conn, asked["id"], role_slug="human")
        qa_request = _request(conn, asked["id"], role_slug="qa")
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-REQ/mention", headers=auth_headers("qa"),
        json={"target": "pm", "message": "qa 同意", "request_id":
              qa_request["id"]})
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        assert _request(conn, asked["id"], role_slug="qa")["state"] == "answered"
        assert _request(conn, asked["id"], role_slug="human")["state"] == "pending"
        assert human_request["id"] != qa_request["id"]
    finally:
        conn.close()


@pytest.mark.parametrize("explicit", [True, False])
async def test_denied_request_reply_leaves_no_plain_outbox_delivery(
        client, app, seeded, explicit, monkeypatch):
    """A rejected slice reply cannot later wake a different task context."""
    from anvil import config
    from anvil.services import governance, mentions, runs

    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    await _task(client)
    await _task(client, "T-BUSY")
    await _ask(client, "T-REQ", {
        "target": "human", "message": "S1 的问题", "need_reply": True,
        "interrupt_hints": {"irreversible": True}, "slice_id": "S1"})
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"])
        governance.update_limits(conn, max_parallel_system=1)
        busy = runs.create_run(conn, "dev", "T-BUSY")
        assert busy["status"] == "created"
        body = {"target": "pm", "message": "同意"}
        if explicit:
            body["request_id"] = request["id"]
        denied = await client.post(
            f"{API}/tasks/T-REQ/mention", headers=human_headers(), json=body)
        assert denied.status_code == 409, denied.text
        assert "concurrency limit" in denied.text
        assert _activity(conn, "T-REQ")["id"] == request["activity_id"]
        assert _request(conn, request["activity_id"])["state"] == "pending"
        assert runs.set_status(conn, busy["id"], "abandoned",
                               from_statuses=("created",))
        assert mentions.process_due(conn, orchestrator=seeded)["attempted"] == 0
        assert not seeded.pumped

        retried = await client.post(
            f"{API}/tasks/T-REQ/mention", headers=human_headers(), json=body)
        assert retried.status_code == 200, retried.text
        reply = _activity(conn, "T-REQ")
        assert reply["payload"]["request_id"] == request["id"]
        assert _request(conn, request["activity_id"])["answered_by_activity_id"] == reply["id"]
        assert _request(conn, reply["id"], "pm")["state"] == "woken"
        [run] = conn.execute("SELECT * FROM runs WHERE task_id='T-REQ'").fetchall()
        assert json.loads(run["target_context_address"])["slice_id"] == "S1"
        assert run["reply_to"] == str(request["activity_id"])
        assert seeded.pumped == [(run["id"], "wake", {})]
    finally:
        conn.close()


async def test_request_reply_failed_settlement_rolls_back_before_pump(
        client, app, seeded, monkeypatch):
    from anvil import config
    from anvil.services import mentions

    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    await _task(client)
    await _ask(client, "T-REQ", {
        "target": "human", "message": "请确认", "need_reply": True,
        "interrupt_hints": {"irreversible": True}})
    conn = open_conn(app.state.db_path)
    try:
        request = _request(conn, _activity(conn, "T-REQ")["id"])
        # Simulate a request that ceased to be open between the initial read
        # and the transactional check at settlement.
        monkeypatch.setattr(mentions, "settle_request", lambda *a, **kw: None)
        reply = await client.post(
            f"{API}/tasks/T-REQ/mention", headers=human_headers(),
            json={"target": "pm", "message": "同意", "request_id": request["id"]})
        assert reply.status_code == 409, reply.text
        assert _activity(conn, "T-REQ")["id"] == request["activity_id"]
        assert not conn.execute("SELECT 1 FROM runs WHERE task_id='T-REQ'").fetchone()
        assert not conn.execute(
            "SELECT 1 FROM context_slots WHERE task_id='T-REQ' AND scope='reply'").fetchone()
        assert not seeded.pumped
    finally:
        conn.close()
