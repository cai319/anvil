"""DecisionPacket: evidence origin, freshness, attach/refresh and legacy fallback."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import decision_packet as dp
from anvil.services import interrupt_policy as ip
from anvil.services import reviews
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso
from tests.conftest import seed_task_row as _task


def _old(hours: int = 72) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _step(step_id: str = "S1", **fields) -> dict:
    base = {"step_id": step_id, "title": "step", "role_slug": "dev"}
    base.update(fields)
    return base


# ---- origin tagging ------------------------------------------------------


def test_current_step_entries_tag_origin_and_freshness():
    old = _old()
    step = _step("D1", evidence=[
        {"kind": "test", "ref": "pytest", "captured_at": old,
         "digest": "abc123"},
    ], summary="完成")
    entries = dp.current_step_entries(step)

    assert [e["kind"] for e in entries] == ["test", "summary"]
    first, summary = entries
    assert first["id"] == "ev_1"
    assert first["origin"] == "step"
    assert first["source_step_id"] == "D1"
    assert first["captured_at"] == old
    assert first["fresh"] is False
    assert first["digest"] == "abc123"
    assert summary["id"] == "summary"
    assert summary["origin"] == "step"
    assert summary["source_step_id"] == "D1"
    assert summary["fresh"] is True
    assert summary["captured_at"] == step.get("ended_at")


def test_current_step_entries_read_evidence_json_as_well_as_evidence():
    step = _step("D1", evidence_json=json.dumps([
        {"kind": "file", "ref": "reports/a.txt", "sha256": "deadbeef"},
    ]))
    entries = dp.current_step_entries(step)
    assert len(entries) == 1
    assert entries[0]["kind"] == "file"
    assert entries[0]["digest"] == "deadbeef"
    assert entries[0]["origin"] == "step"
    assert entries[0]["source_step_id"] == "D1"


def test_upstream_entries_tag_origin_and_prefix_ids():
    old = _old()
    entries = dp.upstream_entries(
        _step("S1", evidence=[{"kind": "test", "ref": "pytest",
                               "captured_at": old}]), "S1")
    assert len(entries) == 1
    entry = entries[0]
    assert entry["id"] == "S1:ev_1"
    assert entry["origin"] == "upstream"
    assert entry["source_step_id"] == "S1"
    assert entry["captured_at"] == old
    # Frozen fresh reflects the source step's own age; upstream evidence is
    # still exempt from the deciding step's TTL below.
    assert entry["fresh"] is False


# ---- freshness rules -----------------------------------------------------


def test_upstream_stale_evidence_does_not_age_packet():
    old = _old()
    upstream = dp.upstream_entries(
        _step("S1", evidence=[{"kind": "test", "ref": "pytest",
                               "captured_at": old}]), "S1")
    current = {"id": "ev_1", "kind": "note", "ref": "ok",
               "captured_at": now_iso(), "fresh": True, "origin": "step",
               "source_step_id": "D1"}
    packet = {"evidence": upstream + [current],
              "upstream": [{"step_id": "S1"}]}
    assert dp.packet_has_stale_evidence(packet) is False
    assert dp.packet_has_marked_stale_evidence(packet) is False


def test_current_step_stale_evidence_flags_packet():
    old = _old()
    stale = {"id": "ev_1", "kind": "test", "ref": "pytest",
             "captured_at": old, "fresh": True, "origin": "step",
             "source_step_id": "D1"}
    packet = {"evidence": [stale]}
    assert dp.packet_has_stale_evidence(packet) is True
    assert dp.packet_has_marked_stale_evidence(packet) is False

    marked = {**stale, "fresh": False}
    assert dp.packet_has_stale_evidence({"evidence": [marked]}) is True
    assert dp.packet_has_marked_stale_evidence({"evidence": [marked]}) is True


def test_freshness_ignores_summary_kind_ttl_like_v1871():
    # A summary entry carries the step's ended_at; ensure_packet keeps it
    # fresh=True so it does not trigger stale checks even when older than TTL.
    step = _step("D1", ended_at=_old(), summary="完成")
    entries = dp.current_step_entries(step)
    packet = {"evidence": entries}
    assert entries[-1]["kind"] == "summary"
    assert entries[-1]["fresh"] is True
    # packet_has_stale_evidence still recomputes captured_at for every entry
    # (v1.87.1 semantics), so only assert the frozen marker here.
    assert dp.packet_has_marked_stale_evidence(packet) is False


# ---- historical packet fallback -----------------------------------------


def test_historical_packet_prefix_fallback_with_upstream_list():
    old = _old()
    packet = {
        "evidence": [
            {"id": "S1:ev_1", "kind": "test", "ref": "pytest",
             "captured_at": old, "fresh": False},
            {"id": "ev_2", "kind": "note", "ref": "ok",
             "captured_at": now_iso(), "fresh": True},
        ],
        "upstream": [{"step_id": "S1"}],
    }
    assert dp.packet_has_stale_evidence(packet) is False
    assert dp.packet_has_marked_stale_evidence(packet) is False


def test_historical_packet_prefix_fallback_with_raw_upstream_json():
    old = _old()
    packet = {
        "evidence": [
            {"id": "S1:ev_1", "kind": "test", "ref": "pytest",
             "captured_at": old, "fresh": False},
        ],
        "upstream_json": json.dumps([{"step_id": "S1"}]),
    }
    assert dp.packet_has_stale_evidence(packet) is False
    assert dp.packet_has_marked_stale_evidence(packet) is False


def test_historical_packet_accepts_raw_evidence_json_row():
    old = _old()
    row = {
        "evidence_json": json.dumps([
            {"id": "S1:ev_1", "kind": "test", "ref": "pytest",
             "captured_at": old, "fresh": False},
        ]),
        "upstream_json": json.dumps([{"step_id": "S1"}]),
    }
    assert dp.packet_has_stale_evidence(row) is False
    assert dp.packet_evidence(row)[0]["id"] == "S1:ev_1"


def test_explicit_origin_overrides_historical_prefix():
    old = _old()
    step_entry = {"id": "S1:ev_1", "kind": "test", "ref": "pytest",
                  "captured_at": old, "fresh": False, "origin": "step"}
    packet = {"evidence": [step_entry], "upstream": [{"step_id": "S1"}]}
    assert dp.packet_has_stale_evidence(packet) is True
    assert dp.packet_has_marked_stale_evidence(packet) is True

    upstream_entry = {"id": "ev_9", "kind": "test", "ref": "pytest",
                      "captured_at": old, "fresh": False,
                      "origin": "upstream", "source_step_id": "S1"}
    assert dp.packet_has_stale_evidence({"evidence": [upstream_entry]}) is False


# ---- evidence_missing resolution ----------------------------------------


def test_evidence_missing_resolves_via_upstream_evidence():
    old = _old()
    step = {"step_id": "D1", "evidence_required": True}
    upstream = {"id": "S1:ev_1", "kind": "test", "ref": "pytest -q",
                "captured_at": old, "fresh": False, "origin": "upstream",
                "source_step_id": "S1"}
    packet = {"evidence": [upstream], "upstream": [{"step_id": "S1"}]}
    assert dp.evidence_missing(step, packet) is False
    assert dp.evidence_resolves(None, step, packet) is True


def test_evidence_missing_true_when_unresolved_or_summary_only():
    step = {"step_id": "D1", "evidence_required": True}
    assert dp.evidence_missing(step, {"evidence": []}) is True
    summary = {"id": "summary", "kind": "summary", "ref": "step.summary",
               "fresh": True}
    assert dp.evidence_missing(step, {"evidence": [summary]}) is True
    assert dp.evidence_missing({"step_id": "D1"}, {"evidence": []}) is False


def test_evidence_missing_resolves_upstream_with_connection(tmp_path):
    conn = connect(str(tmp_path / "dp.db"))
    step = {"step_id": "D1", "evidence_required": True}
    upstream = {"id": "S1:ev_1", "kind": "test", "ref": "pytest -q",
                "fresh": False, "origin": "upstream", "source_step_id": "S1"}
    packet = {"task_id": "T1", "evidence": [upstream],
              "upstream": [{"step_id": "S1"}]}
    assert dp.evidence_missing(step, packet, conn=conn, task_id="T1") is False


# ---- attach / refresh ----------------------------------------------------


def test_refresh_entry_defaults_captured_at_and_marks_step():
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    refreshed = dp.refresh_entry(
        {"id": "S1:ev_1", "kind": "test", "ref": "pytest"}, now=moment)
    assert refreshed["origin"] == "step"
    assert refreshed["captured_at"] == moment.isoformat()
    assert refreshed["fresh"] is True


def test_refresh_entry_refreshes_captured_at_and_recomputes_freshness():
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    old = (moment - timedelta(hours=48)).isoformat()
    refreshed = dp.refresh_entry(
        {"kind": "test", "ref": "pytest", "captured_at": old,
         "fresh": True, "origin": "upstream", "source_step_id": "S1"},
        now=moment, source_step_id="D1")
    assert refreshed["captured_at"] == moment.isoformat()
    assert refreshed["fresh"] is True
    assert refreshed["origin"] == "step"
    assert refreshed["source_step_id"] == "D1"


def test_refresh_entry_respects_explicit_fresh_false_marker():
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    refreshed = dp.refresh_entry(
        {"kind": "test", "ref": "pytest", "fresh": False,
         "captured_at": moment.isoformat(),
         "origin": "upstream", "source_step_id": "S1"},
        now=moment)
    assert refreshed["captured_at"] == moment.isoformat()
    assert refreshed["fresh"] is False
    assert refreshed["origin"] == "step"
    assert "source_step_id" not in refreshed


def test_merge_entries_replaces_upstream_copy_and_dedups():
    old = _old()
    current = [
        {"id": "S1:ev_1", "kind": "test", "ref": "pytest", "fresh": False,
         "captured_at": old, "origin": "upstream", "source_step_id": "S1"},
        {"id": "ev_2", "kind": "file", "ref": "reports/a.txt", "fresh": True,
         "captured_at": now_iso(), "origin": "step", "source_step_id": "D1"},
        {"id": "ev_1", "kind": "test", "ref": "pytest", "fresh": False,
         "captured_at": old, "origin": "step", "source_step_id": "D1"},
    ]
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    merged = dp.merge_entries(current, [
        {"id": "ev_1", "kind": "test", "ref": "pytest", "fresh": True,
         "captured_at": old},
        {"id": "ev_3", "kind": "url", "ref": "https://example.com/x"},
    ], now=moment)
    assert [(e["kind"], e["ref"]) for e in merged] == [
        ("test", "pytest"),
        ("file", "reports/a.txt"),
        ("url", "https://example.com/x"),
    ]
    refreshed = merged[0]
    assert refreshed["origin"] == "step"
    assert "source_step_id" not in refreshed
    assert refreshed["fresh"] is True
    assert refreshed["captured_at"] == moment.isoformat()
    assert merged[1]["id"] == "ev_2"


def test_attach_evidence_persists_merged_entries_and_digest(tmp_path):
    conn = connect(str(tmp_path / "attach.db"))
    old = _old()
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
         "captured_at": old},
        {"id": "ev_3", "kind": "url", "ref": "https://example.com/x"},
    ], now=moment, source_step_id="D1")

    row = conn.execute(
        "SELECT evidence_json, evidence_digest FROM gate_packets WHERE id='P1'"
    ).fetchone()
    entries = json.loads(row["evidence_json"])
    assert [(e["kind"], e["ref"]) for e in entries] == [
        ("test", "pytest"),
        ("file", "reports/a.txt"),
        ("url", "https://example.com/x"),
    ]
    assert entries[0]["origin"] == "step"
    assert entries[0]["source_step_id"] == "D1"
    assert entries[0]["fresh"] is True
    assert entries[0]["captured_at"] == now
    assert row["evidence_digest"] == dp.entries_digest(entries)
    assert row["evidence_digest"] != "old-digest"

    # The merged packet no longer looks stale after the refresh.
    packet = {"evidence": entries, "upstream": [{"step_id": "S1"}]}
    assert dp.packet_has_stale_evidence(packet, now=moment) is False


def test_attach_evidence_is_noop_for_missing_packet_or_empty_entries(tmp_path):
    conn = connect(str(tmp_path / "noop.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, authority, question, evidence_json, created_at) "
        "VALUES ('P1','T1','W1',1,'D1','decision','ai','q?',?,?)",
        (json.dumps([{"kind": "note", "ref": "keep", "fresh": True}]), now))
    conn.commit()
    dp.attach_evidence(conn, "P1", [])
    dp.attach_evidence(conn, "P1", ["not-a-dict"])
    dp.attach_evidence(conn, "missing", [{"kind": "note", "ref": "x"}])
    row = conn.execute(
        "SELECT evidence_json FROM gate_packets WHERE id='P1'").fetchone()
    assert json.loads(row["evidence_json"]) == [
        {"kind": "note", "ref": "keep", "fresh": True}]


# ---- freshness helper / packet normalization ----------------------------


def test_captured_is_fresh_applies_one_ttl_rule():
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert dp.captured_is_fresh(
        (moment - timedelta(hours=1)).isoformat(), now=moment) is True
    assert dp.captured_is_fresh(
        (moment - timedelta(hours=25)).isoformat(), now=moment) is False
    assert dp.captured_is_fresh(
        (moment - timedelta(hours=1)).isoformat(),
        marked_fresh=False, now=moment) is False
    assert dp.captured_is_fresh(None, now=moment) is True
    assert dp.captured_is_fresh("not-a-date", now=moment) is True


def test_normalize_packet_parses_evidence_and_acceptance_from_raw_row():
    row = {
        "task_id": "T1",
        "evidence_json": json.dumps([
            {"kind": "note", "ref": "r", "fresh": True}]),
        "acceptance_json": json.dumps([
            {"criterion": "c", "status": "unmet"}]),
        "upstream_json": json.dumps([{"step_id": "S1"}]),
        "risks_json": json.dumps(["diff_cap_exceeded"]),
    }
    normalized = dp.normalize_packet(row)
    assert [e["ref"] for e in normalized["evidence"]] == ["r"]
    assert normalized["acceptance"] == [{"criterion": "c", "status": "unmet"}]
    assert dp.packet_has_unmet_acceptance(normalized) is True
    # Raw rows normalize only what trigger rules read; parsed packets keep
    # their risk signals (v1.87.1 interrupt-policy parity).
    parsed = {"evidence": normalized["evidence"],
              "acceptance": normalized["acceptance"],
              "risks": ["diff_cap_exceeded"]}
    assert dp.packet_risks(parsed) == ["diff_cap_exceeded"]
    assert dp.packet_risks(normalized) == []


def test_packet_trigger_facts_cover_evidence_and_acceptance_for_parsed_and_raw():
    old = _old()
    stale = {"id": "ev_1", "kind": "note", "ref": "r",
             "captured_at": old, "fresh": False, "origin": "step"}
    step = _step("D1", evidence_required=True)
    acceptance = [{"criterion": "c", "status": "unmet"}]
    parsed = {"evidence": [stale], "acceptance": acceptance}
    raw = {"evidence_json": json.dumps([stale]),
           "acceptance_json": json.dumps(acceptance)}
    assert dp.packet_trigger_facts(step, parsed) == {
        "evidence_stale", "acceptance_unmet"}
    assert dp.packet_trigger_facts(step, raw) == {
        "evidence_stale", "acceptance_unmet"}

    historical_upstream = {
        "id": "S1:ev_1", "kind": "test", "ref": "pytest",
        "captured_at": old, "fresh": False,
    }
    raw_upstream = {
        "evidence_json": json.dumps([historical_upstream]),
        "upstream_json": json.dumps([{"step_id": "S1"}]),
    }
    assert dp.packet_trigger_facts(step, raw_upstream) == set()


def test_packet_trigger_facts_resolves_missing_evidence_via_upstream():
    old = _old()
    step = _step("D1", evidence_required=True)
    upstream = {"id": "S1:ev_1", "kind": "test", "ref": "pytest -q",
                "captured_at": old, "fresh": False, "origin": "upstream",
                "source_step_id": "S1"}
    parsed = {"evidence": [upstream], "upstream": [{"step_id": "S1"}]}
    raw = {"evidence_json": json.dumps([upstream]),
           "upstream_json": json.dumps([{"step_id": "S1"}])}
    assert "evidence_missing" not in dp.packet_trigger_facts(step, parsed)
    assert "evidence_missing" not in dp.packet_trigger_facts(step, raw)


# ---- consistency across decide / escalate / interrupt policy ------------


def _seed_roles(conn):
    from anvil.services import roles as roles_service
    for slug in ("qa", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})


def _consistency_workflow(conn):
    return wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "验收", "role": "lead", "kind": "decision",
         "decision_authority": "human", "depends_on": ["S1"],
         "on_reject": ["S1"]},
    ]})


def _step_of(conn, wid: str, sid: str) -> dict:
    return next(s for s in wf_service.get_workflow(conn, wid)["steps"]
                if s["step_id"] == sid)


def _interrupt(conn, wid: str, sid: str, packet_id: str):
    return ip.evaluate_interrupt(conn, ip.InterruptRequest(
        task_id="T1", producer="test", kind=ip.InterruptKind.MENTION,
        requested_strength=ip.InterruptStrength.ASK,
        workflow_id=wid, step_id=sid, packet_id=packet_id))


def test_decide_and_interrupt_policy_agree_upstream_stale_is_exempt(tmp_path):
    conn = connect(str(tmp_path / "c-up.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _consistency_workflow(conn)
    old = _old()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', evidence_json=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    step = _step_of(conn, wf["id"], "D1")
    packet = reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="test")
    assert dp.packet_has_stale_evidence(packet) is False

    decision = _interrupt(conn, wf["id"], "D1", packet["id"])
    assert "evidence_stale" not in decision.evidence["gating_facts"]

    wf = wf_service.decide_step(conn, wf["id"], "D1", "human", True)
    assert _step_of(conn, wf["id"], "D1")["status"] == "approved"


def test_decide_and_interrupt_policy_agree_current_step_stale_gates(tmp_path):
    conn = connect(str(tmp_path / "c-stale.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _consistency_workflow(conn)
    old = _old()
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()

    step = _step_of(conn, wf["id"], "D1")
    packet = reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="test")
    assert dp.packet_has_stale_evidence(packet) is True
    assert "evidence_stale" in reviews.escalation_triggers(
        step, packet, conn=conn, task_id="T1")

    decision = _interrupt(conn, wf["id"], "D1", packet["id"])
    assert decision.reason == "evidence_stale"
    assert "evidence_stale" in decision.evidence["gating_facts"]

    with pytest.raises(ConflictError) as exc:
        wf_service.decide_step(conn, wf["id"], "D1", "human", True)
    assert "evidence_stale" in str(exc.value)


def test_decide_and_interrupt_policy_agree_missing_resolves_upstream(tmp_path):
    conn = connect(str(tmp_path / "c-missing.db"))
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "验收", "role": "lead", "kind": "decision",
         "decision_authority": "ai", "depends_on": ["S1"],
         "on_reject": ["S1"], "evidence_required": True},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved', evidence_json=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (json.dumps([{"kind": "test", "ref": "pytest -q",
                      "captured_at": now_iso()}]), wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET status='running' "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    step = _step_of(conn, wf["id"], "D1")
    packet = reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="lead")
    assert dp.evidence_missing(step, packet, conn=conn, task_id="T1") is False
    assert "evidence_missing" not in reviews.escalation_triggers(
        step, packet, conn=conn, task_id="T1")

    decision = _interrupt(conn, wf["id"], "D1", packet["id"])
    assert "evidence_missing" not in decision.evidence["gating_facts"]

    wf = wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "通过")
    assert _step_of(conn, wf["id"], "D1")["status"] == "approved"


def test_escalate_with_fresh_evidence_refreshes_decide_and_interrupt(tmp_path):
    conn = connect(str(tmp_path / "c-refresh.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _consistency_workflow(conn)
    old = _old()
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()

    step = _step_of(conn, wf["id"], "D1")
    stale_packet = reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="test")
    assert "evidence_stale" in _interrupt(
        conn, wf["id"], "D1", stale_packet["id"]).evidence["gating_facts"]

    wf = wf_service.escalate_step(
        conn, wf["id"], "D1", "lead", "附本步骤新鲜证据后升级",
        proposed_decision="approve",
        evidence=[{"kind": "test", "ref": "pytest"}])
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert dp.packet_has_stale_evidence(packet) is False
    refreshed = [e for e in packet["evidence"] if e.get("ref") == "pytest"]
    assert len(refreshed) == 1
    assert refreshed[0]["source_step_id"] == "D1"

    decision = _interrupt(conn, wf["id"], "D1", packet["id"])
    assert "evidence_stale" not in decision.evidence["gating_facts"]

    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "接受",
        override_reason="人工确认新鲜证据后通过")
    assert _step_of(conn, wf["id"], "D1")["status"] == "approved"


def test_decide_with_fresh_evidence_refreshes_stale_packet(tmp_path):
    conn = connect(str(tmp_path / "c-decide-refresh.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _consistency_workflow(conn)
    old = _old()
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.commit()

    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "附新鲜证据后通过",
        evidence=[{"kind": "test", "ref": "pytest"}])
    assert _step_of(conn, wf["id"], "D1")["status"] == "approved"
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert dp.packet_has_stale_evidence(packet) is False
    assert "evidence_stale" not in _interrupt(
        conn, wf["id"], "D1", packet["id"]).evidence["gating_facts"]


def test_packet_created_event_marks_only_current_step_stale(tmp_path):
    """The packet_created ``stale`` flag uses DecisionPacket's upstream-exempt rule."""
    conn = connect(str(tmp_path / "c-event-stale.db"))
    _task(conn)
    _seed_roles(conn)
    wf = _consistency_workflow(conn)
    old = _old()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', evidence_json=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (json.dumps([{"kind": "test", "ref": "pytest",
                      "captured_at": old}]), wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    step = _step_of(conn, wf["id"], "D1")
    reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="test", force=True)
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='gate.packet_created' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert json.loads(row["payload_json"])["stale"] is False

    conn.execute(
        "UPDATE workflow_steps SET evidence_json=? "
        "WHERE workflow_id=? AND step_id='D1'",
        (json.dumps([{"kind": "test", "ref": "pytest-self",
                      "captured_at": old}]), wf["id"]))
    conn.commit()
    step = _step_of(conn, wf["id"], "D1")
    reviews.ensure_packet(
        conn, wf_service.get_workflow(conn, wf["id"]), step,
        created_by="test", force=True)
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='gate.packet_created' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert json.loads(row["payload_json"])["stale"] is True
