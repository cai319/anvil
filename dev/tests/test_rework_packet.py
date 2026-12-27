"""Ticket #481: structured ReworkPacket, new Attempt rework and re-verification gate."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import deliverables
from anvil.services import evidence_release as ev
from anvil.services import findings as findings_service
from anvil.services import rework
from anvil.services import roles as roles_service
from anvil.services import task_readiness
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.services.task_readiness import ReadinessPhase
from anvil.util import ConflictError, now_iso


def _brief(conn, tid="T1", acceptance=("登录可用", "回归通过")):
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', "
        "intent_brief_version=1, intent_brief_json=? WHERE id=?",
        (json.dumps({
            "goal": "实现登录", "true_intent": "可登录", "acceptance": list(acceptance),
            "non_goals": [], "weight": "standard", "plan_shape": "auto",
        }), tid))


def _seed(tmp_path, *, with_finding=True, with_deliverable=True,
          assignees=("dev", "qa")):
    conn = connect(str(tmp_path / "rework.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,"
        "acceptance_json,created_at,updated_at) VALUES ('T1','登录任务','todo',?,?,?,?)",
        (1 if with_finding else 0, json.dumps(["登录可用"]), now, now))
    for slug in assignees:
        conn.execute(
            "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
            "VALUES ('T1', ?, ?)", (slug, now))
    for slug in assignees:
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    _brief(conn)
    if with_finding:
        conn.execute(
            "INSERT INTO task_reviewers (task_id, role_slug, added_at) "
            "VALUES ('T1','qa',?)", (now,))
    conn.commit()
    steps = [
        {"id": "S1", "title": "实现登录", "role": "dev",
         "verifier_role": "qa", "acceptance": ["登录可用"]},
        {"id": "S2", "title": "独立验证", "role": "qa",
         "depends_on": ["S1"], "verifier_role": "dev",
         "acceptance": ["回归通过"]},
        {"id": "S3", "title": "汇总交付", "role": "dev",
         "depends_on": ["S2"], "verifier_role": "qa"},
    ]
    if with_deliverable:
        steps[0]["deliverables"] = [
            {"category": "source", "ref": "src/login.py", "required": True}]
    wf = wf_service.create_workflow(conn, "T1", {
        "weight": "standard",
        "acceptance": ["rule-1"],
        "steps": steps,
    })
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', updated_at=? WHERE workflow_id=?",
        (now, wf["id"]))
    conn.execute(
        "UPDATE workflow_slices SET status='approved', updated_at=? WHERE workflow_id=?",
        (now, wf["id"]))
    conn.execute(
        "UPDATE workflows SET status='done', finished_at=?, updated_at=? WHERE id=?",
        (now, now, wf["id"]))
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    if with_finding:
        conn.execute(
            "INSERT INTO task_finding_boards (task_id,status,summary,created_at,updated_at) "
            "VALUES ('T1','completed','summary',?,?)", (now, now))
        conn.execute(
            "INSERT INTO task_findings (id,task_id,author_role,title,status,severity,"
            "risk_type,file_path,workflow_id,step_id,created_at,updated_at) "
            "VALUES ('F1','T1','qa','登录绕过','submitted','high','authn_authz',"
            "'src/login.py',?,'S2',?,?)", (wf["id"], now, now))
    conn.commit()
    return conn, wf


def test_final_review_rejection_persists_complete_rework_packet(tmp_path):
    conn, wf = _seed(tmp_path)
    try:
        result = tasks_service.review(
            conn, "T1", False, "human", feedback="登录校验仍可绕过，请修复后补回归证据",
            acceptance_criteria=["登录可用"])
        assert result["status"] == "in_progress"
        packets = rework.list_packets(conn, task_id="T1")
        assert len(packets) == 1
        p = packets[0]
        assert p["round"] == 1
        assert p["brief_version"] == 1
        assert p["brief_digest"]
        assert p["acceptance"] == ["登录可用", "回归通过"]
        assert "登录可用" in p["unmet_acceptance"]
        assert "登录校验仍可绕过" in p["human_feedback"]
        assert p["deliverables"]["missing"] == ["source"]
        assert p["gating_findings"] and p["gating_findings"][0]["id"] == "F1"
        assert p["evidence_gaps"]
        assert p["required_evidence"]
        assert p["target_slices"]
        target_ids = [t["slice_id"] for t in p["target_slices"]]
        assert "S2" in target_ids  # gating finding slice coordinate wins
        assert p["workflow_id"] == wf["id"]
        # Structured routing metadata and audit trail.
        audit = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id='T1' "
            "AND action='review.rework_packet' ORDER BY id DESC LIMIT 1").fetchone()
        assert audit is not None
        payload = json.loads(audit["payload_json"])
        assert payload["packet_id"] == p["packet_id"]
        assert payload["target_slice_ids"] == target_ids
    finally:
        conn.close()


def test_rework_explicit_target_wins_and_resets_only_target_slice(tmp_path):
    conn, wf = _seed(tmp_path)
    try:
        definition_before = conn.execute(
            "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
            (wf["id"],)).fetchone()
        tasks_before = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        old_runs = conn.execute(
            "SELECT id FROM runs WHERE task_id='T1' ORDER BY id").fetchall()
        tasks_service.review(
            conn, "T1", False, "human", feedback="请重做实现",
            target_slice_id="S1")
        p = rework.list_packets(conn, task_id="T1")[0]
        assert p["selection"] == "explicit"
        assert [t["slice_id"] for t in p["target_slices"]] == ["S1"]
        # S2/S3 stay approved; S1 is re-dispatched as a new work Attempt.
        statuses = {row["slice_id"]: row["status"]
                    for row in conn.execute(
                        "SELECT slice_id, status FROM workflow_slices "
                        "WHERE workflow_id=?", (wf["id"],))}
        assert statuses["S2"] == "approved"
        assert statuses["S3"] == "approved"
        assert statuses["S1"] in ("pending", "running")
        new_runs = [dict(row) for row in conn.execute(
            "SELECT * FROM runs WHERE task_id='T1' AND step_id='S1' "
            "ORDER BY rowid").fetchall()]
        assert len(new_runs) >= 1
        assert any(r.get("rework_packet_id") == p["packet_id"] for r in new_runs)
        for r in new_runs:
            if r.get("rework_packet_id") == p["packet_id"]:
                assert r["requested_session_mode"] == "fresh_with_handoff"
        # Structure unchanged; no new main task; no re-clarification.
        after = conn.execute(
            "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
            (wf["id"],)).fetchone()
        assert dict(after) == dict(definition_before)
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == tasks_before
        task = conn.execute(
            "SELECT clarification_status, intent_brief_version FROM tasks "
            "WHERE id='T1'").fetchone()
        assert task["clarification_status"] == "confirmed"
        assert task["intent_brief_version"] == 1
    finally:
        conn.close()


def test_target_mapping_matches_paths_acceptance_then_falls_back_last(tmp_path):
    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        # Match by acceptance text.
        tasks_service.review(
            conn, "T1", False, "human", feedback="回归证据不足",
            acceptance_criteria=["回归通过"])
        p = rework.list_packets(conn, task_id="T1")[0]
        assert p["selection"] == "matched"
        assert [t["slice_id"] for t in p["target_slices"]] == ["S2"]

        # Fallback to last executable physical Slice when nothing matches.
        conn.execute(
            "UPDATE tasks SET status='in_review', acceptance_json='[]', "
            "intent_brief_json=? WHERE id='T1'",
            (json.dumps({"goal": "g", "true_intent": "t", "acceptance": [],
                         "non_goals": [], "weight": "standard",
                         "plan_shape": "auto"}),))
        conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.commit()
        tasks_service.review(
            conn, "T1", False, "human", feedback="整体再补一下")
        p2 = rework.list_packets(conn, task_id="T1")[0]
        assert p2["selection"] == "last_analysis"
        assert [t["slice_id"] for t in p2["target_slices"]] == ["S3"]
    finally:
        conn.close()


def test_readiness_blocks_final_review_until_new_acceptance_evidence(tmp_path):
    conn, wf = _seed(tmp_path)
    try:
        # Old passing evidence exists before rejection; it must not satisfy rework.
        candidate = ev.register_candidate(
            conn, wf["id"], kind="git", ref="git:" + "a" * 40, slice_id="S1")
        ev.record_acceptance_evidence(
            conn, wf["id"], slice_id="S1", rule_id="rule-1", scope="S1",
            result="passed", verified_by="engine", verifier_role="qa",
            candidate_version_id=candidate["candidate_version_id"])
        tasks_service.review(conn, "T1", False, "human", feedback="请返工")
        readiness = task_readiness.evaluate_task_readiness(
            conn, "T1", ReadinessPhase.FINAL_REVIEW)
        codes = [b.code for b in readiness.blockers]
        assert "rework_verification_required" in codes

        # Mark target complete and workflow done; still blocked without new evidence.
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=? WHERE id=?",
            (now_iso(), wf["id"]))
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
        conn.commit()
        readiness = task_readiness.evaluate_task_readiness(
            conn, "T1", ReadinessPhase.ENTER_REVIEW)
        assert "rework_verification_required" in [b.code for b in readiness.blockers]

        # New engine Acceptance Evidence after rejection unblocks re-verification.
        new_candidate = ev.register_candidate(
            conn, wf["id"], kind="git", ref="git:" + "b" * 40, slice_id="S1")
        for rule_id in ("rule-1", "登录可用"):
            ev.record_acceptance_evidence(
                conn, wf["id"], slice_id="S1", rule_id=rule_id, scope="S1",
                result="passed", verified_by="engine", verifier_role="qa",
                candidate_version_id=new_candidate["candidate_version_id"])
        readiness = task_readiness.evaluate_task_readiness(
            conn, "T1", ReadinessPhase.ENTER_REVIEW)
        assert readiness.ready, readiness.blockers
    finally:
        conn.close()


def test_rework_attempt_uses_fresh_with_handoff_and_packet_context(tmp_path):
    from anvil.services import context_packet
    from anvil.services import session_slots

    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        # Existing Slice native session that must NOT be resumed by rework.
        slot_id = session_slots.bind(
            conn, role_slug="dev", task_id="T1", workflow_id=wf["id"],
            slice_id="S1", stage="work", session_id="sess-old",
            runtime_id="claude-code", cwd="/tmp/ws", model_id="m1")
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
            "slice_key, cycle_key, slice_id, session_id, status, created_at, "
            "updated_at) VALUES ('dev', 'T1:S1', 'T1', 'S1', 'S1', 'S1', "
            "'sess-old', 'idle', ?, ?)", (now_iso(), now_iso()))
        conn.commit()
        tasks_service.review(
            conn, "T1", False, "human", feedback="请按结构化返工包重做",
            target_slice_id="S1")
        packet = rework.list_packets(conn, task_id="T1")[0]
        run = conn.execute(
            "SELECT * FROM runs WHERE task_id='T1' AND step_id='S1' "
            "AND rework_packet_id=? ORDER BY rowid DESC LIMIT 1",
            (packet["packet_id"],)).fetchone()
        assert run is not None
        assert run["origin"] == "rework"
        assert run["requested_session_mode"] == "fresh_with_handoff"
        row = conn.execute(
            "SELECT session_id FROM role_task_sessions WHERE task_id='T1' "
            "AND slice_id='S1'").fetchone()
        assert row is None or not row["session_id"]
        slot = session_slots.get(conn, slot_id)
        assert slot is None or not slot["session_id"]
        # A fresh-with-handoff context packet carries the full packet and the
        # work run id as attempt coordinates.
        pkt = context_packet.build_context_packet(
            conn, run_id=run["id"], requested_session_mode="fresh_with_handoff",
            actual_session_mode="fresh_with_handoff")
        assert "ReworkPacket" in pkt.text
        assert any(b.get("name") == "rework_packet" for b in pkt.blocks)
        assert pkt.coordinates()["attempt_id"] == run["id"]
        assert pkt.requested_session_mode == "fresh_with_handoff"
        assert pkt.actual_session_mode == "fresh_with_handoff"
    finally:
        conn.close()


def test_accepts_task_dual_path_is_removed(tmp_path):
    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        # The removed flag is not registered; the old step marker is rejected
        # at definition validation and never bypasses task final review.
        from anvil import config, config_registry
        from anvil.services import features
        assert not hasattr(config, "ACCEPTANCE_STEP_ENABLED")
        assert "acceptance_step" not in {f.key for f in features.FLAGS}
        assert "acceptance_step" in config_registry.REMOVED_FEATURE_KEYS
        assert "ANVIL_ACCEPTANCE_STEP" in {
            e.env for e in config_registry.REMOVED_ENTRIES}
        with pytest.raises(ConflictError, match="accepts_task.*removed"):
            wf_service.validate_definition(conn, {"steps": [
                {"id": "D", "title": "验收", "role": "qa",
                 "kind": "decision", "accepts_task": True},
            ]})
        # task_requires_final_review is unconditionally true.
        from anvil.services import task_closeout
        assert task_closeout.task_requires_final_review(conn, "T1") is True
    finally:
        conn.close()


def test_assignee_fallback_packet_blocks_final_review_until_evidence(tmp_path):
    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        # Make the workflow have no executable physical Slice so rejection
        # routes to the assignee-fallback packet (target_slices=[]).
        conn.execute(
            "UPDATE workflow_slices SET kind='decision' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflow_steps SET kind='decision' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflows SET weight='light' WHERE id=?", (wf["id"],))
        conn.commit()
        tasks_service.review(
            conn, "T1", False, "human", feedback="请补充验证证据")
        packet = rework.list_packets(conn, task_id="T1")[0]
        assert packet["target_slices"] == []
        assert packet["routing"]["mode"] == rework.MODE_ASSIGNEE_FALLBACK

        readiness = task_readiness.evaluate_task_readiness(
            conn, "T1", ReadinessPhase.FINAL_REVIEW)
        codes = [b.code for b in readiness.blockers]
        assert "rework_verification_required" in codes
        blocker = next(
            b for b in readiness.blockers
            if b.code == "rework_verification_required")
        assert any(
            r.get("code") == "new_acceptance_evidence_missing"
            for r in blocker.evidence.get("reasons") or [])

        candidate = ev.register_candidate(
            conn, wf["id"], kind="git", ref="git:" + "f" * 40)
        ev.record_acceptance_evidence(
            conn, wf["id"], rule_id="rule-1", scope=None, result="passed",
            verified_by="engine", verifier_role="qa",
            candidate_version_id=candidate["candidate_version_id"])
        updated = rework.get_packet(conn, packet["packet_id"])
        assert updated["status"] == "verified"
        assert rework.readiness_blocker(conn, "T1", wf["id"]) is None
    finally:
        conn.close()


@pytest.mark.parametrize("mode", ["legacy", "shadow", "plan"])
def test_rework_never_spends_target_capacity_on_an_unrelated_slice(tmp_path, monkeypatch, mode):
    from tests.runtime_model import ScenarioHarness
    harness = ScenarioHarness(tmp_path, monkeypatch, config_overrides={
        "SCHEDULER_DISPATCH_MODE": mode})
    try:
        tid = harness.create_task()
        wid = harness.create_workflow(tid, {"steps": [
            {"id": "other", "role": "developer", "title": "independent"},
            {"id": "target", "role": "developer", "title": "fix"},
        ]})["id"]
        packet = {"workflow_id": wid, "task_id": tid, "packet_id": "rp",
                  "target_slices": [{"slice_id": "target"}]}
        result = rework.start_attempts(
            harness.conn, packet, starter=harness.executor._starter_for(harness.conn, wid))
        assert result["started"] == ["target"]
        assert result["attempts"]["target"]
        assert result["deferred"] == []
        assert [r[0] for r in harness.conn.execute(
            "SELECT step_id FROM runs WHERE workflow_id=?", (wid,))] == ["target"]
        assert not rework.start_attempts(harness.conn, packet)["started"]
        assert harness.conn.execute(
            "SELECT count(*) FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0] == 1
    finally:
        harness.close()


@pytest.mark.parametrize("reason", ["stale_plan", "schedule_repaired"])
def test_rework_dispatch_replans_with_packet_handoff(tmp_path, monkeypatch, reason):
    import sqlite3
    from contextlib import closing

    from anvil.services import dispatch_plan

    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    commit_plan = dispatch_plan.commit_plan
    notes = []

    def race(db, plan, **kwargs):
        # Change the graph once between planning and acquiring the writer.
        monkeypatch.setattr(dispatch_plan, "commit_plan", commit_plan)
        with closing(sqlite3.connect(tmp_path / "rework.db", timeout=1)) as writer, writer:
            if reason == "stale_plan":
                writer.execute("UPDATE workflow_slices SET title='edited' "
                               "WHERE workflow_id=? AND slice_id='S2'", (wf["id"],))
            else:
                writer.execute("DELETE FROM workflow_schedule WHERE workflow_id=?", (wf["id"],))
        result = commit_plan(db, plan, **kwargs)
        notes.append(result.get("note"))
        return result

    try:
        monkeypatch.setattr(dispatch_plan, "commit_plan", race)
        tasks_service.review(conn, "T1", False, "human", feedback="重做实现", target_slice_id="S1")
        assert notes == [reason]
        packet = rework.list_packets(conn, task_id="T1")[0]
        runs = conn.execute(
            "SELECT id, origin, rework_packet_id, requested_session_mode FROM runs "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchall()
        assert len(runs) == 1
        assert tuple(runs[0])[1:] == ("rework", packet["packet_id"], "fresh_with_handoff")
        target = conn.execute(
            "SELECT status, attempt_run_id FROM rework_packet_targets "
            "WHERE packet_id=? AND slice_id='S1'", (packet["packet_id"],)).fetchone()
        assert tuple(target) == ("dispatched", runs[0]["id"])
    finally:
        conn.close()


def test_rework_dispatch_does_not_claim_another_run(tmp_path, monkeypatch):
    from anvil.services import dispatch_plan, runs

    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    start_attempts = rework.start_attempts

    def ordinary(role, task_id, prompt, step, commit=True):
        return runs.create_run(conn, role, task_id, prompt=prompt, step_id=step["step_id"],
                               workflow_id=wf["id"], origin="step", commit=commit)

    def race(db, packet, **kwargs):
        # The ordinary scheduler wins after the requeue transaction commits.
        plan = dispatch_plan.build_plan(db, wf["id"])
        assert dispatch_plan.commit_plan(db, plan, starter=ordinary)["started"] == ["S1"]
        return start_attempts(db, packet, **kwargs)

    try:
        monkeypatch.setattr(rework, "start_attempts", race)
        tasks_service.review(conn, "T1", False, "human", feedback="重做实现", target_slice_id="S1")
        packet = rework.list_packets(conn, task_id="T1")[0]
        assert [tuple(row) for row in conn.execute(
            "SELECT origin, rework_packet_id FROM runs WHERE workflow_id=? AND step_id='S1'",
            (wf["id"],))] == [("step", None)]
        target = conn.execute(
            "SELECT status, attempt_run_id FROM rework_packet_targets "
            "WHERE packet_id=? AND slice_id='S1'", (packet["packet_id"],)).fetchone()
        assert tuple(target) == ("pending", None)
    finally:
        conn.close()


@pytest.mark.parametrize("mode", ["plan", "shadow", "legacy"])
def test_deferred_attempt_keeps_handoff_on_later_scheduler_tick(tmp_path, monkeypatch, mode):
    from anvil import config
    from anvil.scheduler import Scheduler
    monkeypatch.setattr(config, "SCHEDULER_DISPATCH_MODE", mode)
    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        # Crash boundary after the durable requeue, before immediate dispatch.
        with monkeypatch.context() as patch:
            patch.setattr(rework, "start_attempts", lambda *a, **kw: {
                "started": [], "deferred": ["S1"], "attempts": {"S1": None}})
            tasks_service.review(conn, "T1", False, "human", feedback="补验", target_slice_id="S1")
        packet = rework.list_packets(conn, task_id="T1")[0]
        scheduler = Scheduler(str(tmp_path / "rework.db"), None, daemon=None)
        scheduler._advance_workflows(conn)
        scheduler._advance_workflows(conn)
        assert [tuple(r) for r in conn.execute(
            "SELECT r.origin,r.requested_session_mode,t.status,t.packet_id "
            "FROM runs r JOIN rework_packet_targets t ON t.attempt_run_id=r.id "
            "AND t.packet_id=r.rework_packet_id WHERE r.workflow_id=? AND r.step_id='S1'",
            (wf["id"],))] == [("rework", "fresh_with_handoff", "dispatched", packet["packet_id"])]
    finally:
        conn.close()


def test_rework_does_not_commit_caller_and_rolls_back_with_caller(tmp_path):
    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    try:
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
        task = dict(conn.execute("SELECT * FROM tasks WHERE id='T1'").fetchone())
        rework.create_and_start(conn, task, feedback="修正", reviewer="human",
                                target_slice_id="S1", commit=False)
        assert conn.execute("SELECT count(*) FROM runs WHERE origin='rework'").fetchone()[0] == 1
        conn.rollback()
        assert conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()[0] == "in_review"
        for table in ("rework_packets", "rework_packet_targets", "runs"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        conn.close()


def test_rework_audit_failure_rolls_back_run_and_releases_writer(tmp_path, monkeypatch):
    from anvil.services import ledger

    conn, wf = _seed(tmp_path, with_finding=False, with_deliverable=False)
    emit = ledger.emit_audit
    def fail(*args, **kwargs):
        if kwargs.get("action") == "rework.attempts_started":
            raise RuntimeError("audit unavailable")
        return emit(*args, **kwargs)
    try:
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
        task = dict(conn.execute("SELECT * FROM tasks WHERE id='T1'").fetchone())
        packet = rework.create_and_start(
            conn, task, feedback="修正", reviewer="human", target_slice_id="S1",
            start=False, commit=True)["packet"]
        monkeypatch.setattr(ledger, "emit_audit", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            rework.start_attempts(conn, packet)
        assert not conn.in_transaction
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
        assert tuple(conn.execute(
            "SELECT status,attempt_run_id FROM rework_packet_targets").fetchone()) == ("pending", None)
        monkeypatch.setattr(ledger, "emit_audit", emit)
        assert rework.start_attempts(conn, packet)["started"] == ["S1"]
    finally:
        conn.close()
