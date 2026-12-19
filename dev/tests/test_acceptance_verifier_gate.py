"""v1.88.0 #480: independent verifier acceptance and evidence binding.

Public seams under test:

- Workflow draft/definition validation: every confirmed Intent Brief
  acceptance lands on a step that declares an independent ``verifier_role``
  (must differ from the executor). Missing or self-verification is rejected.
- Standard/strict workflows require an independent AI Role verifier; the human
  final-review decision alone is not an AI verifier.
- Acceptance Evidence is engine-recorded and bound to the immutable Candidate
  Version, approved revision and acceptance rules. Deliverable mutations
  invalidate earlier evidence; stale evidence cannot release a newer candidate.
- Implementer/Agent self-reports never release work.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import board
from anvil.services import deliverables
from anvil.services import evidence_release as ev
from anvil.services import roles
from anvil.services import workflow as wf_service
from anvil.util import ConflictError

from tests.conftest import seed_task_row as _task


def _seed_roles(conn, *slugs: str) -> None:
    for slug in slugs or ("dev", "qa", "lead", "pm"):
        roles.create(conn, slug=slug, display_name=slug, definition={})


def _brief(conn, acceptance, *, tid: str = "T1", weight: str = "standard",
           plan_shape: str = "auto") -> None:
    brief = {
        "goal": "g",
        "true_intent": "t",
        "acceptance": list(acceptance),
        "non_goals": [],
        "weight": weight,
        "plan_shape": plan_shape,
    }
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief), tid))
    conn.commit()


def _draft(conn, tree, *, created_by: str = "human", tid: str = "T1"):
    return board.create_draft(
        conn, goal="g", tree=tree, created_by=created_by,
        source_task=tid, kind="workflow")


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "verifier-gate.db"))
    _task(c)
    _seed_roles(c)
    return c


# ---- brief acceptance -> independent verifier_role ------------------------


def test_brief_acceptance_without_verifier_role_is_rejected(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev",
                 "acceptance": ["实现登录"]},
                {"id": "S2", "title": "独立验证", "role": "qa",
                 "depends_on": ["S1"], "brief_refs": ["1"]},
            ],
        })
    message = str(exc.value)
    assert "verifier_role" in message or "verifier" in message
    assert "登录可用" in message


def test_verifier_role_equal_to_executor_is_rejected(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev",
                 "acceptance": ["实现登录"]},
                {"id": "S2", "title": "独立验证", "role": "qa",
                 "verifier_role": "qa", "depends_on": ["S1"],
                 "brief_refs": ["1"]},
            ],
        })
    assert "verifier" in str(exc.value).lower()


def test_independent_verifier_role_accepts_brief_acceptance(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "verifier_role": "qa", "brief_refs": ["1"],
             "acceptance": ["实现登录"]},
        ],
    })
    assert draft["status"] == "pending"


def test_reviewer_alias_counts_as_verifier_role(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "reviewer": "qa", "brief_refs": ["1"],
             "acceptance": ["实现登录"]},
        ],
    })
    assert draft["status"] == "pending"


def test_decision_step_without_independent_verifier_is_rejected(conn):
    """A human decision step is not an independent AI verifier by itself."""
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev",
                 "acceptance": ["实现登录"]},
                {"id": "D1", "title": "最终裁决", "role": "lead",
                 "kind": "decision", "decision_authority": "human",
                 "depends_on": ["S1"], "on_reject": ["S1"],
                 "brief_refs": ["1"]},
            ],
        })
    assert "verifier" in str(exc.value).lower()


def test_decision_step_with_independent_verifier_is_accepted(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "D1", "title": "最终裁决", "role": "lead",
             "kind": "decision", "decision_authority": "human",
             "verifier_role": "qa", "depends_on": ["S1"],
             "on_reject": ["S1"], "brief_refs": ["1"]},
        ],
    })
    assert draft["status"] == "pending"


def test_standard_and_strict_require_ai_role_verifier(conn):
    for weight in ("standard", "strict"):
        _brief(conn, ["登录可用"], weight=weight)
        with pytest.raises(ConflictError) as exc:
            _draft(conn, {
                "steps": [
                    {"id": "S1", "title": "实现登录", "role": "dev",
                     "verifier_role": "human", "brief_refs": ["1"],
                     "acceptance": ["实现登录"]},
                ],
            })
        assert "verifier" in str(exc.value).lower() or "actor" in str(
            exc.value).lower()


def test_template_verifier_meeple_satisfies_independent_verifier(conn):
    _brief(conn, ["登录可用"])
    template = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "meeple_role_binding": {
            "meeple_impl": "dev", "meeple_verify": "qa"},
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl",
             "verifier_meeple": "meeple_verify",
             "brief_refs": ["1"], "acceptance": ["登录可用"]},
        ],
    }
    draft = _draft(conn, template)
    assert draft["status"] == "pending"


def test_template_missing_verifier_meeple_is_rejected(conn):
    _brief(conn, ["登录可用"])
    template = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "meeple_role_binding": {
            "meeple_impl": "dev", "meeple_verify": "qa"},
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl",
             "brief_refs": ["1"], "acceptance": ["登录可用"]},
        ],
    }
    with pytest.raises(ConflictError) as exc:
        _draft(conn, template)
    assert "verifier" in str(exc.value).lower()


def test_validate_draft_enforces_brief_verifier(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        board.validate_draft(
            conn, kind="workflow", tree={
                "steps": [
                    {"id": "S1", "title": "实现登录", "role": "dev",
                     "acceptance": ["登录可用"]},
                ],
            }, created_by="human", source_task="T1")
    assert "verifier" in str(exc.value).lower()


# ---- evidence binding + deliverable invalidation --------------------------


def _workflow_with_verifier(conn, tid: str = "T1"):
    wf = wf_service.create_workflow(conn, tid, {
        "weight": "light",
        "acceptance": ["rule-1"],
        "steps": [
            {"id": "S1", "title": "实现", "role": "dev",
             "verifier_role": "qa"},
        ],
    })
    return wf


def test_acceptance_evidence_must_come_from_independent_verifier(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "a" * 40, slice_id="S1")
    with pytest.raises(ConflictError) as exc:
        ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
            result="passed", verified_by="engine",
            verifier_role="dev",
            candidate_version_id=candidate["candidate_version_id"])
    assert "verifier" in str(exc.value).lower()


def test_deliverable_change_invalidates_evidence_and_blocks_release(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "b" * 40, slice_id="S1")
    ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
        result="passed", verified_by="engine", verifier_role="qa",
        candidate_version_id=candidate["candidate_version_id"])
    receipt = ev.release_candidate(
        conn, wid, candidate["candidate_version_id"], slice_id="S1")
    assert receipt["status"] == "released"

    # A deliverable change invalidates earlier evidence and receipts.
    deliverables.create_explicit(
        conn, "T1", kind="url", title="report",
        ref="https://example.com/report", created_by="dev")

    view = ev.evidence_view(conn, wid, slice_id="S1")
    assert view["acceptance_evidence"] == []
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
    with pytest.raises(ConflictError):
        ev.verify_release(conn, wid, receipt["release_id"])

    # A newer version cannot reuse the invalidated evidence either.
    newer = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "c" * 40, slice_id="S1")
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, newer["candidate_version_id"], slice_id="S1")


def test_deliverable_update_and_delete_also_invalidate_evidence(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "d" * 40, slice_id="S1")
    ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
        result="passed", verified_by="engine", verifier_role="qa",
        candidate_version_id=candidate["candidate_version_id"])
    item = deliverables.create_explicit(
        conn, "T1", kind="url", title="report",
        ref="https://example.com/r1", created_by="dev")
    deliverables.update_explicit(conn, "T1", item["id"], {"title": "r1b"})
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")

    # Re-record and release, then delete invalidates again.
    candidate2 = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "e" * 40, slice_id="S1")
    ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
        result="passed", verified_by="engine", verifier_role="qa",
        candidate_version_id=candidate2["candidate_version_id"])
    assert ev.release_candidate(
        conn, wid, candidate2["candidate_version_id"],
        slice_id="S1")["status"] == "released"
    deliverables.delete_explicit(conn, "T1", item["id"])
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, candidate2["candidate_version_id"], slice_id="S1")


def test_implementer_self_report_cannot_release_even_with_verifier_step(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "f" * 40, slice_id="S1")
    ev.record_agent_evidence(
        conn, wid, slice_id="S1", payload=[{"status": "passed"}],
        candidate_version_id=candidate["candidate_version_id"])
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")
    with pytest.raises(ConflictError):
        ev.record_acceptance_evidence(
            conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
            result="passed", verified_by="dev",
            verifier_role="qa",
            candidate_version_id=candidate["candidate_version_id"])


def test_acceptance_evidence_inherits_declared_verifier_role(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "1" * 40, slice_id="S1")
    evidence = ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
        result="passed", verified_by="engine",
        candidate_version_id=candidate["candidate_version_id"])
    assert evidence["details"]["verifier_role"] == "qa"
    receipt = ev.release_candidate(
        conn, wid, candidate["candidate_version_id"], slice_id="S1")
    assert receipt["status"] == "released"


def test_materialized_deliverable_invalidates_evidence(conn):
    wf = _workflow_with_verifier(conn)
    wid = wf["id"]
    candidate = ev.register_candidate(
        conn, wid, kind="git", ref="git:" + "2" * 40, slice_id="S1")
    ev.record_acceptance_evidence(
        conn, wid, slice_id="S1", rule_id="rule-1", scope="S1",
        result="passed", verified_by="engine",
        candidate_version_id=candidate["candidate_version_id"])
    assert ev.release_candidate(
        conn, wid, candidate["candidate_version_id"],
        slice_id="S1")["status"] == "released"

    created = deliverables.materialize_declared(
        conn, "T1", {"step_id": "S1", "deliverables": [
            {"category": "source", "ref": "work/app/out.txt"}]})
    assert created
    conn.commit()
    with pytest.raises(ConflictError):
        ev.release_candidate(
            conn, wid, candidate["candidate_version_id"], slice_id="S1")


def test_standard_strict_validation_requires_verifier_without_brief_acceptance(conn):
    """No confirmed acceptance must not let standard/strict skip verifier coverage."""
    _brief(conn, [], weight="standard")
    for weight in ("standard", "strict"):
        with pytest.raises(ConflictError) as exc:
            _draft(conn, {
                "weight": weight,
                "steps": [{"id": "S1", "title": "实现", "role": "dev"}],
            })
        assert "independent AI verifier" in str(exc.value)


def test_standard_strict_readiness_requires_verifier_without_brief_acceptance(conn):
    from anvil.services import task_readiness
    from anvil.services.task_readiness import ReadinessPhase

    for weight in ("standard", "strict"):
        wf = wf_service.create_workflow(conn, "T1", {
            "weight": weight,
            "steps": [{"id": "S1", "title": "实现", "role": "dev"}],
        })
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=updated_at "
            "WHERE id=?", (wf["id"],))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
        conn.commit()
        readiness = task_readiness.evaluate_task_readiness(
            conn, "T1", ReadinessPhase.FINAL_REVIEW)
        blocker = next(
            (b for b in readiness.blockers
             if b.code == "verifier_acceptance_missing"), None)
        assert blocker is not None
        assert blocker.evidence.get("reason") == "no_verifier_coverage"
        # Reset for the next weight iteration.
        conn.execute(
            "UPDATE workflows SET status='terminated' WHERE id=?", (wf["id"],))
        conn.commit()
