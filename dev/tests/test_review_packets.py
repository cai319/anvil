"""Review packets and immutable decision records."""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import decision_packet as dp
from anvil.services import inbox
from anvil.services import reviews
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

from tests.conftest import seed_task_row as _task


def _seed_roles(conn):
    from anvil.services import roles as roles_service
    for slug in ("qa", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})


def test_gate_submit_creates_packet_and_records_decision(tmp_path):
    conn = connect(str(tmp_path / "p.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "设计评审", "role": "dev", "gate": True,
         "reviewer": "qa", "acceptance": ["覆盖接口契约"]}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf = wf_service.submit_step(conn, wf["id"], "S1", "dev", "设计完成")
    packet = reviews.latest_packet(conn, wf["id"], "S1")
    assert packet is not None
    assert "设计评审" in packet["question"]
    assert packet["authority"] == "human"
    assert packet["evidence"]
    wf = wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    decisions = reviews.decisions_for_step(conn, wf["id"], "S1")
    assert decisions[-1]["decision"] == "approve"
    assert decisions[-1]["decider_type"] == "human"
    assert decisions[-1]["packet_id"] == packet["id"]
    assert conn.execute(
        "SELECT 1 FROM activities WHERE task_id=? AND kind='decision' LIMIT 1", ("T1",)
    ).fetchone()


def test_decision_step_records_reject(tmp_path):
    conn = connect(str(tmp_path / "d.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "验收决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf = wf_service.submit_step(conn, wf["id"], "S1", "dev", "实现完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    wf = wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "验收不通过")
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert packet is not None
    assert packet["authority"] == "ai"
    decisions = reviews.decisions_for_step(conn, wf["id"], "D1")
    assert decisions[-1]["decision"] == "reject"
    assert decisions[-1]["rework_targets"] == ["S1"]


def test_ai_approval_escalates_on_configured_or_unmet_triggers(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "发布验收", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "escalate": ["policy_or_security"],
         "acceptance": [{"criterion": "安全评审完成", "status": "unmet"}]},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    with pytest.raises(ConflictError) as exc:
        wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "通过")
    message = str(exc.value)
    assert "escalation_required" in message
    assert "policy_or_security" in message
    assert "acceptance_unmet" in message
    wf = wf_service.escalate_step(conn, wf["id"], "D1", "lead", "需人工确认安全评审")
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert set(packet["recommendation"]["triggers"]) >= {
        "policy_or_security", "acceptance_unmet"}
    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "人工确认放行",
        override_reason="安全负责人人工确认")
    decisions = reviews.decisions_for_step(conn, wf["id"], "D1")
    assert decisions[-1]["decision"] == "approve"
    assert "acceptance_unmet" in decisions[-1]["reasons"]


def test_gate_reject_can_widen_rework_scope(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S0", "title": "实现", "role": "dev"},
        {"id": "S1", "title": "评审", "role": "qa", "gate": True,
         "reviewer": "lead", "depends_on": ["S0"]},
    ]})
    started: list[str] = []

    def starter(role, *args):
        started.append(role)
        return {"id": f"r_{role}"}

    wf_service.advance(conn, wf["id"], starter=starter)
    wf_service.submit_step(conn, wf["id"], "S0", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=starter)
    wf_service.submit_step(conn, wf["id"], "S1", "qa", "评审完成")
    with pytest.raises(ConflictError):
        wf_service.review_step(
            conn, wf["id"], "S1", False, "重做", rework_targets=["missing"])
    wf = wf_service.review_step(
        conn, wf["id"], "S1", False, "实现需要返工", rework_targets=["S0"])
    by_id = {s["step_id"]: s for s in wf["steps"]}
    assert by_id["S0"]["status"] == "pending"
    assert by_id["S1"]["status"] == "pending"
    decision = reviews.decisions_for_step(conn, wf["id"], "S1")[-1]
    assert set(decision["rework_targets"]) == {"S0", "S1"}


def test_evidence_normalization_rejects_unsafe_paths():
    assert reviews.normalize_evidence(["tests passed"])[0]["kind"] == "note"
    with pytest.raises(reviews.EvidenceError):
        reviews.normalize_evidence([{"kind": "file", "ref": "/etc/passwd"}])
    with pytest.raises(reviews.EvidenceError):
        reviews.normalize_evidence([{"kind": "file", "ref": "../../secret"}])
    with pytest.raises(reviews.EvidenceError):
        reviews.normalize_evidence([{"kind": "bogus", "ref": "x"}])


