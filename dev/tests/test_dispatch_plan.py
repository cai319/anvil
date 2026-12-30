"""#478: read-only dispatch plan -> single-transaction commit kernel."""
from __future__ import annotations

import sqlite3

import pytest

from anvil.services import dispatch_plan, leases
from anvil.services import workflow as wf_service
from tests.runtime_model import ScenarioHarness


class _ReadOnlyConnection:
    """Proxy that fails if the planner executes anything other than a SELECT."""

    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql, *args, **kwargs):
        text = str(sql).strip()
        self.queries.append(text)
        first = text.split(None, 1)[0].upper() if text else ""
        if first not in ("SELECT", "PRAGMA", "WITH", "EXPLAIN"):
            raise AssertionError(f"plan must be read-only, got: {text}")
        return self._conn.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        raise AssertionError(f"plan must be read-only, got executemany: {sql}")

    def commit(self):
        raise AssertionError("plan must not commit")

    def rollback(self):
        raise AssertionError("plan must not rollback")

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _statuses(conn, workflow_id: str) -> dict[str, str]:
    return {
        row["step_id"]: row["status"]
        for row in conn.execute(
            "SELECT step_id, status FROM workflow_steps "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,))
    }


def test_build_plan_is_read_only_and_explains_ready_and_blocked(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-PLAN")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "实现", "role": "developer"},
            {"id": "S2", "title": "验证", "role": "developer",
             "depends_on": ["S1"]},
        ]})
        wid = wf["id"]
        readonly = _ReadOnlyConnection(harness.conn)

        plan = dispatch_plan.build_plan(readonly, wid)

        assert plan["workflow_id"] == wid
        assert plan["workflow_status"] == "running"
        assert [item["slice_id"] for item in plan["dispatches"]] == ["S1"]
        pending = {item["slice_id"]: item for item in plan["pending"]}
        assert pending["S1"]["ready"] is True
        assert pending["S1"]["action"] == "dispatch"
        assert pending["S2"]["ready"] is False
        assert pending["S2"]["blocked_reason"] == "dependency"
        assert pending["S2"]["blocked"]["object_id"] == "S1"
        # The plan is read-only: no lifecycle write happened.
        assert _statuses(harness.conn, wid) == {"S1": "pending", "S2": "pending"}
        assert readonly.queries
    finally:
        harness.close()


def test_plan_commit_single_transaction_is_idempotent(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-COMMIT")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "实现", "role": "developer"},
        ]})
        wid = wf["id"]
        plan = dispatch_plan.build_plan(harness.conn, wid)
        starter = harness.executor._starter_for(harness.conn, wid)

        first = dispatch_plan.commit_plan(
            harness.conn, plan, starter=starter, commit=True)

        assert first["started"] == ["S1"]
        assert _statuses(harness.conn, wid) == {"S1": "running"}
        step = harness.conn.execute(
            "SELECT status, run_id, lease_id, fence_token FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "running"
        assert step["run_id"]
        assert step["lease_id"] and step["fence_token"] == 1

        # Replaying the same plan is a no-op: no second run and no new lease.
        second = dispatch_plan.commit_plan(
            harness.conn, plan, starter=starter, commit=True)
        assert second["started"] == []
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)
        ).fetchone()[0] == 1
        leases = harness.conn.execute(
            "SELECT COUNT(*) FROM leases WHERE resource_key=?",
            (f"{wid}:S1",)).fetchall()
        assert len(leases) == 1
        assert harness.conn.execute(
            "SELECT fence_token FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()["fence_token"] == 1
    finally:
        harness.close()


class _QueryCounter:
    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        return self._conn.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _set_role_concurrency(conn, slug: str, value: int) -> None:
    import json
    row = conn.execute(
        "SELECT definition_json FROM roles WHERE slug=?", (slug,)).fetchone()
    definition = json.loads(row["definition_json"] or "{}")
    definition.setdefault("concurrency", {})["max_parallel"] = value
    conn.execute(
        "UPDATE roles SET definition_json=? WHERE slug=?",
        (json.dumps(definition), slug))
    conn.commit()


def test_role_capacity_and_parallel_independent_lanes(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-CAP")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "D1", "title": "dev 1", "role": "developer"},
            {"id": "D2", "title": "dev 2", "role": "developer"},
            {"id": "Q1", "title": "qa 1", "role": "tester"},
        ]})
        wid = wf["id"]
        # Default role capacity is 1: one developer slot plus one tester slot.
        plan = dispatch_plan.build_plan(harness.conn, wid)
        assert [d["slice_id"] for d in plan["dispatches"]] == ["D1", "Q1"]
        pending = {p["slice_id"]: p for p in plan["pending"]}
        assert pending["D1"]["ready"] is True
        assert pending["Q1"]["ready"] is True
        assert pending["D2"]["blocked_reason"] == "role_busy"

        # Explicit role concurrency=2 lets both independent developer lanes
        # dispatch in the same plan (capacity allocation).
        _set_role_concurrency(harness.conn, "developer", 2)
        plan2 = dispatch_plan.build_plan(harness.conn, wid)
        assert [d["slice_id"] for d in plan2["dispatches"]] == [
            "D1", "D2", "Q1"]
        resources = plan2["resources"]
        assert resources["roles"]["developer"]["limit"] == 2
        assert resources["roles"]["developer"]["used"] == 2
    finally:
        harness.close()


