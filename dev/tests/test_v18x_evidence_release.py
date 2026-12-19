"""v1.8x #226: candidate versions, evidence separation, release transaction.

Public seams under test:

- ``evidence_release.register_candidate`` only accepts immutable references
  (``git:<sha>``, ``artifact:<digest>``, ``manifest:<sha256>``) plus a manifest
  digest for multi-artifact candidates; mutable paths/tags are rejected.
- ``record_agent_evidence`` is input-only; ``record_acceptance_evidence`` is
  engine-only and binds rule, scope, candidate, and source evidence.
- ``release_candidate`` is a transaction that requires candidate = approved
  revision = rules = passing engine evidence. A mismatch writes no receipt.
- ``verify_release`` re-checks the target still matches before merge/publish.
"""
from __future__ import annotations

import hashlib
import sqlite3

import pytest

from anvil.db import connect
from anvil.services import evidence_release as ev
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA256 = hashlib.sha256(b"artifact").hexdigest()


def _conn(tmp_path, *, acceptance=None):
    conn = connect(str(tmp_path / "evidence-release.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','evidence','todo',?,?)", (now, now))
    conn.commit()
    definition = {
        "acceptance": acceptance or ["rule-1"],
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    return conn, wf


def _approved_revision(conn, wid):
    return conn.execute(
        "SELECT approved_revision_id FROM workflows WHERE id=?",
        (wid,)).fetchone()["approved_revision_id"]


def test_candidate_refs_are_immutable_and_paths_are_rejected(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        again = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        assert candidate["candidate_version_id"] == again["candidate_version_id"]
        assert candidate["revision_id"] == _approved_revision(conn, wid)

        for bad in (SHA_A + "x", "main", "../build", "/tmp/out"):
            with pytest.raises(ConflictError):
                ev.register_candidate(
                    conn, wid, kind="git", ref=bad, slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM candidate_versions").fetchone()[0] == 1
    finally:
        conn.close()


def test_multi_artifact_candidate_requires_manifest_digest(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    artifacts = [
        {"kind": "artifact", "ref": f"artifact:{SHA_A}", "digest": SHA_A},
        {"kind": "artifact", "ref": f"artifact:{SHA_B}", "digest": SHA_B},
    ]
    try:
        with pytest.raises(ConflictError):
            ev.register_candidate(
                conn, wid, kind="manifest", ref=f"manifest:{SHA256}",
                artifacts=artifacts, slice_id="S1")
        candidate = ev.register_candidate(
            conn, wid, kind="manifest", ref=f"manifest:{SHA256}",
            manifest_digest=SHA256, artifacts=artifacts, slice_id="S1")
        assert candidate["manifest_digest"] == SHA256
        assert len(candidate["artifacts"]) == 2
    finally:
        conn.close()


def test_agent_and_acceptance_evidence_are_separate_and_engine_only(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        agent = ev.record_agent_evidence(
            conn, wid, slice_id="S1", payload=[{"kind": "test", "ref": "pytest"}],
            candidate_version_id=candidate["candidate_version_id"],
            submitted_at=now_iso())
        assert agent["kind"] == "agent"

        with pytest.raises(ConflictError):
            ev.record_acceptance_evidence(
                conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
                result="passed", verified_by="agent",
                candidate_version_id=candidate["candidate_version_id"],
                source_evidence_ids=[agent["evidence_id"]])
        with pytest.raises(ConflictError):
            ev.record_acceptance_evidence(
                conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
                result="passed", verified_by="engine",
                candidate_version_id=candidate["candidate_version_id"],
                source_evidence_ids=["missing-evidence"])

        acceptance = ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
            result="passed", verified_by="engine",
            candidate_version_id=candidate["candidate_version_id"],
            source_evidence_ids=[agent["evidence_id"]])
        assert acceptance["verified_by"] == "engine"

        view = ev.evidence_view(conn, wid, slice_id="S1")
        assert [row["evidence_id"] for row in view["agent_evidence"]] == [
            agent["evidence_id"]]
        assert [row["evidence_id"] for row in view["acceptance_evidence"]] == [
            acceptance["evidence_id"]]
    finally:
        conn.close()


def _passing_candidate(conn, wid, *, rule_id="rule-1", ref=f"git:{SHA_A}"):
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref=ref, slice_id="S1")
    ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id=rule_id, scope="S1",
        result="passed", verified_by="engine",
        candidate_version_id=candidate["candidate_version_id"])
    return candidate


def test_release_requires_passing_engine_evidence(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        with pytest.raises(ConflictError, match="evidence"):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0

        ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
            result="failed", verified_by="engine",
            candidate_version_id=candidate["candidate_version_id"])
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0
    finally:
        conn.close()


def test_agent_self_report_alone_cannot_release(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        ev.record_agent_evidence(
            conn, wid, slice_id="S1", payload=[{"status": "passed"}],
            candidate_version_id=candidate["candidate_version_id"])
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0
    finally:
        conn.close()


def test_release_rejects_wrong_candidate_and_revision_mismatch(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','other','todo',?,?)", (now, now))
    conn.commit()
    wf2 = wf_service.create_workflow(
        conn, "T2", {"acceptance": ["rule-1"],
                     "steps": [{"id": "S1", "title": "flat",
                                "role": "developer"}]})
    try:
        candidate = _passing_candidate(conn, wid)
        other = _passing_candidate(conn, wf2["id"])
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, other["candidate_version_id"], slice_id="S1")

        # Candidate bound to the old approved revision cannot release after
        # the workflow points at a different revision.
        conn.execute(
            "UPDATE workflows SET approved_revision_id='rev_other' WHERE id=?",
            (wid,))
        conn.commit()
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0
    finally:
        conn.close()


def test_old_evidence_cannot_release_a_new_candidate(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        first = _passing_candidate(conn, wid, ref=f"git:{SHA_A}")
        second = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_B}", slice_id="S1")
        # Registering a newer candidate invalidates the earlier evidence.
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, second["candidate_version_id"], slice_id="S1")
        with pytest.raises(ConflictError):
            ev.release_candidate(
                conn, wid, first["candidate_version_id"], slice_id="S1")
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0
    finally:
        conn.close()


def test_release_checks_declared_rules(tmp_path):
    conn, wf = _conn(tmp_path, acceptance=["rule-1", "rule-2"])
    wid = wf["id"]
    try:
        candidate = ev.register_candidate(
            conn, wid, kind="git", ref=f"git:{SHA_A}", slice_id="S1")
        ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
            result="passed", verified_by="engine",
            candidate_version_id=candidate["candidate_version_id"])
        with pytest.raises(ConflictError, match="rule"):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")

        ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-2", scope="S1",
            result="passed", verified_by="engine",
            candidate_version_id=candidate["candidate_version_id"])
        with pytest.raises(ConflictError, match="rule"):
            ev.record_acceptance_evidence(
                conn, wid, slice_id="S1", rule_id="rule-undeclared",
                scope="S1", result="passed", verified_by="engine",
                candidate_version_id=candidate["candidate_version_id"])
        receipt = ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert receipt["status"] == "released"
        assert receipt["rule_ids"] == ["rule-1", "rule-2"]
    finally:
        conn.close()


def test_submit_binds_candidate_and_engine_check_keeps_it(tmp_path):
    from anvil.services import check_ledger

    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    wf_service.advance(conn, wid, starter=lambda *a: {"id": "run-S1"})
    try:
        wf_service.submit_step(
            conn, wid, "S1", "developer", "完成", run_id="run-S1",
            candidate_version_ref=f"git:{SHA_A}")
        step = conn.execute(
            "SELECT candidate_version_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["candidate_version_id"]
        agent = conn.execute(
            "SELECT candidate_version_id FROM agent_evidence "
            "WHERE workflow_id=? AND slice_id='S1'", (wid,)).fetchone()
        assert agent["candidate_version_id"] == step["candidate_version_id"]

        check_ledger._insert(conn, {
            "record_type": "run",
            "task_id": "T1",
            "workflow_id": wid,
            "step_id": "S1",
            "scope_step_id": "S1",
            "check_id": "rule-1",
            "classification": "passed",
            "run_id": "run-S1",
            "created_at": now_iso(),
        })
        evidence = conn.execute(
            "SELECT candidate_version_id FROM acceptance_evidence "
            "WHERE workflow_id=? AND slice_id='S1'", (wid,)).fetchone()
        assert evidence["candidate_version_id"] == \
            step["candidate_version_id"]
    finally:
        conn.close()


def test_release_records_receipt_and_verify_detects_drift(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = _passing_candidate(conn, wid)
        receipt = ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert receipt["status"] == "released"
        assert receipt["candidate_version_id"] == \
            candidate["candidate_version_id"]
        assert receipt["revision_id"] == _approved_revision(conn, wid)
        assert conn.execute(
            "SELECT release_id FROM acceptance_evidence "
            "WHERE evidence_id=?", (receipt["evidence_ids"][0],)
        ).fetchone()["release_id"] == receipt["release_id"]

        assert ev.verify_release(
            conn, wid, receipt["release_id"])["ok"] is True

        conn.execute(
            "UPDATE workflows SET approved_revision_id=NULL WHERE id=?",
            (wid,))
        conn.commit()
        with pytest.raises(ConflictError):
            ev.verify_release(conn, wid, receipt["release_id"])
    finally:
        conn.close()


# ---- Transaction boundaries (#237) ---------------------------------------


def test_release_update_failure_rolls_back_receipt_and_evidence(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = _passing_candidate(conn, wid)
        conn.execute(
            "CREATE TRIGGER fail_evidence_link BEFORE UPDATE OF release_id "
            "ON acceptance_evidence BEGIN SELECT RAISE(ABORT, 'boom'); END")
        with pytest.raises(sqlite3.IntegrityError):
            ev.release_candidate(
                conn, wid, candidate["candidate_version_id"], slice_id="S1")

        # The receipt insert and every evidence link rolled back together.
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 0
        linked = conn.execute(
            "SELECT COUNT(*) FROM acceptance_evidence WHERE release_id IS NOT NULL"
        ).fetchone()[0]
        assert linked == 0
    finally:
        conn.close()


def test_duplicate_release_is_idempotent_and_does_not_double_apply(tmp_path):
    conn, wf = _conn(tmp_path)
    wid = wf["id"]
    try:
        candidate = _passing_candidate(conn, wid)
        first = ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
        second = ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
        assert first["release_id"] == second["release_id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_releases").fetchone()[0] == 1
        linked = conn.execute(
            "SELECT DISTINCT release_id FROM acceptance_evidence "
            "WHERE release_id IS NOT NULL").fetchall()
        assert [row["release_id"] for row in linked] == [first["release_id"]]
    finally:
        conn.close()


@pytest.mark.parametrize(("kind", "field"), [
    ("artifact", "digest"), ("manifest", "manifest_digest"),
])
def test_submit_ref_preserves_digest_and_immutable_identity(tmp_path, kind, field):
    conn, wf = _conn(tmp_path)
    try:
        wid = wf["id"]
        ref = f"{kind}:{SHA256}"
        result = ev.register_candidate_ref(conn, wid, ref, slice_id="S1")
        assert result[field] == SHA256
        assert ev.register_candidate_ref(conn, wid, ref, slice_id="S1")[
            "candidate_version_id"] == result["candidate_version_id"]
        with pytest.raises(ConflictError, match="candidate_ref_mutable"):
            ev.register_candidate_ref(conn, wid, f"{kind}:../output")
        with pytest.raises(ConflictError, match="candidate_ref_immutable"):
            ev.register_candidate(conn, wid, kind=kind, ref=ref, slice_id="S1",
                                  **{field: "a" * 64})
        assert conn.execute("SELECT COUNT(*) FROM candidate_versions").fetchone()[0] == 1
    finally:
        conn.close()