def test_evidence_required_blocks_submit(tmp_path):
    conn = connect(str(tmp_path / "e.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    with pytest.raises(ConflictError):
        wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成",
        evidence=[{"kind": "test", "ref": "pytest tests/test_x.py"}])
    assert wf["steps"][0]["evidence"][0]["kind"] == "test"


def test_human_authority_decision_skips_ai_run_and_opens_packet(tmp_path):
    conn = connect(str(tmp_path / "h.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "人工验收", "role": "lead", "kind": "decision",
         "decision_authority": "human", "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    started: list[str] = []

    def starter(role, *args):
        started.append(role)
        return {"id": f"r_{role}"}

    wf_service.advance(conn, wf["id"], starter=starter)
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=starter)
    assert started == ["dev"]
    wf = wf_service.get_workflow(conn, wf["id"])
    d1 = next(s for s in wf["steps"] if s["step_id"] == "D1")
    assert d1["status"] == "submitted"
    assert d1["run_id"] is None
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert packet["status"] == "pending_human"
    items = collect_inbox(conn)["items"]
    assert any(i["kind"] == "decision" and i["meta"]["step_id"] == "D1" for i in items)
    wf = wf_service.decide_step(conn, wf["id"], "D1", "human", True, "同意")
    assert next(s for s in wf["steps"] if s["step_id"] == "D1")["status"] == "approved"
    assert wf["status"] == "done"


def test_joint_authority_ai_recommends_then_human_approves(tmp_path):
    conn = connect(str(tmp_path / "j.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "联合验收", "role": "lead", "kind": "decision",
         "decision_authority": "joint", "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    wf = wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "建议通过")
    d1 = next(s for s in wf["steps"] if s["step_id"] == "D1")
    assert d1["status"] == "submitted"
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert packet["status"] == "pending_human"
    assert packet["recommendation"]["decision"] == "approve"
    assert reviews.decisions_for_step(conn, wf["id"], "D1")[-1]["decision"] == "recommend_approve"
    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "同意 AI 建议")
    assert next(s for s in wf["steps"] if s["step_id"] == "D1")["status"] == "approved"


def test_gate_review_rejects_superseded_packet_id(tmp_path):
    conn = connect(str(tmp_path / "p.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "审核", "role": "dev", "gate": True}]})
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "S1")
    reviews.ensure_packet(conn, wf, step, created_by="test", commit=True)
    with pytest.raises(ConflictError) as exc:
        wf_service.review_step(
            conn, wf["id"], "S1", True, "ok", packet_id="bogus")
    assert "packet_superseded" in str(exc.value)


def test_gate_review_requires_ack_for_stale_evidence(tmp_path):
    conn = connect(str(tmp_path / "p2.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "审核", "role": "dev", "gate": True}]})
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', evidence_json=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        wf_service.review_step(conn, wf["id"], "S1", True, "ok")
    assert "evidence_stale" in str(exc.value)
    wf_service.review_step(
        conn, wf["id"], "S1", True, "ok", acknowledge_stale=True)
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "S1")
    assert step["status"] == "approved"


def _decision_workflow(conn, authority: str = "human"):
    return wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "人工验收", "role": "lead", "kind": "decision",
         "decision_authority": authority, "depends_on": ["S1"],
         "on_reject": ["S1"]},
    ]})


def test_human_decision_ignores_upstream_stale_evidence(tmp_path):
    """上游 S1 的证据停留超过 TTL 不能拖住 D1：TTL 只算本步骤证据。"""
    conn = connect(str(tmp_path / "p3.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _decision_workflow(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', evidence_json=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    # No acknowledge needed: the stale entry belongs to the upstream step.
    wf = wf_service.decide_step(conn, wf["id"], "D1", "human", True)
    step = next(s for s in wf["steps"] if s["step_id"] == "D1")
    assert step["status"] == "approved"
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert dp.packet_has_stale_evidence(packet) is False
    upstream = [e for e in packet["evidence"] if e.get("origin") == "upstream"]
    assert upstream and all(e.get("source_step_id") == "S1" for e in upstream)


def test_human_decision_requires_ack_for_current_step_stale_evidence(tmp_path):
    """本步骤自己的过期证据仍必须显式确认接受。"""
    conn = connect(str(tmp_path / "p3b.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _decision_workflow(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        wf_service.decide_step(conn, wf["id"], "D1", "human", True)
    assert "evidence_stale" in str(exc.value)
    wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, acknowledge_stale=True)
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "D1")
    assert step["status"] == "approved"


def test_packet_staleness_is_recomputed_from_captured_at():
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    packet = {"evidence": [{"kind": "test", "ref": "pytest",
                            "fresh": True, "captured_at": old}]}
    assert dp.packet_has_stale_evidence(packet) is True
    fresh = {"evidence": [{"kind": "test", "ref": "pytest",
                           "fresh": False,
                           "captured_at": now_iso()}]}
    assert dp.packet_has_stale_evidence(fresh) is True


def test_supersede_pending_packets_persists_reason(tmp_path):
    conn = connect(str(tmp_path / "supersede.db"))
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_by,"
        " created_at, updated_at) VALUES ('W1','T1','{}','terminated','human',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES ('P1','T1','W1',1,'S1','decision','pending_human','human','q?',?)",
        (now,))
    conn.commit()

    moved = reviews.supersede_pending_packets(
        conn, "W1", reason="reconcile_stale")
    conn.commit()

    assert moved == 1
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE action='packet.superseded'"
    ).fetchone()
    assert row is not None
    payload = json.loads(row["payload_json"])
    assert payload["reason"] == "reconcile_stale"
    assert payload["workflow_id"] == "W1"
    assert payload["packet_ids"] == ["P1"]
    # Re-running finds nothing to supersede and writes no duplicate audit.
    assert reviews.supersede_pending_packets(conn, "W1", reason="again") == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='packet.superseded'"
    ).fetchone()[0] == 1