def test_resource_pool_and_system_capacity_are_respected(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-POOL")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "D1", "title": "dev", "role": "developer"},
            {"id": "Q1", "title": "qa", "role": "tester"},
        ]})
        wid = wf["id"]
        # Both roles share fake-runtime; cap the runtime pool at 1.
        harness.conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('max_parallel_runtime', '1', '2026-01-01T00:00:00+00:00') "
            "ON CONFLICT(key) DO UPDATE SET value='1'")
        harness.conn.commit()
        plan = dispatch_plan.build_plan(harness.conn, wid)
        assert [d["slice_id"] for d in plan["dispatches"]] == ["D1"]
        pending = {p["slice_id"]: p for p in plan["pending"]}
        assert pending["Q1"]["blocked_reason"] == "runtime_busy"
        assert pending["Q1"]["blocked"]["evidence"]["pool"] == "runtime"
        assert plan["resources"]["runtimes"]["fake-runtime"] == {
            "limit": 1, "used": 1}

        # Existing active run consumes the system pool even when its role has no
        # runtime mapping in the roles table.
        harness.conn.execute("UPDATE settings SET value='10' "
                             "WHERE key='max_parallel_runtime'")
        harness.conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T-OTHER','other','in_progress','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:00:00+00:00')")
        harness.conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-ACTIVE','orphan-role','T-OTHER','running',"
            "'2026-01-01T00:00:00+00:00')")
        harness.conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('max_parallel_system', '1', '2026-01-01T00:00:00+00:00') "
            "ON CONFLICT(key) DO UPDATE SET value='1'")
        harness.conn.commit()
        plan_system = dispatch_plan.build_plan(harness.conn, wid)
        assert plan_system["dispatches"] == []
        pending_system = {p["slice_id"]: p for p in plan_system["pending"]}
        assert pending_system["D1"]["blocked_reason"] == "runtime_busy"
        assert pending_system["D1"]["blocked"]["evidence"]["pool"] == "system"
    finally:
        harness.close()


@pytest.mark.parametrize("pool", ["runtime", "system"])
def test_communication_reserve_rechecked_at_commit(tmp_path, monkeypatch, pool):
    from anvil.services import governance

    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "D", "title": "dev", "role": "developer"},
            {"id": "Q", "title": "qa", "role": "tester"},
        ]})["id"]
        governance.set_setting(conn, f"max_parallel_{pool}", 2)
        plan = dispatch_plan.build_plan(conn, wid)
        assert len(plan["dispatches"]) == 2

        # A configuration change does not invalidate the workflow version.
        with sqlite3.connect(harness.db_path) as writer:
            governance.set_setting(writer, "communication_reserve", 1)
        starter = harness.executor._starter_for(conn, wid)
        result = dispatch_plan.commit_plan(conn, plan, starter=starter)
        assert result.get("note") == "stale_capacity"
        assert not leases.for_workflow(conn, wid)

        fresh = dispatch_plan.build_plan(conn, wid)
        assert len(fresh["dispatches"]) == 1
        [blocked] = fresh["blocked"]
        evidence = blocked["blocked"]["evidence"]
        assert evidence["pool"] == pool and evidence["limit"] == 1
        resources = fresh["resources"]
        assert resources["limits"][pool] == 2
        assert resources["limits"]["communication_reserve"] == 1
        assert dispatch_plan.commit_plan(conn, fresh, starter=starter)["started"] == ["D"]
    finally:
        harness.close()


def test_communication_reserve_tracks_each_runtime_and_system(tmp_path, monkeypatch):
    from anvil.services import governance

    harness = ScenarioHarness(tmp_path, monkeypatch, roles=("developer", "local", "remote"))
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "D", "title": "dev", "role": "developer"},
        ]})["id"]
        governance.update_limits(conn, max_parallel_runtime=2, max_parallel_system=3)
        governance.set_setting(conn, "communication_reserve", 1)
        other = harness.create_task("T-OTHER")
        conn.execute("UPDATE roles SET definition_json=json_set(definition_json, "
                     "'$.runtime.id', 'other-runtime') WHERE slug='remote'")
        conn.executemany(
            "INSERT INTO runs (id, role_slug, task_id, status, origin, stage, started_at) "
            "VALUES (?, ?, ?, 'created', ?, ?, ?)",
            [(role, role, other, origin, stage, harness.clock.now_iso())
             for role, origin, stage in (("local", "dispatch", "work"),
                                         ("remote", "mention", "reply"))])
        conn.commit()
        plan = dispatch_plan.build_plan(conn, wid)
        # The remote reply occupies the system reserve, but not the local one.
        assert not plan["dispatches"]
        assert plan["resources"]["system"]["limit"] == 3
        runtimes = plan["resources"]["runtimes"]
        assert runtimes["fake-runtime"]["limit"] == 1
        assert runtimes["other-runtime"]["limit"] == 2

        # Both reserves are now occupied. Dispatch the remaining execution slot.
        conn.execute("UPDATE runs SET origin='mention', stage='reply' WHERE id='local'")
        conn.commit()
        plan = dispatch_plan.build_plan(conn, wid)
        assert plan["resources"]["runtimes"]["fake-runtime"]["limit"] == 2
        starter = harness.executor._starter_for(conn, wid)
        assert dispatch_plan.commit_plan(conn, plan, starter=starter)["started"] == ["D"]
    finally:
        harness.close()


