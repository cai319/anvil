"""Copy into dev/tests/test_scheduler_probe.py in both archives and run pytest -s."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
import sqlite3
from time import perf_counter_ns
from unittest.mock import patch

from anvil import scheduler
from anvil.db import connect
from anvil.services import evidence_remediation, invariant_audit, roles, runs, workflow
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
    stride = float(os.environ.get("PROBE_TICK_SECONDS", "0"))
    clock = 1.0
    sched._monotonic = lambda: clock
    count = int(os.environ.get("PROBE_WORKFLOWS", "4"))
    approvals = int(os.environ.get("PROBE_APPROVALS", "1"))
    wids = []
    try:
        for role in ("developer", "tester"):
            roles.create(db, slug=role, display_name=role, definition={})
        for index in range(count):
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
            nonlocal clock
            clock += stride
            sched.tick_once()
            assert sched.last_tick_metrics["phase_failures"] == 0
            assert "advance.advance_workflows" in sched.last_phase_timings_ms

        def verify():
            assert not orch.pumps
            assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == count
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

        phase_sql = {}
        record = sched._record_phase_timing

        def tracked(domain, name, started):
            phase_sql[f"{domain}.{name}"] = len(statements) - sum(phase_sql.values())
            return record(domain, name, started)

        attribution = {}
        traces = []

        def counted(name, fn):
            def call(*args, **kwargs):
                begin = len(statements)
                result = fn(*args, **kwargs)
                attribution[name] = attribution.get(name, 0) + len(statements) - begin
                return result
            return call

        with (patch.object(scheduler, "open_conn", traced),
              patch.object(sched, "_record_phase_timing", tracked), ExitStack() as stack):
            if os.environ.get("PROBE_ATTRIBUTION") == "1":
                for owner, key in ((evidence_remediation, "scan_workflows"),
                                   (workflow, "advance"), (sched, "_nudge_stalled")):
                    stack.enter_context(patch.object(owner, key, counted(key, getattr(owner, key))))
            for _ in range(int(os.environ.get("PROBE_TRACE_TICKS", "1"))):
                phase_sql.clear()
                attribution.clear()
                statements.clear()
                tick()
                traces.append(dict(sql=len(statements), **attribution))
        if attribution:
            print("SCHED_ATTRIBUTION", json.dumps(traces[-1]))
        samples = []
        for _ in range(int(os.environ.get("PROBE_SAMPLES", "200"))):
            start = perf_counter_ns()
            tick()
            samples.append(perf_counter_ns() - start)
        assert verify() == before
        # Save an isolated waiting fleet. Each trial releases exactly one
        # gate. Restore and rewarm outside the measured interval so previous
        # trials cannot consume a shared developer/tester slot.
        saved = sqlite3.connect(":memory:")
        try:
            if approvals > 1:
                assert not db.in_transaction
                db.backup(saved)
            approval_ns = []
            for index in range(approvals):
                if index:
                    saved.backup(db)
                    tick()
                target = wids[index % count]
                start = perf_counter_ns()
                workflow.review_step(db, target, "S1", approve=True)
                tick()
                approval_ns.append(perf_counter_ns() - start)
                wf = workflow.get_workflow(db, target)
                assert [s["status"] for s in wf["steps"]] == [
                    "approved", "running", "running", "pending"]
                assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == count + 2
                started = [s["run_id"] for s in wf["steps"] if s["status"] == "running"]
                assert sorted((rid, event) for rid, event, _ in orch.pumps) == sorted(
                    (rid, "wake") for rid in started)
                orch.pumps.clear()
        finally:
            saved.close()
        print("SCHED_PROBE", json.dumps(dict(
            sql=len(statements), phase_sql=phase_sql, audited=before, traces=traces,
            tick_seconds=stride, maintenance_seconds=sched.slow_phase_interval,
            samples_ns=samples, approval_ns=approval_ns)))
    finally:
        db.close()
