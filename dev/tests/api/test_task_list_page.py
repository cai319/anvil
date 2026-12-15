"""#449: paginated compact task list, filters, projection and history window."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import open_conn
from tests.conftest import API, human_headers

pytestmark = [pytest.mark.usefixtures("client")]

BASE = datetime(2026, 3, 1, tzinfo=timezone.utc)
HEAVY_KEYS = (
    "description", "intent_brief", "scope_paths", "acceptance",
    "knowledge_repos", "plan_seed", "knowledge_mode", "base_branch",
    "task_workspace", "reviewer_roles", "board_reviewer_roles",
)


def _ts(seconds: int) -> str:
    return (BASE + timedelta(seconds=seconds)).isoformat()


def _seed_task(conn, tid: str, *, status: str = "todo", created: int = 0,
               workspace_id: str | None = None, assignee: str = "dev",
               type_: str = "feature", tag: str = "backend",
               archived_at: str | None = None, planner: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, type, status, priority, tags_json, "
        "repo, knowledge_mode, base_branch, scope_paths_json, "
        "knowledge_repos_locked, description, acceptance_json, workflow_weight, "
        "assignee, planner, lease_expires_at, claimed_at, created_by, "
        "parent_id, parent_step_id, due_at, created_at, updated_at, "
        "archived_at, issue_board_enabled, workspace_id) "
        "VALUES (:id, :title, :type, :status, 2, :tags, 'main', 'auto', "
        "'main', :scope, 0, :description, :acceptance, 'standard', "
        ":assignee, :planner, :ts, :ts, 'human', NULL, NULL, NULL, :ts, :ts, "
        ":archived_at, 1, :workspace_id)",
        {"id": tid, "title": f"任务 {tid}", "type": type_, "status": status,
         "tags": json.dumps([tag]), "scope": json.dumps(["src/**"]),
         "description": "long-description-" * 20,
         "acceptance": json.dumps(["acceptance"]), "assignee": assignee,
         "planner": planner, "ts": _ts(created),
         "archived_at": archived_at, "workspace_id": workspace_id})
    conn.execute(
        "INSERT INTO task_deps (task_id, depends_on) VALUES (?,?)",
        (tid, f"DEP-{tid}"))
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES (?,?,?)", (tid, assignee, _ts(created)))
    conn.execute(
        "INSERT INTO task_role_claims (task_id, role_slug, status, "
        "claimed_at, lease_expires_at, updated_at) VALUES (?,?,?,?,?,?)",
        (tid, assignee, "pending", _ts(created), _ts(created), _ts(created)))


def _conn(app):
    return open_conn(app.state.db_path)


async def _walk_page(client, params: dict) -> tuple[list[dict], list[dict]]:
    items: list[dict] = []
    pages: list[dict] = []
    cursor = None
    for _ in range(50):
        query = dict(params)
        if cursor:
            query["cursor"] = cursor
        resp = await client.get(
            f"{API}/tasks/page", params=query, headers=human_headers())
        assert resp.status_code == 200, resp.text
        page = resp.json()
        pages.append(page)
        items.extend(page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"] and page["next_cursor"] != cursor
        cursor = page["next_cursor"]
    else:  # pragma: no cover - defensive
        raise AssertionError("task list pagination did not terminate")
    return items, pages


async def test_task_list_page_defaults_to_active_window_and_walks_cursor(
        client, app):
    conn = _conn(app)
    try:
        conn.execute(
            "INSERT INTO workspaces (id, name, repo, created_at, updated_at) "
            "VALUES (?,?,?,?,?)", ("W-1", "频道一", "repo-1", _ts(0), _ts(0)))
        # Active window (tie on created_at proves the id DESC tie-breaker).
        _seed_task(conn, "T-A1", status="todo", created=10, workspace_id="W-1")
        _seed_task(conn, "T-A2", status="in_progress", created=20,
                   workspace_id="W-1")
        _seed_task(conn, "T-A3", status="in_review", created=30)
        _seed_task(conn, "T-A4", status="todo", created=30)
        # History and archive must not crowd the default active window.
        _seed_task(conn, "T-H1", status="done", created=40)
        _seed_task(conn, "T-H2", status="closed", created=35)
        _seed_task(conn, "T-AR", status="done", created=50,
                   archived_at=_ts(55))
        conn.commit()
    finally:
        conn.close()

    resp = await client.get(
        f"{API}/tasks/page", params={"limit": 2}, headers=human_headers())
    assert resp.status_code == 200, resp.text
    first = resp.json()
    assert first["total"] == 4
    assert first["has_more"] is True and first["next_cursor"]
    assert [t["id"] for t in first["items"]] == ["T-A4", "T-A3"]
    for item in first["items"]:
        for key in HEAVY_KEYS:
            assert key not in item, key
        for key in ("id", "title", "status", "tags", "assignees", "roster",
                    "role_claims", "depends_on", "awaiting_human",
                    "awaiting_human_reason", "planning_active",
                    "created_at", "updated_at", "workspace", "dispatch_status"):
            assert key in item, key
    assert first["items"][0]["depends_on"] == ["DEP-T-A4"]

    items, pages = await _walk_page(client, {"limit": 2})
    assert [t["id"] for t in items] == ["T-A4", "T-A3", "T-A2", "T-A1"]
    assert len({t["id"] for t in items}) == 4
    assert all(page["total"] == 4 for page in pages)
    assert pages[-1]["has_more"] is False

    # Legacy /tasks remains the full-field compatibility path (CLI/old callers).
    legacy = await client.get(f"{API}/tasks", headers=human_headers())
    assert legacy.status_code == 200, legacy.text
    legacy_rows = legacy.json()
    assert {"T-A1", "T-H1", "T-H2"} <= {t["id"] for t in legacy_rows}
    assert "T-AR" not in {t["id"] for t in legacy_rows}
    a1 = next(t for t in legacy_rows if t["id"] == "T-A1")
    assert a1["description"].startswith("long-description-")


async def test_task_list_page_filters_scope_status_archive_and_workspace(
        client, app):
    conn = _conn(app)
    try:
        _seed_task(conn, "T-TODO", status="todo", created=5,
                   workspace_id="W-1", type_="bug", tag="urgent")
        _seed_task(conn, "T-PROG", status="in_progress", created=4,
                   workspace_id="W-2")
        _seed_task(conn, "T-DONE", status="done", created=3,
                   workspace_id="W-1")
        _seed_task(conn, "T-CLOSED", status="closed", created=2)
        _seed_task(conn, "T-ARCH", status="done", created=1,
                   archived_at=_ts(10), workspace_id="W-1")
        conn.commit()
    finally:
        conn.close()

    async def ids(path: str, **params) -> list[str]:
        r = await client.get(f"{API}{path}", params=params,
                             headers=human_headers())
        assert r.status_code == 200, r.text
        body = r.json()
        rows = body["items"] if isinstance(body, dict) else body
        return [row["id"] for row in rows]

    assert await ids("/tasks/page", scope="active") == ["T-TODO", "T-PROG"]
    assert await ids("/tasks/page", scope="history") == ["T-DONE", "T-CLOSED"]
    assert await ids("/tasks/page", scope="archived") == ["T-ARCH"]
    assert await ids("/tasks/page", scope="all") == [
        "T-TODO", "T-PROG", "T-DONE", "T-CLOSED"]
    assert await ids("/tasks/page", scope="all", include_archived=True) == [
        "T-TODO", "T-PROG", "T-DONE", "T-CLOSED", "T-ARCH"]
    assert await ids("/tasks/page", archived_only=True) == ["T-ARCH"]
    assert await ids("/tasks/page", status="done") == ["T-DONE"]
    assert await ids("/tasks/page", status="done,closed") == [
        "T-DONE", "T-CLOSED"]
    assert await ids("/tasks/page", workspace_id="W-1") == ["T-TODO"]
    assert await ids("/tasks/page", workspace_id="W-1", scope="all") == [
        "T-TODO", "T-DONE"]
    assert await ids("/tasks/page", type="bug") == ["T-TODO"]
    assert await ids("/tasks/page", tag="urgent") == ["T-TODO"]

    for path, params in (
        ("/tasks/page", {"scope": "bogus"}),
        ("/tasks/page", {"status": "bogus"}),
        ("/tasks/page", {"cursor": "not-a-cursor"}),
    ):
        bad = await client.get(f"{API}{path}", params=params,
                               headers=human_headers())
        assert bad.status_code == 422, (params, bad.text)


async def test_task_list_page_preserves_waiting_human_and_planning_state(
        client, app):
    conn = _conn(app)
    try:
        _seed_task(conn, "T-WAIT", status="in_progress", created=10)
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            ("W-WAIT", "T-WAIT", "{}", "running", _ts(10), _ts(10)))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, gate, kind, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("W-WAIT", "S1", "decision", "dev", "running", 0, "decision",
             _ts(10)))
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, status, authority, question, created_at) "
            "VALUES (?,?,?,1,?,?,?,'human','q?',?)",
            ("P-WAIT", "T-WAIT", "W-WAIT", "S1", "decision",
             "pending_human", _ts(10)))
        _seed_task(conn, "T-PLAN", status="todo", created=11, planner="cindy")
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES (?,?,?,?,?)",
            ("R-PLAN", "cindy", "T-PLAN", "running", _ts(11)))
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/tasks/page", params={"limit": 10},
                         headers=human_headers())
    assert r.status_code == 200, r.text
    rows = {row["id"]: row for row in r.json()["items"]}
    assert rows["T-WAIT"]["awaiting_human"] is True
    assert rows["T-WAIT"]["awaiting_human_reason"] == "decision"
    assert rows["T-PLAN"]["planning_active"] is True
    assert rows["T-PLAN"]["awaiting_human"] is False

    summary = await client.get(
        f"{API}/tasks/status-summary",
        params={"task_ids": "T-WAIT,T-PLAN"}, headers=human_headers())
    assert summary.status_code == 200, summary.text
    by_task = {row["task_id"]: row for row in summary.json()}
    assert by_task["T-WAIT"]["workflow"]["status"] == "running"
    assert by_task["T-WAIT"]["workflow"]["steps"][0]["step_id"] == "S1"
    assert by_task["T-WAIT"]["run_statuses"] == {}
    assert by_task["T-PLAN"]["workflow"] is None


async def test_task_list_page_filters_for_agent_participants(client, app):
    conn = _conn(app)
    try:
        _seed_task(conn, "T-OWN", status="todo", created=5, assignee="dev")
        _seed_task(conn, "T-OTHER", status="todo", created=4,
                   assignee="qa")
        conn.execute(
            "INSERT INTO tasks (id, title, status, scope_paths_json, "
            "acceptance_json, created_at, updated_at) "
            "VALUES (?,?,?,'[]','[]',?,?)",
            ("T-OPEN", "open", "todo", _ts(3), _ts(3)))
        conn.commit()
    finally:
        conn.close()

    conn = _conn(app)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            ("dev-token", "dev", None, None,
             "2026-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()
    agent = await client.get(
        f"{API}/tasks/page", headers={"X-Anvil-Session": "dev-token"})
    assert agent.status_code == 200, agent.text
    assert {t["id"] for t in agent.json()["items"]} == {"T-OWN", "T-OPEN"}
    assert agent.json()["total"] == 2


async def test_compact_projection_matches_legacy_task_card_fields(client, app):
    conn = _conn(app)
    try:
        conn.execute(
            "INSERT INTO workspaces (id, name, repo, created_at, updated_at) "
            "VALUES (?,?,?,?,?)", ("W-1", "频道一", "repo-1", _ts(0), _ts(0)))
        _seed_task(conn, "T-PARITY", status="in_progress", created=10,
                   workspace_id="W-1", assignee="dev")
        conn.execute(
            "INSERT INTO task_role_claims (task_id, role_slug, status, "
            "updated_at) VALUES (?,?,?,?)",
            ("T-PARITY", "qa", "pending", _ts(10)))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            ("W-PARITY", "T-PARITY", "{}", "running", _ts(10), _ts(10)))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, gate, kind, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("W-PARITY", "S1", "decision", "dev", "running", 0, "decision",
             _ts(10)))
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, status, authority, question, created_at) "
            "VALUES (?,?,?,1,?,?,?,'human','q?',?)",
            ("P-PARITY", "T-PARITY", "W-PARITY", "S1", "decision",
             "pending_human", _ts(10)))
        conn.commit()
    finally:
        conn.close()

    page = await client.get(
        f"{API}/tasks/page", params={"scope": "all"}, headers=human_headers())
    assert page.status_code == 200, page.text
    compact = page.json()["items"][0]
    legacy = await client.get(f"{API}/tasks", headers=human_headers())
    assert legacy.status_code == 200, legacy.text
    full = next(row for row in legacy.json() if row["id"] == "T-PARITY")

    for key, value in compact.items():
        assert key in full, key
        assert full[key] == value, (key, full[key], value)
    assert compact["awaiting_human"] is True
    assert compact["workspace"] == {"id": "W-1", "name": "频道一", "repo": "repo-1"}