def test_retry_priority_and_lane_failure_barrier_in_plan(
        tmp_path, monkeypatch):
    from tests.runtime_model import loop_failure_definition

    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-RETRY")
        wf = harness.create_workflow(
            task_id, loop_failure_definition(cycle_keys=("C1", "C2")))
        wid = wf["id"]
        # C1 implement failed; C2 implement must be lane_barrier blocked.
        ok = harness.conn.execute(
            "UPDATE workflow_slices SET status='failed', failure_reason='boom' "
            "WHERE workflow_id=? AND slice_id='deliver.C1.implement'", (wid,))
        assert ok.rowcount == 1
        harness.conn.commit()
        plan = dispatch_plan.build_plan(harness.conn, wid)
        pending = {p["slice_id"]: p for p in plan["pending"]}
        assert pending["deliver.C2.implement"]["blocked_reason"] == "lane_barrier"
        assert "deliver.C1.implement" not in [
            d["slice_id"] for d in plan["dispatches"]]

        # Retry priority: a due retrying Slice wins the sole role slot over a
        # fresh Slice declared earlier.
        harness.create_task("T-CONTEST")
        wf2 = harness.create_workflow(
            "T-CONTEST", {"steps": [
                {"id": "FRESH", "title": "fresh", "role": "developer"},
                {"id": "RETRY", "title": "retry", "role": "developer"},
            ]})
        harness.conn.execute(
            "UPDATE workflow_steps SET recovery_count=1, "
            "failure_reason='agent_exit_1', "
            "next_retry_at='2025-12-31T23:59:00+00:00' "
            "WHERE workflow_id=? AND step_id='RETRY'", (wf2["id"],))
        harness.conn.commit()
        plan2 = dispatch_plan.build_plan(harness.conn, wf2["id"])
        assert [d["slice_id"] for d in plan2["dispatches"]] == ["RETRY"]
        pending2 = {p["slice_id"]: p for p in plan2["pending"]}
        assert pending2["FRESH"]["blocked_reason"] == "role_busy"
    finally:
        harness.close()


def test_plan_query_count_is_constant_not_per_slice(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        counts = {}
        for label, size in (("small", 5), ("large", 60)):
            task_id = harness.create_task(f"T-{label.upper()}")
            steps = [{"id": f"S{i}", "title": f"step {i}",
                      "role": "developer"}
                     for i in range(size)]
            wf = harness.create_workflow(task_id, {"steps": steps})
            counter = _QueryCounter(harness.conn)
            plan = dispatch_plan.build_plan(counter, wf["id"])
            assert plan["summary"]["pending_count"] == size
            counts[label] = len(counter.queries)
        assert counts["large"] <= counts["small"] + 2, counts
        assert counts["large"] < size * 2
    finally:
        harness.close()


@pytest.mark.parametrize("expired_lease", [False, True])
def test_commit_failure_rolls_back_every_planned_dispatch(
        tmp_path, monkeypatch, expired_lease):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-ATOMIC")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "D1", "title": "dev", "role": "developer"},
            {"id": "Q1", "title": "qa", "role": "tester"},
        ]})
        wid = wf["id"]
        plan = dispatch_plan.build_plan(harness.conn, wid)
        assert len(plan["dispatches"]) == 2
        if expired_lease:
            key = f"{wid}:{plan['dispatches'][1]['slice_id']}"
            old = leases.acquire(harness.conn, "step", key, holder="previous")
            harness.conn.execute("UPDATE leases SET expires_at='2000-01-01' WHERE id=?",
                                 (old["id"],))
            harness.conn.commit()
        calls = {"n": 0}
        base_starter = harness.executor._starter_for(harness.conn, wid)

        def flaky_starter(role, task_id, prompt, step):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("starter failed on second dispatch")
            return base_starter(role, task_id, prompt, step)

        with pytest.raises(RuntimeError, match="starter failed"):
            dispatch_plan.commit_plan(
                harness.conn, plan, starter=flaky_starter, commit=True)
        harness.conn.rollback()
        assert _statuses(harness.conn, wid) == {"D1": "pending", "Q1": "pending"}
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)
        ).fetchone()[0] == 0
        if expired_lease:
            assert leases.active(harness.conn, "step", key) is None
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM leases WHERE resource_key LIKE ?",
            (f"{wid}:%",)).fetchone()[0] == int(expired_lease)
    finally:
        harness.close()


def test_shadow_mode_records_zero_diff_and_keeps_legacy_behavior(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch,
        config_overrides={"SCHEDULER_DISPATCH_MODE": "shadow"})
    try:
        task_id = harness.create_task("T-SHADOW-OK")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "dev", "role": "developer"},
            {"id": "S2", "title": "qa", "role": "tester",
             "depends_on": ["S1"]},
        ]})
        wid = wf["id"]
        result = harness.executor.start(harness.conn, wid)

        assert result == ["S1"]
        # advance result carries the shadow comparison summary.
        raw = wf_service.advance(
            harness.conn, wid, starter=harness.executor._starter_for(
                harness.conn, wid))
        # (No second slice is ready yet; comparison remains zero-diff.)
        assert raw["shadow"]["same"] is True
        assert raw["shadow"]["differences"] == []
        diffs = harness.conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action=?",
            (dispatch_plan.AUDIT_SHADOW_DIFF,)).fetchone()[0]
        assert diffs == 0
        audits = harness.conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action=?",
            (dispatch_plan.AUDIT_SHADOW,)).fetchone()[0]
        assert audits >= 2
    finally:
        harness.close()


