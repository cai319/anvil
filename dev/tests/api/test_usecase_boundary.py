"""Ticket #486: thin HTTP adapters, typed request models, unified errors.

These tests drive the public HTTP/OpenAPI seams:

- every non-2xx JSON error keeps the legacy ``detail`` payload and adds a
  machine-readable ``error`` envelope with stable code + actionable message;
- core task/workflow/HITL mutations declare typed request models instead of
  untyped ``additionalProperties`` body objects;
- extra/legacy request fields remain accepted (additive compatibility).
"""
from __future__ import annotations

import httpx
import pytest

from anvil.db import open_conn
from tests.api.conftest import agent_headers
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload,
    task_payload,
)

pytestmark = pytest.mark.usefixtures("client")


def _assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    error = body.get("error")
    assert isinstance(error, dict), body
    assert error["code"] == code, body
    assert isinstance(error["message"], str) and error["message"].strip(), body
    assert isinstance(error["action"], str) and error["action"].strip(), body
    assert error["status"] == status, body
    assert "detail" in body, body
    return body


async def _seed_roles(client, *slugs: str) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=human_headers())
    for slug in slugs:
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=human_headers())
        assert r.status_code in (200, 201), r.text


async def _create_task(client, tid: str = "T-UC", **kw) -> dict:
    payload = {**task_payload(id_=tid), **kw}
    r = await client.post(f"{API}/tasks", json=payload,
                          headers=human_headers())
    assert r.status_code == 201, r.text
    return r.json()


async def test_error_envelope_is_consistent_across_statuses(
        client, app, monkeypatch):
    await _seed_roles(client, "pm")
    await _create_task(client, "T-UC-ERR")

    # 401 from the auth middleware (real-token mode).
    monkeypatch.delenv("ANVIL_TEST_AUTH", raising=False)
    app_factory = pytest.importorskip("anvil.main")
    real_app = app_factory.create_app({
        "db_url": f"sqlite+aiosqlite:///{app.state.db_path}",
        "test_auth": False,
    })
    transport = httpx.ASGITransport(app=real_app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport,
                                 base_url="http://test") as real_client:
        unauthorized = await real_client.get(f"{API}/tasks")
    body = _assert_error(unauthorized, 401, "unauthorized")
    assert body["detail"] == "missing X-Anvil-Session"

    # 403: agent identity on a human-only endpoint.
    agent = agent_headers(app, "pm", "uc-agent-token")
    forbidden = await client.patch(
        f"{API}/tasks/T-UC-ERR", json={"title": "nope"}, headers=agent)
    body = _assert_error(forbidden, 403, "forbidden")
    assert "human" in body["detail"]

    # 404: missing resource, legacy detail preserved.
    missing = await client.get(f"{API}/tasks/NOPE", headers=human_headers())
    body = _assert_error(missing, 404, "not_found")
    assert body["detail"] == "task not found"

    # 409: state conflict with actionable envelope.
    conflict = await client.post(
        f"{API}/tasks/T-UC-ERR/review", json={"approve": True},
        headers=human_headers())
    body = _assert_error(conflict, 409, "conflict")
    assert "review" in str(body["detail"])


async def test_request_validation_returns_unified_envelope(client):
    await _seed_roles(client, "pm")
    response = await client.post(
        f"{API}/board/drafts/approve", json={"draft_ids": "not-a-list"},
        headers=human_headers())
    body = _assert_error(response, 422, "validation_error")
    assert isinstance(body["detail"], list)
    assert body["error"]["details"]
    assert body["detail"] == body["error"]["details"]


