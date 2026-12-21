"""Real expansion, submission and dispatch with a fake process starter."""
from copy import deepcopy

import pytest

from anvil.services import workflow, working_set
from anvil.util import ConflictError
from tests.conftest import advance_workflow, find_step
from tests.test_plan_slices_consumer import CONSUMER_WF, PRODUCED, conn
from tests.test_slice_evidence_runtime import _producer_contract, _verify_contract, _workspace_file


def _producer(name, role):
    return dict(id=name, title=name, role=role, acceptance=["实现完成", "验证通过"],
                subagent_hint=False, evidence_contract=_producer_contract(
                    requirement=dict(deliverables=[f"reports/{name}.md"])))


def _start(conn, *, gate=False):
    tree = deepcopy(CONSUMER_WF)
    planner, delivery, final = tree["steps"]
    planner["gate"] = gate
    reviews = [_producer("review-code", "developer"), _producer("review-design", "tester")]
    ids = [step["id"] for step in reviews]
    verify = dict(id="verify", title="独立验证", role="pm", depends_on=ids,
                  subagent_hint=False, acceptance=["验证通过"],
                  verification_contract=_verify_contract(required_evidence_refs=[
                      dict(step_id=sid, requirement_id="E1") for sid in ids]))
    delivery["loop"].update(body=[*reviews, verify], concurrency="parallel")
    final.update(_producer("F1", "lead"))
    wf = workflow.create_workflow(conn, "T1", tree)
    assert advance_workflow(conn, wf) == ["P1"]
    return wf


def _submit(conn, wf, sid):
    step = find_step(workflow.get_workflow(conn, wf["id"]), sid)
    assert step["status"] == "running"
    path = "reports/" + sid.split(".")[-1] + ".md"
    _workspace_file(conn, path, sid)
    return workflow.submit_step(conn, wf["id"], sid, step["role_slug"], "核对完成",
                                run_id=step["run_id"],
                                evidence=[dict(kind="file", ref=path, requirement_id="E1")])


@pytest.mark.parametrize("first,second", [("review-code", "review-design"),
                                           ("review-design", "review-code")])
def test_parallel_reviews_join_before_verify_and_final_report(conn, first, second):
    wf = _start(conn)
    plan = deepcopy(PRODUCED)
    plan["cycles"][1]["materials"] = [{"kind": "note", "ref": "支付模块接口清单"}]
    wf = workflow.apply_slice_plan(conn, wf["id"], "P1", "lead", plan)
    for cycle in ("auth", "pay"):
        prefix = f"deliver.{cycle}."
        entry = prefix + "review-code"
        sibling = prefix + "review-design"
        assert advance_workflow(conn, wf) == [entry]
        assert advance_workflow(conn, wf) == []
        ws = working_set.submit_working_set(
            conn, entry, dict(scope=cycle, constraints=["仅核对本轮"],
                              open_questions=[], artifacts=[], next_steps=["verify"]),
            attempt_id=f"run-{entry}", submitter="developer")
        working_set.bind_working_set(conn, sibling, working_set_id=ws["working_set_id"])
        assert advance_workflow(conn, wf) == [sibling]
        current = workflow.get_workflow(conn, wf["id"])
        assert all(find_step(current, sid)["status"] == "running" for sid in (entry, sibling))
        assert advance_workflow(conn, wf) == []
        _submit(conn, wf, prefix + first)
        assert advance_workflow(conn, wf) == []
        other = prefix + second
        with pytest.raises(ConflictError, match="evidence_contract_missing"):
            workflow.submit_step(conn, wf["id"], other,
                                 find_step(wf, other)["role_slug"], "缺证据")
        assert advance_workflow(conn, wf) == []
        _submit(conn, wf, other)
        assert advance_workflow(conn, wf) == [prefix + "verify"]
        assert advance_workflow(conn, wf) == []
        _submit(conn, wf, prefix + "verify")
    assert advance_workflow(conn, wf) == ["F1"]
    assert advance_workflow(conn, wf) == []


@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("materials", [None, [{"kind": "file", "ref": "x", "must_read": True}],
                                      [{"kind": "file", "ref": ""}]])
def test_unusable_cycle_is_rejected_before_plan_or_review_is_saved(conn, gate, materials):
    wf = _start(conn, gate=gate)
    plan = deepcopy(PRODUCED)
    if materials is not None:
        plan["cycles"][1]["materials"] = materials
    with pytest.raises(ConflictError, match="pay.*material"):
        workflow.apply_slice_plan(conn, wf["id"], "P1", "lead", plan)
    fresh = workflow.get_workflow(conn, wf["id"])
    planner = find_step(fresh, "P1")
    assert planner["status"] == "running" and not planner.get("plan_json")
    assert len(fresh["steps"]) == 3
    assert not conn.execute("SELECT 1 FROM cycle_split_plans").fetchone()
    assert not conn.execute("SELECT 1 FROM gate_packets").fetchone()