def test_shadow_records_difference_and_plan_switch_changes_behavior(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch,
        config_overrides={"SCHEDULER_DISPATCH_MODE": "shadow"})
    try:
        task_id = harness.create_task("T-SHADOW-DIFF")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "D1", "title": "dev 1", "role": "developer"},
            {"id": "D2", "title": "dev 2", "role": "developer"},
        ]})
        wid = wf["id"]
        _set_role_concurrency(harness.conn, "developer", 2)
        result = wf_service.advance(
            harness.conn, wid,
            starter=harness.executor._starter_for(harness.conn, wid))
        # Legacy behavior still wins in shadow mode: old dispatcher serializes
        # the same role regardless of the new capacity allocation.
        assert result["started"] == ["D1"]
        assert result["shadow"]["same"] is False
        assert any(diff["kind"] == "dispatch_order"
                   for diff in result["shadow"]["differences"])
        row = harness.conn.execute(
            "SELECT payload_json FROM audit WHERE action=? ORDER BY id DESC LIMIT 1",
            (dispatch_plan.AUDIT_SHADOW_DIFF,)).fetchone()
        assert row is not None
        report = dispatch_plan.shadow_report(harness.conn, workflow_id=wid)
        assert report["diff_comparisons"] >= 1
        assert report["total_differences"] >= 1

        # Switch the flag to plan -> capacity allocation now dispatches the
        # second developer Slice (D1 is still running).
        import json
        from anvil import config as app_config
        monkeypatch.setattr(app_config, "SCHEDULER_DISPATCH_MODE", "plan")
        result2 = harness.executor.start(harness.conn, wid)
        assert result2 == ["D2"]
        assert json.loads(row["payload_json"])["plan_dispatches"] == ["D1", "D2"]

        # Rollback switch restores legacy inline behavior for a fresh workflow.
        monkeypatch.setattr(app_config, "SCHEDULER_PLAN_COMMIT_ENABLED", False)
        task2 = harness.create_task("T-ROLLBACK")
        wf2 = harness.create_workflow(task2, {"steps": [
            {"id": "A1", "title": "a1", "role": "tester"},
            {"id": "A2", "title": "a2", "role": "tester"},
        ]})
        rolled = wf_service.advance(
            harness.conn, wf2["id"],
            starter=harness.executor._starter_for(harness.conn, wf2["id"]))
        assert rolled["started"] == ["A1"]
        assert "shadow" not in rolled
    finally:
        harness.close()


def _split_plan(*, c2_blocked_by: bool) -> dict:
    return {
        "cycles": [
            {
                "cycle_key": "C1", "title": "C1",
                "materials": [{"kind": "note", "ref": "n1"}],
                "slice_order": ["impl", "verify"],
                "entry_logical_step_id": "impl",
                "role_overrides": {"impl": "developer", "verify": "tester"},
                "logical_steps": [
                    {"logical_step_id": "impl", "title": "实现"},
                    {"logical_step_id": "verify", "title": "验证",
                     "depends_on": ["impl"]},
                ],
            },
            {
                "cycle_key": "C2", "title": "C2",
                "materials": [{"kind": "note", "ref": "n2"}],
                "slice_order": ["impl", "verify"],
                "entry_logical_step_id": "impl",
                "role_overrides": {"impl": "developer", "verify": "tester"},
                "blocked_by": ["C1"] if c2_blocked_by else [],
                "logical_steps": [
                    {"logical_step_id": "impl", "title": "实现"},
                    {"logical_step_id": "verify", "title": "验证",
                     "depends_on": ["impl"]},
                ],
            },
        ],
    }


def test_canonical_split_plan_lane_pipeline_and_parallel_cycles(
        tmp_path, monkeypatch):
    from anvil.services import cycle_split_plan as plan_service
    from anvil.services import workflow_state

    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-CANON")
        wf = harness.create_workflow(task_id, {"steps": [{
            "id": "P1", "title": "split", "role": "developer",
            "kind": "plan_slices"}]})
        wid = wf["id"]
        submitted = plan_service.submit_split_plan(
            harness.conn, wid, "L1", "P1", _split_plan(c2_blocked_by=False))
        published = plan_service.publish_split_plan(
            harness.conn, submitted["plan_id"])
        cycle_ids = {c["cycle_key"]: c["cycle_id"]
                     for c in published["cycles"]}
        slices = {
            (row["cycle_key"], row["logical_step_id"]): row["slice_id"]
            for row in harness.conn.execute(
                "SELECT slice_id, cycle_key, logical_step_id FROM workflow_slices "
                "WHERE workflow_id=? AND slice_kind='loop_slice'", (wid,))
        }
        # Approve the split producer; only C1.impl is ready.
        workflow_state.transition_step(
            harness.conn, wid, "P1", "approved", from_statuses=("pending",))
        harness.conn.commit()
        first = wf_service.advance(
            harness.conn, wid,
            starter=harness.executor._starter_for(harness.conn, wid))
        assert first["started"] == [slices[("C1", "impl")]]

        # Complete C1.impl: C1.verify and C2.impl now belong to different
        # Lanes/roles and dispatch together (lane pipeline + parallel cycles).
        row = harness.conn.execute(
            "SELECT role_slug, run_id FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=?",
            (wid, slices[("C1", "impl")])).fetchone()
        from anvil.services import task_workspace
        evidence_file = task_workspace.path_for(task_id) / ".anvil" / "evidence.md"
        evidence_file.parent.mkdir(parents=True, exist_ok=True)
        evidence_file.write_text("done", encoding="utf-8")
        wf_service.submit_step(
            harness.conn, wid, slices[("C1", "impl")], row["role_slug"],
            "done", run_id=row["run_id"],
            evidence=[{"kind": "file", "ref": ".anvil/evidence.md"}])
        second = wf_service.advance(
            harness.conn, wid,
            starter=harness.executor._starter_for(harness.conn, wid))
        assert set(second["started"]) == {
            slices[("C1", "verify")], slices[("C2", "impl")]}

        # Failure barrier on the canonical graph: failing C1.verify (the same
        # Lane's predecessor) keeps C2.verify blocked and C1.verify retryable.
        workflow_state.transition_step(
            harness.conn, wid, slices[("C1", "verify")], "failed",
            from_statuses=("running",),
            fields={"failure_reason": "boom",
                    "ended_at": "2026-01-01T00:00:00+00:00"})
        harness.conn.commit()
        plan = dispatch_plan.build_plan(harness.conn, wid)
        pending = {item["slice_id"]: item for item in plan["pending"]}
        assert pending[slices[("C2", "verify")]]["blocked_reason"] == (
            "lane_barrier")
        assert pending[slices[("C2", "verify")]]["blocked"]["object_id"] == (
            slices[("C1", "verify")])
        audit = harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0]
        assert audit >= 3
    finally:
        harness.close()


