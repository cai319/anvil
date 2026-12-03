"""Agent Inbox 拉模式：check 不推进 cursor、commit 前进、at-least-once、排除自己消息。"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import agent_inbox
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "ib.db"))
    now = now_iso()
    c.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','t','in_progress',?,?)",
              (now, now))
    c.commit()
    yield c
    c.close()


def test_check_commit_and_self_exclusion(conn):
    tasks_service.comment(conn, "T1", "pm", "PRD 已更新")
    tasks_service.comment(conn, "T1", "developer", "我自己的进展")   # 自己发的不进 inbox
    tasks_service.mention(conn, "T1", "tester", "developer", "请确认接口")

    items = agent_inbox.items(conn, "developer", "T1")
    texts = [i["text"] for i in items]
    assert any("PRD 已更新" in t for t in texts)
    assert any("请确认接口" in t for t in texts)
    assert not any("我自己的进展" in t for t in texts)

    # check 不推进 cursor：再次读取仍返回同一批（at-least-once）
    assert len(agent_inbox.items(conn, "developer", "T1")) == 2
    up_to = items[-1]["id"]
    agent_inbox.commit(conn, "developer", "T1", up_to)
    assert agent_inbox.unread_count(conn, "developer", "T1") == 0
    assert agent_inbox.items(conn, "developer", "T1") == []

    # 新消息继续可见
    tasks_service.comment(conn, "T1", "pm", "补充一条")
    assert agent_inbox.unread_count(conn, "developer", "T1") == 1


def test_slice_scoped_inbox_does_not_leak_or_advance_other_slice(conn):
    tasks_service.comment(conn, "T1", "pm", "A-only", slice_key="A")
    tasks_service.comment(conn, "T1", "pm", "B-only", slice_key="B")
    tasks_service.comment(conn, "T1", "pm", "task-wide")

    a_items = agent_inbox.items(conn, "developer", "T1", cycle_key="A")
    a_texts = [i["text"] for i in a_items]
    assert "A-only" in a_texts
    assert "task-wide" in a_texts
    assert "B-only" not in a_texts

    b_before = agent_inbox.items(conn, "developer", "T1", cycle_key="B")
    assert "B-only" in [i["text"] for i in b_before]
    agent_inbox.commit(conn, "developer", "T1", a_items[-1]["id"], cycle_key="A")

    # A 的 cursor 不影响 B；task-wide 是独立 cursor。
    assert agent_inbox.unread_count(conn, "developer", "T1", cycle_key="A") == 0
    assert agent_inbox.unread_count(conn, "developer", "T1", cycle_key="B") == 2
    assert agent_inbox.unread_count(conn, "developer", "T1") == 1


def _activity(conn, text, *, cycle_key=None, slice_key=None):
    cur = conn.execute(
        "INSERT INTO activities "
        "(task_id, role_slug, kind, payload_json, created_at, slice_key, cycle_key) "
        "VALUES ('T1','pm','comment',?,?,?,?)",
        (json.dumps({"body": text}), now_iso(), slice_key, cycle_key),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_cycle_scoped_inbox_uses_cycle_key(conn):
    """#240：scope 只用 canonical cycle_key；legacy 行由迁移回填。"""
    _activity(conn, "A-new", cycle_key="A", slice_key="A")
    _activity(conn, "B-only", cycle_key="B", slice_key="B")
    _activity(conn, "task-wide")

    texts = [i["text"] for i in agent_inbox.items(
        conn, "developer", "T1", cycle_key="A")]
    assert "A-new" in texts
    assert "task-wide" in texts
    assert "B-only" not in texts


def test_commit_cycle_key_writes_canonical_cycle_cursor(conn):
    _activity(conn, "A-1", cycle_key="A", slice_key="A")
    items = agent_inbox.items(conn, "developer", "T1", cycle_key="A")
    agent_inbox.commit(conn, "developer", "T1", items[-1]["id"], cycle_key="A")

    row = conn.execute(
        "SELECT scope, cycle_key, last_activity_id FROM context_inbox_cursors "
        "WHERE role_slug='developer' AND task_id='T1' AND scope='cycle' "
        "AND cycle_key='A'").fetchone()
    assert row is not None
    assert row["cycle_key"] == "A"
    # legacy cursor table is not written by the active path anymore.
    assert conn.execute(
        "SELECT COUNT(*) FROM role_inbox_cursors WHERE role_slug='developer' "
        "AND task_id='T1'").fetchone()[0] == 0
    assert agent_inbox.unread_count(
        conn, "developer", "T1", cycle_key="A") == 0


def test_cursor_read_uses_canonical_cycle_cursor(conn):
    """cursor 从 canonical context_inbox_cursors 按 cycle_key 读取。"""
    aid = _activity(conn, "A-seen", cycle_key="A", slice_key="A")
    conn.execute(
        "INSERT INTO context_inbox_cursors "
        "(cursor_id, role_slug, scope, task_id, cycle_key, last_activity_id, "
        " updated_at) VALUES ('cur-A','developer','cycle','T1','A',?,?)",
        (aid, now_iso()),
    )
    conn.commit()
    _activity(conn, "B-unseen", cycle_key="B", slice_key="B")

    assert agent_inbox.unread_count(
        conn, "developer", "T1", cycle_key="A") == 0
    assert agent_inbox.unread_count(
        conn, "developer", "T1", cycle_key="B") == 1
