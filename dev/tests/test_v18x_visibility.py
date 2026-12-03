"""v1.8x #222: one visibility projection (task|cycle|slice|private).

Public seams under test:
- ``visibility.can_see`` / ``activity_where`` implement the vocabulary;
- ``agent_inbox`` with ``slice_id`` uses a per-Slice cursor, never leaks a
  sibling Slice's raw messages, and admits only explicitly authorized
  cycle-shared structured records;
- ``visibility.authorize_file_read`` bounds runtime file reads to the role home,
  the Slice scope or an explicitly authorized Cycle material;
- raw subagent output is never reusable by a later Slice.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import agent_inbox, ledger, visibility
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "visibility.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','vis','in_progress',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def _emit(conn, text, *, step_id=None, cycle_key=None, visibility=None,
          payload_extra=None, role="pm"):
    payload = {"body": text}
    payload.update(payload_extra or {})
    return ledger.emit_activity(
        conn, kind="comment", task_id="T1", role_slug=role,
        payload=payload, step_id=step_id, slice_key=cycle_key,
        visibility=visibility)


# ---- vocabulary -----------------------------------------------------------


def test_default_visibility_matches_spec():
    assert visibility.default_activity_visibility(step_id="S1") == "slice"
    assert visibility.default_activity_visibility(cycle_key="C1") == "cycle"
    assert visibility.default_activity_visibility() == "task"
    assert visibility.normalize("BOGUS") == "slice"


def test_can_see_rules():
    viewer = visibility.ViewerScope(
        task_id="T1", role_slug="dev", cycle_key="C1", slice_id="S1")
    assert visibility.can_see(
        viewer, visibility="task", task_id="T1")
    assert not visibility.can_see(
        viewer, visibility="task", task_id="T2")
    assert visibility.can_see(
        viewer, visibility="private", task_id="T1", role_slug="dev")
    assert not visibility.can_see(
        viewer, visibility="private", task_id="T1", role_slug="pm")
    assert visibility.can_see(
        viewer, visibility="slice", task_id="T1", slice_id="S1")
    assert not visibility.can_see(
        viewer, visibility="slice", task_id="T1", slice_id="S2")
    # cycle without explicit authorization is not a credential.
    assert not visibility.can_see(
        viewer, visibility="cycle", task_id="T1", cycle_key="C1",
        kind="comment")
    assert visibility.can_see(
        viewer, visibility="cycle", task_id="T1", cycle_key="C1",
        kind="comment", payload={"authorized": True})
    assert visibility.can_see(
        viewer, visibility="cycle", task_id="T1", cycle_key="C1",
        kind="step")


def test_raw_subagent_output_is_never_reusable():
    assert visibility.subagent_output_reusable() is False


# ---- inbox: slice projection + independent cursors -----------------------


def test_slice_inbox_never_leaks_sibling_raw_messages(conn):
    _emit(conn, "S1-only", step_id="S1", cycle_key="C1")
    _emit(conn, "S2-only", step_id="S2", cycle_key="C1")
    _emit(conn, "task-wide")
    # A cycle row is a raw message: it needs an explicit authorization flag.
    _emit(conn, "cycle-raw", cycle_key="C1", visibility="cycle")
    _emit(conn, "cycle-authorized", cycle_key="C1", visibility="cycle",
          payload_extra={"authorized": True})

    texts = [i["text"] for i in agent_inbox.items(
        conn, "dev", "T1", slice_id="S1", cycle_key="C1")]
    assert "S1-only" in texts
    assert "task-wide" in texts
    assert "cycle-authorized" in texts
    assert "S2-only" not in texts
    assert "cycle-raw" not in texts


def test_slice_cursor_does_not_advance_sibling_or_cycle_cursor(conn):
    _emit(conn, "S1-1", step_id="S1", cycle_key="C1")
    _emit(conn, "S1-2", step_id="S1", cycle_key="C1")
    _emit(conn, "S2-1", step_id="S2", cycle_key="C1")

    s1 = agent_inbox.items(conn, "dev", "T1", slice_id="S1", cycle_key="C1")
    assert [i["text"] for i in s1] == ["S1-1", "S1-2"]
    up_to = s1[-1]["id"]
    agent_inbox.commit(conn, "dev", "T1", up_to, slice_id="S1",
                       cycle_key="C1")

    assert agent_inbox.unread_count(
        conn, "dev", "T1", slice_id="S1", cycle_key="C1") == 0
    # Sibling Slice keeps its own unread cursor.
    assert agent_inbox.unread_count(
        conn, "dev", "T1", slice_id="S2", cycle_key="C1") == 1
    # The per-Slice commit must not move the legacy cycle cursor either.
    legacy = conn.execute(
        "SELECT COUNT(*) AS n FROM role_inbox_cursors WHERE role_slug='dev'"
    ).fetchone()
    assert legacy["n"] == 0


def test_slice_cursor_is_persisted_in_explicit_table(conn):
    _emit(conn, "S1-1", step_id="S1", cycle_key="C1")
    item = agent_inbox.items(
        conn, "dev", "T1", slice_id="S1", cycle_key="C1")[0]
    agent_inbox.commit(conn, "dev", "T1", item["id"], slice_id="S1",
                       cycle_key="C1")
    row = conn.execute(
        "SELECT scope, slice_id, last_activity_id FROM context_inbox_cursors "
        "WHERE role_slug='dev'").fetchone()
    assert row["scope"] == "slice"
    assert row["slice_id"] == "S1"
    assert row["last_activity_id"] == item["id"]


def test_legacy_cycle_inbox_still_reads(conn):
    _emit(conn, "C1-msg", step_id="S1", cycle_key="C1")
    _emit(conn, "task-wide")
    texts = [i["text"] for i in agent_inbox.items(
        conn, "dev", "T1", cycle_key="C1")]
    assert "C1-msg" in texts and "task-wide" in texts


# ---- runtime file access ---------------------------------------------------


def test_file_read_bounds_role_home_to_owner(conn, tmp_path, monkeypatch):
    agents = tmp_path / "agents"
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    target = agents / "dev" / "notes.md"
    target.parent.mkdir(parents=True)
    target.write_text("secret", encoding="utf-8")

    owner = visibility.ViewerScope(task_id="T1", role_slug="dev")
    other = visibility.ViewerScope(task_id="T1", role_slug="pm")
    allowed = visibility.authorize_file_read(conn, owner, target)
    assert allowed["allowed"] is True
    assert allowed["visibility"] == "private"
    denied = visibility.authorize_file_read(conn, other, target)
    assert denied["allowed"] is False


def test_file_read_is_bounded_by_slice_scope(conn, tmp_path, monkeypatch):
    root = tmp_path / "task-workspaces"
    monkeypatch.setattr(config, "task_workspaces_root", lambda: root)
    task_root = root / "T1"
    (task_root / "src").mkdir(parents=True)
    (task_root / "other").mkdir(parents=True)
    inside = task_root / "src" / "auth.py"
    outside = task_root / "other" / "lost.py"
    inside.write_text("ok", encoding="utf-8")
    outside.write_text("nope", encoding="utf-8")
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "scope_paths_json, updated_at) VALUES ('W1','S1','s','dev',?,?)",
        (json.dumps(["src/**"]), now_iso()))
    conn.commit()

    viewer = visibility.ViewerScope(
        task_id="T1", role_slug="dev", workflow_id="W1", slice_id="S1")
    ok = visibility.authorize_file_read(conn, viewer, inside)
    assert ok["allowed"] is True and ok["visibility"] == "slice"
    leak = visibility.authorize_file_read(conn, viewer, outside)
    assert leak["allowed"] is False
    assert leak["reason"] == "outside_slice_scope"


def test_file_read_allows_explicitly_authorized_cycle_material(
        conn, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "task_workspaces_root", lambda: tmp_path / "ws")
    material = tmp_path / "materials" / "cycle-brief.md"
    material.parent.mkdir(parents=True)
    material.write_text("authorized", encoding="utf-8")
    now = now_iso()
    conn.execute(
        "INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
        "title, split_plan_id, created_at) VALUES ('CY1','W1','L1','C1','c',"
        "'P1',?)", (now,))
    conn.execute(
        "INSERT INTO cycle_materials (material_id, plan_id, cycle_id, kind, "
        "ref, archived_path, created_at) VALUES ('M1','P1','CY1','note',"
        "'cycle-brief',?,?)", (str(material), now))
    conn.commit()

    viewer = visibility.ViewerScope(
        task_id="T1", role_slug="dev", workflow_id="W1", cycle_id="CY1",
        cycle_key="C1", slice_id="S2")
    allowed = visibility.authorize_file_read(conn, viewer, material)
    assert allowed["allowed"] is True
    assert allowed["visibility"] == "cycle"
    assert allowed["reason"] == "authorized_material"