def test_shadow_zero_diff_for_loop_retry_and_failure_barrier(
        tmp_path, monkeypatch):
    from tests.runtime_model import loop_failure_definition

    harness = ScenarioHarness(
        tmp_path, monkeypatch,
        config_overrides={"SCHEDULER_DISPATCH_MODE": "shadow"})
    try:
        task_id = harness.create_task("T-SHADOW-LOOP")
        wf = harness.create_workflow(
            task_id, loop_failure_definition(cycle_keys=("C1", "C2")))
        wid = wf["id"]
        # First advance starts C1.implement in both legacy and plan.
        first = wf_service.advance(
            harness.conn, wid,
            starter=harness.executor._starter_for(harness.conn, wid))
        assert first["started"] == ["deliver.C1.implement"]
        assert first["shadow"]["same"] is True, first["shadow"]["differences"]
        # Fail C1.implement: the next shadow advance must agree on the Lane
        # failure barrier and downstream blocked decisions.
        row = harness.conn.execute(
            "SELECT role_slug, run_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='deliver.C1.implement'",
            (wid,)).fetchone()
        wf_service.fail_step(
            harness.conn, wid, "deliver.C1.implement", "boom", "agent_error",
            failure_class="agent_exit_1")
        harness.conn.commit()
        barrier = wf_service.advance(
            harness.conn, wid,
            starter=harness.executor._starter_for(harness.conn, wid))
        assert barrier["started"] == []
        assert barrier["shadow"]["same"] is True, barrier["shadow"]["differences"]
        # A pending retry competing with a fresh Slice: both schedulers choose
        # the retry first and agree on the legacy role-busy deferral.
        harness.create_task("T-SHADOW-RETRY")
        wf2 = harness.create_workflow("T-SHADOW-RETRY", {"steps": [
            {"id": "FRESH", "title": "fresh", "role": "developer"},
            {"id": "RETRY", "title": "retry", "role": "developer"},
        ]})
        harness.conn.execute(
            "UPDATE workflow_steps SET recovery_count=1, "
            "failure_reason='agent_exit_1', "
            "next_retry_at='2025-12-31T23:59:00+00:00' "
            "WHERE workflow_id=? AND step_id='RETRY'", (wf2["id"],))
        harness.conn.commit()
        shadow = wf_service.advance(
            harness.conn, wf2["id"],
            starter=harness.executor._starter_for(harness.conn, wf2["id"]))
        assert shadow["started"] == ["RETRY"]
        assert shadow["shadow"]["same"] is True, shadow["shadow"]["differences"]
        assert dispatch_plan.shadow_report(
            harness.conn, workflow_id=wf2["id"])["total_differences"] == 0
    finally:
        harness.close()


def test_scheduler_tick_commits_plan_atomically_and_recovers_restart(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-TICK")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "D1", "title": "dev", "role": "developer"},
            {"id": "Q1", "title": "qa", "role": "tester"},
        ]})
        wid = wf["id"]
        harness.tick()

        # Both independent roles start in the same scheduler tick, each with
        # its own run and fenced lease (plan -> one commit transaction).
        rows = {
            row["step_id"]: row
            for row in harness.conn.execute(
                "SELECT step_id, status, run_id, lease_id, fence_token "
                "FROM workflow_steps WHERE workflow_id=?", (wid,))
        }
        assert rows["D1"]["status"] == "running"
        assert rows["Q1"]["status"] == "running"
        assert rows["D1"]["run_id"] and rows["Q1"]["run_id"]
        assert rows["D1"]["fence_token"] == 1
        assert rows["Q1"]["fence_token"] == 1
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)
        ).fetchone()[0] == 2

        # Process restart preserves the committed plan; the next tick does
        # not create duplicate attempts or bump fence tokens.
        harness.restart()
        harness.tick()
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)
        ).fetchone()[0] == 2
        after = {
            row["step_id"]: (row["run_id"], row["fence_token"])
            for row in harness.conn.execute(
                "SELECT step_id, run_id, fence_token FROM workflow_steps "
                "WHERE workflow_id=?", (wid,))
        }
        assert after["D1"] == (rows["D1"]["run_id"], 1)
        assert after["Q1"] == (rows["Q1"]["run_id"], 1)
    finally:
        harness.close()


