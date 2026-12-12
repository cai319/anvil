"""#343: four distinct operator kill switches, each independently callable.

The operations must not be entangled:

* stopping RSI cycles/evaluation does not stop publishing or touch workflows;
* stopping publishing does not stop in-flight workflows;
* pause/terminate is scoped to one workflow;
* rollback only moves new-workflow defaults and is snapshot-scoped.

Each operation has its own audit event.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import governance, operations, role_eval, role_space, roles
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.services.eval_runner import EvalWorker
from anvil.util import now_iso


WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "alpha", "depends_on": ["S1"]},
    ],
}
WF_BETA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "beta", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "beta", "depends_on": ["S1"]},
    ],
}


@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Setting up a published snapshot in these tests needs the #333 gate open.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def _seed_role(conn, slug: str = "alpha", body: str = "v1", *,
               rsi: bool = False) -> None:
    definition: dict = {"runtime": {"id": "claude-code"}}
    if rsi:
        definition["rsi"] = {"enabled": True}
    roles.create(conn, slug=slug, display_name=slug, definition=definition)
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n"
        f"身份 {body}\n"
        "<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")


def _task(conn, tid: str) -> None:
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


def _running_workflow(conn, *, tid: str, definition: dict = WF_ALPHA):
    _task(conn, tid)
    wf = wf_service.create_workflow(conn, tid, definition)
    started = wf_service.advance(conn, wf["id"], starter=_starter(conn, wf["id"]))
    assert started["started"] == ["S1"]
    run = conn.execute(
        "SELECT * FROM runs WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    return wf, dict(run)


def _audit(conn, action: str) -> list[dict]:
    return governance.list_audit(conn, action=action)


# ---------------------------------------------------------------------------
# 1. stop cycles/evaluation
# ---------------------------------------------------------------------------

def test_stop_cycles_does_not_stop_publishing_or_workflows(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "ops.db"))
    try:
        _seed_role(conn, rsi=True)
        published = role_space.publish(conn, "alpha", actor="human")
        wf, run = _running_workflow(conn, tid="T1")
        queued = role_eval.enqueue(
            conn, role_slug="alpha", suite_id="default",
            candidate_version=1, baseline_version=0)
        from anvil.services import rsi as rsi_service
        assert rsi_service.start_reflection(conn, "alpha") is not None

        result = operations.stop_cycles(
            conn, actor="human", reason="contain a bad cycle")
        assert result["operation"] == "cycles"
        assert result["stopped"] is True
        # No new reflection cycle can start while the switch is stopped.
        assert rsi_service.start_reflection(conn, "alpha") is None

        state = operations.status(conn)
        assert state["cycles"]["stopped"] is True
        assert state["publishing"]["stopped"] is False

        # Evaluation admission stops: a queued row is left untouched.
        assert EvalWorker(str(tmp_path / "ops.db")).process_once() is None
        row = conn.execute(
            "SELECT status FROM eval_runs WHERE id=?", (queued["id"],)).fetchone()
        assert row["status"] == "queued"

        # Publishing still works while cycles are stopped.
        (config.AGENTS_DIR / "alpha" / "PRINCIPLES.md").write_text(
            "准则 v2\n", encoding="utf-8")
        published_b = role_space.publish(conn, "alpha", actor="human")
        assert published_b["version"] != published["version"]

        # The in-flight workflow and its runs are untouched.
        assert wf_service.get_workflow(conn, wf["id"])["status"] == "running"
        run_after = conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)).fetchone()
        assert run_after["status"] == run["status"]

        stopped = _audit(conn, "operations.cycles.stop")
        assert stopped, "stopping cycles must be audited"
        assert stopped[0]["payload"]["reason"] == "contain a bad cycle"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. stop publishing
# ---------------------------------------------------------------------------

def test_stop_publishing_does_not_stop_inflight_workflows(tmp_path):
    conn = db.connect(str(tmp_path / "publish.db"))
    try:
        _seed_role(conn)
        published = role_space.publish(conn, "alpha", actor="human")
        wf, run = _running_workflow(conn, tid="T1")

        result = operations.stop_publishing(
            conn, actor="human", reason="freeze release")
        assert result["operation"] == "publishing"
        assert result["stopped"] is True
        assert operations.status(conn)["publishing"]["stopped"] is True
        assert operations.status(conn)["cycles"]["stopped"] is False

        # A new publish is refused; the publish pointer stays usable.
        (config.AGENTS_DIR / "alpha" / "PRINCIPLES.md").write_text(
            "准则 v2\n", encoding="utf-8")
        with pytest.raises(ValueError):
            role_space.publish(conn, "alpha", actor="human")
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == published["version"]
        assert _audit(conn, "operations.publishing.blocked"), \
            "a refused publish must be audited"

        # In-flight work is untouched by the publishing switch.
        assert wf_service.get_workflow(conn, wf["id"])["status"] == "running"
        run_after = conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)).fetchone()
        assert run_after["status"] == run["status"]

        assert _audit(conn, "operations.publishing.stop")
        operations.resume_publishing(conn, actor="human", reason="release ok")
        published_b = role_space.publish(conn, "alpha", actor="human")
        assert published_b["version"] != published["version"]
        assert _audit(conn, "operations.publishing.resume")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. pause / terminate one workflow
# ---------------------------------------------------------------------------

def test_pause_and_terminate_are_scoped_to_one_workflow(tmp_path):
    conn = db.connect(str(tmp_path / "wf.db"))
    try:
        _seed_role(conn)
        _seed_role(conn, slug="beta")
        published = role_space.publish(conn, "alpha", actor="human")
        role_space.publish(conn, "beta", actor="human")
        wf_a, run_a = _running_workflow(conn, tid="T1")
        wf_b, run_b = _running_workflow(conn, tid="T2", definition=WF_BETA)
        map_a = _stored_map(conn, wf_a["id"])
        map_b = _stored_map(conn, wf_b["id"])

        paused = operations.pause_workflow(
            conn, wf_a["id"], reason="critically bad version", actor="human")
        assert paused["operation"] == "pause"
        assert paused["workflow_id"] == wf_a["id"]
        assert paused["paused_runs"] == [run_a["id"]]
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_a["id"],)).fetchone()[
                "status"] == "suspended"
        # The other workflow is untouched.
        assert wf_service.get_workflow(conn, wf_b["id"])["status"] == "running"
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_b["id"],)).fetchone()[
                "status"] == run_b["status"]
        assert _stored_map(conn, wf_a["id"]) == map_a
        assert _stored_map(conn, wf_b["id"]) == map_b
        assert _audit(conn, "workflow.pause")

        terminated = operations.terminate_workflow(
            conn, wf_b["id"], reason="abandon bad run", actor="human")
        assert terminated["operation"] == "terminate"
        assert terminated["terminated"] is True
        assert wf_service.get_workflow(conn, wf_b["id"])["status"] == "terminated"
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_b["id"],)).fetchone()[
                "status"] == "abandoned"
        # Pausing A did not terminate it, and terminating B did not resume it.
        assert wf_service.get_workflow(conn, wf_a["id"])["status"] == "running"
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_a["id"],)).fetchone()[
                "status"] == "suspended"
        assert _stored_map(conn, wf_a["id"]) == map_a
        assert _audit(conn, "workflow.terminate")
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == published["version"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. rollback to a prior published snapshot
# ---------------------------------------------------------------------------

def test_rollback_operation_only_changes_new_workflow_defaults(tmp_path):
    conn = db.connect(str(tmp_path / "rollback.db"))
    try:
        _seed_role(conn)
        _seed_role(conn, slug="beta")
        pub_a = role_space.publish(conn, "alpha", actor="human")
        beta_pub = role_space.publish(conn, "beta", actor="human")
        wf_a, run_a = _running_workflow(conn, tid="T1")
        assert _stored_map(conn, wf_a["id"])["alpha"]["version"] == pub_a["version"]

        # Beta is published at v1; a later alpha publish must not touch it.
        (config.AGENTS_DIR / "alpha" / "PRINCIPLES.md").write_text(
            "准则 v2\n", encoding="utf-8")
        pub_b = role_space.publish(conn, "alpha", actor="human")
        assert pub_b["version"] != pub_a["version"]
        _task(conn, "T2")
        wf_b = wf_service.create_workflow(conn, "T2", WF_ALPHA)
        assert _stored_map(conn, wf_b["id"])["alpha"]["version"] == pub_b["version"]

        result = operations.rollback_role(
            conn, "alpha", pub_a["version"], actor="human",
            reason="revert bad release")
        assert result["operation"] == "rollback"
        assert result["version"] == pub_a["version"]
        assert result["previous_version"] == pub_b["version"]

        # New alpha workflows see A again; existing maps never move.
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == pub_a["version"]
        assert _stored_map(conn, wf_a["id"])["alpha"]["version"] == pub_a["version"]
        assert _stored_map(conn, wf_b["id"])["alpha"]["version"] == pub_b["version"]
        _task(conn, "T3")
        wf_c = wf_service.create_workflow(conn, "T3", WF_ALPHA)
        assert _stored_map(conn, wf_c["id"])["alpha"]["version"] == pub_a["version"]

        # The other role's publish pointer is untouched.
        assert role_space.publish_status(
            conn, "beta")["published"]["version"] == beta_pub["version"]

        # The in-flight run is not switched or terminated.
        run_after = conn.execute(
            "SELECT status, role_snapshot_version FROM runs WHERE id=?",
            (run_a["id"],)).fetchone()
        assert run_after["status"] == run_a["status"]
        assert run_after["role_snapshot_version"] == pub_a["version"]

        rolled = _audit(conn, "role.rollback")
        assert rolled, "rollback must be audited"
        assert rolled[0]["payload"]["version"] == pub_a["version"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Independence of the two global switches
# ---------------------------------------------------------------------------

def test_cycle_and_publishing_switches_are_independent(tmp_path):
    conn = db.connect(str(tmp_path / "independent.db"))
    try:
        operations.stop_cycles(conn, actor="human")
        operations.stop_publishing(conn, actor="human")
        assert operations.status(conn) == {
            "cycles": {"stopped": True},
            "publishing": {"stopped": True},
        }

        operations.resume_cycles(conn, actor="human")
        state = operations.status(conn)
        assert state["cycles"]["stopped"] is False
        assert state["publishing"]["stopped"] is True

        operations.resume_publishing(conn, actor="human")
        state = operations.status(conn)
        assert state["cycles"]["stopped"] is False
        assert state["publishing"]["stopped"] is False

        for action in ("operations.cycles.stop", "operations.cycles.resume",
                       "operations.publishing.stop",
                       "operations.publishing.resume"):
            assert _audit(conn, action), f"missing audit event: {action}"
    finally:
        conn.close()
