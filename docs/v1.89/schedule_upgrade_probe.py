"""Open one disposable fleet in four processes: old, new, old, new."""
import os
from pathlib import Path

from anvil import db, scheduler
from anvil.services import human_todos, invariant_audit, roles, runs, workflow
from tests.runtime_model.fakes import FakeOrchestrator
from tests.runtime_model.harness import _stub_config
from tests.test_workflow import WF
from tests.test_workflow_snapshot_map import _starter, _task


def test_schedule_upgrade(monkeypatch):
    root = Path(os.environ["PROBE_DIR"])
    stage = os.environ["PROBE_STAGE"]
    path = root / "upgrade.db"
    marker = root / "marker"
    assert stage in {"seed", "upgrade", "rollback", "resume"}
    assert path.exists() == (stage != "seed")
    _stub_config(monkeypatch, root / "data", path)
    conn = db.connect(str(path))
    try:
        assert db.schema_version(conn) == 5
        if stage == "seed":
            _task(conn, "T1")
            for role in ("pm", "developer", "tester"):
                roles.create(conn, slug=role, display_name=role, definition={})
            wid = workflow.create_workflow(conn, "T1", WF)["id"]
            workflow.advance(conn, wid, starter=_starter(conn, wid))
            rid = conn.execute("SELECT id FROM runs").fetchone()[0]
            runs.set_status(conn, rid, "running", from_statuses=("created",))
            workflow.submit_step(conn, wid, "S1", "pm", "ready", run_id=rid)
            assert not conn.execute("SELECT 1 FROM sqlite_master WHERE "
                                    "name='workflow_schedule'").fetchone()
        else:
            wid = conn.execute("SELECT id FROM workflows").fetchone()[0]

        def version():
            return conn.execute("SELECT version FROM workflow_schedule "
                                "WHERE workflow_id=?", (wid,)).fetchone()[0]

        if stage == "upgrade":
            marker.write_bytes(version())
        if stage == "rollback":
            assert version() == marker.read_bytes()
            workflow.review_step(conn, wid, "S1", approve=True)
            assert version() != marker.read_bytes()
        if stage == "resume":
            sched = scheduler.Scheduler(str(path), FakeOrchestrator(), daemon=None)
            sched.tick_once()
            assert sched.last_tick_metrics["phase_failures"] == 0
            assert len(sched.orchestrator.pumps) == 2
        expected = {
            "rollback": ["approved", "pending", "pending", "pending"],
            "resume": ["approved", "running", "running", "pending"],
        }.get(stage, ["submitted", "pending", "pending", "pending"])
        steps = workflow.get_workflow(conn, wid)["steps"]
        assert [s["status"] for s in steps] == expected
        if stage == "resume":
            assert sorted((rid, event) for rid, event, _ in sched.orchestrator.pumps) == sorted(
                (s["run_id"], "wake") for s in steps if s["status"] == "running")
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == (3 if stage == "resume" else 1)
        assert conn.execute("PRAGMA quick_check").fetchall()[0][0] == "ok"
        human_todos.sync(conn)  # same materialization as app startup
        report = invariant_audit.audit(conn)
        assert report["ok"], report["violations"]
    finally:
        conn.close()
