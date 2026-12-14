"""v1.8x #224: per-Slice session slots, TTL and recovery.

Public seams under test:
- ``session_slots.bind`` records a legal use and returns the canonical slot;
- ``session_slots.decide`` applies the role/runtime/cwd/model resume predicate
  and returns ``fresh | resume | fresh_with_handoff``;
- ``session_slots.reap`` reclaims expired *non-active* bindings, keeps the row
  for audit and emits ``context_slot.reaped``;
- a Slot is scoped per Slice ``(workflow_id, slice_id, stage)``, per Task
  ``(role_slug, task_id, stage)`` or globally.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.db.v18x_context import shadow_context_clear
from anvil.services import session_slots


def _iso(dt: datetime) -> str:
    return dt.isoformat()


BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _bind(conn, **overrides):
    values = {
        "role_slug": "developer",
        "task_id": "T1",
        "workflow_id": "W1",
        "slice_id": "S1",
        "stage": "work",
        "session_id": "sess-A",
        "runtime_id": "claude-code",
        "cwd": "/tmp/ws",
        "model_id": "model-a",
        "now": _iso(BASE),
    }
    values.update(overrides)
    return session_slots.bind(conn, **values)


def _decide(conn, **overrides):
    values = {
        "role_slug": "developer",
        "task_id": "T1",
        "workflow_id": "W1",
        "slice_id": "S1",
        "stage": "work",
        "runtime_id": "claude-code",
        "cwd": "/tmp/ws",
        "model_id": "model-a",
        "now": _iso(BASE),
    }
    values.update(overrides)
    return session_slots.decide(conn, **values)


def test_a_b_a_keeps_slice_sessions_isolated_and_resumable(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        slot_a = _bind(conn, slice_id="S1", session_id="sess-A")
        assert _decide(conn, slice_id="S2")["actual_mode"] == "fresh"
        slot_b = _bind(conn, slice_id="S2", session_id="sess-B")
        assert slot_a != slot_b

        decision = _decide(conn, slice_id="S1")
        assert decision["actual_mode"] == "resume"
        assert decision["recovery_point_verified"] is True
        assert decision["recovery_location"] == "sess-A"
        assert decision["slot"]["session_id"] == "sess-A"

        # Back to B: still its own session, never A's.
        assert _decide(conn, slice_id="S2")["recovery_location"] == "sess-B"
    finally:
        conn.close()


def test_resume_predicate_role_runtime_cwd_model_mismatch_forces_fresh(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        _bind(conn)
        for field, value in (
            ("role_slug", "reviewer"),
            ("runtime_id", "other-runtime"),
            ("cwd", "/tmp/other"),
            ("model_id", "model-b"),
        ):
            decision = _decide(conn, **{field: value})
            assert decision["actual_mode"] == "fresh", field
            assert decision["reason"], field
            assert decision["recovery_location"] is None, field
    finally:
        conn.close()


def test_permission_shrink_forces_fresh_but_expansion_resumes(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        _bind(conn, permissions=["read", "write", "deploy"])
        assert _decide(
            conn, permissions=["read", "write", "deploy"]
        )["actual_mode"] == "resume"
        shrink = _decide(conn, permissions=["read"])
        assert shrink["actual_mode"] == "fresh"
        assert any("permission" in b for b in shrink["blockers"])
        assert _decide(
            conn, permissions=["read", "write", "deploy", "admin"]
        )["actual_mode"] == "resume"
    finally:
        conn.close()


def test_slice_ttl_is_14_days_task_ttl_is_30_days_from_last_use(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        _bind(conn, slice_id="S1", now=_iso(BASE))
        row = conn.execute(
            "SELECT * FROM context_slots WHERE slice_id='S1' AND scope='slice'"
        ).fetchone()
        assert row["last_used_at"] == _iso(BASE)
        assert row["expires_at"] == _iso(BASE + timedelta(days=14))

        _bind(conn, slice_id=None, stage="planning", task_id="T1",
              session_id="sess-task", now=_iso(BASE))
        task_row = conn.execute(
            "SELECT * FROM context_slots WHERE scope='task'"
        ).fetchone()
        assert task_row["expires_at"] == _iso(BASE + timedelta(days=30))

        # A later legal use refreshes the countdown from that moment.
        later = BASE + timedelta(days=10)
        assert session_slots.touch(
            conn, row["slot_id"], now=_iso(later)) is True
        refreshed = conn.execute(
            "SELECT expires_at FROM context_slots WHERE slot_id=?",
            (row["slot_id"],)).fetchone()
        assert refreshed["expires_at"] == _iso(later + timedelta(days=14))
    finally:
        conn.close()


def test_slice_key_includes_workflow_and_task_key_includes_role(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        w1 = _bind(conn, workflow_id="W1", slice_id="S1", session_id="s-w1")
        w2 = _bind(conn, workflow_id="W2", slice_id="S1", session_id="s-w2")
        assert w1 != w2
        assert _decide(conn, workflow_id="W1", slice_id="S1")[
            "recovery_location"] == "s-w1"
        assert _decide(conn, workflow_id="W2", slice_id="S1")[
            "recovery_location"] == "s-w2"

        t_dev = _bind(conn, role_slug="developer", task_id="T9", slice_id=None,
                      stage="planning", session_id="s-dev")
        t_rev = _bind(conn, role_slug="reviewer", task_id="T9", slice_id=None,
                      stage="planning", session_id="s-rev")
        assert t_dev != t_rev
    finally:
        conn.close()


def test_slice_clear_matches_the_normalized_work_stage(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        _bind(conn, slice_id="S1", stage="verify")
        row = conn.execute(
            "SELECT stage FROM context_slots WHERE slice_id='S1'").fetchone()
        assert row["stage"] == "work"
        shadow_context_clear(conn, role_slug="developer", task_id="T1",
                             slice_id="S1", stage="verify")
        assert conn.execute(
            "SELECT 1 FROM context_slots WHERE slice_id='S1'").fetchone() is None
    finally:
        conn.close()


def test_global_slot_is_representable(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        slot_id = _bind(conn, task_id=None, workflow_id=None, slice_id=None,
                        stage=None, session_id="sess-global")
        decision = _decide(conn, task_id=None, workflow_id=None, slice_id=None,
                           stage=None)
        assert decision["scope"] == "global"
        assert decision["slot_id"] == slot_id
        assert decision["actual_mode"] == "resume"
        row = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?", (slot_id,)).fetchone()
        assert row["task_id"] is None
        assert row["stage"] is None
    finally:
        conn.close()


def test_aux_slot_is_independent_of_the_legacy_global_slot(tmp_path):
    """#364: a staged no-task aux slot must not overwrite the shared global one."""
    conn = connect(str(tmp_path / "slots.db"))
    try:
        global_slot = _bind(conn, task_id=None, workflow_id=None,
                            slice_id=None, stage=None, session_id="sess-global")
        aux_slot = _bind(conn, task_id=None, workflow_id=None, slice_id=None,
                         stage="aux:run-1", session_id="sess-aux")
        assert aux_slot != global_slot

        global_row = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?", (global_slot,)).fetchone()
        assert global_row["scope"] == "global"
        assert global_row["stage"] is None
        assert global_row["session_id"] == "sess-global"

        aux_row = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?", (aux_slot,)).fetchone()
        assert aux_row["scope"] == "aux"
        assert aux_row["stage"] == "aux:run-1"
        assert aux_row["session_id"] == "sess-aux"
    finally:
        conn.close()