@pytest.mark.parametrize(("deny", "outer"), [
    (sqlite3.SQLITE_TRANSACTION, False),
    (sqlite3.SQLITE_SAVEPOINT, False),
    (sqlite3.SQLITE_SAVEPOINT, True),
])
def test_failed_transaction_setup_preserves_caller_state(deny, outer):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("CREATE TABLE workflows (id TEXT, status TEXT)")
        conn.execute("INSERT INTO workflows VALUES ('w', 'running')")
        if not outer:
            conn.commit()

        def authorize(action, operation, *_):
            if action == deny and operation == "BEGIN":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            dispatch_plan.commit_plan(conn, {"workflow_id": "w"})
        assert not dispatch_plan.in_plan_commit()
        assert conn.in_transaction == outer
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize("mode", ["plan", "shadow", "legacy"])
def test_idle_advance_keeps_owner_without_building_repeated_detail_views(
        tmp_path, monkeypatch, mode):
    from anvil import config

    harness = ScenarioHarness(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_DISPATCH_MODE", mode)
    try:
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "S1", "title": "Build", "role": "developer"},
            {"id": "S2", "title": "Check", "role": "tester", "depends_on": ["S1"]},
        ]})["id"]
        assert harness.advance(wid)["started"] == ["S1"]
        owner = harness.executor.run_id_for(wid, "S1")
        harness.restart()
        queries = []
        harness.conn.set_trace_callback(queries.append)
        try:
            result = harness.advance(wid)
        finally:
            harness.conn.set_trace_callback(None)
        assert result["started"] == [] and not result["done"]
        assert _statuses(harness.conn, wid) == {"S1": "running", "S2": "pending"}
        assert harness.conn.execute(
            "SELECT run_id FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
            (wid,)).fetchone()[0] == owner
        assert harness.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        # No task-board fetch on the plan path. Rollback modes need one detailed view.
        detail_reads = [sql for sql in queries if "FROM task_reviewers" in sql]
        assert len(detail_reads) <= (0 if mode == "plan" else 2)
    finally:
        harness.close()


@pytest.mark.parametrize("layout", ["canonical", "legacy", "mixed"])
def test_snapshot_keeps_prompt_order_and_canonical_dispatch_order(tmp_path, monkeypatch, layout):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task("T-MIXED"), {"steps": [
            {"id": "A", "title": "first", "role": "developer"},
            {"id": "B", "title": "second", "role": "tester", "depends_on": ["A"]},
            {"id": "C", "title": "third", "role": "developer", "depends_on": ["B"]},
        ]})["id"]
        if layout == "legacy":
            conn.execute("DELETE FROM workflow_slices WHERE workflow_id=?", (wid,))
        elif layout == "mixed":
            # A has no canonical row. B is canonical-only. C has both.
            conn.execute("DELETE FROM workflow_slices WHERE workflow_id=? AND slice_id='A'", (wid,))
            conn.execute("DELETE FROM workflow_steps WHERE workflow_id=? AND step_id='B'", (wid,))
        plan = dispatch_plan.build_plan(_ReadOnlyConnection(conn), wid)
        snapshot = plan["_snapshot"]
        steps = snapshot["workflow"]["steps"]
        units = snapshot["units"]
        assert [s["step_id"] for s in steps] == (list("ACB") if layout == "mixed" else list("ABC"))
        assert [u["slice_id"] for u in units] == (list("BCA") if layout == "mixed" else list("ABC"))
        assert [u["row_order"] for u in units] == [0, 1, 2]
        assert [d["slice_id"] for d in plan["dispatches"]] == ["A"]
        assert {u["slice_id"]: u["step_payload"] for u in units} == {
            s["step_id"]: s for s in steps}
        assert plan["summary"]["blocked_by_reason"] == {"dependency": 2}
    finally:
        harness.close()


@pytest.mark.parametrize("mixed", [False, True])
def test_suspended_turn_keeps_one_role_slot_only_in_its_own_workflow(tmp_path, monkeypatch, mixed):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task = harness.create_task("T-IDLE")
        wid = harness.create_workflow(task, {"steps": [
            {"id": "D1", "title": "first", "role": "developer"},
            {"id": "D2", "title": "second", "role": "developer"},
        ]})["id"]
        other = harness.create_workflow(harness.create_task("T-OTHER"), {"steps": [
            {"id": "D3", "title": "third", "role": "developer"},
        ]})["id"]
        conn = harness.conn
        conn.execute(
            "INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,status,suspend_kind) "
            "VALUES ('idle-run','developer',?,?,'D1','suspended','idle')", (task, wid))
        conn.execute("UPDATE workflow_slices SET status='running',run_id='idle-run' "
                     "WHERE workflow_id=? AND slice_id='D1'", (wid,))
        if mixed:
            # A canonical row in another workflow must not mask a legacy-only owner here.
            conn.execute("DELETE FROM workflow_slices WHERE workflow_id=? AND slice_id='D1'", (wid,))
            conn.execute("UPDATE workflow_slices SET status='running' WHERE workflow_id=?", (other,))
        conn.commit()
        plan = dispatch_plan.build_plan(conn, wid)
        assert plan["resources"]["roles"]["developer"]["used"] == 1
        assert next(p for p in plan["pending"] if p["slice_id"] == "D2")["blocked_reason"] == "role_busy"
        if mixed:
            conn.execute("UPDATE workflow_slices SET status='pending' WHERE workflow_id=?", (other,))
        assert [p["slice_id"] for p in dispatch_plan.build_plan(conn, other)["dispatches"]] == ["D3"]
        _set_role_concurrency(conn, "developer", 2)
        assert [p["slice_id"] for p in dispatch_plan.build_plan(conn, wid)["dispatches"]] == ["D2"]
    finally:
        harness.close()


