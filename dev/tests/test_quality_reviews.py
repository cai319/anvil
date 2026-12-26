"""Decision authority, professional checks and independent signatures."""
import pytest

from anvil.db import connect
from anvil.services import findings, quality_reviews as qr
from anvil.util import ConflictError, now_iso
from tests.test_findings_correction import _task, _finding


@pytest.fixture
def db(tmp_path):
    c = connect(str(tmp_path / "q.db"))
    _task(c)
    _task(c, "T2", board=False)
    t = now_iso()
    for role in ["author", "reviewer", "analyst", "peer", "backup"]:
        c.execute("INSERT INTO roles(slug,display_name,home_path,created_at,updated_at) "
                  "VALUES(?,?,?,?,?)", (role, role, "", t, t))
        for tid in ("T1", "T2"):
            c.execute("INSERT INTO task_assignees VALUES(?,?,?)", (tid, role, t))
    c.commit()
    yield c
    c.close()


def create(db, mode="specialist", actor="human", **kwargs):
    return qr.create(db, "T1", actor, dict(title="核对导出记录", scope="同一范围与版本",
                                         mode=mode, owner_role="analyst", **kwargs))


def act(db, item, who, action, role=None):
    return qr.act(db, "T1", item["id"], who, action, item["version"], "依据为原始清单 v2", role)


def test_return_cannot_use_plain_submit_to_bypass_author(db):
    _finding(db, status="changes_requested")
    with pytest.raises(PermissionError):
        findings.submit_finding(db, "T1", "F1", "reviewer")


def test_role_cannot_grant_itself_decision_authority(db):
    req = create(db, "delegated", "analyst")
    assert req["status"] == "proposed"
    with pytest.raises(PermissionError):
        act(db, req, "analyst", "authorize")
    ok = act(db, req, "human", "authorize")
    done = act(db, ok, "analyst", "respond")
    assert done["status"] == "resolved" and done["assignee"] is None
    with pytest.raises(ConflictError):
        act(db, ok, "analyst", "respond")


def test_independent_signoff_for_this_revision_only(db):
    _finding(db, status="draft", title="报表有差异")
    req = create(db, "independent", finding_id="F1", peer_roles=["peer", "backup"])
    with pytest.raises(ConflictError):
        findings.submit_finding(db, "T1", "F1", "author")
    pending = act(db, req, "analyst", "respond")
    assert pending["assignee"] == "peer"
    with pytest.raises(PermissionError):
        act(db, pending, "analyst", "endorse")
    signed = act(db, pending, "peer", "endorse")
    assert signed["status"] == "resolved"
    findings.submit_finding(db, "T1", "F1", "author")
    item = findings.update_finding(db, "T1", "F1", "author", {"title":"更正范围"})
    assert item["status"] == "changes_requested"
    with pytest.raises(ConflictError):
        findings.submit_finding(db, "T1", "F1", "author")
    assert qr.list_reviews(db, "T1", "human")["items"][0]["assignee"] == "analyst"


def test_manager_decides_without_second_signature_on_boardless_task(db):
    from anvil.services.task_readiness import evaluate_task_readiness
    item = qr.create(db, "T2", "human", {
        "mode": "delegated", "title": "视频可否后补", "scope": "交付清单标为可选",
        "owner_role": "author"})
    assert item["assignee"] == "author"
    assert not evaluate_task_readiness(db, "T2", "enter_review").ready
    with pytest.raises(LookupError):
        act(db, item, "author", "respond")
    done = qr.act(db, "T2", item["id"], "author", "respond", 1, "同意后补")
    assert done["status"] == "resolved"
    assert evaluate_task_readiness(db, "T2", "enter_review").ready
    assert len(done["history"]) == 2


def test_information_gap_does_not_create_signoff_for_missing_role(db):
    from anvil.services import human_todos
    req = create(db, "independent")
    idle = act(db, req, "analyst", "respond")
    assert idle["status"] == "unassigned"
    key = ("quality_review", req["id"], "handle")
    assert human_todos.get(db, key).state.value == "open"
    with pytest.raises(ConflictError):
        act(db, idle, "human", "assign", "analyst")
    assigned = act(db, idle, "human", "assign", "peer")
    assert human_todos.get(db, key).state.value == "resolved"
    returned = act(db, assigned, "peer", "return")
    assert returned["assignee"] == "analyst"
    assert not qr.delivery_current(db, "T1", req["id"], "peer", assigned["version"])
    assert act(db, returned, "analyst", "respond")["assignee"] == "peer"


def test_disabled_peer_skipped_and_older_analyst_cannot_sign(db):
    req = create(db, "independent", peer_roles=["peer", "backup"])
    db.execute("UPDATE roles SET enabled=0 WHERE slug='peer'")
    pending = act(db, req, "analyst", "respond")
    assert pending["assignee"] == "backup"
    back = act(db, pending, "backup", "return")
    changed = act(db, back, "human", "assign", "author")
    current = act(db, changed, "author", "respond")
    with pytest.raises(ConflictError):
        act(db, current, "human", "assign", "analyst")


def test_cannot_reclassify_specialist_finding_as_management(db):
    _finding(db, status="draft")
    with pytest.raises(ConflictError):
        create(db, "delegated", finding_id="F1")
    with pytest.raises(ConflictError):
        create(db, "independent", finding_id="F1", peer_roles=["author"])
    req = create(db, "specialist", finding_id="F1")
    with pytest.raises(ConflictError):
        create(db, "specialist", finding_id="F1", publisher_role="reviewer")
    with pytest.raises(PermissionError):
        findings.update_finding(db, "T1", "F1", "reviewer", {"title": "更改"})
    assert act(db, req, "analyst", "respond")["status"] == "resolved"
    with pytest.raises(PermissionError):
        findings.submit_finding(db, "T1", "F1", "analyst")


