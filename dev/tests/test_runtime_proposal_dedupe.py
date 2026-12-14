"""Repeat runtime anomalies with the same signature stay one inbox item."""
from __future__ import annotations

from anvil import db
from anvil.services import runtime_proposals


def test_same_runtime_anomaly_updates_evidence_instead_of_duplicating(tmp_path):
    conn = db.connect(str(tmp_path / "rtp.db"))
    try:
        kwargs = dict(
            component_type="skill", component_key="skill:sandbox-temp",
            title="sandbox temp spool denied",
            summary="role runtime cannot mkdir its temp channel",
            proposed_change_md="allow the per-role temp spool",
            origin="agent", origin_role="web-game-tester",
            evidence={"message": "EPERM: mkdir /private/tmp/cindy-msgs"})
        first = runtime_proposals.create_or_update(conn, **kwargs)
        second = runtime_proposals.create_or_update(conn, **kwargs)

        assert first["created"] is True
        assert second["created"] is False
        assert second["proposal"]["id"] == first["proposal"]["id"]
        rows = conn.execute(
            "SELECT id, evidence_count FROM runtime_proposals").fetchall()
        assert len(rows) == 1
        assert int(rows[0]["evidence_count"]) == 2
    finally:
        conn.close()