def test_workflow_paused_before_write_lock_does_not_start_a_slice(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "S1", "title": "Build", "role": "developer"},
        ]})["id"]
        plan = dispatch_plan.build_plan(conn, wid)
        assert [d["slice_id"] for d in plan["dispatches"]] == ["S1"]
        conn.commit()
        path = conn.execute("PRAGMA database_list").fetchone()[2]

        def pause_before_begin(statement):
            if statement == "BEGIN IMMEDIATE":
                other = sqlite3.connect(path)
                try:
                    other.execute("UPDATE workflows SET status='paused' WHERE id=?", (wid,))
                    other.commit()
                finally:
                    other.close()

        conn.set_trace_callback(pause_before_begin)
        try:
            result = dispatch_plan.commit_plan(conn, plan, starter=harness.executor._starter_for(conn, wid))
        finally:
            conn.set_trace_callback(None)
        assert conn.execute("SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()[0] == "paused"
        assert not conn.in_transaction
        assert result["started"] == [] and result["skipped"] == ["S1"]
        assert _statuses(conn, wid) == {"S1": "pending"}
        assert not leases.for_workflow(conn, wid)
        assert not conn.execute("SELECT 1 FROM runs WHERE workflow_id=?", (wid,)).fetchone()
    finally:
        harness.close()


@pytest.mark.parametrize("mutation", ["role", "aba", "archive", "task_done", "wrong_workflow"])
def test_dispatch_rejects_stale_plan_without_any_side_effects(tmp_path, monkeypatch, mutation):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        tid = harness.create_task()
        wid = harness.create_workflow(tid, {"steps": [
            {"id": "S1", "title": "build", "role": "developer"},
            {"id": "S2", "title": "parallel", "role": "tester"},
        ]})["id"]
        plan = dispatch_plan.build_plan(conn, wid)
        assert len(plan["dispatches"]) == 2
        conn.commit()
        with sqlite3.connect(harness.db_path) as writer:
            if mutation == "role":
                writer.execute("UPDATE workflow_slices SET role_slug='tester' "
                               "WHERE workflow_id=? AND slice_id='S1'", (wid,))
            elif mutation == "aba":
                for status in ("paused", "running"):
                    writer.execute("UPDATE workflows SET status=? WHERE id=?", (status, wid))
            elif mutation == "archive":
                writer.execute("UPDATE tasks SET archived_at=updated_at WHERE id=?", (tid,))
            elif mutation == "task_done":
                writer.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
            else:
                plan["_snapshot"]["workflow_id"] = "another-workflow"
        calls = []
        result = dispatch_plan.commit_plan(conn, plan, starter=lambda *a: calls.append(a))
        assert not calls
        assert not conn.in_transaction
        assert not result["changed"] and not result["started"]
        assert set(result["skipped"]) == {"S1", "S2"}
        assert not leases.for_workflow(conn, wid)
        assert not conn.execute("SELECT 1 FROM runs WHERE workflow_id=?", (wid,)).fetchone()
        if mutation == "aba":
            assert set(harness.advance(wid)["started"]) == {"S1", "S2"}
    finally:
        harness.close()


def test_stale_plan_cannot_commit_or_discard_the_outer_write(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "S1", "title": "build", "role": "developer"},
        ]})["id"]
        plan = dispatch_plan.build_plan(conn, wid)
        conn.commit()
        conn.execute("UPDATE workflow_steps SET title='edited' WHERE workflow_id=?", (wid,))
        result = dispatch_plan.commit_plan(
            conn, plan, starter=harness.executor._starter_for(conn, wid), commit=False)
        assert not result["started"] and conn.in_transaction
        sql = "SELECT title FROM workflow_steps WHERE workflow_id=?"
        assert conn.execute(sql, (wid,)).fetchone()[0] == "edited"
        conn.rollback()
        assert conn.execute(sql, (wid,)).fetchone()[0] == "build"
    finally:
        harness.close()


