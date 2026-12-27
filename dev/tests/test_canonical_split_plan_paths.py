"""v1.88.0 code review: Split Plan loop Slices are visible to every path.

Split Plan Loop Slices (``slice_kind='loop_slice'``) live only in
``workflow_slices``; they have no legacy ``workflow_steps`` projection. These
tests publish a real Split Plan and exercise recovery, lease renewal, wait
catalog parity, acceptance rule lookup and closeout ownership against those
canonical-only rows.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import canonical_steps
from anvil.services import cycle_split_plan as plan_service
from anvil.services import deliverables
from anvil.services import durable_recovery
from anvil.services import evidence_release
from anvil.services import leases
from anvil.services import roles as roles_service
from anvil.services import task_closeout
from anvil.services import wait_catalog
from anvil.services import workflow as wf_service
from anvil.util import now_iso

BODY = [
    {"id": "impl", "title": "实现", "role": "developer"},
    {"id": "verify", "title": "验证", "role": "tester",
     "depends_on": ["impl"]},
]


def _definition() -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "developer",
             "kind": "plan_slices", "acceptance": ["切片清单完整"]},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "concurrency": "serial",
                 "roles": {"impl": "developer", "verify": "tester"},
                 "cycles": {"from_step": "P1"},
                 "body": BODY,
             }},
        ],
    }


def _cycle() -> dict:
    return {
        "cycle_key": "C1",
        "title": "C1",
        "delivers": ["可演示"],
        "acceptance": ["验收通过"],
        "materials": [{"kind": "note", "ref": "note-1"}],
        "slice_order": ["impl", "verify"],
        "entry_logical_step_id": "impl",
    }


def _published(tmp_path):
    conn = connect(str(tmp_path / "canonical-split.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','split','in_progress',?,?)", (now, now))
    for slug in ("developer", "tester", "auditor"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", _definition())
    wid = wf["id"]
    plan = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1", {"cycles": [_cycle()]})
    plan_service.publish_split_plan(conn, plan["plan_id"])
    rows = [
        dict(row) for row in conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice' ORDER BY slice_index, slice_id",
            (wid,)).fetchall()
    ]
    assert len(rows) == 2
    for row in rows:
        assert conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wid, row["slice_id"])).fetchone() is None
    conn.execute("UPDATE workflows SET status='running' WHERE id=?", (wid,))
    conn.commit()
    return conn, wid, rows


def test_split_plan_failed_slice_is_retried_by_durable_recovery(tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl = rows[0]
    stamp = now_iso()
    try:
        conn.execute(
            "UPDATE workflow_slices SET status='failed', "
            "failure_reason='agent_exit_1', recovery_count=0, ended_at=? "
            "WHERE workflow_id=? AND slice_id=?",
            (stamp, wid, impl["slice_id"]))
        conn.commit()

        report = durable_recovery.scan_failed_slices(conn, now=stamp)

        assert report["retried"] == [f"{wid}:{impl['slice_id']}"]
        row = conn.execute(
            "SELECT status, recovery_count, next_retry_at "
            "FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
            (wid, impl["slice_id"])).fetchone()
        assert row["status"] == "pending"
        assert row["recovery_count"] == 1
        assert row["next_retry_at"]
        # Still Slice-only after recovery; no legacy projection was created.
        assert conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wid, impl["slice_id"])).fetchone() is None
    finally:
        conn.close()


def test_split_plan_terminal_slice_escalates_and_retry_cycle_recovers(tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl = rows[0]
    stamp = now_iso()
    try:
        conn.execute(
            "UPDATE workflow_slices SET status='failed', "
            "failure_reason='spec_error', recovery_count=0, ended_at=? "
            "WHERE workflow_id=? AND slice_id=?",
            (stamp, wid, impl["slice_id"]))
        conn.commit()

        report = durable_recovery.scan_failed_slices(conn, now=stamp)

        assert report["escalated"] == [f"{wid}:{impl['slice_id']}"]
        step = canonical_steps.get_step_row(conn, wid, impl["slice_id"])
        assert step is not None
        group = durable_recovery.escalation_group(
            {"id": wid},
            {"step_id": impl["slice_id"], "loop_id": step["loop_id"],
             "cycle_key": "C1", "slice_kind": "loop_slice"})
        assert group["group_type"] == "cycle"
        outcome = durable_recovery.retry_cycle(
            conn, wid, step["loop_id"], "C1", now=stamp)
        assert impl["slice_id"] in outcome["retried"]
        status = conn.execute(
            "SELECT status FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id=?", (wid, impl["slice_id"])).fetchone()["status"]
        assert status == "pending"
    finally:
        conn.close()


def test_split_plan_running_slice_lease_is_renewed_and_expired_recovers(
        tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl = rows[0]
    sid = impl["slice_id"]
    stamp = now_iso()
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, started_at) VALUES ('R-SPLIT','developer','T1',"
            "'running',?,?,?)", (wid, sid, stamp))
        conn.execute(
            "UPDATE workflow_slices SET status='running', run_id='R-SPLIT', "
            "role_slug='developer' WHERE workflow_id=? AND slice_id=?",
            (wid, sid))
        lease = leases.acquire(
            conn, "step", f"{wid}:{sid}", holder_type="role",
            holder="developer", run_id="R-SPLIT", ttl_seconds=60)
        conn.execute(
            "UPDATE workflow_slices SET lease_id=?, fence_token=? "
            "WHERE workflow_id=? AND slice_id=?",
            (lease["id"], int(lease["fence"]), wid, sid))
        soon = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
        conn.execute("UPDATE leases SET expires_at=? WHERE id=?",
                     (soon, lease["id"]))
        conn.commit()

        sched = Scheduler.__new__(Scheduler)
        sched._daemon_injected = True
        sched._daemon = None
        sched._renew_step_leases(conn)

        renewed = conn.execute(
            "SELECT status, expires_at FROM leases WHERE id=?",
            (lease["id"],)).fetchone()
        assert renewed["status"] == "active"
        assert renewed["expires_at"] > soon

        past = "2000-01-01T00:00:00+00:00"
        conn.execute("UPDATE leases SET expires_at=? WHERE id=?",
                     (past, lease["id"]))
        conn.commit()
        sched._advance_workflows(conn)
        row = conn.execute(
            "SELECT status, failure_reason FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=?", (wid, sid)).fetchone()
        assert row["status"] == "pending"
        assert row["failure_reason"] == "lease_expired"
    finally:
        conn.close()


def test_split_plan_slices_are_visible_to_wait_catalog(tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl, verify = rows[0], rows[1]
    stamp = now_iso()
    try:
        # Gate wait evidence + entries for a canonical-only Slice.
        conn.execute(
            "UPDATE workflow_slices SET gate=1, status='submitted', "
            "submitted_at=?, updated_at=? WHERE workflow_id=? AND slice_id=?",
            (stamp, stamp, wid, verify["slice_id"]))
        conn.commit()
        gates = wait_catalog.submitted_gate_steps(conn, workflow_id=wid)
        assert [g["step_id"] for g in gates] == [verify["slice_id"]]
        gate_evidence = wait_catalog._gate_evidence(conn, [wid])
        assert [e.step_id for e in gate_evidence] == [verify["slice_id"]]
        facts = wait_catalog.step_wait_facts(conn, wid)
        assert facts[verify["slice_id"]].waiting_reason == "gate"

        # Decision packet on a canonical-only decision Slice.
        conn.execute(
            "UPDATE workflow_slices SET kind='decision', gate=0, "
            "status='running' WHERE workflow_id=? AND slice_id=?",
            (wid, impl["slice_id"]))
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, status, authority, question, created_at) "
            "VALUES ('P-SPLIT','T1',?,1,?,'decision','pending_human',"
            "'human','继续?',?)", (wid, impl["slice_id"], stamp))
        conn.commit()
        pending = wait_catalog.pending_decision_packets(conn, workflow_id=wid)
        assert [p["step_id"] for p in pending] == [impl["slice_id"]]
        assert pending[0]["title"] == impl["title"]

        # Rework escalation evidence + entries on a canonical-only Slice.
        conn.execute(
            "UPDATE workflow_slices SET kind='task', status='failed', "
            "failure_reason='rework_escalated', ended_at=?, updated_at=? "
            "WHERE workflow_id=? AND slice_id=?",
            (stamp, stamp, wid, impl["slice_id"]))
        conn.commit()
        rework_evidence = wait_catalog._rework_escalation_evidence(conn, [wid])
        assert {e.step_id for e in rework_evidence} == {impl["slice_id"]}
        entries = wait_catalog.entries_for_source(
            conn, "rework_escalation", workflow_ids=[wid])
        assert [e.object_id for e in entries] == [f"{wid}:{impl['slice_id']}"]
    finally:
        conn.close()


def test_evidence_release_includes_split_plan_slice_acceptance_rules(tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl = rows[0]
    try:
        conn.execute(
            "UPDATE workflow_slices SET acceptance_json=? "
            "WHERE workflow_id=? AND slice_id=?",
            (json.dumps(["rule-loop"]), wid, impl["slice_id"]))
        conn.commit()
        revision = {"acceptance_json": json.dumps(["rule-1"])}
        rules = evidence_release._declared_rule_ids(
            conn, wid, revision, impl["slice_id"])
        assert rules == {"rule-1", "rule-loop"}
    finally:
        conn.close()


def test_closeout_recovery_ownership_uses_split_plan_slice_role(tmp_path):
    conn, wid, rows = _published(tmp_path)
    impl = rows[0]
    stamp = now_iso()
    try:
        conn.execute(
            "UPDATE workflow_slices SET deliverables_json=? "
            "WHERE workflow_id=? AND slice_id=?",
            (json.dumps([{"category": "source", "ref": "src/app.py",
                          "required": True}]), wid, impl["slice_id"]))
        conn.execute(
            "UPDATE workflows SET status='done', weight='light', "
            "finished_at=?, updated_at=? WHERE id=?",
            (stamp, stamp, wid))
        conn.execute(
            "UPDATE tasks SET status='in_review', updated_at=? WHERE id='T1'",
            (stamp,))
        conn.commit()

        assert deliverables.declarations_for_workflow(conn, wid)[0]["step_id"] == (
            impl["slice_id"])
        outcome = task_closeout.decide_closeout(conn, "T1")
        assert outcome.action is task_closeout.CloseoutAction.RECOVER_AGENT
        assert outcome.recovery is not None
        assert outcome.recovery.roles == ("developer",)
        assert outcome.recovery.step_ids == (impl["slice_id"],)
    finally:
        conn.close()


def test_split_plan_delivery_follows_slice_binding_and_human_decision(tmp_path):
    from anvil.services.daemon import DaemonManager

    conn, wid, rows = _published(tmp_path)
    sid = rows[0]["slice_id"]
    mgr = DaemonManager(str(tmp_path / "canonical-split.db"), enabled=False)
    try:
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,started_at) "
            "VALUES ('R1','developer','T1','projecting',?,?,?)", (wid, sid, now_iso()))
        conn.execute("UPDATE workflow_slices SET status='running',run_id='R1' "
                     "WHERE workflow_id=? AND slice_id=?", (wid, sid))
        assert mgr._run_dispatchable(conn, "R1")
        conn.execute("INSERT INTO decision_requests "
                     "(id,task_id,workflow_id,slice_id,run_id,created_at) "
                     "VALUES ('D1','T1',?,?,'R1',?)", (wid, sid, now_iso()))
        assert not mgr._run_dispatchable(conn, "R1")
        conn.execute("UPDATE decision_requests SET state='answered' WHERE id='D1'")
        assert mgr._run_dispatchable(conn, "R1")
        conn.execute("UPDATE workflow_slices SET run_id=NULL WHERE workflow_id=? "
                     "AND slice_id=?", (wid, sid))
        assert not mgr._run_dispatchable(conn, "R1")
    finally:
        mgr.shutdown()
        conn.close()


def test_split_plan_mention_finds_live_owner_in_the_requested_cycle(tmp_path):
    from anvil.services import runs

    conn, wid, rows = _published(tmp_path)
    sid = rows[0]["slice_id"]
    try:
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,cycle_key) "
            "VALUES ('R1','developer','T1','suspended',?,?,'C1')", (wid, sid))
        conn.execute("UPDATE workflow_slices SET status='running',run_id='R1' "
                     "WHERE workflow_id=? AND slice_id=?", (wid, sid))
        assert runs.find_running_step_run(conn, "T1", "developer", cycle_key="C2") is None
        owner = runs.find_running_step_run(conn, "T1", "developer", cycle_key="C1")
        assert owner and owner["id"] == "R1"
        conn.execute("UPDATE workflow_slices SET run_id='R2' WHERE workflow_id=? "
                     "AND slice_id=?", (wid, sid))
        assert runs.find_running_step_run(conn, "T1", "developer", cycle_key="C1") is None
    finally:
        conn.close()
