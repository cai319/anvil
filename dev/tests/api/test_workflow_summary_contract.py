"""#448: task workflow compact summary vs full on-demand detail contract.

The task-detail workflow page polls the compact summary (status, step
summaries, progress and WaitFacts).  The full definition, history, slices and
execution read models stay behind their existing on-demand endpoints.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import slice_decisions  # noqa: E402
from tests.api.conftest import (  # noqa: E402
    create_workflow as _create_workflow,
    list_slices as _slices,
)
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
)

OLD = "2026-01-01T00:00:00+00:00"
BIG = "详细说明" + ("X" * 8000)

# Fields that only belong to the full definition / detailed step read model.
HEAVY_TOP_KEYS = ("definition", "role_snapshot_map", "dispatch")
HEAVY_STEP_KEYS = (
    "instructions", "acceptance", "evidence", "deliverables", "slice_spec",
    "cycle_spec", "slice_lock", "slice_replan", "diff_stats", "artifact",
    "artifact_verification", "scope_paths", "decision_options", "escalate",
    "plan_json", "blocked_by", "contract", "feedback", "summary",
    "lease_holder",
)

FLAT = {
    "steps": [
        {"id": "S1", "title": "需求基线", "role": "pm", "depends_on": [],
         "gate": True, "instructions": BIG, "acceptance": [BIG]},
        {"id": "S2", "title": "实现", "role": "developer", "depends_on": ["S1"],
         "instructions": BIG},
    ],
}

LOOP = {
    "steps": [{
        "id": "deliver",
        "title": "交付循环",
        "role": "lead",
        "loop": {
            "cycles": ["c1", "c2"],
            "body": [
                {"id": "implement", "title": "实现", "role": "developer"},
                {"id": "test", "title": "验证", "role": "tester",
                 "depends_on": ["implement"]},
            ],
        },
    }],
}


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer", "tester", "lead"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid: str):
    r = await client.post(f"{API}/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


def _patch_heavy_step_fields(app, wid: str) -> None:
    """Give the detailed read model every heavy field; summary must not leak them."""
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET evidence_json=?, deliverables_json=?, "
            "scope_paths_json=?, slice_spec_json=?, cycle_spec_json=?, "
            "plan_json=?, contract=?, feedback=?, diff_stats_json=?, "
            "artifact_json=?, artifact_verify_json=? WHERE workflow_id=? "
            "AND step_id='S1'",
            (
                '[{"id":"e1","label":"证据"}]',
                '[{"kind":"file","path":"PRD.md"}]',
                '["src/**"]',
                '{"goal":"切片"}',
                '{"key":"S1"}',
                '{"slices":[]}',
                "contract-body",
                "feedback-body",
                '{"added":1}',
                '{"branch":"b","files":[]}',
                '{"ok":true}',
                wid,
            ),
        )
        conn.commit()
    finally:
        conn.close()


async def test_workflow_summary_excludes_heavy_definition_and_keeps_progress(
        client, app):
    await _seed(client)
    await _task(client, "T-SUMMARY")
    wf = _create_workflow(app, "T-SUMMARY", FLAT)
    _patch_heavy_step_fields(app, wf["id"])

    detail_resp = await client.get(
        f"{API}/tasks/T-SUMMARY/workflow", headers=auth_headers())
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert detail["definition"]["steps"]
    assert detail["steps"][0]["instructions"] == BIG
    assert detail["steps"][0]["evidence"]

    summary_resp = await client.get(
        f"{API}/tasks/T-SUMMARY/workflow/summary", headers=auth_headers())
    assert summary_resp.status_code == 200, summary_resp.text
    summary = summary_resp.json()

    for key in HEAVY_TOP_KEYS:
        assert key not in summary, key
    assert summary["id"] == wf["id"]
    assert summary["task_id"] == "T-SUMMARY"
    assert summary["status"] == detail["status"] == "running"
    assert summary["execution_no"] == detail["execution_no"] == 1
    assert summary["weight"] == detail["weight"] == "standard"
    assert summary["created_at"] == detail["created_at"]
    assert summary["updated_at"] == detail["updated_at"]
    assert summary["done_count"] == detail["done_count"] == 0
    assert summary["total_count"] == detail["total_count"] == 2
    assert summary["aggregate_status"] == detail["aggregate_status"]

    steps = {s["step_id"]: s for s in summary["steps"]}
    assert list(steps) == ["S1", "S2"]
    detail_steps = {s["step_id"]: s for s in detail["steps"]}
    for step_id in ("S1", "S2"):
        step = steps[step_id]
        full = detail_steps[step_id]
        for key in HEAVY_STEP_KEYS:
            assert key not in step, (step_id, key)
        for key in ("title", "role_slug", "status", "kind", "gate",
                    "slice_kind", "cycle_key", "loop_item_id",
                    "logical_step_id", "source_step_id", "slice_index",
                    "depends_on", "on_reject", "run_id", "subagent_hint",
                    "verifier_role", "recovery_count", "next_retry_at",
                    "failure_reason"):
            assert step[key] == full[key], (step_id, key, step[key], full[key])
    assert steps["S1"]["gate"] is True
    assert steps["S1"]["waiting_for_human"] is False
    assert summary["waiting_for_human"] is False

    # The compact payload must be dramatically smaller than the full detail.
    assert len(summary_resp.content) * 4 < len(detail_resp.content)

    # Explicit workflow-id summary sibling and missing-workflow 404s.
    by_wid = await client.get(
        f"{API}/workflows/{wf['id']}/summary", headers=auth_headers())
    assert by_wid.status_code == 200, by_wid.text
    assert by_wid.json()["id"] == wf["id"]
    assert by_wid.json()["steps"] == summary["steps"]

    await _task(client, "T-NO-WF")
    missing = await client.get(
        f"{API}/tasks/T-NO-WF/workflow/summary", headers=auth_headers())
    assert missing.status_code == 404
    unknown = await client.get(
        f"{API}/workflows/W-UNKNOWN/summary", headers=auth_headers())
    assert unknown.status_code == 404


async def test_workflow_summary_wait_facts_match_detail_and_slices(client, app):
    await _seed(client)
    await _task(client, "T-WAIT-SUM")
    wf = _create_workflow(app, "T-WAIT-SUM", FLAT)
    conn = open_conn(app.state.db_path)
    try:
        decision = slice_decisions.create(
            conn, task_id="T-WAIT-SUM", workflow_id=wf["id"],
            execution_no=1, slice_id="S1", cycle_key="S1",
            loop_item_id=None, run_id=None, questions=[], actor="pm")
        conn.commit()
    finally:
        conn.close()

    summary = (await client.get(
        f"{API}/tasks/T-WAIT-SUM/workflow/summary",
        headers=auth_headers())).json()
    detail = (await client.get(
        f"{API}/tasks/T-WAIT-SUM/workflow", headers=auth_headers())).json()
    slices = await _slices(client, wf["id"])

    summary_steps = {s["step_id"]: s for s in summary["steps"]}
    detail_steps = {s["step_id"]: s for s in detail["steps"]}
    slice_steps = {s["step_id"]: s for s in slices["slices"]}
    for step_id in ("S1", "S2"):
        for field in ("waiting_for_human", "waiting_reason", "waiting_since"):
            assert (summary_steps[step_id][field]
                    == detail_steps[step_id][field]
                    == slice_steps[step_id][field])
    assert summary_steps["S1"]["waiting_for_human"] is True
    assert summary_steps["S1"]["waiting_reason"] == "slice_decision"
    assert summary_steps["S1"]["waiting_since"] == decision["created_at"]
    assert summary_steps["S2"]["waiting_for_human"] is False
    assert summary_steps["S2"]["waiting_reason"] is None
    assert summary_steps["S2"]["waiting_since"] is None
    for field in ("waiting_for_human", "waiting_reason", "waiting_since"):
        assert summary[field] == detail[field] == slices[field]
    assert summary["waiting_for_human"] is True
    assert summary["waiting_since"] == decision["created_at"]

    # Answering the decision clears the summary read model as well.
    conn = open_conn(app.state.db_path)
    try:
        slice_decisions.answer(
            conn, decision["id"], answered_by="human", answer_data={})
        conn.commit()
    finally:
        conn.close()
    summary = (await client.get(
        f"{API}/tasks/T-WAIT-SUM/workflow/summary",
        headers=auth_headers())).json()
    assert summary["waiting_for_human"] is False
    summary_steps = {s["step_id"]: s for s in summary["steps"]}
    assert summary_steps["S1"]["waiting_for_human"] is False

    # Gate wait fact keeps its stable submitted_at anchor in summary too.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='submitted', submitted_at=?, "
            "updated_at=? WHERE workflow_id=? AND step_id='S1'",
            (OLD, OLD, wf["id"]))
        conn.commit()
    finally:
        conn.close()
    summary = (await client.get(
        f"{API}/tasks/T-WAIT-SUM/workflow/summary",
        headers=auth_headers())).json()
    detail = (await client.get(
        f"{API}/tasks/T-WAIT-SUM/workflow", headers=auth_headers())).json()
    summary_steps = {s["step_id"]: s for s in summary["steps"]}
    detail_steps = {s["step_id"]: s for s in detail["steps"]}
    assert summary_steps["S1"]["waiting_for_human"] is True
    assert summary_steps["S1"]["waiting_reason"] == "gate"
    assert summary_steps["S1"]["waiting_since"] == OLD
    assert summary_steps["S1"]["waiting_reason"] == detail_steps["S1"]["waiting_reason"]
    assert summary["waiting_reason"] == detail["waiting_reason"] == "gate"


async def test_workflow_summary_preserves_loop_slice_coordinates(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-SUM")
    wf = _create_workflow(app, "T-LOOP-SUM", LOOP)

    summary = (await client.get(
        f"{API}/tasks/T-LOOP-SUM/workflow/summary",
        headers=auth_headers())).json()
    detail = (await client.get(
        f"{API}/tasks/T-LOOP-SUM/workflow", headers=auth_headers())).json()
    slices = await _slices(client, wf["id"])

    assert [s["step_id"] for s in summary["steps"]] == [
        s["step_id"] for s in detail["steps"]
    ]
    detail_steps = {s["step_id"]: s for s in detail["steps"]}
    summary_steps = {s["step_id"]: s for s in summary["steps"]}
    assert summary_steps["deliver"]["slice_kind"] == "loop_header"
    assert summary_steps["deliver.c1.implement"]["slice_kind"] == "loop_body"
    assert summary_steps["deliver.c1.implement"]["loop_item_id"] == "deliver"
    assert summary_steps["deliver.c1.implement"]["cycle_key"] == "c1"
    for step_id, step in summary_steps.items():
        full = detail_steps[step_id]
        for key in ("title", "role_slug", "status", "kind", "gate",
                    "slice_kind", "cycle_key", "loop_item_id",
                    "logical_step_id", "parent_slice_id", "slice_index",
                    "depends_on", "on_reject", "subagent_hint"):
            assert step[key] == full[key], (step_id, key)
    # Loop headers are aggregates and must not be counted as work units.
    assert summary["total_count"] == detail["total_count"] == 4
    assert summary["done_count"] == detail["done_count"] == 0
    assert summary["aggregate_status"] == detail["aggregate_status"]

    # Slices read model (single WorkflowViewModel source) stays intact.
    assert slices["loops"][0]["loop_item_id"] == "deliver"
    assert slices["loops"][0]["slice_count"] == 4
    assert [c["cycle_key"] for c in slices["cycles"]] == ["c1", "c2"]
    assert len(slices["slices"]) == 4
    assert all(s["loop_item_id"] == "deliver" for s in slices["slices"])
    assert all("waiting_for_human" in s for s in slices["slices"])


async def test_summary_waits_follow_current_run_without_changing_scheduler(
        client, app, monkeypatch):
    from types import SimpleNamespace

    from anvil.services import background_wait, daemon
    from anvil.services.delivery_writer import FrameWrite

    await _seed(client)
    await _task(client, "T-WAIT")
    wid = _create_workflow(app, "T-WAIT", FLAT)["id"]
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,status,suspend_kind) "
            "VALUES ('r','pm','T-WAIT',?,'S1','suspended','idle')", (wid,))
        conn.execute(
            "UPDATE workflow_steps SET status='running',run_id='r' "
            "WHERE workflow_id=? AND step_id='S1'", (wid,))
        aid = conn.execute(
            "INSERT INTO activities(task_id,role_slug,run_id,kind,created_at) "
            "VALUES ('T-WAIT','pm','r','mention',?)", (OLD,)).lastrowid
        conn.execute(
            "INSERT INTO mention_deliveries(id,activity_id,task_id,role_slug,state,"
            "created_at,updated_at) VALUES ('m',?,'T-WAIT','tester','read',?,?)",
            (aid, OLD, OLD))
        conn.commit()
        role = daemon._Role(role="pm")
        role.proc = SimpleNamespace(poll=lambda: None)
        manager = object.__new__(daemon.DaemonManager)
        manager._roles = {"pm": role}
        monkeypatch.setattr(daemon, "get_manager", lambda: manager)

        async def waits():
            resp = await client.get(f"{API}/tasks/T-WAIT/workflow/summary",
                                    headers=auth_headers())
            assert resp.status_code == 200, resp.text
            return resp.json()["run_waits"]

        def write(run_id):
            return FrameWrite(role.proc, role.proc_generation, daemon._Queued(run_id=run_id),
                              ack=lambda: None, deadline=float("inf"))

        assert await waits() == {"r": {"activity": "idle", "held": False}}
        role.turn_output.begin("r", role.proc_generation)
        role.turn_output.observe(None, role.proc_generation, {"status": "completed"}, ("r", "a"))
        assert await waits() == {"r": {"activity": "output", "held": False}}
        conn.execute("UPDATE mention_deliveries SET reply_required=1 WHERE id='m'")
        conn.commit()
        assert (await waits())["r"]["activity"] == "reply"
        role.turn_output.begin("r", role.proc_generation)
        role.current_run_id = "r"
        role.busy = True
        # A stale writer cannot cover a suspended wait.
        role.pending_write = write("r")
        assert await waits() == {"r": {"activity": "reply", "held": True}}
        role.pending_write = None
        role.proc.poll = lambda: 1
        assert (await waits())["r"]["held"] is None
        role.proc.poll = lambda: None
        role.current_run_id = None
        role.busy = False
        now = 100.
        monkeypatch.setattr(background_wait, "monotonic", lambda: now)
        event = dict(type="system", subtype="task_started", task_type="local_agent",
                     task_id="child")
        role.background_wait.observe("r", role.proc_generation, event)
        assert await waits() == {"r": {"activity": "subagent", "held": False}}
        assert role.background_wait._reported is None
        role.current_run_id = "other"
        assert await waits() == {"r": {"activity": "reply", "held": False}}
        role.current_run_id = None
        role.proc.poll = lambda: 1
        assert (await waits())["r"]["activity"] == "reply"
        role.proc.poll = lambda: None
        now += background_wait.QUIET_SECONDS + 1
        assert (await waits())["r"]["activity"] == "reply"
        conn.execute("UPDATE mention_deliveries SET state='answered' WHERE id='m'")
        conn.commit()
        assert (await waits())["r"]["activity"] == "idle"
        role.proc_generation += 1
        role.background_wait.observe("r", role.proc_generation, event)
        role.background_wait.observe(None, role.proc_generation,
                                     dict(event, subtype="task_notification", status="completed"))
        assert (await waits())["r"]["activity"] == "idle"
        conn.execute("UPDATE runs SET status='running',suspend_kind=NULL WHERE id='r'")
        conn.commit()
        assert await waits() == {}

        # A child can already be working before the parent goes idle. Only a
        # live event (never the static hint) should light up the graph then.
        role.current_run_id = "r"
        role.busy = True
        role.pending_write = write("older")
        assert await waits() == {}
        role.pending_write = write("r")
        assert await waits() == {"r": {"activity": "delivery", "held": True}}
        role.proc_generation += 1
        assert await waits() == {}
        role.pending_write = None
        assert await waits() == {}
        role.background_wait.observe("r", role.proc_generation, event)
        assert await waits() == {"r": {"activity": "subagent", "held": True}}
        assert role.background_wait._reported is None
        role.current_run_id = "other"
        assert await waits() == {}
        role.current_run_id = "r"
        role.background_wait.observe("r", role.proc_generation,
                                     dict(event, subtype="task_notification", status="completed"))
        assert await waits() == {}
    finally:
        conn.close()


async def test_wait_badge_only_for_blocking_child_in_this_execution(client, app):
    from anvil.util import now_iso

    await _seed(client)
    await _task(client, "T-PARENT")
    wid = _create_workflow(app, "T-PARENT", FLAT)["id"]
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,status,suspend_kind) "
            "VALUES ('parent-run','pm','T-PARENT',?,'S1','suspended','idle')", (wid,))
        conn.execute(
            "UPDATE workflow_steps SET status='running',run_id='parent-run' "
            "WHERE workflow_id=? AND step_id='S1'", (wid,))
        conn.execute(
            "INSERT INTO tasks(id,title,parent_id,parent_step_id,parent_workflow_id,"
            "parent_execution_no,created_at,updated_at) VALUES "
            "('child','child','T-PARENT','S1',?,1,?,?)", (wid, now_iso(), now_iso()))

        async def activity():
            conn.commit()
            resp = await client.get(f"{API}/workflows/{wid}/summary", headers=auth_headers())
            assert resp.status_code == 200, resp.text
            return resp.json()["run_waits"]["parent-run"]["activity"]

        assert await activity() == "delegation"
        conn.execute("UPDATE tasks SET type='dispatch' WHERE id='child'")
        assert await activity() == "idle"
        conn.execute("UPDATE tasks SET type=NULL,parent_execution_no=2 WHERE id='child'")
        assert await activity() == "idle"
        conn.execute("UPDATE tasks SET parent_execution_no=1,status='in_review' WHERE id='child'")
        assert await activity() == "idle"
        conn.execute("UPDATE tasks SET status='done' WHERE id='child'")
        assert await activity() == "idle"
    finally:
        conn.close()


async def test_canonical_loop_wait_and_planning_hint_are_independent(client, app):
    await _seed(client)
    await _task(client, "T-CANON")
    wid = _create_workflow(app, "T-CANON", LOOP)["id"]
    sid = "deliver.c1.implement"
    conn = open_conn(app.state.db_path)
    try:
        # A materialized loop Slice can exist without a compatibility row.
        conn.execute("DELETE FROM workflow_steps WHERE workflow_id=? AND step_id=?", (wid, sid))
        conn.execute(
            "INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,status,suspend_kind) "
            "VALUES ('loop-run','developer','T-CANON',?,?,'suspended','idle')", (wid, sid))
        assert conn.execute(
            "UPDATE workflow_slices SET status='running',run_id='loop-run',subagent_hint=1,"
            "nudge_count=3,last_nudge_at=? "
            "WHERE workflow_id=? AND slice_id=?", (OLD, wid, sid)).rowcount == 1
        conn.commit()
        from anvil.services import workflow
        step = next(s for s in workflow.get_workflow(conn, wid)["steps"] if s["step_id"] == sid)
        assert (step.get("nudge_count"), step.get("last_nudge_at")) == (3, OLD)
        summary = (await client.get(f"{API}/workflows/{wid}/summary",
                                    headers=auth_headers())).json()
        assert summary["run_waits"]["loop-run"]["activity"] == "idle"
        slices = (await _slices(client, wid))["slices"]
        assert [s["step_id"] for s in slices if s["subagent_hint"]] == [sid]
    finally:
        conn.close()