def test_resubmit_transfers_responsibility_without_rewriting_creator(db):
    _finding(db, status="changes_requested")
    req = create(db, "specialist", finding_id="F1")
    next_owner = act(db, req, "human", "transfer", "reviewer")
    act(db, next_owner, "analyst", "respond")
    item = findings.resubmit_finding(db, "T1", "F1", "reviewer")
    assert item["author_role"] == "author"
    with pytest.raises(PermissionError):
        findings.withdraw_finding(db, "T1", "F1", "author")
    assert findings.withdraw_finding(db, "T1", "F1", "reviewer")["status"] == "withdrawn"


def test_same_content_new_dispute_requires_new_opinion(db):
    req = create(db, "independent", peer_roles=["peer"])
    first = act(db, req, "analyst", "respond")
    done = act(db, first, "peer", "endorse")
    disputed = act(db, done, "human", "reopen")
    current = act(db, disputed, "analyst", "respond")
    assert current["status"] == "reviewing"
    with pytest.raises(ConflictError):
        act(db, first, "peer", "endorse")
    assert act(db, current, "peer", "endorse")["status"] == "resolved"


def test_proxy_rollback_and_expired_human_request(db, monkeypatch):
    from anvil.services import finding_delivery
    def fail(*args, **kwargs):
        raise RuntimeError("outbox unavailable")
    monkeypatch.setattr(finding_delivery, "enqueue", fail)
    with pytest.raises(RuntimeError):
        create(db)
    assert not qr.list_reviews(db, "T1", "human")["items"]
    db.execute("UPDATE tasks SET status='closed' WHERE id='T1'")
    db.commit()
    with pytest.raises(ConflictError):
        create(db)


def test_stale_batch_preview_does_not_decide_modified_content(db):
    _finding(db, severity="low")
    preview = findings.batch_preview(db, "T1", finding_ids=["F1"])
    findings.update_finding(db, "T1", "F1", "author", {"title": "调整范围"})
    with pytest.raises(ConflictError, match="preview_stale"):
        findings.batch_confirm(db, "T1", "human", finding_ids=["F1"], preview_id=preview["preview_id"])


def test_plan_inputs_are_rechecked_at_draft_and_approval(db):
    from anvil.services import workflow, template_v2
    from tests.test_v18x_template_v2 import VALID
    req = create(db, "delegated")
    definition = {"quality_review_refs":[{"id": req["id"], "version": 1}]}
    with pytest.raises(ConflictError, match="尚无有效结论"):
        workflow.validate_definition(db, definition, task_id="T1")
    done = act(db, req, "analyst", "respond")
    with pytest.raises(ConflictError, match="最新为 v2"):
        workflow.create_workflow(db, "T1", definition)
    definition["quality_review_refs"][0]["version"] = done["version"]
    qr.validate_plan_refs(db, "T1", definition)
    compiled = template_v2.compile_template_v2(
        {**VALID, **definition}, {"meeple_impl":"analyst","meeple_verify":"reviewer"})
    assert compiled["quality_review_refs"] == definition["quality_review_refs"]
    with pytest.raises(ConflictError, match="不是本任务"):
        qr.validate_plan_refs(db, "T2", definition)
    act(db, done, "human", "reopen")
    with pytest.raises(ConflictError, match="尚无有效结论"):
        workflow.create_workflow(db, "T1", definition)


def test_bounded_returns_and_duplicate_proposal(db):
    req = create(db, "independent", peer_roles=["peer"])
    assert create(db, "independent", peer_roles=["peer"])["id"] == req["id"]
    for _ in range(3):
        req = act(db, req, "analyst", "respond")
        req = act(db, req, "peer", "return")
    pending = act(db, req, "analyst", "respond")
    assert pending["status"] == "unassigned"
    assert act(db, pending, "human", "assign", "backup")["assignee"] == "backup"


def test_export_preserves_source_and_marks_disputed_evidence(db):
    from anvil.services import issue_tracker

    def exported():
        item, = issue_tracker._candidates(db, "T1", ["F1"])
        return issue_tracker.build_description_md({"id": "T1"}, None, item,
                                                  source="test", submitted_at=now_iso())

    _finding(db, status="draft")
    req = create(db, "independent", finding_id="F1", peer_roles=["peer"])
    act(db, act(db, req, "analyst", "respond"), "peer", "endorse")
    findings.submit_finding(db, "T1", "F1", "author")
    md = exported()
    assert "分析负责人 analyst" in md and "指定提交人 author" in md and "独立复核 peer" in md
    findings.update_finding(db, "T1", "F1", "author", {"title": "修订筛选范围"})
    assert "未结意见" in exported() and "独立复核 peer" not in exported()


@pytest.mark.parametrize("status", ["draft", "changes_requested"])
def test_human_can_retire_unsubstantiated_link_without_approving_it(db, status):
    _finding(db, status=status)
    req = create(db, "independent", finding_id="F1")
    waiting = act(db, req, "analyst", "respond")
    with pytest.raises(PermissionError):
        act(db, waiting, "author", "withdraw")
    assert "withdraw" in qr.list_reviews(db, "T1", "human")["items"][0]["actions"]
    retired = act(db, waiting, "human", "withdraw")
    assert retired["status"] == "cancelled" and not qr.pending(db, "T1")
    assert findings.get_finding(db, "F1")["status"] == "withdrawn"
    assert retired["history"][-1]["action"] == "withdraw"
    with pytest.raises((ConflictError, PermissionError)):
        findings.submit_finding(db, "T1", "F1", "author")
