"""#449 service-level read model tests: task list pagination and bounded SQL."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import tasks as tasks_service

BASE = datetime(2026, 2, 1, tzinfo=timezone.utc)


class _QueryRecorder:
    """Wrap a connection to record executed SQL without changing behaviour."""

    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        return self._conn.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _ts(seconds: int) -> str:
    return (BASE + timedelta(seconds=seconds)).isoformat()


def _seed_task(conn, tid: str, *, status: str = "todo", created: int = 0,
               assignee: str = "dev", workspace_id: str | None = None,
               archived_at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, workspace_id, "
        "archived_at, scope_paths_json, acceptance_json, description, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,'[]','[]',?,?,?)",
        (tid, f"task-{tid}", status, assignee, workspace_id, archived_at,
         "heavy-description", _ts(created), _ts(created)))
    conn.execute(
        "INSERT INTO task_deps (task_id, depends_on) VALUES (?,?)",
        (tid, f"DEP-{tid}"))
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES (?,?,?)", (tid, assignee, _ts(created)))
    conn.execute(
        "INSERT INTO task_role_claims (task_id, role_slug, status, "
        "claimed_at, lease_expires_at, updated_at) VALUES (?,?,?,?,?,?)",
        (tid, assignee, "pending", _ts(created), _ts(created),
         _ts(created)))


def test_task_list_page_sql_count_is_constant_as_history_grows(tmp_path):
    conn = connect(str(tmp_path / "task-list.db"))
    try:
        conn.execute(
            "INSERT INTO workspaces (id, name, repo, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            ("W-1", "频道一", "repo-1", _ts(0), _ts(0)))
        for i in range(3):
            _seed_task(conn, f"S-{i}", created=i, workspace_id="W-1")
        conn.commit()
        small_rec = _QueryRecorder(conn)
        small = tasks_service.list_page(small_rec, limit=50)
        assert len(small["items"]) == 3

        for i in range(40):
            _seed_task(conn, f"L-{i}", created=100 + i,
                       workspace_id="W-1")
        # Historical terminal tasks must not change the active window or
        # increase the query count.
        for i in range(10):
            _seed_task(conn, f"H-{i}", status="done", created=500 + i)
        conn.commit()
        large_rec = _QueryRecorder(conn)
        large = tasks_service.list_page(large_rec, limit=20)

        assert len(large["items"]) == 20
        assert large["has_more"] is True
        assert large["total"] == 43
        assert len(small_rec.queries) == len(large_rec.queries)
        assert len(large_rec.queries) <= 30, large_rec.queries
    finally:
        conn.close()


def test_legacy_task_list_sql_count_is_constant_as_tasks_grow(tmp_path):
    conn = connect(str(tmp_path / "legacy-list.db"))
    try:
        for i in range(3):
            _seed_task(conn, f"S-{i}", created=i)
        conn.commit()
        small_rec = _QueryRecorder(conn)
        small = tasks_service.list_all(small_rec)
        assert len(small) == 3

        for i in range(40):
            _seed_task(conn, f"L-{i}", created=100 + i)
        conn.commit()
        large_rec = _QueryRecorder(conn)
        large = tasks_service.list_all(large_rec)

        assert len(large) == 43
        # Same statement budget regardless of the number of tasks: no
        # per-task dependency/assignee/roster/claim queries.
        assert len(small_rec.queries) == len(large_rec.queries)
        assert len(large_rec.queries) <= 35, large_rec.queries
    finally:
        conn.close()


def test_legacy_task_list_same_timestamp_preserves_insertion_order(tmp_path):
    """Equal created_at rows keep insertion order after the #449 list indexes.

    The legacy GET /tasks list has no cursor tie-breaker; pre-#449 SQLite
    returned equal-timestamp rows in rowid (insertion) order. The additive
    list indexes must not reorder them by id (decompose lands a whole
    pipeline under one timestamp, and callers take the first root task).
    """
    conn = connect(str(tmp_path / "legacy-order.db"))
    try:
        for tid in ("T-FIRST", "T-SECOND", "T-THIRD"):
            _seed_task(conn, tid, workspace_id="W-1", created=0)
        conn.commit()

        filtered = tasks_service.list_all(conn, workspace_id="W-1")
        assert [row["id"] for row in filtered] == [
            "T-FIRST", "T-SECOND", "T-THIRD"]
        unfiltered = tasks_service.list_all(conn)
        assert [row["id"] for row in unfiltered] == [
            "T-FIRST", "T-SECOND", "T-THIRD"]
    finally:
        conn.close()


def test_list_page_projects_compact_fields_and_keeps_card_state(tmp_path):
    conn = connect(str(tmp_path / "compact.db"))
    try:
        _seed_task(conn, "T-COMPACT", status="todo", created=1,
                   workspace_id="W-1")
        conn.execute(
            "INSERT INTO task_role_claims (task_id, role_slug, status, "
            "updated_at) VALUES (?,?,?,?)",
            ("T-COMPACT", "qa", "pending", _ts(1)))
        conn.execute(
            "INSERT INTO workspaces (id, name, repo, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            ("W-1", "频道一", "repo-1", _ts(1), _ts(1)))
        conn.commit()

        page = tasks_service.list_page(conn, limit=10)
        item = page["items"][0]
        for key in ("id", "title", "status", "tags", "assignees", "roster",
                    "role_claims", "awaiting_human", "planning_active",
                    "workspace_id", "workspace", "created_at", "updated_at",
                    "dispatch_status", "depends_on"):
            assert key in item, key
        assert item["depends_on"] == ["DEP-T-COMPACT"]
        for heavy in ("description", "intent_brief", "scope_paths",
                      "acceptance", "knowledge_repos", "plan_seed"):
            assert heavy not in item, heavy
        assert sorted(c["role_slug"] for c in item["role_claims"]) == [
            "dev", "qa"]
        assert item["assignees"] == ["dev"]
        assert item["roster"] == ["dev"]
        assert item["workspace"] == {
            "id": "W-1", "name": "频道一", "repo": "repo-1"}
    finally:
        conn.close()


def test_list_page_scope_and_status_filter_semantics(tmp_path):
    conn = connect(str(tmp_path / "scope.db"))
    try:
        _seed_task(conn, "T-TODO", status="todo", created=5)
        _seed_task(conn, "T-PROG", status="in_progress", created=4)
        _seed_task(conn, "T-DONE", status="done", created=3)
        _seed_task(conn, "T-CLOSED", status="closed", created=2)
        _seed_task(conn, "T-ARCH", status="done", created=1,
                   archived_at=_ts(10))
        conn.commit()

        active = tasks_service.list_page(conn)
        assert [t["id"] for t in active["items"]] == ["T-TODO", "T-PROG"]
        history = tasks_service.list_page(conn, scope="history")
        assert [t["id"] for t in history["items"]] == ["T-DONE", "T-CLOSED"]
        archived = tasks_service.list_page(conn, scope="archived")
        assert [t["id"] for t in archived["items"]] == ["T-ARCH"]
        all_unarchived = tasks_service.list_page(conn, scope="all")
        assert [t["id"] for t in all_unarchived["items"]] == [
            "T-TODO", "T-PROG", "T-DONE", "T-CLOSED"]
        done = tasks_service.list_page(conn, status="done")
        assert [t["id"] for t in done["items"]] == ["T-DONE"]
        multi = tasks_service.list_page(conn, status="done,closed")
        assert [t["id"] for t in multi["items"]] == ["T-DONE", "T-CLOSED"]
    finally:
        conn.close()


def _seed_summary_task(conn, tid: str, seq: int) -> None:
    _seed_task(conn, tid, created=seq)
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (f"W-{tid}", tid, "{}", "running", _ts(seq), _ts(seq)))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (f"W-{tid}", "S1", "step", "dev", "running", 0, "task", _ts(seq)))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES (?,?,?,?,?,?,?)",
        (f"R-{tid}", "dev", tid, f"W-{tid}", "S1", "running", _ts(seq)))


def test_status_summary_sql_count_is_constant_as_task_count_grows(tmp_path):
    conn = connect(str(tmp_path / "status-summary.db"))
    try:
        for i in range(2):
            _seed_summary_task(conn, f"S-{i}", i)
        conn.commit()
        small_rec = _QueryRecorder(conn)
        small = tasks_service.status_summaries(small_rec, ["S-0", "S-1"])
        assert len(small) == 2

        for i in range(20):
            _seed_summary_task(conn, f"L-{i}", 100 + i)
        conn.commit()
        ids = [f"L-{i}" for i in range(20)]
        large_rec = _QueryRecorder(conn)
        large = tasks_service.status_summaries(large_rec, ids)

        assert len(large) == 20
        assert large[0]["workflow"]["steps"][0]["step_id"] == "S1"
        assert large[0]["run_statuses"]["dev"]["status"] == "running"
        assert len(small_rec.queries) == len(large_rec.queries)
        assert len(large_rec.queries) <= 6, large_rec.queries
    finally:
        conn.close()


def test_task_list_page_indexes_are_present_and_used(tmp_path):
    conn = connect(str(tmp_path / "indexes.db"))
    try:
        for name in ("idx_tasks_list_created", "idx_tasks_list_status",
                     "idx_tasks_list_workspace"):
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (name,)).fetchone()
            assert row is not None, name
        for i in range(50):
            _seed_task(conn, f"T-{i}", created=i,
                       workspace_id=f"W-{i % 2}")
        conn.commit()
        conn.execute("ANALYZE")
        conn.commit()
        plan = [r["detail"] for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM tasks t "
            "WHERE t.archived_at IS NULL AND t.status IN "
            "('todo','in_progress','in_review') "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT 10")]
        assert any("idx_tasks" in line for line in plan), plan
        assert not any(line.startswith("SCAN tasks") for line in plan), plan
    finally:
        conn.close()
