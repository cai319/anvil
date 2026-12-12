"""#340: pause/terminate act on one workflow and never switch its versions.

A critically bad release is contained by pausing or terminating a specific
workflow, not by silently moving its pinned role->snapshot map. Both operations
emit audit events visible in the task timeline.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import governance, ledger, role_space, roles
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Publishing is gated by #333; these tests set up a published snapshot.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "alpha", "depends_on": ["S1"]},
    ],
}


def _seed(conn) -> dict:
    roles.create(
        conn, slug="alpha", display_name="alpha",
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / "alpha"
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
    return role_space.publish(conn, "alpha", actor="human")


def _task(conn, tid: str = "T1") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,'todo',?,?)", (tid, "任务", now, now))
    conn.commit()


def _starter(conn, wid: str):
    def starter(role, task_id, prompt, step):
        return runs_service.create_run(
            conn, role, task_id, prompt=prompt,
            step_id=step["step_id"], workflow_id=wid,
            slice_key=step.get("cycle_key"), stage=step.get("stage"),
            origin="step")
    return starter


def _stored_map(conn, wid: str) -> dict:
    row = conn.execute(
        "SELECT role_snapshot_map FROM workflows WHERE id=?", (wid,)).fetchone()
    raw = row["role_snapshot_map"]
    return json.loads(raw) if raw else {}


def _running_workflow(conn, published: dict):
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)
    started = wf_service.advance(conn, wf["id"], starter=_starter(conn, wf["id"]))
    assert started["started"] == ["S1"]
    run = conn.execute(
        "SELECT * FROM runs WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert run["role_snapshot_version"] == published["version"]
    return wf, dict(run)


def test_pause_workflow_suspends_runs_without_switching_versions(tmp_path):
    conn = db.connect(str(tmp_path / "pause.db"))
    try:
        published = _seed(conn)
        wf, run = _running_workflow(conn, published)
        before_map = _stored_map(conn, wf["id"])

        result = wf_service.pause_workflow(
            conn, wf["id"], reason="critically bad version", actor="human")

        assert result["workflow_id"] == wf["id"]
        assert result["paused_runs"] == [run["id"]]
        after_run = conn.execute(
            "SELECT status, suspend_kind FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert after_run["status"] == "suspended"
        assert after_run["suspend_kind"] == "workflow_paused"
        # The workflow itself is not terminated and its version map is fixed.
        assert wf_service.get_workflow(conn, wf["id"])["status"] == "running"
        assert _stored_map(conn, wf["id"]) == before_map
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == published["version"]

        audits = governance.list_audit(conn, task_id="T1")
        paused = [r for r in audits if r["action"] == "workflow.pause"]
        assert paused, "pause must be visible in the audit timeline"
        assert paused[0]["payload"]["workflow_id"] == wf["id"]
        assert paused[0]["payload"]["reason"] == "critically bad version"
        timeline = [e["event_type"] for e in ledger.list_task_events(
            conn, "T1")["items"]]
        assert "audit.workflow.pause" in timeline
    finally:
        conn.close()


def test_terminate_workflow_keeps_versions_and_is_audited(tmp_path):
    conn = db.connect(str(tmp_path / "terminate.db"))
    try:
        published = _seed(conn)
        wf, run = _running_workflow(conn, published)
        before_map = _stored_map(conn, wf["id"])

        result = wf_service.terminate_workflow(
            conn, wf["id"], reason="critically bad version", actor="human")

        assert result["workflow_id"] == wf["id"]
        assert result["terminated"] is True
        assert wf_service.get_workflow(conn, wf["id"])["status"] == "terminated"
        assert _stored_map(conn, wf["id"]) == before_map
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == published["version"]
        after_run = conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)).fetchone()
        assert after_run["status"] == "abandoned"

        audits = governance.list_audit(conn, task_id="T1")
        terminated = [r for r in audits if r["action"] == "workflow.terminate"]
        assert terminated, "terminate must be visible in the audit timeline"
        assert terminated[0]["payload"]["workflow_id"] == wf["id"]
        assert terminated[0]["payload"]["reason"] == "critically bad version"
        timeline = [e["event_type"] for e in ledger.list_task_events(
            conn, "T1")["items"]]
        assert "audit.workflow.terminate" in timeline
    finally:
        conn.close()
