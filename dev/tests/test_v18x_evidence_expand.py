"""v1.8x #213: candidate/agent/acceptance evidence shadow tables."""
from __future__ import annotations

from anvil.db import connect
from anvil.db.v18x_evidence import (
    shadow_acceptance_evidence,
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import check_ledger
from anvil.util import now_iso


def test_candidate_is_registered_immutably(tmp_path):
    conn = connect(str(tmp_path / "ev.db"))
    try:
        one = shadow_candidate_version(
            conn, workflow_id="W1", slice_id="S1", kind="git",
            ref="abc123", digest="d", created_at=now_iso())
        two = shadow_candidate_version(
            conn, workflow_id="W1", slice_id="S1", kind="git",
            ref="abc123", digest="d", created_at=now_iso())
        assert one == two
        assert conn.execute(
            "SELECT COUNT(*) FROM candidate_versions").fetchone()[0] == 1
    finally:
        conn.close()


def test_agent_and_acceptance_evidence_are_separate(tmp_path):
    conn = connect(str(tmp_path / "ev.db"))
    try:
        agent = shadow_agent_evidence(
            conn, task_id="T1", workflow_id="W1", slice_id="S1",
            run_id="R1", attempt_id="R1", payload=[{"check": "ok"}],
            submitted_at=now_iso())
        acceptance = shadow_acceptance_evidence(
            conn, task_id="T1", workflow_id="W1", slice_id="S1",
            run_id="R1", attempt_id="R1", rule_id="check-1", scope="S1",
            result="passed", verified_at=now_iso(),
            source_evidence_ids=[agent], details={"source": "engine"})
        assert conn.execute(
            "SELECT COUNT(*) FROM agent_evidence").fetchone()[0] == 1
        row = conn.execute(
            "SELECT * FROM acceptance_evidence WHERE evidence_id=?",
            (acceptance,)).fetchone()
        assert row["rule_id"] == "check-1"
        assert row["result"] == "passed"
        assert agent in row["source_evidence_ids_json"]
    finally:
        conn.close()


def test_check_ledger_run_shadows_acceptance_evidence(tmp_path):
    conn = connect(str(tmp_path / "ev.db"))
    try:
        check_ledger._insert(conn, {
            "record_type": "run",
            "task_id": "T1",
            "workflow_id": "W1",
            "step_id": "S1",
            "scope_step_id": "S1",
            "check_id": "check-1",
            "classification": "valid_red",
            "run_id": "R1",
            "created_at": now_iso(),
        })
        row = conn.execute(
            "SELECT * FROM acceptance_evidence WHERE workflow_id='W1' "
            "AND slice_id='S1'").fetchone()
        assert row is not None
        assert row["rule_id"] == "check-1"
        assert row["result"] == "valid_red"
        assert row["verified_by"] == "engine"
    finally:
        conn.close()
