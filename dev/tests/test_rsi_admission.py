"""RSI admission invariant: no promote verdict, no HITL/application (v1.85)."""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import human_todos, proposals, role_space, roles, rsi
from anvil.services.eval_runner import EvalWorker


def _seed(conn, slug: str = "rsi-admit-role") -> None:
    roles.create(conn, slug=slug, display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})
    role_space.snapshot(conn, slug, kind="evolution", source="baseline",
                        status="active", force=True)


def _edit() -> dict:
    return {
        "operator": "append_principle", "tier": "human_approval",
        "target": "principles", "content_md": "提交前必须跑验收。",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "predicted_effect": {"dimension": "verification_discipline"},
    }


def test_missing_suite_stays_inconclusive_and_out_of_hitl(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_AUTO", True)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_SUITE", "does-not-exist")
    # Keep this test about the eval gate, not the disabled publishing gate.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    path = str(tmp_path / "admit.db")
    conn = db.connect(path)
    try:
        _seed(conn)
        applied, candidates, errors = rsi._ingest_edits(
            conn, "rsi-admit-role", "C-1", "R-1", [_edit()])
        assert errors == []
        assert candidates == 1
        cand = proposals.list_candidates(conn, role="rsi-admit-role")[0]
        assert cand["status"] == "queued"
        queued = conn.execute(
            "SELECT COUNT(*) FROM eval_runs WHERE candidate_id=? AND status='queued'",
            (cand["id"],)).fetchone()[0]
        assert queued == 1

        result = EvalWorker(path).process_once()
        assert result["verdict"] == "inconclusive"
        assert result["reason"] == "suite_not_found"
        cand = proposals.get_candidate(conn, cand["id"])
        assert cand["status"] == "inconclusive"
        assert cand["eval"]["verdict"] == "inconclusive"

        human_todos.sync(conn)
        conn.commit()
        todo = conn.execute(
            "SELECT COUNT(*) FROM human_todos WHERE source='rsi_candidate' "
            "AND object_id=?", (cand["id"],)).fetchone()[0]
        assert todo == 0
        with pytest.raises(ValueError):
            rsi.promote_candidate(conn, cand["id"])
    finally:
        conn.close()
