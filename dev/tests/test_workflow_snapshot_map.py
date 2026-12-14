"""#338: a workflow fixes role -> published snapshot at creation and inherits it.

These tests exercise the workflow-creation seam and the run-creation seam at the
highest level: what map a workflow persists, what version a retry/handoff/child
run resolves, and that a publish between two handoffs cannot change an in-flight
workflow. They deliberately do not read file-reader internals.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import role_space, roles
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso


@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Publishing is gated by #333; these tests set up published snapshots.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    # The pinned read path is an explicit cutover; workflow creation pins only
    # while the operator switch is on.
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)

# Two serial steps for the same role so a publish between them is observable.
WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "alpha", "depends_on": ["S1"]},
    ],
}

WF_ALPHA_BETA = {
    "steps": [
        {"id": "S1", "title": "规划", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "实现", "role": "beta", "depends_on": ["S1"]},
    ],
}


def _seed_role(conn, slug: str, body: str = "v1") -> None:
    roles.create(
        conn, slug=slug, display_name=slug,
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n"
        f"身份 {body}\n"
        "<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")


def _bump(conn, slug: str, body: str) -> dict:
    """Change live content then publish a new snapshot."""
    home = config.AGENTS_DIR / slug
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")
    return role_space.publish(conn, slug, actor="human")


def _conn(tmp_path, name: str = "wf-map.db"):
    return db.connect(str(tmp_path / name))


def _task(conn, tid: str = "T1") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,'todo',?,?)", (tid, "任务", now, now))
    conn.commit()


def _stored_map(conn, wid: str) -> dict:
    row = conn.execute(
        "SELECT role_snapshot_map FROM workflows WHERE id=?", (wid,)).fetchone()
    assert row is not None, "workflow row missing"
    raw = row["role_snapshot_map"]
    return json.loads(raw) if raw else {}


def _starter(conn, wid: str):
    def starter(role, task_id, prompt, step):
        return runs_service.create_run(
            conn, role, task_id, prompt=prompt,
            step_id=step["step_id"], workflow_id=wid,
            slice_key=step.get("cycle_key"), stage=step.get("stage"),
            origin="step")
    return starter


def test_workflow_creation_persists_role_snapshot_map(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        _seed_role(conn, "beta")
        pub_a = role_space.publish(conn, "alpha", actor="human")
        pub_b = role_space.publish(conn, "beta", actor="human")
        _task(conn)

        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA_BETA)
        wf_map = _stored_map(conn, wf["id"])

        assert wf_map["alpha"]["version"] == pub_a["version"]
        assert wf_map["alpha"]["manifest_digest"] == pub_a["manifest_digest"]
        assert wf_map["alpha"]["status"] == "pinned"
        assert wf_map["beta"]["version"] == pub_b["version"]
        assert wf_map["beta"]["status"] == "pinned"
    finally:
        conn.close()


def test_publish_between_handoffs_keeps_in_flight_workflow_on_old_snapshot(tmp_path):
    """ADR acceptance: publish A, create workflow, publish B mid-run, later
    steps still resolve A; a new workflow resolves B."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        first = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)

        started = wf_service.advance(conn, wf["id"], starter=_starter(conn, wf["id"]))
        assert started["started"] == ["S1"]
        first_run = conn.execute(
            "SELECT * FROM runs WHERE workflow_id=? AND step_id='S1'",
            (wf["id"],)).fetchone()
        assert first_run["role_snapshot_version"] == first["version"]

        wf_service.submit_step(conn, wf["id"], "S1", "alpha", "第一步完成")

        # Publish a new content version between the two handoffs.
        second = _bump(conn, "alpha", "v2")
        assert second["version"] != first["version"]

        started = wf_service.advance(conn, wf["id"], starter=_starter(conn, wf["id"]))
        assert started["started"] == ["S2"]
        second_run = conn.execute(
            "SELECT * FROM runs WHERE workflow_id=? AND step_id='S2'",
            (wf["id"],)).fetchone()
        # In-flight workflow stays on the map fixed at creation.
        assert second_run["role_snapshot_version"] == first["version"]
        assert second_run["role_snapshot_digest"] == first["manifest_digest"]

        # A workflow created after the publish resolves the new snapshot.
        _task(conn, "T2")
        wf2 = wf_service.create_workflow(conn, "T2", WF_ALPHA)
        assert _stored_map(conn, wf2["id"])["alpha"]["version"] == second["version"]
    finally:
        conn.close()


