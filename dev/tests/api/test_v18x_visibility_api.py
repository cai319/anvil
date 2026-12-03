"""v1.8x #222 API: run visibility projection + per-Slice inbox cursor."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil import config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.services import task_workspace  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, human_headers  # noqa: E402


def _activity(conn, text, *, step_id=None, cycle_key=None, visibility=None,
              payload_extra=None):
    payload = {"body": text}
    payload.update(payload_extra or {})
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, step_id, cycle_key, visibility) VALUES (?,?,?,?,?,?,?,?)",
        ("T-VIS", "pm", "comment", json.dumps(payload), now_iso(), step_id,
         cycle_key, visibility or ("slice" if step_id else "task")))


def _seed(app):
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-VIS','vis','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, stage, started_at) VALUES "
            "('R-VIS','developer','T-VIS','running','W-VIS','S1','work',?)",
            (now,))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, "
            "created_at, expires_at) VALUES "
            "('run-token','developer','R-VIS','T-VIS',?,NULL)", (now,))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug,"
            " scope_paths_json, updated_at) VALUES ('W-VIS','S1','s','developer',"
            "?,?)", (json.dumps(["src/**"]), now))
        _activity(conn, "S1-VISIBLE", step_id="S1")
        _activity(conn, "S2-SECRET", step_id="S2")
        _activity(conn, "TASK-WIDE")
        _activity(conn, "CYCLE-RAW", cycle_key="C1", visibility="cycle")
        conn.commit()
    finally:
        conn.close()


async def test_run_visibility_projection_and_file_authorization(
        client, app, tmp_path):
    _seed(app)
    response = await client.get(
        f"{API}/runs/R-VIS/visibility", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["viewer"]["slice_id"] == "S1"
    assert set(body["visibility_values"]) == {
        "task", "cycle", "slice", "private"}
    assert body["subagent_output_reusable"] is False

    root = task_workspace.path_for("T-VIS")
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "other").mkdir(parents=True, exist_ok=True)
    inside = root / "src" / "a.py"
    outside = root / "other" / "b.py"
    inside.write_text("ok", encoding="utf-8")
    outside.write_text("no", encoding="utf-8")

    ok = await client.get(
        f"{API}/runs/R-VIS/visibility", params={"path": str(inside)},
        headers=human_headers())
    assert ok.json()["file"]["allowed"] is True
    assert ok.json()["file"]["visibility"] == "slice"

    leak = await client.get(
        f"{API}/runs/R-VIS/visibility", params={"path": str(outside)},
        headers=human_headers())
    assert leak.json()["file"]["allowed"] is False


async def test_run_bound_inbox_is_slice_scoped_and_cursor_is_independent(
        client, app):
    _seed(app)
    headers = {"X-Anvil-Session": "run-token"}

    first = await client.get(f"{API}/me/inbox", headers=headers)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["slice_id"] == "S1"
    texts = [i["text"] for i in body["items"]]
    assert "S1-VISIBLE" in texts
    assert "TASK-WIDE" in texts
    assert "S2-SECRET" not in texts
    assert "CYCLE-RAW" not in texts
    up_to = body["items"][-1]["id"]

    committed = await client.post(
        f"{API}/me/inbox/commit",
        json={"up_to": up_to}, headers=headers)
    assert committed.status_code == 200, committed.text
    assert committed.json()["slice_id"] == "S1"

    after = await client.get(f"{API}/me/inbox", headers=headers)
    assert after.json()["unread"] == 0

    # Sibling Slice cursor is untouched: its raw message remains unread.
    conn = open_conn(app.state.db_path)
    try:
        from anvil.services import agent_inbox
        # S2 still sees its own raw message plus the task-wide note; the S1
        # commit did not move the sibling cursor.
        texts = [i["text"] for i in agent_inbox.items(
            conn, "developer", "T-VIS", slice_id="S2", cycle_key=None)]
        assert "S2-SECRET" in texts and "S1-VISIBLE" not in texts
        assert agent_inbox.unread_count(
            conn, "developer", "T-VIS", slice_id="S2", cycle_key=None) == 2
    finally:
        conn.close()
