"""Canonical Roster resolution: task_assignees first, legacy assignee fallback."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow_contract
from anvil.services.workflow_definition import participants, validate
from anvil.util import ConflictError


def _conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    conn = connect(str(tmp_path / "roster.db"))
    for slug in ("pm", "dev", "worker"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    return conn


def test_legacy_assignee_is_roster_when_no_team_binding(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="legacy", assignee="worker")
        assert tasks_service.get(conn, task["id"])["assignees"] == []
        assert tasks_service.roster_roles(conn, task["id"]) == ["worker"]
        assert workflow_contract._roster_list(conn, task["id"]) == ["worker"]
        assert participants._participant_roles(conn, task["id"]) == {"worker"}
    finally:
        conn.close()


def test_team_roster_ignores_claim_time_assignee(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="team", assignees=["pm", "dev"])
        # A claim writes tasks.assignee; it must not become a third Roster member.
        conn.execute("UPDATE tasks SET assignee='dev' WHERE id=?", (task["id"],))
        conn.commit()
        assert sorted(tasks_service.roster_roles(conn, task["id"])) == ["dev", "pm"]
        assert participants._participant_roles(conn, task["id"]) == {"pm", "dev"}
    finally:
        conn.close()


def test_flat_workflow_must_cover_roster(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="flat", assignees=["pm", "dev"])
        with pytest.raises(ConflictError, match="pm"):
            validate.validate_role_coverage(conn, task["id"], {
                "steps": [{"id": "S1", "role": "dev"}],
            })
        validate.validate_role_coverage(conn, task["id"], {
            "steps": [
                {"id": "S1", "role": "pm"},
                {"id": "S2", "role": "dev", "depends_on": ["S1"]},
            ],
        })
    finally:
        conn.close()


# ---- #245: reserved / unknown role slugs at task boundaries --------------


def test_task_creation_rejects_reserved_and_unknown_roles(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        for kwargs in (
                {"assignee": "human"},
                {"assignees": ["system"]},
                {"planner": "workflow"},
                {"assignees": ["ghost-role"]},
                {"planner": "ghost-role"},
        ):
            with pytest.raises(ConflictError, match="保留字|unknown"):
                tasks_service.create(conn, title="bad", **kwargs)
    finally:
        conn.close()


def test_roster_assignment_rejects_reserved_and_unknown_roles(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="ok", assignees=["pm"])
        for fn in (tasks_service.assign_roles, tasks_service.add_assignees):
            with pytest.raises(ConflictError, match="保留字"):
                fn(conn, task["id"], ["human"])
            with pytest.raises(ConflictError, match="unknown role"):
                fn(conn, task["id"], ["ghost-role"])
        assert tasks_service.roster_roles(conn, task["id"]) == ["pm"]
    finally:
        conn.close()


def test_task_update_rejects_reserved_and_unknown_roles(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="ok", assignees=["pm"])
        with pytest.raises(ConflictError, match="保留字"):
            tasks_service.update(conn, task["id"], assignee="human")
        with pytest.raises(ConflictError, match="unknown"):
            tasks_service.update(conn, task["id"], planner="ghost-role")
        updated = tasks_service.update(conn, task["id"], assignee="pm")
        assert updated["assignee"] == "pm"
    finally:
        conn.close()


def test_human_actor_identity_remains_valid_outside_roles(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="human flow", assignees=["pm"])
        tasks_service.mention(conn, task["id"], "pm", "human", "请确认",
                              reply_required=True)
        assert tasks_service.waiting_for_human(conn, task["id"], "pm") is True
        conn.execute(
            "INSERT INTO decision_requests (id, task_id, workflow_id, slice_id, "
            "state, created_at) VALUES ('D1', ?, 'W1', 'S1', 'pending', 'now')",
            (task["id"],))
        conn.commit()
        row = conn.execute(
            "SELECT answered_by FROM decision_requests WHERE id='D1'").fetchone()
        assert row["answered_by"] is None
        conn.execute(
            "UPDATE decision_requests SET state='answered', answered_by='human' "
            "WHERE id='D1'")
        assert conn.execute(
            "SELECT answered_by FROM decision_requests WHERE id='D1'"
        ).fetchone()["answered_by"] == "human"
    finally:
        conn.close()


def test_agent_subtask_cannot_bypass_role_validation(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        parent = tasks_service.create(conn, title="parent", assignees=["pm"])
        with pytest.raises(ConflictError, match="保留字"):
            tasks_service.create(
                conn, title="child", parent_id=parent["id"],
                assignees=["human"], created_by="agent:pm")
        with pytest.raises(ConflictError, match="unknown role"):
            tasks_service.create(
                conn, title="child", parent_id=parent["id"],
                assignees=["ghost-role"], created_by="agent:pm")
    finally:
        conn.close()
