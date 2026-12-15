"""#444: prompt-render recent context uses a bounded query, not full timeline."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import mention_lifecycle
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")
from anvil.graph import nodes  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "bounded.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','t','d','in_progress',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def test_reply_and_task_prompts_use_bounded_query_not_timeline(
        conn, monkeypatch):
    for i in range(400):
        tasks_service.comment(conn, "T1", "pm", f"OLD-{i:03d} " + "x" * 20)
    tasks_service.mention(conn, "T1", "pm", "developer", "LATEST-FEEDBACK")
    reply = runs_service.create_run(
        conn, "developer", "T1", prompt="[anvil:reply]回复这条反馈")
    task = runs_service.create_run(conn, "developer", "T1", prompt="普通任务")

    def boom(*args, **kwargs):
        raise AssertionError("prompt rendering must not load the full timeline")

    def lifecycle_boom(*args, **kwargs):
        raise AssertionError("prompt rendering must not resolve mention lifecycle")

    monkeypatch.setattr(tasks_service, "timeline", boom)
    monkeypatch.setattr(mention_lifecycle, "resolve_mention_lifecycle",
                        lifecycle_boom)

    reply_prompt = nodes._prompt_for_run(
        conn, reply, {"title": "t", "description": "d"})
    task_prompt = nodes._prompt_for_run(
        conn, task, {"title": "t", "description": "d"})
    assert "LATEST-FEEDBACK" in reply_prompt
    assert "LATEST-FEEDBACK" in task_prompt
    assert "OLD-000" not in reply_prompt


def test_recent_transcript_sql_is_constant_regardless_of_history_length(tmp_path):
    from anvil.graph import nodes

    def sql_count(history: int) -> int:
        c = connect(str(tmp_path / f"h{history}.db"))
        try:
            now = now_iso()
            c.execute(
                "INSERT INTO tasks (id,title,status,created_at,updated_at) "
                "VALUES ('T1','t','in_progress',?,?)", (now, now))
            c.commit()
            for i in range(history):
                c.execute(
                    "INSERT INTO activities (task_id, role_slug, kind, "
                    "payload_json, created_at) VALUES (?,?,?,?,?)",
                    ("T1", "pm", "comment", '{"body":"old"}',
                     f"2026-01-01T00:00:{i // 1000:02d}.{i % 1000:03d}+00:00"))
            c.execute(
                "INSERT INTO activities (task_id, role_slug, kind, "
                "payload_json, created_at) VALUES (?,?,?,?,?)",
                ("T1", "pm", "comment", '{"body":"NEWEST"}',
                 "2026-01-01T01:00:00+00:00"))
            c.commit()
            queries: list[str] = []
            c.set_trace_callback(queries.append)
            text = nodes._recent_transcript(c, "T1", limit=24)
            c.set_trace_callback(None)
            assert "NEWEST" in text
            return len(queries)
        finally:
            c.close()

    small = sql_count(5)
    large = sql_count(600)
    assert small == large
    assert large <= 2
