"""DecisionPacket: evidence origin, freshness, attach/refresh and legacy fallback."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import decision_packet as dp
from anvil.util import now_iso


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


def test_refresh_entry_recomputes_freshness_from_captured_at():
    moment = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    old = (moment - timedelta(hours=48)).isoformat()
    refreshed = dp.refresh_entry(
        {"kind": "test", "ref": "pytest", "captured_at": old,
         "fresh": True, "origin": "upstream", "source_step_id": "S1"},
        now=moment)
    assert refreshed["captured_at"] == old
    assert refreshed["fresh"] is False
    assert refreshed["origin"] == "step"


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
    now = now_iso()
    merged = dp.merge_entries(current, [
        {"id": "ev_1", "kind": "test", "ref": "pytest", "fresh": True,
         "captured_at": now},
        {"id": "ev_3", "kind": "url", "ref": "https://example.com/x"},
    ])
    assert [(e["kind"], e["ref"]) for e in merged] == [
        ("test", "pytest"),
        ("file", "reports/a.txt"),
        ("url", "https://example.com/x"),
    ]
    refreshed = merged[0]
    assert refreshed["origin"] == "step"
    assert "source_step_id" not in refreshed
    assert refreshed["fresh"] is True
    assert refreshed["captured_at"] == now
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
    now = now_iso()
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
    ])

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
    assert "source_step_id" not in entries[0]
    assert entries[0]["fresh"] is True
    assert entries[0]["captured_at"] == now
    assert row["evidence_digest"] == dp.entries_digest(entries)
    assert row["evidence_digest"] != "old-digest"

    # The merged packet no longer looks stale after the refresh.
    packet = {"evidence": entries, "upstream": [{"step_id": "S1"}]}
    assert dp.packet_has_stale_evidence(packet) is False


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
