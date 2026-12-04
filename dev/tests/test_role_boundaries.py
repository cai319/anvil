"""#249: verifier and board reviewer Role integrity."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import findings as findings_service
from anvil.services import roles as roles_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError


def _conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    conn = connect(str(tmp_path / "roles.db"))
    for slug, definition in (
            ("dev", {}), ("qa", {}), ("auditor", {}),
            ("cindy", {"kind": "onboarding"}),
            ("off", {"enabled": False})):
        roles_service.create(conn, slug=slug, display_name=slug,
                             definition=definition)
    conn.execute("UPDATE roles SET enabled=0 WHERE slug='off'")
    conn.commit()
    return conn


def _task(conn, assignees=("dev",), *, board: bool = False):
    return tasks_service.create(
        conn, title="t", assignees=list(assignees),
        issue_board_enabled=board)


def _enable_board(conn, task):
    conn.execute(
        "UPDATE tasks SET issue_board_enabled=1, plan_first=1 WHERE id=?",
        (task["id"],))
    findings_service.ensure_board(conn, task["id"])
    conn.commit()


def _wf(conn, task, reviewer="qa", role="dev"):
    return wf_service.create_workflow(conn, task["id"], {
        "steps": [{"id": "S1", "title": "impl", "role": role,
                   "reviewer": reviewer}]})


def test_verifier_must_be_real_enabled_non_reserved_role(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = _task(conn)
        for reviewer, message in (
                ("human", "natural person"),
                ("system", "natural person"),
                ("ghost", "does not exist"),
                ("off", "disabled"),
                ("cindy", "onboarding"),
                ("dev", "differ from executor")):
            with pytest.raises(ConflictError, match=message):
                _wf(conn, task, reviewer=reviewer)
        wf = _wf(conn, task, reviewer="qa")
        assert wf["steps"][0]["verifier_role"] == "qa"
    finally:
        conn.close()


def test_loop_body_verifier_uses_same_validation(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = _task(conn)
        definition = {"steps": [{
            "id": "deliver", "title": "loop",
            "loop": {"cycles": ["C1"], "body": [
                {"id": "impl", "role": "dev", "verifier_role": "human"},
            ]},
        }]}
        with pytest.raises(ConflictError, match="natural person"):
            wf_service.create_workflow(conn, task["id"], definition)
        definition["steps"][0]["loop"]["body"][0]["verifier_role"] = "ghost"
        with pytest.raises(ConflictError, match="does not exist"):
            wf_service.create_workflow(conn, task["id"], definition)
        definition["steps"][0]["loop"]["body"][0]["verifier_role"] = "qa"
        wf_service.create_workflow(conn, task["id"], definition)
    finally:
        conn.close()


def test_board_reviewer_must_be_independent_from_implementer(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = _task(conn, assignees=("dev", "qa"))
        tasks_service.update(conn, task["id"], assignee="dev")
        _enable_board(conn, task)
        with pytest.raises(ConflictError, match="independent from the implementer"):
            findings_service.add_reviewers(
                conn, task["id"], ["dev"], by="human")
        board = findings_service.add_reviewers(
            conn, task["id"], ["qa"], by="human")
        assert board["board_reviewer_roles"] == ["qa"]
    finally:
        conn.close()


def test_workflow_implementer_cannot_be_board_reviewer(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = _task(conn)
        _wf(conn, task, reviewer="qa", role="dev")
        _enable_board(conn, task)
        with pytest.raises(ConflictError, match="independent from the implementer"):
            findings_service.add_reviewers(conn, task["id"], ["dev"], by="human")
    finally:
        conn.close()


def test_reviewer_cannot_author_findings_on_own_slice(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        task = _task(conn)
        wf = _wf(conn, task, reviewer="qa", role="dev")
        _enable_board(conn, task)
        conn.execute(
            "INSERT OR IGNORE INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (task["id"], "dev", "legacy", "now"))
        conn.commit()
        with pytest.raises(ConflictError, match="implementer"):
            findings_service.create_finding(
                conn, task["id"], "dev", {"title": "self review"})
        slice_id = wf["steps"][0]["step_id"]
        conn.execute(
            "UPDATE task_reviewers SET role_slug='qa' WHERE task_id=?",
            (task["id"],))
        conn.execute(
            "INSERT OR REPLACE INTO workflow_slices "
            "(id, workflow_id, slice_id, step_id, slice_kind, title, role_slug, "
            "status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("wfs-self", wf["id"], slice_id, slice_id, "flat", "impl",
             "qa", "pending", "now", "now"))
        conn.commit()
        with pytest.raises(ConflictError, match="own implementation"):
            findings_service.create_finding(
                conn, task["id"], "qa", {"title": "own slice"},
                workflow_id=wf["id"], slice_id=slice_id)
    finally:
        conn.close()
