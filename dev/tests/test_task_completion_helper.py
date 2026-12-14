"""Ticket #285: 任务完成副作用的共享 helper。

helper 只负责完成后的副作用（结束 runs、经验/RSI 捕获、下游通知），
``tasks.status`` 仍由调用方通过 ``transition_task`` 写入。
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import tasks as tasks_service
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "KNOWLEDGE_REPOS_DIR", data / "knowledge-repos")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "EXPERIENCE_CAPTURE_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    c = connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def _seed(conn) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("qa-role", "QA", "/tmp/qa-role", '{"rsi": {"enabled": true}}', now, now))
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,updated_at) "
        "VALUES ('T-SRC','源任务','done','qa-role',?,?)", (now, now))
    conn.execute(
        "INSERT INTO task_assignees (task_id,role_slug,joined_at) "
        "VALUES ('T-SRC','qa-role',?)", (now,))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES ('R-ACTIVE','qa-role','T-SRC','suspended',?)", (now,))
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T-DOWN','下游任务','todo',?,?)", (now, now))
    conn.execute(
        "INSERT INTO task_assignees (task_id,role_slug,joined_at) "
        "VALUES ('T-DOWN','qa-role',?)", (now,))
    conn.execute(
        "INSERT INTO task_deps (task_id,depends_on) VALUES ('T-DOWN','T-SRC')")
    conn.commit()


def test_complete_task_side_effects_covers_every_completion_effect(conn):
    _seed(conn)

    tasks_service.complete_task_side_effects(conn, "T-SRC", actor="qa-role")

    # 1) 结束活跃 runs
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R-ACTIVE'").fetchone()["status"] == "completed"

    # 2) 经验捕获（completion 草稿）
    capture = conn.execute(
        "SELECT trigger FROM knowledge_captures WHERE task_id='T-SRC'").fetchone()
    assert capture is not None and capture["trigger"] == "completion"

    # 3) RSI 观测
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE task_id='T-SRC' "
        "AND event_type='rsi.observation'").fetchone()[0] == 1

    # 4) 下游任务参与角色收到交接通知
    mentions = [json.loads(row["payload_json"]) for row in conn.execute(
        "SELECT payload_json FROM events WHERE task_id='T-DOWN' "
        "AND event_type='message.mention' ORDER BY id")]
    assert any(
        item.get("target") == "qa-role"
        and "上游任务 T-SRC 已完成" in str(item.get("message") or "")
        for item in mentions)

    # helper 不拥有 tasks.status：调用方负责状态迁移。
    assert tasks_service.get(conn, "T-SRC")["status"] == "done"


def test_explicit_completion_key_is_used_for_rsi_observation(conn):
    """An explicit completion key must flow through to the business-key
    observation; the mutable tasks.updated_at fallback must not win."""
    _seed(conn)
    conn.execute(
        "UPDATE tasks SET updated_at='1999-01-01T00:00:00+00:00' "
        "WHERE id='T-SRC'")
    conn.commit()

    tasks_service.complete_task_side_effects(
        conn, "T-SRC", actor="qa-role", completion_key="acceptance:42")

    payloads = [json.loads(row["payload_json"]) for row in conn.execute(
        "SELECT payload_json FROM events WHERE task_id='T-SRC' "
        "AND event_type='rsi.observation'")]
    assert len(payloads) == 1
    assert payloads[0]["completion_key"] == "acceptance:42"
    assert conn.execute(
        "SELECT completion_key FROM rsi_observations WHERE task_id='T-SRC'"
    ).fetchone()["completion_key"] == "acceptance:42"
