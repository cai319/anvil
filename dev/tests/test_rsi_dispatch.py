"""RSI dispatch cap and trigger window (v1.85)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anvil import config, db
from anvil.scheduler_phases.evolution import EvolutionPhases
from anvil.services import roles, rsi
from anvil.util import now_iso


def _seed_role(conn, slug: str = "rsi-dispatch-role") -> None:
    roles.create(conn, slug=slug, display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})


def _observation(conn, role: str, trigger: str = "review_reject",
                 ts: str | None = None) -> None:
    conn.execute(
        "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
        "VALUES (?,?,?,?,?)",
        (ts or now_iso(), "rsi.observation", "system", role,
         json.dumps({"role": role, "trigger": trigger,
                     "task_title": "t", "feedback": ""}, ensure_ascii=False)))
    conn.commit()


def test_due_ignores_observations_outside_window(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "due.db"))
    try:
        _seed_role(conn)
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        _observation(conn, "rsi-dispatch-role", "review_reject", ts=old)
        decision = rsi.due(conn, "rsi-dispatch-role", window_hours=24 * 7)
        assert decision["due"] is False
        assert decision["observations"] == 0
    finally:
        conn.close()


def test_dispatch_ignores_suspended_global_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 2)
    conn = db.connect(str(tmp_path / "dispatch.db"))
    try:
        _seed_role(conn)
        # 35 parked task sessions must not consume the RSI execution quota.
        for index in range(35):
            conn.execute(
                "INSERT INTO runs (id, role_slug, status, origin, started_at) "
                "VALUES (?,?,?,?,?)",
                (f"R-PARK-{index}", "other-role", "suspended", "mention",
                 now_iso()))
        _observation(conn, "rsi-dispatch-role", "review_reject")
        conn.commit()
        EvolutionPhases()._rsi_dispatch(conn)
        started = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE role_slug='rsi-dispatch-role' "
            "AND origin='rsi_reflect'").fetchone()[0]
        assert started == 1
    finally:
        conn.close()
