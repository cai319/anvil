"""#447 service-level read model tests: bounded SQL for timeline pages and run summaries."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service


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


def _seed_task(conn, tid: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, "t", "in_progress", "[]", "[]",
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    conn.commit()


MENTION_BASE = datetime(2026, 1, 3, tzinfo=timezone.utc)


def _seed_mentions(conn, tid: str, count: int) -> list[int]:
    ids: list[int] = []
    for i in range(count):
        ts = (MENTION_BASE + timedelta(seconds=i)).isoformat()
        payload = {
            "target": "human",
            "message": f"mention-{i}",
            "reply_required": True,
            "park_run": True,
        }
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            (tid, "dev", "mention",
             json.dumps(payload, ensure_ascii=False), ts))
        ids.append(int(cur.lastrowid))
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at, reply_required) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (f"D-{cur.lastrowid}", cur.lastrowid, tid, "human", "pending",
             ts, ts, 1))
    conn.commit()
    return ids


HISTORY_BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _seed_history(conn, tid: str, count: int, start_second: int = 0) -> None:
    for i in range(count):
        ts = (HISTORY_BASE + timedelta(seconds=start_second + i)).isoformat()
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            (tid, "dev", "comment", '{"body":"noise"}', ts))
    conn.commit()


def test_timeline_page_sql_count_is_constant_as_history_and_mentions_grow(tmp_path):
    conn = connect(str(tmp_path / "read-model.db"))
    try:
        _seed_task(conn, "T-SMALL")
        _seed_history(conn, "T-SMALL", 5)
        _seed_mentions(conn, "T-SMALL", 2)

        _seed_task(conn, "T-LARGE")
        _seed_history(conn, "T-LARGE", 400)
        _seed_mentions(conn, "T-LARGE", 60)

        small_rec = _QueryRecorder(conn)
        small = tasks_service.timeline_page(small_rec, "T-SMALL", limit=50)
        large_rec = _QueryRecorder(conn)
        large = tasks_service.timeline_page(large_rec, "T-LARGE", limit=50)

        assert len(small["items"]) <= 50
        assert len(large["items"]) == 50
        assert small["has_more"] is False
        assert large["has_more"] is True
        # Same constant statement budget regardless of mention/history size;
        # never one lifecycle query per mention (the old N+1 path).
        assert len(small_rec.queries) == len(large_rec.queries)
        assert len(large_rec.queries) <= 20, large_rec.queries
        assert len(large["items"]) < 60
    finally:
        conn.close()


def test_run_list_summary_omits_prompt_and_profile_snapshot(tmp_path):
    conn = connect(str(tmp_path / "runs.db"))
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, "
            "profile_snapshot, worktree_path, native_session_id, log_path, "
            "started_at, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("R-SUM", "dev", "T1", "completed", "x" * 1000, "snapshot-digest",
             "/tmp/wt", "pg:1", "/tmp/log", "2026-01-01T00:00:00+00:00",
             "task"))
        conn.commit()

        rows = runs_service.list_runs(conn, task_id="T1")
        assert len(rows) == 1
        summary = rows[0]
        for heavy in ("prompt", "profile_snapshot", "worktree_path",
                      "native_session_id", "log_path", "wake_note"):
            assert heavy not in summary, heavy
        assert summary["id"] == "R-SUM"
        assert summary["status"] == "completed"
        assert summary["origin"] == "task"

        detail = runs_service.get_run(conn, "R-SUM")
        assert detail is not None
        assert detail["prompt"] == "x" * 1000
        assert detail["profile_snapshot"] == "snapshot-digest"
        assert detail["worktree_path"] == "/tmp/wt"
        assert detail["native_session_id"] == "pg:1"
        assert detail["log_path"] == "/tmp/log"
    finally:
        conn.close()


def test_timeline_thread_resolution_matches_full_timeline_across_pages(tmp_path):
    """Paginated thread links equal the full-timeline oracle, including nested
    legacy chains and reply_to pointing at a higher-id mention."""
    conn = connect(str(tmp_path / "threads.db"))
    try:
        _seed_task(conn, "T-THREAD")
        # Root newer id, child older? Insert with explicit timestamps so the
        # page boundary splits ancestor chains in several ways.
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("T-THREAD", "pm", "mention",
             json.dumps({"target": "qa", "message": "root"}),
             "2026-01-01T00:00:00+00:00"))
        root = int(cur.lastrowid)
        # Legacy nested chain: child -> mid -> root (no thread_id anywhere).
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("T-THREAD", "qa", "mention",
             json.dumps({"target": "pm", "message": "mid",
                         "reply_to": str(root)}),
             "2026-01-01T00:00:01+00:00"))
        mid = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("T-THREAD", "pm", "mention",
             json.dumps({"target": "qa", "message": "child",
                         "reply_to": str(mid)}),
             "2026-01-01T00:00:02+00:00"))
        child = int(cur.lastrowid)
        # reply_to points to a later-created (higher id) mention, which itself
        # carries an explicit thread id.
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("T-THREAD", "pm", "mention",
             json.dumps({"target": "qa", "message": "root2"}),
             "2026-01-01T00:00:04+00:00"))
        root2 = int(cur.lastrowid)
        conn.execute(
            "UPDATE activities SET payload_json=? WHERE id=?",
            (json.dumps({"target": "qa", "message": "root2",
                         "thread_id": "thread-root2"}), root2))
        cur = conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            ("T-THREAD", "qa", "mention",
             json.dumps({"target": "pm", "message": "early-child",
                         "reply_to": str(root2)}),
             "2026-01-01T00:00:03+00:00"))
        early_child = int(cur.lastrowid)
        # Filler history pushes the roots onto older pages.
        for i in range(40):
            conn.execute(
                "INSERT INTO activities (task_id, role_slug, kind, "
                "payload_json, created_at) VALUES (?,?,?,?,?)",
                ("T-THREAD", "pm", "comment", '{"body":"x"}',
                 f"2026-01-01T00:01:{i:02d}+00:00"))
        conn.commit()
        full = tasks_service.timeline(conn, "T-THREAD")

        pages = []
        cursor = None
        while True:
            page = tasks_service.timeline_page(
                conn, "T-THREAD", limit=7, cursor=cursor)
            pages.append(page)
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        collected = []
        for page in reversed(pages):
            collected.extend(page["items"])
        assert collected == full
        by_key = {e["key"]: e for e in collected}
        assert by_key[f"activity-{root}"]["thread_id"] is None
        assert by_key[f"activity-{mid}"]["thread_id"] == str(root)
        assert by_key[f"activity-{child}"]["thread_id"] == str(root)
        assert by_key[f"activity-{child}"]["reply_to"] == str(mid)
        assert by_key[f"activity-{early_child}"]["thread_id"] == "thread-root2"
        assert by_key[f"activity-{early_child}"]["reply_to"] == str(root2)
    finally:
        conn.close()


def test_timeline_after_id_sql_count_is_constant_as_history_grows(tmp_path):
    conn = connect(str(tmp_path / "timeline-delta.db"))
    try:
        for tid, history in (("T-DELTA-SMALL", 5), ("T-DELTA-LARGE", 400)):
            _seed_task(conn, tid)
            _seed_history(conn, tid, history)
            _seed_mentions(conn, tid, 40 if history > 100 else 2)
        # Anchor both tasks on their latest existing row.
        small_latest = tasks_service.timeline_page(conn, "T-DELTA-SMALL", limit=1)
        large_latest = tasks_service.timeline_page(conn, "T-DELTA-LARGE", limit=1)
        assert small_latest["items"] and large_latest["items"]
        small_anchor = small_latest["items"][-1]["key"]
        large_anchor = large_latest["items"][-1]["key"]
        _seed_history(conn, "T-DELTA-SMALL", 3, start_second=300000)
        _seed_history(conn, "T-DELTA-LARGE", 3, start_second=300000)

        small_rec = _QueryRecorder(conn)
        small = tasks_service.timeline_page(
            small_rec, "T-DELTA-SMALL", limit=50, after_id=small_anchor)
        large_rec = _QueryRecorder(conn)
        large = tasks_service.timeline_page(
            large_rec, "T-DELTA-LARGE", limit=50, after_id=large_anchor)

        assert len(small["items"]) == 3
        assert len(large["items"]) == 3
        # Constant bounded query count: delta never falls back to full history.
        assert len(small_rec.queries) == len(large_rec.queries)
        assert len(large_rec.queries) <= 20, large_rec.queries
    finally:
        conn.close()


def test_delta_batches_replacements_and_preserves_outer_transaction(tmp_path):
    from contextlib import closing

    counts = []
    with closing(connect(str(tmp_path / "edits.db"))) as conn:
        for size in (1, 50, 200):
            tid = f"T-DELTA-{size}"
            _seed_task(conn, tid)
            ids = _seed_mentions(conn, tid, size)
            _seed_history(conn, tid, 1, start_second=300000)
            anchor = tasks_service.timeline_page(conn, tid, limit=1)["items"][0]["key"]
            conn.executemany(
                "INSERT INTO audit (task_id, action, payload_json, created_at) "
                "VALUES (?, 'mention.edit', ?, '2026-01-10')",
                [(tid, json.dumps({"mention_id": mid})) for mid in ids])
            recorded = _QueryRecorder(conn)
            page = tasks_service.timeline_page(recorded, tid, after_id=anchor, limit=200)
            assert conn.in_transaction
            assert [r["payload"]["request_id"] for r in page["replacements"]] == [
                f"D-{mid}" for mid in ids]
            assert len(page["items"]) == size and not page["has_more"]
            counts.append(len(recorded.queries))
            conn.rollback()
            assert not tasks_service.timeline_page(conn, tid, after_id=anchor)["items"]
        assert len(set(counts)) == 1 and counts[0] <= 20


def test_delta_projection_uses_one_snapshot_and_recovers_on_read_failure(tmp_path):
    import sqlite3
    from contextlib import closing

    import pytest
    from anvil.db import open_conn

    path = str(tmp_path / "concurrent-mention.db")
    tid = "T-CONCURRENT"
    with closing(connect(path)) as conn, closing(open_conn(path)) as writer:
        _seed_task(conn, tid)
        mid, = _seed_mentions(conn, tid, 1)
        _seed_history(conn, tid, 1, start_second=300000)
        anchor = tasks_service.timeline_page(conn, tid, limit=1)["items"][0]["key"]
        tasks_service.edit_mention(writer, mid, actor="dev", message="edited")
        before = tasks_service.timeline(conn, tid)

        class ConcurrentWithdrawal(_QueryRecorder):
            def execute(self, sql, *args, **kwargs):
                if "AND kind='mention' AND id IN" in sql:
                    tasks_service.withdraw_mention(writer, mid, actor="dev")
                return super().execute(sql, *args, **kwargs)

        page = tasks_service.timeline_page(ConcurrentWithdrawal(conn), tid, after_id=anchor)
        assert not conn.in_transaction
        assert page["items"] == before[2:]
        assert page["replacements"] == before[:1]

        class BrokenRead(_QueryRecorder):
            def execute(self, sql, *args, **kwargs):
                if "AND kind='mention' AND id IN" in sql:
                    raise sqlite3.OperationalError("interrupted")
                return super().execute(sql, *args, **kwargs)

        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            tasks_service.timeline_page(BrokenRead(conn), tid, after_id=anchor)
        assert not conn.in_transaction
        retried = tasks_service.timeline_page(conn, tid, after_id=anchor)
        assert retried["replacements"][0]["payload"]["mention_reason"] == "withdrawn"
        assert len(retried["items"]) == 2
