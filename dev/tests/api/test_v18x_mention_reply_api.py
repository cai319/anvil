"""v1.8x #225: Mention / Reply Run HTTP API.

Covers Slice-, Cycle- and Task-scoped replies, the canonical
``POST /mentions/{id}/reply`` endpoint, authorization rejection without
fallback, and confirms the legacy ``POST /tasks/{tid}/mention`` path still
creates ordinary runs.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import context_preflight, session_slots  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
)


class _Orch:
    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event))

    def resume_review(self, *args, **kwargs):
        return False


@pytest.fixture
async def seeded(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("dev", "qa"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    app.state.orchestrator = _Orch()
    return app.state.orchestrator


async def _setup(client, app, tid: str) -> dict:
    r = await client.post(f"{API}/tasks", json=task_payload(id=tid, assignee="dev"),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, tid, {
            "steps": [{"id": "S1", "title": "slice", "role": "dev",
                       "acceptance": ["ok"]}]})
        conn.commit()
        return {"workflow_id": wf["id"]}
    finally:
        conn.close()


def _run_rows(app, task_id):
    conn = open_conn(app.state.db_path)
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM runs WHERE task_id=? ORDER BY started_at", (task_id,))]
    finally:
        conn.close()


async def test_legacy_mention_still_creates_ordinary_run(client, app, seeded):
    await _setup(client, app, "T-LEGACY")
    r = await client.post(
        f"{API}/tasks/T-LEGACY/mention", headers=auth_headers("dev"),
        json={"target": "dev", "message": "普通提及"})
    assert r.status_code == 200, r.text
    runs = _run_rows(app, "T-LEGACY")
    assert len(runs) == 1
    assert runs[0]["run_kind"] == "work"
    assert runs[0]["reply_scope"] == "mention"
    assert runs[0]["message"] == "普通提及"
    conn = open_conn(app.state.db_path)
    try:
        assert context_preflight.preflight_run(conn, runs[0]["id"])["ok"]
    finally:
        conn.close()


async def test_slice_scoped_reply_records_addresses_and_pumps(client, app, seeded):
    info = await _setup(client, app, "T-SLICE")
    conn = open_conn(app.state.db_path)
    try:
        session_slots.bind(
            conn, role_slug="dev", task_id="T-SLICE",
            workflow_id=info["workflow_id"], slice_id="S1", stage="work",
            session_id="sess-work", runtime_id="rt", cwd="/tmp/ws",
            model_id="m")
        conn.commit()
    finally:
        conn.close()

    target = {"task_id": "T-SLICE", "workflow_id": info["workflow_id"],
              "slice_id": "S1", "stage": "work"}
    r = await client.post(
        f"{API}/tasks/T-SLICE/replies", headers=auth_headers("dev"),
        json={"target": "dev", "message": "请补充复现步骤",
              "reply_scope": "slice", "reply_to": "M-1",
              "target_address": target})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run_kind"] == "reply"
    assert body["reply_scope"] == "slice"
    assert body["target_role_slug"] == "dev"
    assert body["queued"] is False and body["temporary"] is False
    assert body["target_context_address"] == target
    run = _run_rows(app, "T-SLICE")[0]
    assert run["id"] == body["run_id"]
    assert run["step_id"] is None
    assert seeded.pumped == [(body["run_id"], "wake")]


async def test_busy_target_reply_is_queued(client, app, seeded):
    info = await _setup(client, app, "T-BUSY")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, stage, started_at) VALUES ('WORK-BUSY','dev','T-BUSY',"
            "'running',?,'S1','work',?)", (info["workflow_id"], now_iso()))
        conn.commit()
    finally:
        conn.close()

    target = {"task_id": "T-BUSY", "workflow_id": info["workflow_id"],
              "slice_id": "S1", "stage": "work"}
    r = await client.post(
        f"{API}/tasks/T-BUSY/replies", headers=auth_headers("dev"),
        json={"target": "dev", "message": "忙时排队", "reply_scope": "slice",
              "target_address": target})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["queued"] is True
    assert body["status"] == "created"

    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM context_slots WHERE reply_run_id=?",
            (body["run_id"],)).fetchone()["n"] == 0
        work = conn.execute(
            "SELECT status FROM runs WHERE id='WORK-BUSY'").fetchone()
        assert work["status"] == "running"
    finally:
        conn.close()
    # Queued in the same target's delivery queue, not redirected elsewhere.
    assert seeded.pumped == [(body["run_id"], "wake")]


async def test_unauthorized_target_is_rejected_without_fallback(client, app, seeded):
    info = await _setup(client, app, "T-DENY")
    r = await client.post(
        f"{API}/tasks/T-DENY/replies", headers=auth_headers("dev"),
        json={"target": "qa", "message": "越权回复", "reply_scope": "slice",
              "target_address": {"task_id": "T-DENY",
                                 "workflow_id": info["workflow_id"],
                                 "slice_id": "S1", "stage": "work"},
              "allow_temporary": True})
    assert r.status_code == 403, r.text
    assert _run_rows(app, "T-DENY") == []
    assert seeded.pumped == []


async def test_task_scoped_temporary_reply_has_no_slice(client, app, seeded):
    await _setup(client, app, "T-TASK")
    r = await client.post(
        f"{API}/tasks/T-TASK/replies", headers=auth_headers("dev"),
        json={"target": "dev", "message": "任务级回复", "reply_scope": "task",
              "target_address": {"task_id": "T-TASK"}, "allow_temporary": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply_scope"] == "task"
    assert body["temporary"] is True
    target = body["target_context_address"]
    assert "slice_id" not in target and "cycle_id" not in target


async def test_cycle_scoped_reply_records_cycle_coordinates(client, app, seeded):
    info = await _setup(client, app, "T-CYCLE")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
            "title, state, split_plan_id, created_at) "
            "VALUES ('C1',?,'L1','C1','cycle','published','P1',?)",
            (info["workflow_id"], now_iso()))
        conn.commit()
    finally:
        conn.close()

    target = {"task_id": "T-CYCLE", "workflow_id": info["workflow_id"],
              "loop_item_id": "L1", "cycle_id": "C1"}
    r = await client.post(
        f"{API}/tasks/T-CYCLE/replies", headers=auth_headers("dev"),
        json={"target": "dev", "message": "cycle 回复", "reply_scope": "cycle",
              "target_address": target, "allow_temporary": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply_scope"] == "cycle"
    assert body["target_context_address"]["cycle_id"] == "C1"


async def test_canonical_mention_reply_endpoint(client, app, seeded):
    info = await _setup(client, app, "T-MENTION-ID")
    conn = open_conn(app.state.db_path)
    try:
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES ('T-MENTION-ID','dev','mention',?,?)",
            (json.dumps({"target": "dev", "message": "请看一下"}), now_iso()))
        mention_id = str(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    target = {"task_id": "T-MENTION-ID", "workflow_id": info["workflow_id"],
              "slice_id": "S1", "stage": "work"}
    r = await client.post(
        f"{API}/mentions/{mention_id}/reply", headers=auth_headers("dev"),
        json={"reply_scope": "slice", "target_address": target,
              "allow_temporary": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply_to"] == mention_id
    assert body["target_role_slug"] == "dev"
    assert body["run_kind"] == "reply"