def test_missing_schedule_marker_forces_fresh_plan_before_dispatch(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "S1", "title": "build", "role": "developer"},
        ]})["id"]
        conn.execute("DELETE FROM workflow_schedule WHERE workflow_id=?", (wid,))
        conn.commit()
        plan = dispatch_plan.build_plan(conn, wid)
        conn.execute("UPDATE workflow_slices SET role_slug='tester' WHERE workflow_id=?", (wid,))
        conn.commit()
        result = dispatch_plan.commit_plan(
            conn, plan, starter=harness.executor._starter_for(conn, wid))
        assert not result["started"] and not conn.in_transaction
        assert conn.execute("SELECT version FROM workflow_schedule WHERE workflow_id=?", (wid,)).fetchone()
        assert harness.advance(wid)["started"] == ["S1"]
        assert conn.execute("SELECT role_slug FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0] == "tester"
    finally:
        harness.close()


@pytest.mark.parametrize("other_role", ["developer", "tester"])
def test_commit_checks_cross_workflow_capacity_without_blocking_free_roles(
        tmp_path, monkeypatch, other_role):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        a = harness.create_workflow(harness.create_task("T-A"), {"steps": [
            {"id": "A", "title": "first", "role": "developer"}]})["id"]
        b = harness.create_workflow(harness.create_task("T-B"), {"steps": [
            {"id": "B", "title": "second", "role": other_role}]})["id"]
        plans = [dispatch_plan.build_plan(conn, wid) for wid in (a, b)]
        assert all(len(p["dispatches"]) == 1 for p in plans)
        first = dispatch_plan.commit_plan(conn, plans[0], starter=harness.executor._starter_for(conn, a))
        assert first["started"] == ["A"]
        second = dispatch_plan.commit_plan(conn, plans[1], starter=harness.executor._starter_for(conn, b))
        if other_role == "developer":
            assert second["note"] == "stale_capacity"
            assert second["skipped"] == ["B"] and not second["changed"]
            assert not leases.for_workflow(conn, b)
            assert not conn.execute("SELECT 1 FROM runs WHERE workflow_id=?", (b,)).fetchone()
        else:
            assert second["started"] == ["B"]
    finally:
        harness.close()


@pytest.mark.parametrize("change", [
    "freeze", "max_parallel_system", "max_parallel_runtime", "role_limit",
    "disabled", "deleted", "runtime",
])
def test_commit_rejects_entire_batch_after_governance_change(tmp_path, monkeypatch, change):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        _set_role_concurrency(conn, "developer", 2)
        second_role = "developer"
        if change == "max_parallel_runtime":
            # Distinct roles consume slots from the same runtime.
            second_role = "tester"
            conn.execute(
                "UPDATE roles SET definition_json=json_set(definition_json,'$.runtime',"
                "(SELECT json_extract(definition_json,'$.runtime') FROM roles "
                "WHERE slug='developer')) WHERE slug='tester'")
            conn.commit()
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "D1", "title": "first", "role": "developer"},
            {"id": "D2", "title": "second", "role": second_role},
        ]})["id"]
        plan = dispatch_plan.build_plan(conn, wid)
        assert len(plan["dispatches"]) == 2
        conn.commit()
        with sqlite3.connect(harness.db_path) as writer:
            if change == "disabled":
                writer.execute("UPDATE roles SET enabled=0 WHERE slug='developer'")
            elif change == "deleted":
                writer.execute("DELETE FROM roles WHERE slug='developer'")
            elif change in ("runtime", "role_limit"):
                key, value = ("$.runtime", "other") if change == "runtime" else ("$.concurrency.max_parallel", 1)
                writer.execute("UPDATE roles SET definition_json=json_set(definition_json,?,?) "
                               "WHERE slug='developer'", (key, value))
            else:
                writer.execute("INSERT INTO settings(key,value,updated_at) VALUES (?,'1','2026-01-01') "
                               "ON CONFLICT(key) DO UPDATE SET value='1'", (change,))
        calls = []
        counter = _QueryCounter(conn)
        result = dispatch_plan.commit_plan(counter, plan, starter=lambda *args: calls.append(args))
        assert not calls and result["note"] == "stale_capacity"
        # One version check and at most four shared capacity reads per batch.
        assert sum(q.startswith("SELECT") for q in counter.queries) <= 5
        assert result["skipped"] == ["D1", "D2"] and not result["changed"]
        assert not leases.for_workflow(conn, wid) and not conn.in_transaction
        assert _statuses(conn, wid) == {"D1": "pending", "D2": "pending"}
        if change == "freeze":
            frozen = dispatch_plan.build_plan(conn, wid)
            assert not frozen["dispatches"]
            # A pure deferral may still publish its governance observation.
            replay = dispatch_plan.commit_plan(conn, frozen)
            assert replay.get("note") != "stale_capacity"
            conn.execute("UPDATE settings SET value='0' WHERE key='freeze'")
            conn.commit()
            assert harness.advance(wid)["started"] == ["D1", "D2"]
    finally:
        harness.close()


def test_commit_capacity_read_errors_fail_closed_and_keep_caller_transaction(tmp_path, monkeypatch):
    class Unavailable(_QueryCounter):
        def execute(self, sql, *args, **kwargs):
            if "FROM settings" in sql:
                raise sqlite3.OperationalError("cannot read settings")
            return super().execute(sql, *args, **kwargs)

    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        conn = harness.conn
        wid = harness.create_workflow(harness.create_task(), {"steps": [
            {"id": "S", "title": "work", "role": "developer"}]})["id"]
        plan = dispatch_plan.build_plan(conn, wid)
        conn.execute("INSERT INTO settings(key,value,updated_at) VALUES ('freeze','1','2026-01-01') "
                     "ON CONFLICT(key) DO UPDATE SET value='1'")
        with pytest.raises(sqlite3.OperationalError, match="cannot read settings"):
            dispatch_plan.commit_plan(Unavailable(conn), plan, commit=False)
        for commit in (False, True):
            result = dispatch_plan.commit_plan(conn, plan, commit=commit)
            assert result["note"] == "stale_capacity" and conn.in_transaction
        assert conn.execute("SELECT value FROM settings WHERE key='freeze'").fetchone()[0] == "1"
        assert not leases.for_workflow(conn, wid)
        conn.rollback()
        assert harness.advance(wid)["started"] == ["S"]
    finally:
        harness.close()