def test_supersede_step_packets_closes_only_pending_packets_for_step(tmp_path):
    conn = connect(str(tmp_path / "supersede_step.db"))
    _task(conn)
    now = now_iso()
    for packet_id, step_id, revision, status in (
        ("P1", "S1", 1, "pending_human"),
        ("P2", "S1", 2, "pending_ai"),
        ("P3", "S1", 3, "decided"),
        ("P4", "S2", 1, "pending_human"),
    ):
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, revision, status, authority, question, created_at) "
            "VALUES (?, 'T1', 'W1', 1, ?, 'decision', ?, ?, 'human', 'q?', ?)",
            (packet_id, step_id, revision, status, now))
    conn.commit()

    assert reviews.supersede_step_packets(conn, "W1", "S1") == 2
    statuses = {
        row["id"]: row["status"]
        for row in conn.execute("SELECT id, status FROM gate_packets")
    }
    assert statuses == {
        "P1": "superseded",
        "P2": "superseded",
        "P3": "decided",
        "P4": "pending_human",
    }
    assert reviews.supersede_step_packets(conn, "W1", "S1") == 0


def test_stale_current_step_evidence_blocks_ai_until_escalated_with_fresh(tmp_path):
    """本步骤证据过期时 AI 不能直接通过；升级时附新鲜同 (kind, ref) 证据可刷新包。"""
    conn = connect(str(tmp_path / "s.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "验收", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    conn.execute(
        "UPDATE workflow_steps SET evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "通过")
    assert "evidence_stale" in str(exc.value)

    # Re-supplying the same ref with fresh evidence replaces the stale copy.
    wf = wf_service.escalate_step(
        conn, wf["id"], "D1", "lead", "附本步骤新鲜证据后升级",
        proposed_decision="approve",
        evidence=[{"kind": "test", "ref": "pytest"}])
    d1 = next(s for s in wf["steps"] if s["step_id"] == "D1")
    assert d1["status"] == "submitted"
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert packet["status"] == "pending_human"
    assert packet["recommendation"]["escalated"] is True
    assert "evidence_stale" not in packet["recommendation"]["triggers"]
    pytest_entries = [e for e in packet["evidence"] if e.get("ref") == "pytest"]
    assert len(pytest_entries) == 1
    assert pytest_entries[0]["fresh"] is True
    assert pytest_entries[0]["origin"] == "step"
    assert pytest_entries[0]["source_step_id"] == "D1"
    assert pytest_entries[0]["captured_at"] != old
    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "接受",
        override_reason="人工确认新鲜证据后通过")
    assert next(s for s in wf["steps"] if s["step_id"] == "D1")["status"] == "approved"


def test_attach_evidence_replaces_upstream_copy_and_refreshes(tmp_path):
    conn = connect(str(tmp_path / "attach.db"))
    _task(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    original = [
        {"id": "S1:ev_1", "kind": "test", "ref": "pytest", "fresh": False,
         "captured_at": old, "origin": "upstream", "source_step_id": "S1"},
        {"id": "ev_2", "kind": "file", "ref": "reports/a.txt", "fresh": True,
         "captured_at": now_iso(), "origin": "step", "source_step_id": "D1"},
    ]
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    now = moment.isoformat()
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, authority, question, evidence_json, upstream_json, "
        "evidence_digest, created_at) "
        "VALUES ('P1','T1','W1',1,'D1','decision','ai','q?',?,?,?,?)",
        (json.dumps(original), json.dumps([{"step_id": "S1"}]),
         "old-digest", now))
    conn.commit()

    dp.attach_evidence(conn, "P1", [
        {"id": "ev_1", "kind": "test", "ref": "pytest", "fresh": True,
         "captured_at": now},
        {"id": "ev_3", "kind": "url", "ref": "https://example.com/x"},
    ], now=moment)

    row = conn.execute(
        "SELECT evidence_json, evidence_digest FROM gate_packets WHERE id='P1'"
    ).fetchone()
    entries = json.loads(row["evidence_json"])
    assert [(e["kind"], e["ref"]) for e in entries] == [
        ("test", "pytest"), ("file", "reports/a.txt"),
        ("url", "https://example.com/x")]
    refreshed = entries[0]
    assert refreshed["origin"] == "step"
    assert "source_step_id" not in refreshed
    assert refreshed["fresh"] is True
    assert refreshed["captured_at"] == now
    assert row["evidence_digest"] == dp.entries_digest(entries)
    assert row["evidence_digest"] != "old-digest"
    assert dp.packet_has_stale_evidence(
        {"evidence": entries, "upstream": [{"step_id": "S1"}]},
        now=moment) is False
