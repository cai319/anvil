"""RSI one-shot run lifecycle + artifact-first ingestion (v1.85)."""
from __future__ import annotations

import json

from anvil import config, db
from anvil.services import roles, runs, rsi
from anvil.util import now_iso


def _seed(conn) -> None:
    roles.create(conn, slug="rsi-policy-role", display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})


def _result(payload: dict) -> str:
    return ("# run\n[assistant] thinking\n[result] usage={}\n"
            + json.dumps(payload, ensure_ascii=False) + "\n")


def _run(conn, tmp_path, *, run_id: str, status: str, text: str | None,
         origin: str = "rsi_reflect", role: str = "rsi-policy-role") -> None:
    log = tmp_path / f"{run_id}.log"
    if text is not None:
        log.write_text(text, encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, status, log_path, prompt, origin, "
        "completion_policy, started_at, ended_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, role, status, str(log), "[anvil:rsi-reflect] cycle=C-1",
         origin, "turn", now_iso(), now_iso()))
    conn.commit()


def _payload(*, cycle: str, role: str = "rsi-policy-role") -> dict:
    return {
        "schema_version": 1,
        "cycle_id": cycle,
        "role_slug": role,
        "outcome": {"verdict": "success", "why": "ok"},
        "knowledge_items": [],
        "edits": [],
        "role_proposals": [],
        "runtime_issues": [],
        "no_action_reason": "nothing",
    }


def test_create_run_derives_completion_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "policy.db"))
    try:
        _seed(conn)
        task_run = runs.create_run(conn, "rsi-policy-role", "T-1")
        assert task_run["completion_policy"] == "submit"
        reflection = runs.create_run(
            conn, "rsi-policy-role", None, origin="rsi_reflect")
        assert reflection["completion_policy"] == "turn"
        reminder = runs.create_run(
            conn, "rsi-policy-role", None, completion_policy="turn")
        assert reminder["completion_policy"] == "turn"
    finally:
        conn.close()


def test_completes_on_turn_end_prefers_policy(tmp_path):
    conn = db.connect(str(tmp_path / "helper.db"))
    try:
        _seed(conn)
        run = runs.create_run(
            conn, "rsi-policy-role", None, origin="rsi_reflect")
        assert runs.completes_on_turn_end(run) is True
        task_run = runs.create_run(conn, "rsi-policy-role", "T-1")
        assert runs.completes_on_turn_end(task_run) is False
        assert runs.completes_on_turn_end(task_run, is_reminder=True) is True
    finally:
        conn.close()


def test_reap_ingests_artifact_from_suspended_run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "suspended.db"))
    try:
        _seed(conn)
        _run(conn, tmp_path, run_id="R-SUSP", status="suspended",
             text=_result(_payload(cycle="C-SUSP")))
        summary = rsi.reap_reflections(conn)
        assert summary[0]["outcome"] == "no_change"
        assert summary[0]["recovered_from_status"] == "suspended"
        status = conn.execute(
            "SELECT status FROM runs WHERE id='R-SUSP'").fetchone()["status"]
        assert status == "completed"
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='rsi.reflection_output'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_reap_ingests_artifact_from_abandoned_run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "abandoned.db"))
    try:
        _seed(conn)
        _run(conn, tmp_path, run_id="R-ABAND", status="abandoned",
             text=_result(_payload(cycle="C-ABAND")))
        summary = rsi.reap_reflections(conn)
        assert summary[0]["outcome"] == "no_change"
        assert summary[0]["recovered_from_status"] == "abandoned"
        # Abandoned is terminal history; ingest does not rewrite it.
        status = conn.execute(
            "SELECT status FROM runs WHERE id='R-ABAND'").fetchone()["status"]
        assert status == "abandoned"
    finally:
        conn.close()


def test_backfill_replays_failed_artifact_once(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "backfill.db"))
    try:
        _seed(conn)
        _run(conn, tmp_path, run_id="R-BF", status="abandoned",
             text=_result(_payload(cycle="C-BF")))
        marker = rsi._stable_id("ingest|R-BF")
        conn.execute(
            "INSERT INTO events (ts, event_type, actor_type, actor, source, "
            "source_id, payload_json) VALUES (?,?,?,?,?,?,?)",
            (now_iso(), "rsi.reflection_ingested", "system", "rsi-policy-role",
             "rsi_reflection_ingest", marker,
             json.dumps({"run_id": "R-BF", "outcome": "run_failed"})))
        conn.commit()
        first = rsi.backfill_reflections(conn, role="rsi-policy-role")
        assert first[0]["run_id"] == "R-BF"
        assert rsi.backfill_reflections(conn, role="rsi-policy-role") == []
        count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='rsi.reflection_ingested'"
        ).fetchone()[0]
        assert count == 2
    finally:
        conn.close()


def test_status_surface_reports_failed_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "status.db"))
    try:
        _seed(conn)
        _run(conn, tmp_path, run_id="R-STAT", status="abandoned",
             text=_result(_payload(cycle="C-STAT")))
        rsi.mark_reflection_started(
            conn, "rsi-policy-role", cycle_key="C-STAT", run_id="R-STAT")
        conn.execute(
            "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
            "VALUES (?,?,?,?,?)",
            (now_iso(), "rsi.reflection_ingested", "system", "rsi-policy-role",
             json.dumps({"run_id": "R-STAT", "cycle_id": "C-STAT",
                         "outcome": "run_failed", "knowledge_cards": 0,
                         "candidates": 0, "errors": []}, ensure_ascii=False)))
        conn.commit()
        status = rsi.status(conn, "rsi-policy-role")
        assert status["health"] == "degraded"
        assert status["counts"]["started"] == 1
        assert status["counts"]["run_failed"] == 1
        assert status["cycles"][0]["cycle_id"] == "C-STAT"
        assert status["cycles"][0]["run_status"] == "abandoned"
        assert status["next_due"]["due"] is False
    finally:
        conn.close()


def test_reap_leaves_suspended_run_without_artifact_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "pending.db"))
    try:
        _seed(conn)
        _run(conn, tmp_path, run_id="R-PEND", status="suspended", text=None)
        assert rsi.reap_reflections(conn) == []
        status = conn.execute(
            "SELECT status FROM runs WHERE id='R-PEND'").fetchone()["status"]
        assert status == "suspended"
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='rsi.reflection_ingested'"
        ).fetchone()[0] == 0
    finally:
        conn.close()