def test_retry_and_child_task_inherit_persisted_map_after_restart(tmp_path):
    """A retry or a derived child task restores the map; neither re-resolves
    the publish pointer that moved in between."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        first = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)

        # Move the publish pointer after the workflow was created.
        second = _bump(conn, "alpha", "v2")
        assert second["version"] != first["version"]

        # Retry / process restart: the run is recreated for the same workflow
        # and step, so it must use the persisted map (first), not the pointer.
        retry = runs_service.create_run(
            conn, "alpha", "T1", step_id="S1", workflow_id=wf["id"],
            origin="recovery")
        assert retry["role_snapshot_version"] == first["version"]
        assert retry["role_snapshot_digest"] == first["manifest_digest"]

        # Derived child task (delegation) copies the parent workflow map.
        child = tasks_service.create(
            conn, title="子任务", type="delegation",
            parent_id="T1", parent_step_id="S1")
        assert child["parent_workflow_id"] == wf["id"]
        child_run = runs_service.create_run(conn, "alpha", child["id"])
        assert child_run["role_snapshot_version"] == first["version"]
        assert child_run["role_snapshot_digest"] == first["manifest_digest"]

        # Dispatch child: no own workflow, linked via source_workflow_id.
        dispatched = tasks_service.create(
            conn, title="派遣子任务", type="dispatch", parent_id="T1")
        tasks_service.update_task_fields(
            conn, dispatched["id"], fields={"source_workflow_id": wf["id"]})
        dispatch_run = runs_service.create_run(conn, "alpha", dispatched["id"])
        assert dispatch_run["role_snapshot_version"] == first["version"]
        assert dispatch_run["role_snapshot_digest"] == first["manifest_digest"]
    finally:
        conn.close()


def test_role_outside_workflow_map_fails_before_model_invocation(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        _seed_role(conn, "beta")
        role_space.publish(conn, "alpha", actor="human")
        role_space.publish(conn, "beta", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)  # only alpha

        run = runs_service.create_run(
            conn, "beta", "T1", workflow_id=wf["id"], step_id="S9",
            origin="step")

        assert run["status"] == "failed"
        assert run["failure_class"] == "role_snapshot_unavailable"
        assert run["role_snapshot_version"] is None
        from anvil.services import governance
        actions = [r["action"] for r in governance.list_audit(conn, role="beta")]
        assert "run.snapshot_unavailable" in actions
    finally:
        conn.close()


def test_routable_role_set_is_fixed_at_creation(tmp_path):
    """Roles declared for a workflow (including loop body roles that are not
    dispatched yet) are pinned when the workflow is created."""
    conn = _conn(tmp_path)
    try:
        for slug in ("alpha", "beta", "gamma"):
            _seed_role(conn, slug)
            role_space.publish(conn, slug, actor="human")
        _task(conn, "T1")
        definition = {
            "steps": [
                {"id": "S1", "title": "准备", "role": "alpha", "depends_on": []},
                {"id": "S2", "title": "循环", "depends_on": ["S1"], "loop": {
                    "cycles": [{"key": "c1", "title": "一轮"}],
                    "body": [
                        {"id": "audit", "title": "审计", "role": "beta"},
                        {"id": "verify", "title": "复核", "role": "gamma",
                         "depends_on": ["audit"]},
                    ],
                }},
            ],
        }
        wf = wf_service.create_workflow(conn, "T1", definition)
        declared = wf_service.definition_roles(definition)
        assert {"alpha", "beta", "gamma"} <= declared
        wf_map = _stored_map(conn, wf["id"])
        assert set(wf_map) >= declared
        # Not one of the loop roles has run yet, yet each is pinned.
        for slug in ("beta", "gamma"):
            assert wf_map[slug]["status"] == "pinned"
    finally:
        conn.close()


def test_task_scoped_run_inherits_the_tasks_workflow_map_without_workflow_id(
        tmp_path):
    """POST /runs, governance wake and closeout findings runs have no explicit
    ``workflow_id``; they still inherit the task's running workflow map instead
    of re-resolving the publish pointer."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        first = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)
        second = _bump(conn, "alpha", "v2")
        assert second["version"] != first["version"]

        # No workflow_id: the task's own running workflow map is used.
        run = runs_service.create_run(conn, "alpha", "T1")
        assert run["role_snapshot_version"] == first["version"]
        assert run["role_snapshot_digest"] == first["manifest_digest"]
        assert run["role_snapshot_status"] == "pinned"
    finally:
        conn.close()


def test_task_scoped_planner_run_outside_workflow_uses_publish_pointer(
        tmp_path):
    """A task-scoped run of a role outside the workflow map (Cindy) must not
    inherit a map that cannot name it. It resolves its own publish pointer;
    only workflow-bound runs still fail closed when their role is missing."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        role_space.publish(conn, "alpha", actor="human")
        _seed_role(conn, "cindy")
        cindy = role_space.publish(conn, "cindy", actor="human")
        _task(conn, "T1")
        wf_service.create_workflow(conn, "T1", WF_ALPHA)  # alpha only

        run = runs_service.create_run(conn, "cindy", "T1")

        assert run["status"] != "failed"
        assert run["failure_class"] is None
        assert run["role_snapshot_status"] == "pinned"
        assert run["role_snapshot_version"] == cindy["version"]
        assert run["role_snapshot_digest"] == cindy["manifest_digest"]
    finally:
        conn.close()


def test_workflow_creation_keeps_unpinned_when_cutover_flag_is_off(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")
        role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)

        wf_map = _stored_map(conn, wf["id"])
        assert wf_map["alpha"]["status"] == "unpinned"
        assert wf_map["alpha"]["version"] is None

        run = runs_service.create_run(
            conn, "alpha", "T1", workflow_id=wf["id"], step_id="S1",
            origin="step")
        assert run["status"] == "created"
        assert run["role_snapshot_version"] is None
        assert run["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()


def test_unpublished_role_is_an_explicit_unpinned_entry(tmp_path):
    """Migration compatibility: a Role with no publish pointer is recorded as
    an explicit `unpinned` entry (not silently omitted), so the run keeps the
    legacy live path instead of failing as 'outside the map'."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn, "alpha")  # never published
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)

        wf_map = _stored_map(conn, wf["id"])
        assert wf_map["alpha"]["status"] == "unpinned"
        assert wf_map["alpha"]["version"] is None

        run = runs_service.create_run(
            conn, "alpha", "T1", workflow_id=wf["id"], step_id="S1",
            origin="step")
        assert run["status"] == "created"
        assert run["role_snapshot_version"] is None
        assert run["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()