def test_reaper_reclaims_expired_idle_bindings_and_retains_audit(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        # Reaped: idle slice binding last used 15 days ago.
        old = _bind(conn, slice_id="S1", session_id="sess-old",
                    now=_iso(BASE))
        # Kept: active (busy) slot, even though its TTL is long past.
        busy = _bind(conn, slice_id="S2", session_id="sess-busy",
                     status="busy", now=_iso(BASE))
        # Kept: idle but well within TTL.
        fresh = _bind(conn, slice_id="S3", session_id="sess-fresh",
                      now=_iso(BASE + timedelta(days=10)))

        reaped = session_slots.reap(conn, now=_iso(BASE + timedelta(days=15)))
        reaped_ids = {row["slot_id"] for row in reaped}
        assert old in reaped_ids
        assert busy not in reaped_ids
        assert fresh not in reaped_ids

        old_row = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?", (old,)).fetchone()
        assert old_row["status"] == "reaped"
        assert old_row["session_id"] == ""  # binding reclaimed
        assert old_row["role_slug"] == "developer"  # audit row retained

        events = conn.execute(
            "SELECT event_type, payload_json FROM events "
            "WHERE event_type='context_slot.reaped'").fetchall()
        assert events, "reaping must be audited"
        assert any(old in (e["payload_json"] or "") for e in events)
    finally:
        conn.close()


def test_reaper_skips_slot_held_by_active_lease_until_lease_expires(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        slot_id = _bind(conn, workflow_id="W1", slice_id="S1",
                        session_id="sess-leased", now=_iso(BASE))
        now = BASE + timedelta(days=15)
        conn.execute(
            "INSERT INTO leases (id, resource_type, resource_key, holder_type, "
            "holder, run_id, fence, status, acquired_at, renewed_at, expires_at, "
            "meta_json) VALUES "
            "('lease-1','slice','W1:S1','role','developer','run-1',1,'active',"
            "?,?,?, '{}')",
            (_iso(BASE), _iso(BASE), _iso(BASE + timedelta(days=20))))
        conn.commit()

        assert session_slots.reap(conn, now=_iso(now)) == []

        # Lease expiry releases the active guard; the expired slot is reclaimed.
        conn.execute("UPDATE leases SET expires_at=? WHERE id='lease-1'",
                     (_iso(BASE + timedelta(days=10)),))
        conn.commit()
        reaped = session_slots.reap(conn, now=_iso(now))
        assert [row["slot_id"] for row in reaped] == [slot_id]
    finally:
        conn.close()


def test_decide_reports_fresh_with_handoff_when_requested_and_blocked(tmp_path):
    conn = connect(str(tmp_path / "slots.db"))
    try:
        _bind(conn)
        decision = _decide(conn, model_id="model-b", handoff_available=True)
        assert decision["actual_mode"] == "fresh_with_handoff"
        assert decision["recovery_point_verified"] is False
    finally:
        conn.close()
