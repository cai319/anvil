"""v1.8x #235: knowledge/memory stays task-scoped.

The spec's Out of Scope section keeps knowledge/memory task-scoped for v1.8x:
cycle/slice-specific knowledge is not a new store, it flows through Cycle Entry
Materials and the published Working Set. These tests pin the visibility
projection and assert that no cycle/slice scope or store appears.
"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import knowledge, memory
from anvil.util import now_iso


@pytest.fixture
def env(tmp_path, monkeypatch):
    agents = tmp_path / "agents"
    (agents / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "scope.db"))
    now = now_iso()
    for tid, title in (("TA", "Auth JWT audit"), ("TB", "Admin JWT console")):
        conn.execute(
            "INSERT INTO tasks (id,title,status,tags_json,repo,created_at,updated_at) "
            "VALUES (?,?,'in_progress','[\"jwt\"]','openssl',?,?)",
            (tid, title, now, now))
    conn.commit()
    yield conn
    conn.close()


def test_decision_records_cycle_slice_scope_is_out_of_scope():
    """The out-of-scope decision is recorded next to the scope contract."""
    decision = knowledge.KNOWLEDGE_SCOPE_DECISION
    assert "task-scoped" in decision
    assert "cycle" in decision and "slice" in decision
    assert "materials" in decision and "Working Set" in decision


def test_note_scopes_have_no_cycle_or_slice_store(env):
    """Regression: scope vocabulary and tables are unchanged; no new store."""
    conn = env
    assert knowledge.NOTE_SCOPES == {"task", "role", "unclassified"}
    assert "cycle" not in knowledge.NOTE_SCOPES
    assert "slice" not in knowledge.NOTE_SCOPES
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert not {
        name for name in tables
        if "knowledge" in name and ("cycle" in name or "slice" in name)
    }


def test_visibility_is_derived_from_scope(env):
    """task-scoped knowledge is task-visible; role knowledge is role-private."""
    conn = env
    task_note = memory.write_note(
        conn, "dev", "knowledge/TA/decision.md", "TAVISJWT strict",
        kind="decision", scope="task", task_id="TA")
    role_note = memory.write_note(
        conn, "dev", "vulns/jwt.md", "ROLEVISJWT confusion",
        kind="vulnerability_pattern", scope="role", tags=["jwt"])

    assert knowledge.visibility_for_scope("task") == "task"
    assert knowledge.visibility_for_scope("role") == "private"
    assert knowledge.visibility_for_scope("unclassified") == "private"
    assert knowledge.visibility_for_scope(None) == "private"
    assert task_note["visibility"] == "task"
    assert role_note["visibility"] == "private"

    hits = knowledge.search_knowledge(
        conn, "dev", "TAVISJWT", task_id="TA", scope="task")
    assert hits and hits[0]["visibility"] == "task"
    got = knowledge.get_knowledge(
        conn, "dev", task_note["id"], task_id="TA")
    assert got is not None and got["visibility"] == "task"


def test_notes_carry_cycle_coordinates_without_cross_cycle_leak(env):
    """Cycle coordinates are stored on the row and bound at read time."""
    conn = env
    snap = memory.write_note(
        conn, "dev", "knowledge/TA/cycle-c1.md", "CYCLEC1SNAP strict",
        kind="task_snapshot", scope="task", task_id="TA", slice_key="C1")
    assert snap["cycle_key"] == "C1"

    same = knowledge.latest_task_snapshot(conn, "dev", "TA", slice_key="C1")
    assert same is not None and same["cycle_key"] == "C1"
    # A snapshot tagged for cycle C1 must not enter another cycle's context.
    assert knowledge.latest_task_snapshot(conn, "dev", "TA", slice_key="C2") is None

    wide = memory.write_note(
        conn, "dev", "knowledge/TA/task-wide.md", "TASKWIDESNAP strict",
        kind="task_snapshot", scope="task", task_id="TA")
    assert wide["cycle_key"] is None
    # Task-wide snapshots stay visible to every cycle of the same task.
    other = knowledge.latest_task_snapshot(conn, "dev", "TA", slice_key="C2")
    assert other is not None and other["id"] == wide["id"]


def test_cycle_scoped_write_cannot_create_a_new_scope(env):
    """Unknown/cycle/slice scopes are coerced to unclassified, never stored."""
    conn = env
    note = memory.write_note(
        conn, "dev", "notes/cycle-raw.md", "RAWCYCLE no store",
        kind="note", scope="cycle", task_id="TA")
    assert note["scope"] == "unclassified"
    assert note["visibility"] == "private"
    assert note["task_id"] is None
    # Not auto-injected into the task or the global knowledge projection.
    assert knowledge.search_knowledge(
        conn, "dev", "RAWCYCLE", task_id="TA", scope="task") == []
    assert knowledge.search_knowledge(conn, "dev", "RAWCYCLE") == []


def test_appended_memory_is_role_private(env):
    """Appended memory is role-scoped/private, not task- or cycle-scoped."""
    conn = env
    result = memory.append_memory(
        conn, "dev", "MEMORYVISJWT always verify algorithm allowlist",
        practice_task_id="TA")
    assert result["scope"] == "role"
    assert result["visibility"] == "private"
    assert result["cycle_key"] is None


async def test_api_note_visibility_cycle_key_and_task_isolation(client, app):
    """API read model exposes visibility/cycle_key and rejects cycle scope."""
    from tests.conftest import API, auth_headers, human_headers, task_payload
    from anvil.db import open_conn
    from anvil.services import roles as roles_service

    conn = open_conn(app.state.db_path)
    try:
        roles_service.create(
            conn, slug="qa-role", display_name="qa", definition={})
    finally:
        conn.close()

    for tid in ("TA", "TB"):
        created_task = await client.post(
            f"{API}/tasks", json=task_payload(id_=tid), headers=human_headers())
        assert created_task.status_code == 201
        patched = await client.patch(
            f"{API}/tasks/{tid}", json={"assignee": "qa-role"},
            headers=human_headers())
        assert patched.status_code == 200

    created = await client.post(
        f"{API}/me/notes",
        json={
            "path": "knowledge/TA/decision.md", "content": "APIVISJWT strict",
            "kind": "decision", "scope": "task", "task_id": "TA",
            "cycle_id": "C1",
        },
        headers=auth_headers())
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["visibility"] == "task"
    assert body["cycle_key"] == "C1"

    # Cycle/slice are not knowledge scopes: rejected at the boundary.
    for scope in ("cycle", "slice"):
        bad = await client.post(
            f"{API}/me/notes",
            json={"path": "x.md", "content": "x", "scope": scope},
            headers=auth_headers())
        assert bad.status_code == 422

    # Task-scoped note does not leak into another task's visibility projection.
    other = await client.get(
        f"{API}/me/knowledge/search",
        params={"q": "APIVISJWT", "task_id": "TB"},
        headers=auth_headers())
    assert other.status_code == 200
    assert body["id"] not in {hit["id"] for hit in other.json()["results"]}
