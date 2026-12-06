"""v1.81 #282: planner run brief-version pin and the five expiry entries.

The pin is a provenance scalar only.  The guard compares it with the live
``tasks.intent_brief_version``/``clarification_status``; it never reads a
historical brief body.  Every expiry is reported as ``brief_changed``.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import clarification, planning, roles
from anvil.services import runs as runs_service
from anvil.util import now_iso


# ---- fixtures / helpers ---------------------------------------------------


def _conn(tmp_path):
    conn = connect(str(tmp_path / "pin.db"))
    roles.ensure_onboarding(conn)
    return conn


def _task(conn, tid: str = "T1", *, status: str = "in_progress",
          clarification_status: str = "confirmed", version: int = 2) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,created_at,updated_at,planner,"
        "clarification_status,intent_brief_version) VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, "t", "feature", status, now, now, "cindy",
         clarification_status, version))
    conn.commit()


def _run(conn, run_id: str = "R1", tid: str = "T1", *, status: str = "created",
         stage: str | None = "planning", brief_version: int | None = 2,
         origin: str | None = None, **fields) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,stage,brief_version,"
        "origin,started_at,ended_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, "cindy", tid, status, stage, brief_version, origin, now,
         fields.pop("ended_at", now if status == "failed" else None)))
    for key, value in fields.items():
        conn.execute(f"UPDATE runs SET {key}=? WHERE id=?", (value, run_id))
    conn.commit()


def _bump_current_version(conn, tid: str = "T1", version: int = 3) -> None:
    conn.execute(
        "UPDATE tasks SET intent_brief_version=? WHERE id=?", (version, tid))
    conn.commit()


def _mentions(conn, tid: str = "T1") -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM activities WHERE task_id=? AND kind='mention'", (tid,))]


# ---- migration / create_run ----------------------------------------------


def test_brief_version_is_an_additive_nullable_migration(tmp_path):
    from anvil import db

    path = str(tmp_path / "migrate.db")
    db.connect(path).close()

    # Simulate a pre-v1.81 database: drop the additive column and its marker.
    conn = db.open_conn(path)
    try:
        conn.execute("ALTER TABLE runs DROP COLUMN brief_version")
        conn.execute("DELETE FROM settings WHERE key='schema.brief_pin_v1'")
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
        assert "brief_version" in cols
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.brief_pin_v1'").fetchone()
        assert marker is not None and marker["value"] == "1"
        # SCHEMA_VERSION is intentionally unchanged.
        assert db.schema_version(conn) == 5
    finally:
        conn.close()

    # A second startup is idempotent.
    db.connect(path).close()


def test_create_run_accepts_keyword_brief_version_and_defaults_null(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        pinned = runs_service.create_run(
            conn, "cindy", "T1", stage="planning", brief_version=7)
        assert pinned["brief_version"] == 7
        plain = runs_service.create_run(conn, "cindy", "T1", stage="clarify")
        assert plain["brief_version"] is None
    finally:
        conn.close()


# ---- start_planner_run pinning -------------------------------------------


def test_start_planner_run_pins_confirmed_version(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, clarification_status="confirmed", version=4)
        run = planning.start_planner_run(
            conn, str(tmp_path / "pin.db"), None, "T1", "cindy", assignees=[])
        assert run["stage"] == "planning"
        assert run["brief_version"] == 4
    finally:
        conn.close()


def test_start_planner_run_writes_null_for_skip_and_legacy_version_zero(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, "T-SKIP", clarification_status="skipped", version=3)
        skipped = planning.start_planner_run(
            conn, str(tmp_path / "pin.db"), None, "T-SKIP", "cindy", assignees=[])
        assert skipped["brief_version"] is None

        _task(conn, "T-LEGACY", clarification_status="confirmed", version=0)
        legacy = planning.start_planner_run(
            conn, str(tmp_path / "pin.db"), None, "T-LEGACY", "cindy", assignees=[])
        assert legacy["brief_version"] is None
    finally:
        conn.close()


# ---- shared guard ---------------------------------------------------------


def test_guard_skips_non_planning_and_unpinned_runs(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, version=2)
        base = {"id": "R1", "task_id": "T1", "stage": "planning",
                "brief_version": 2}
        assert clarification.planner_brief_current(conn, base) is None
        assert clarification.planner_brief_current(
            conn, {**base, "stage": "step"}) is None
        assert clarification.planner_brief_current(
            conn, {**base, "brief_version": None}) is None
    finally:
        conn.close()


def test_guard_reports_live_version_and_status_without_reading_brief(tmp_path,
                                                                    monkeypatch):
    conn = _conn(tmp_path)
    try:
        _task(conn, version=2)
        run = {"id": "R1", "task_id": "T1", "stage": "planning",
               "brief_version": 2}

        def _no_history(*_a, **_k):
            raise AssertionError("guard must not read historical brief content")

        monkeypatch.setattr(clarification, "confirmed_brief", _no_history)

        assert clarification.planner_brief_current(conn, run) is None

        _bump_current_version(conn, version=3)
        assert clarification.planner_brief_current(
            conn, run) == "brief_edited_after_planning"

        conn.execute(
            "UPDATE tasks SET intent_brief_version=2, clarification_status='stale' "
            "WHERE id='T1'")
        conn.commit()
        assert clarification.planner_brief_current(
            conn, run) == "clarification_stale"

        conn.execute(
            "UPDATE tasks SET clarification_status='none' WHERE id='T1'")
        conn.commit()
        assert clarification.planner_brief_current(conn, run) == "brief_missing"
    finally:
        conn.close()


# ---- entry 1: cold wake ---------------------------------------------------


def test_cold_wake_raises_before_rendering_brief(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        _task(conn, version=2)
        _run(conn, "R1", brief_version=2)
        _bump_current_version(conn, version=3)

        def _no_history(*_a, **_k):
            raise AssertionError("expired wake must not render the brief")

        monkeypatch.setattr(clarification, "confirmed_brief", _no_history)

        from anvil.services import context_assembler
        with pytest.raises(clarification.BriefExpiredError) as exc:
            context_assembler.build_wake_packet(
                conn, run_id="R1", role="cindy", task_id="T1",
                stage="planning")
        assert exc.value.reason == "brief_edited_after_planning"
    finally:
        conn.close()


def test_cold_wake_failure_marks_exhausted_and_notifies_once(tmp_path):
    db_path = str(tmp_path / "cold.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, status="in_progress", version=2)
        _run(conn, "R1", status="running", brief_version=2)
        _bump_current_version(conn, version=3)

        from anvil.services.daemon import DaemonManager
        from anvil.services.daemon_common import _Queued, _Role, _SpawnSpec
        mgr = DaemonManager(db_path, enabled=False)
        role = _Role(role="cindy")
        item = _Queued(
            text="x", run_id="R1", task_id="T1",
            spec=_SpawnSpec(executable="x", args_new=[], args_resume=[],
                            ctx={}, cwd=".", env={}))
        mgr._delivery_failed(
            conn, role, item,
            clarification.BriefExpiredError("brief_edited_after_planning"))

        row = conn.execute(
            "SELECT status, failure_class, recovery_exhausted FROM runs "
            "WHERE id='R1'").fetchone()
        assert row["status"] == "failed"
        assert row["failure_class"] == "brief_changed"
        assert int(row["recovery_exhausted"]) == 1
        assert len(_mentions(conn)) == 1
        assert json.loads(_mentions(conn)[0]["payload_json"])["target"] == "human"

        # The failed-run recovery query must skip the exhausted run, so the
        # human never gets a second notification from that entry.
        from anvil.scheduler import Scheduler
        Scheduler(db_path, orchestrator=None)._recover_failed_runs(conn)
        count = conn.execute("SELECT COUNT(*) FROM runs WHERE task_id='T1'"
                             ).fetchone()[0]
        assert count == 1
        assert len(_mentions(conn)) == 1
    finally:
        conn.close()


# ---- entry 2: failed-run auto recovery -----------------------------------


def test_failed_run_recovery_stops_expired_pinned_planner_run(tmp_path):
    db_path = str(tmp_path / "recovery.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, status="in_progress", version=2)
        _run(conn, "R1", status="failed", brief_version=2,
             failure_class="agent_error")
        _bump_current_version(conn, version=3)

        from anvil.scheduler import Scheduler
        Scheduler(db_path, orchestrator=None)._recover_failed_runs(conn)

        row = conn.execute(
            "SELECT status, failure_class, recovery_exhausted, recovered_by "
            "FROM runs WHERE id='R1'").fetchone()
        assert row["status"] == "failed"
        assert row["failure_class"] == "brief_changed"
        assert int(row["recovery_exhausted"]) == 1
        assert not row["recovered_by"]
        assert conn.execute("SELECT COUNT(*) FROM runs WHERE task_id='T1'"
                            ).fetchone()[0] == 1
        assert len(_mentions(conn)) == 1
    finally:
        conn.close()


# ---- entry 3: restart recovery -------------------------------------------


def test_restart_recovery_does_not_resume_expired_pinned_planner_run(tmp_path):
    db_path = str(tmp_path / "restart.db")
    conn = connect(db_path)
    try:
        roles.ensure_onboarding(conn)
        _task(conn, status="in_progress", version=2)
        _run(conn, "R1", status="suspended", brief_version=2,
             suspend_kind=runs_service.SUSPEND_SYSTEM_RESTART)
        _bump_current_version(conn, version=3)

        from anvil.scheduler import Scheduler
        Scheduler(db_path, orchestrator=None)._resume_restarted_runs(conn)

        row = conn.execute(
            "SELECT status, failure_class, recovery_exhausted FROM runs "
            "WHERE id='R1'").fetchone()
        assert row["status"] == "failed"
        assert row["failure_class"] == "brief_changed"
        assert int(row["recovery_exhausted"]) == 1
        assert len(_mentions(conn)) == 1
    finally:
        conn.close()


# ---- entry 4: manual reset ------------------------------------------------


async def test_manual_reset_rejects_expired_pinned_planner_run(client, app):
    from tests.conftest import API, auth_headers

    tid = "T-RESET"
    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    try:
        _task(conn, tid, status="in_progress", version=2)
        _run(conn, "R-RESET", tid, status="failed", brief_version=2)
        _bump_current_version(conn, tid, version=3)
    finally:
        conn.close()

    resp = await client.post(f"{API}/runs/R-RESET/restart",
                             headers=auth_headers())
    assert resp.status_code == 409, resp.text
    assert "简报" in resp.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT status FROM runs WHERE id='R-RESET'").fetchone()
        assert row["status"] == "failed"
    finally:
        conn.close()


async def test_manual_reset_allows_matching_or_legacy_pin(client, app):
    from tests.conftest import API, auth_headers

    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    try:
        _task(conn, "T-RESET-OK", status="in_progress", version=2)
        _run(conn, "R-MATCH", "T-RESET-OK", status="failed", brief_version=2)
        _run(conn, "R-LEGACY", "T-RESET-OK", status="failed", brief_version=None)
    finally:
        conn.close()

    for rid in ("R-MATCH", "R-LEGACY"):
        resp = await client.post(f"{API}/runs/{rid}/restart",
                                 headers=auth_headers())
        assert resp.status_code == 200, (rid, resp.text)


# ---- entry 5: session-loss recovery --------------------------------------


def test_session_loss_recovery_stops_expired_pinned_planner_run(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, status="in_progress", version=2)
        _run(conn, "R1", status="running", brief_version=2)
        _bump_current_version(conn, version=3)

        outcome = runs_service.recover_run_after_session_loss(
            conn, "R1", reason="session gone")
        assert outcome == "failed"
        row = conn.execute(
            "SELECT status, failure_class, recovery_exhausted FROM runs "
            "WHERE id='R1'").fetchone()
        assert row["status"] == "failed"
        assert row["failure_class"] == "brief_changed"
        assert int(row["recovery_exhausted"]) == 1
        assert len(_mentions(conn)) == 1
    finally:
        conn.close()


# ---- legacy / stale behavior ---------------------------------------------


def test_legacy_null_pin_keeps_live_behavior(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, version=2)
        _run(conn, "R1", brief_version=None)
        _bump_current_version(conn, version=9)
        run = dict(conn.execute(
            "SELECT * FROM runs WHERE id='R1'").fetchone())
        assert clarification.planner_brief_current(conn, run) is None
    finally:
        conn.close()


def test_stale_clarification_terminates_pinned_run_on_cold_wake(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn, version=2)
        _run(conn, "R1", brief_version=2)
        conn.execute(
            "UPDATE tasks SET clarification_status='stale' WHERE id='T1'")
        conn.commit()
        from anvil.services import context_assembler
        with pytest.raises(clarification.BriefExpiredError) as exc:
            context_assembler.build_wake_packet(
                conn, run_id="R1", role="cindy", task_id="T1",
                stage="planning")
        assert exc.value.reason == "clarification_stale"
    finally:
        conn.close()
