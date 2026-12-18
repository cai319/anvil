"""#468: read-only invariant audit API."""
from __future__ import annotations

import sqlite3

import pytest

from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers

NOW = "2026-01-01T00:00:00+00:00"


def _seed(app, *, violation: bool = False, workflow_id: str = "W-INV",
          task_id: str = "T-INV") -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, scope_paths_json, "
            "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (task_id, "invariant task", "in_progress", "[]", "[]", NOW, NOW))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (workflow_id, task_id, "{}", "running", NOW, NOW))
        conn.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            "slice_kind, title, role_slug, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"wfs-{workflow_id}-S1", workflow_id, "S1", "S1", "flat",
             "slice", "dev", "failed" if violation else "approved",
             NOW, NOW))
        conn.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            "slice_kind, title, role_slug, depends_on_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"wfs-{workflow_id}-S2", workflow_id, "S2", "S2", "flat",
             "slice", "dev", '["S1"]', "pending" if violation else "pending",
             NOW, NOW))
        if violation:
            conn.execute(
                "INSERT INTO runs (id, role_slug, task_id, workflow_id, "
                "step_id, status, run_kind, started_at) VALUES "
                "('R-A','dev',?,?,?,'running','work',?)",
                (task_id, workflow_id, "S1", NOW))
            conn.execute(
                "INSERT INTO runs (id, role_slug, task_id, workflow_id, "
                "step_id, status, run_kind, started_at) VALUES "
                "('R-B','dev',?,?,?,'running','work',?)",
                (task_id, workflow_id, "S1", NOW))
        conn.commit()
    finally:
        conn.close()


def _tables_snapshot(app) -> dict:
    conn = sqlite3.connect(app.state.db_path)
    try:
        out = {}
        for table in (
                "tasks", "workflows", "workflow_slices", "runs",
                "human_todos", "audit", "events"):
            try:
                rows = conn.execute(
                    f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            except sqlite3.OperationalError:
                rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
            out[table] = [tuple(row) for row in rows]
        return out
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_system_invariants_returns_clean_read_model(client, app):
    _seed(app, violation=False)
    response = await client.get(
        f"{API}/system/invariants", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["violations"] == []
    assert body["counts"]["failed_closure_pending"] == 0
    assert body["audited"]["workflows"] == 1
    assert body["filters"] == {"workflow_id": None, "task_id": None}


@pytest.mark.asyncio
async def test_system_invariants_reports_violating_objects_and_reasons(
        client, app):
    _seed(app, violation=True)
    response = await client.get(
        f"{API}/system/invariants", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["total"] == len(body["violations"])
    assert body["counts"]["slice_concurrent_attempts"] == 1
    assert body["counts"]["failed_closure_pending"] == 1
    concurrent = next(
        v for v in body["violations"]
        if v["invariant"] == "slice_concurrent_attempts")
    assert concurrent["object_type"] == "slice"
    assert concurrent["object_id"] == "S1"
    assert concurrent["workflow_id"] == "W-INV"
    assert concurrent["task_id"] == "T-INV"
    assert concurrent["reason"]
    assert concurrent["evidence"]["attempt_ids"] == ["R-A", "R-B"]
    closure = next(
        v for v in body["violations"]
        if v["invariant"] == "failed_closure_pending")
    assert closure["object_id"] == "S2"
    assert "S1" in closure["reason"]


@pytest.mark.asyncio
async def test_system_invariants_is_read_only(client, app):
    _seed(app, violation=True)
    before = _tables_snapshot(app)

    response = await client.get(
        f"{API}/system/invariants", headers=human_headers())

    assert response.status_code == 200, response.text
    assert _tables_snapshot(app) == before


@pytest.mark.asyncio
async def test_system_invariants_filters_by_workflow_and_task(client, app):
    _seed(app, violation=True, workflow_id="W-A", task_id="T-A")
    _seed(app, violation=False, workflow_id="W-B", task_id="T-B")

    by_workflow = await client.get(
        f"{API}/system/invariants", params={"workflow_id": "W-A"},
        headers=human_headers())
    assert by_workflow.status_code == 200, by_workflow.text
    body = by_workflow.json()
    assert body["filters"] == {"workflow_id": "W-A", "task_id": None}
    assert {v["workflow_id"] for v in body["violations"]} == {"W-A"}

    by_task = await client.get(
        f"{API}/system/invariants", params={"task_id": "T-B"},
        headers=human_headers())
    assert by_task.status_code == 200, by_task.text
    assert by_task.json()["ok"] is True

    missing = await client.get(
        f"{API}/system/invariants", params={"workflow_id": "W-NOPE"},
        headers=human_headers())
    assert missing.status_code == 200, missing.text
    assert missing.json()["ok"] is True
    assert missing.json()["audited"]["workflows"] == 0


@pytest.mark.asyncio
async def test_system_invariants_is_human_only(client, app):
    _seed(app, violation=True)
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at) "
            "VALUES ('tok-agent-inv','worker','T-INV',?)", (now_iso(),))
        conn.commit()
    finally:
        conn.close()

    denied = await client.get(
        f"{API}/system/invariants",
        headers={"X-Anvil-Session": "tok-agent-inv"})
    assert denied.status_code == 403, denied.text

    allowed = await client.get(
        f"{API}/system/invariants", headers=human_headers())
    assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
async def test_system_invariants_response_is_typed(client, app):
    spec = app.openapi()
    operation = spec["paths"][f"{API}/system/invariants"]["get"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    ref = schema["$ref"]
    assert ref.rsplit("/", 1)[-1] == "InvariantAuditOut"
    component = spec["components"]["schemas"]["InvariantAuditOut"]
    assert {"ok", "checked_at", "counts", "violations", "audited"} <= set(
        component["properties"])
