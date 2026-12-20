"""Copy into dev/tests/test_scheduler_probe.py in both archives and run pytest -s."""
from copy import deepcopy
import json
import os
from time import perf_counter_ns
from unittest.mock import patch

from anvil import scheduler
from anvil.db import connect
from anvil.services import invariant_audit, roles, runs, workflow
from tests.runtime_model.fakes import FakeOrchestrator
from tests.runtime_model.harness import _stub_config
from tests.test_workflow import WF
from tests.test_workflow_snapshot_map import _starter, _task


def test_scheduler_probe(tmp_path, monkeypatch):
    path = tmp_path / "gates.db"
    _stub_config(monkeypatch, tmp_path / "data", path)
    db = connect(str(path))
    orch = FakeOrchestrator()
    sched = scheduler.Scheduler(str(path), orch, daemon=None)
    sched._monotonic = lambda: 1.0  # stable maintenance cadence after warm-up
    wids = []
    try:
        for role in ("developer", "tester"):
            roles.create(db, slug=role, display_name=role, definition={})
        for index in range(4):
            task, role = f"T{index}", f"pm{index}"
            _task(db, task)
            roles.create(db, slug=role, display_name=role, definition={})
            definition = deepcopy(WF)
            definition["steps"][0]["role"] = role
            wid = workflow.create_workflow(db, task, definition)["id"]
            wids.append(wid)
            assert workflow.advance(db, wid, starter=_starter(db, wid))["started"] == ["S1"]
            rid = db.execute("SELECT id FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0]
            assert runs.set_status(db, rid, "running", from_statuses=("created",))
            workflow.submit_step(db, wid, "S1", role, "ready", run_id=rid)

        def tick():
            sched.tick_once()
            assert sched.last_tick_metrics["phase_failures"] == 0
            assert "advance.advance_workflows" in sched.last_phase_timings_ms

        def verify():
            assert not orch.pumps
            assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 4
            for wid in wids:
                wf = workflow.get_workflow(db, wid)
                assert wf["status"] == "running" and wf["waiting_for_human"]
                assert [s["status"] for s in wf["steps"]] == ["submitted"] + ["pending"] * 3
            report = invariant_audit.audit(db)
            assert report["ok"], report["violations"]
            return report["audited"]

        for _ in range(3):
            tick()
        before = verify()
        statements = []
        original = scheduler.open_conn

        def traced(*args, **kwargs):
            conn = original(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        with patch.object(scheduler, "open_conn", traced):
            tick()
        samples = []
        for _ in range(int(os.environ.get("PROBE_SAMPLES", "200"))):
            start = perf_counter_ns()
            tick()
            samples.append(perf_counter_ns() - start)
        assert verify() == before
        # Confirm the measured idle state still admits useful work after approval.
        workflow.review_step(db, wids[0], "S1", approve=True)
        tick()
        assert [s["status"] for s in workflow.get_workflow(db, wids[0])["steps"]] == [
            "approved", "running", "running", "pending"]
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 6
        print("SCHED_PROBE", json.dumps(dict(
            sql=len(statements), audited=before, samples_ns=samples)))
    finally:
        db.close()