async def test_untyped_dict_bodies_are_replaced_by_typed_models(app):
    spec = app.openapi()

    typed = [
        ("/api/v1/board/decompose", "post", "BoardDecomposeIn"),
        ("/api/v1/board/drafts", "post", "BoardDraftCreateIn"),
        ("/api/v1/board/drafts/approve", "post", "BoardApproveIn"),
        ("/api/v1/board/drafts/reject", "post", "BoardRejectIn"),
        ("/api/v1/inbox/ack", "post", "InboxAckIn"),
        ("/api/v1/human-todos/{todo_id}/resolve", "post",
         "HumanTodoResolveIn"),
        ("/api/v1/human-todos/{todo_id}/dismiss", "post",
         "HumanTodoDismissIn"),
        ("/api/v1/tasks/{tid}/mention", "post", "MentionIn"),
        ("/api/v1/tasks/{tid}/assign", "post", "TaskAssignIn"),
        ("/api/v1/tasks/{tid}/assign-existing", "post",
         "TaskAssignExistingIn"),
        ("/api/v1/tasks/{tid}/dispatches", "post", "DispatchCreateIn"),
        ("/api/v1/tasks/{tid}/clarification/confirm", "post",
         "ClarificationConfirmIn"),
        ("/api/v1/workflows/{wid}/steps/{sid}/submit", "post",
         "StepSubmitIn"),
        ("/api/v1/workflows/{wid}/steps/{sid}/decide", "post",
         "StepDecideIn"),
        ("/api/v1/workflows/{wid}/steps/{sid}/review", "post",
         "StepReviewIn"),
        ("/api/v1/workflows/{wid}/steps/{sid}/retry", "post", None),
        ("/api/v1/operations/workflows/{wid}/pause", "post",
         "OperationActionIn"),
    ]
    for path, method, model in typed:
        operation = spec["paths"][path][method]
        if model is None:
            continue
        schema = operation["requestBody"]["content"]["application/json"][
            "schema"]
        ref = schema.get("$ref")
        if ref is None and "anyOf" in schema:
            ref = next((item.get("$ref") for item in schema["anyOf"]
                        if "$ref" in item), None)
        assert ref == f"#/components/schemas/{model}", (path, schema)


async def test_core_mutations_reject_wrongly_typed_fields(client, app):
    await _seed_roles(client, "pm")
    await _create_task(client, "T-UC-TYPE", assignees=["pm"])

    bad_list = await client.post(
        f"{API}/tasks/T-UC-TYPE/assign", json={"roles": "pm"},
        headers=human_headers())
    _assert_error(bad_list, 422, "validation_error")

    bad_text = await client.post(
        f"{API}/tasks/T-UC-TYPE/mention", json={"message": {"text": "x"}},
        headers=human_headers())
    _assert_error(bad_text, 422, "validation_error")


async def test_unknown_extra_fields_stay_accepted_for_compatibility(client, app):
    await _seed_roles(client, "pm")
    await _create_task(client, "T-UC-EXTRA", assignees=["pm"])
    response = await client.post(
        f"{API}/tasks/T-UC-EXTRA/assign",
        json={"roles": ["pm"], "legacy_future_field": {"ok": True}},
        headers=human_headers())
    assert response.status_code == 200, response.text
    assert response.json()["assignees"] == ["pm"]


async def test_board_approval_permission_and_audit_preserved(client, app):
    await _seed_roles(client, "pm")
    await _create_task(client, "T-UC-AUDIT", assignees=["pm"])
    created = await client.post(
        f"{API}/board/drafts", headers=auth_headers("pm"), json={
            "goal": "audit",
            "source_task": "T-UC-AUDIT",
            "kind": "workflow",
            "tree": {"steps": [
                {"id": "S1", "title": "plan", "role": "pm", "depends_on": []},
            ]},
        })
    assert created.status_code == 201, created.text
    draft_id = created.json()["id"]

    denied = await client.post(
        f"{API}/board/drafts/approve", json={"draft_ids": [draft_id]},
        headers=agent_headers(app, "pm", "uc-board-agent"))
    _assert_error(denied, 403, "forbidden")

    approved = await client.post(
        f"{API}/board/drafts/approve", json={"draft_ids": [draft_id]},
        headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["landed"] == [draft_id]

    # Legacy audit projection stays intact after moving orchestration.
    audit = await client.get(f"{API}/audit", params={"action": "board.approve"},
                             headers=human_headers())
    assert audit.status_code == 200, audit.text
    assert any(row["task_id"] == "T-UC-AUDIT" for row in audit.json())

    # Re-approving the same (now terminal) draft is a consistent conflict.
    again = await client.post(
        f"{API}/board/drafts/approve", json={"draft_ids": [draft_id]},
        headers=human_headers())
    body = _assert_error(again, 409, "conflict")
    assert "pending" in str(body["detail"])


async def test_use_case_layer_owns_audit_and_permissions(client, app):
    from anvil.services.use_cases import hitl
    from anvil.services.use_cases.errors import Forbidden
    from anvil.services.use_cases.principal import Principal

    conn = open_conn(app.state.db_path)
    try:
        with pytest.raises(Forbidden):
            hitl.require_human(
                Principal(role="pm"), "board draft approval")
    finally:
        conn.close()
