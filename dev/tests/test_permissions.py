"""H10 dynamic permission matrix.

``permissions.can`` is a pure, table-driven seam: it answers one question for an
actor, an action and an object in a workflow stage -- is the action allowed, and
if not, is it a permission boundary (403) or a state conflict (409)?

The matrix below is the specification; the findings service consumes the same
decisions so HTTP 403/409 semantics stay unchanged.
"""
from __future__ import annotations

import pytest

from anvil.services import permissions
from anvil.services.permissions import Actor, Stage, Target

ALLOWED = "allowed"
FORBIDDEN = "forbidden"
CONFLICT = "conflict"


def human() -> Actor:
    return Actor(kind="human", role="human")


def system() -> Actor:
    return Actor(kind="system", role="system")


def role(slug: str = "reviewer", *, reviewer: bool = False,
         assignee: bool = False, owns_step: bool = False,
         task_id: str | None = None) -> Actor:
    return Actor(kind="role", role=slug, is_reviewer=reviewer,
                 is_assignee=assignee, owns_step=owns_step, task_id=task_id)


def finding(state: str | None, *, author: str = "author",
            decided_by: str | None = None, task_id: str = "T1") -> Target:
    return Target(type="finding", id="F1", state=state, author_role=author,
                  decided_by=decided_by,
                  decided_at="2020-01-01T00:00:00+00:00" if decided_by else None,
                  task_id=task_id)


def mention(*, author: str = "dev", live: bool = True,
            task_id: str = "T1") -> Target:
    return Target(type="mention", id="A1", role_slug=author,
                  author_role=author, live=live, task_id=task_id)


def draft(state: str | None = "pending") -> Target:
    return Target(type="board_draft", id="D1", state=state)


def stage(task_status: str = "in_progress", *, task_id: str = "T1",
          phase: str | None = None) -> Stage:
    return Stage(task_id=task_id, task_status=task_status, phase=phase)


# action, actor, object, stage, expected decision kind
CASES = [
    # -- findings: edit ---------------------------------------------------
    ("finding.edit", role("author", reviewer=True), finding("draft"),
     stage(), ALLOWED),
    ("finding.edit", role("reviewer", reviewer=True), finding("changes_requested"),
     stage(), ALLOWED),
    ("finding.edit", role("author", reviewer=True), finding("submitted"),
     stage(), ALLOWED),
    ("finding.edit", role("reviewer", reviewer=True), finding("submitted"),
     stage(), FORBIDDEN),
    ("finding.edit", role("author", reviewer=True),
     finding("submitted", decided_by="human"), stage(), CONFLICT),
    ("finding.edit", role("author", reviewer=True), finding("confirmed"),
     stage(), CONFLICT),
    ("finding.edit", human(), finding("draft"), stage(), FORBIDDEN),
    ("finding.edit", role("out", reviewer=False), finding("draft"),
     stage(), FORBIDDEN),
    # -- findings: withdraw ----------------------------------------------
    ("finding.withdraw", role("author", reviewer=True), finding("submitted"),
     stage(), ALLOWED),
    ("finding.withdraw", role("author", reviewer=True), finding("withdrawn"),
     stage(), ALLOWED),
    ("finding.withdraw", role("author", reviewer=True), finding("draft"),
     stage(), CONFLICT),
    ("finding.withdraw", role("author", reviewer=True),
     finding("submitted", decided_by="human"), stage(), CONFLICT),
    ("finding.withdraw", role("reviewer", reviewer=True), finding("submitted"),
     stage(), FORBIDDEN),
    ("finding.withdraw", human(), finding("submitted"), stage(), FORBIDDEN),
    # -- findings: contest -----------------------------------------------
    ("finding.contest", role("reviewer", reviewer=True), finding("submitted"),
     stage(), ALLOWED),
    ("finding.contest", role("author", reviewer=True), finding("submitted"),
     stage(), CONFLICT),
    ("finding.contest", role("reviewer", reviewer=True),
     finding("changes_requested", decided_by="reviewer"), stage(), ALLOWED),
    ("finding.contest", role("reviewer", reviewer=True), finding("draft"),
     stage(), CONFLICT),
    ("finding.contest", role("reviewer", reviewer=True), finding("submitted"),
     stage("done"), CONFLICT),
    ("finding.contest", human(), finding("submitted"), stage(), FORBIDDEN),
    ("finding.contest", role("out", reviewer=False), finding("submitted"),
     stage(), FORBIDDEN),
    # -- findings: resubmit ----------------------------------------------
    ("finding.resubmit", role("author", reviewer=True),
     finding("changes_requested"), stage(), ALLOWED),
    ("finding.resubmit", role("author", reviewer=True), finding("submitted"),
     stage(), ALLOWED),
    ("finding.resubmit", role("author", reviewer=True), finding("draft"),
     stage(), CONFLICT),
    ("finding.resubmit", role("reviewer", reviewer=True),
     finding("changes_requested"), stage(), FORBIDDEN),
    ("finding.resubmit", human(), finding("changes_requested"), stage(),
     FORBIDDEN),
    # -- findings: human dispositions ------------------------------------
    ("finding.confirm", human(), finding("submitted"), stage(), ALLOWED),
    ("finding.confirm", human(), finding("draft"), stage(), CONFLICT),
    ("finding.confirm", role("author", reviewer=True), finding("submitted"),
     stage(), FORBIDDEN),
    ("finding.false_positive", human(), finding("submitted"), stage(), ALLOWED),
    ("finding.false_positive", human(), finding("withdrawn"), stage(), CONFLICT),
    ("finding.request_changes", human(), finding("submitted"), stage(), ALLOWED),
    ("finding.request_changes", human(), finding("confirmed"), stage(), ALLOWED),
    ("finding.request_changes", human(), finding("draft"), stage(), CONFLICT),
    ("finding.request_changes", human(), finding("submitted"), stage("done"),
     CONFLICT),
    ("finding.request_changes", role("author", reviewer=True),
     finding("submitted"), stage(), FORBIDDEN),
    # -- findings: delete -------------------------------------------------
    ("finding.delete", human(), finding("submitted"), stage(), ALLOWED),
    ("finding.delete", role("reviewer", reviewer=True), finding("draft"),
     stage(), ALLOWED),
    ("finding.delete", role("reviewer", reviewer=True), finding("submitted"),
     stage(), CONFLICT),
    ("finding.delete", role("out", reviewer=False), finding("draft"),
     stage(), FORBIDDEN),
    # -- issue board completion -------------------------------------------
    ("finding_board.complete", role("reviewer", reviewer=True),
     Target(type="finding_board", state="in_progress"), stage(), ALLOWED),
    ("finding_board.complete", human(),
     Target(type="finding_board", state="in_progress"), stage(), ALLOWED),
    ("finding_board.complete", role("dev", assignee=True),
     Target(type="finding_board", state="in_progress"), stage(), FORBIDDEN),
    ("finding_board.complete", role("reviewer", reviewer=False),
     Target(type="finding_board", state="in_progress"), stage(), FORBIDDEN),
    ("finding_board.complete", system(),
     Target(type="finding_board", state="in_progress"), stage(), FORBIDDEN),
    # -- evidence attach: bound roles only --------------------------------
    ("evidence.attach", human(), Target(type="evidence", task_id="T1"),
     stage(), ALLOWED),
    ("evidence.attach", role("dev", assignee=True),
     Target(type="evidence", task_id="T1"), stage(), ALLOWED),
    ("evidence.attach", role("reviewer", reviewer=True),
     Target(type="evidence", task_id="T1"), stage(), ALLOWED),
    ("evidence.attach", role("dev", owns_step=True),
     Target(type="evidence", task_id="T1"), stage(), ALLOWED),
    ("evidence.attach", role("dev", task_id="T1"),
     Target(type="evidence", task_id="T1"), stage(), ALLOWED),
    ("evidence.attach", role("dev"), Target(type="evidence", task_id="T1"),
     stage(), FORBIDDEN),
    ("evidence.attach", role("dev", task_id="T2"),
     Target(type="evidence", task_id="T1"), stage(), FORBIDDEN),
    ("evidence.attach", system(), Target(type="evidence", task_id="T1"),
     stage(), FORBIDDEN),
    # -- mention lifecycle -------------------------------------------------
    ("mention.edit", role("dev"), mention(author="dev"), stage(), ALLOWED),
    ("mention.edit", role("dev"), mention(author="qa"), stage(), FORBIDDEN),
    ("mention.edit", role("dev"), mention(author="dev", live=False),
     stage(), CONFLICT),
    ("mention.edit", role("dev"), mention(author="dev"), stage("done"),
     CONFLICT),
    ("mention.edit", human(), mention(author="dev"), stage(), FORBIDDEN),
    ("mention.withdraw", role("dev"), mention(author="dev"), stage(), ALLOWED),
    ("mention.withdraw", role("dev"), mention(author="dev", live=False),
     stage(), CONFLICT),
    ("mention.withdraw", role("dev"), mention(author="qa"), stage(), FORBIDDEN),
    ("mention.reply", human(), mention(), stage(), ALLOWED),
    ("mention.reply", human(), mention(live=False), stage(), CONFLICT),
    ("mention.reply", role("dev"), mention(), stage(), FORBIDDEN),
    # -- draft approval ----------------------------------------------------
    ("draft.approve", human(), draft("pending"), stage(), ALLOWED),
    ("draft.approve", human(), draft("approved"), stage(), CONFLICT),
    ("draft.reject", human(), draft("pending"), stage(), ALLOWED),
    ("draft.reject", role("cindy"), draft("pending"), stage(), FORBIDDEN),
    ("draft.approve", system(), draft("pending"), stage(), FORBIDDEN),
    # -- task-level human-only actions ------------------------------------
    ("task.final_review", human(), Target(type="task", id="T1"),
     stage("in_review"), ALLOWED),
    ("task.final_review", human(), Target(type="task", id="T1"),
     stage("in_progress"), CONFLICT),
    ("task.final_review", role("dev", assignee=True),
     Target(type="task", id="T1"), stage("in_review"), FORBIDDEN),
    ("task.acceptance", human(), Target(type="task", id="T1"),
     stage("in_review"), ALLOWED),
    ("task.acceptance", human(), Target(type="task", id="T1"),
     stage("in_progress"), ALLOWED),
    ("task.acceptance", human(), Target(type="task", id="T1"),
     stage("done"), CONFLICT),
    ("task.acceptance", role("dev", assignee=True), Target(type="task", id="T1"),
     stage("in_review"), FORBIDDEN),
    ("task.cancel", human(), Target(type="task", id="T1"),
     stage("in_progress"), ALLOWED),
    ("task.cancel", human(), Target(type="task", id="T1"), stage("done"),
     CONFLICT),
    ("task.cancel", role("dev", assignee=True), Target(type="task", id="T1"),
     stage("in_progress"), FORBIDDEN),
    ("task.reopen", human(), Target(type="task", id="T1"), stage("closed"),
     ALLOWED),
    ("task.reopen", human(), Target(type="task", id="T1"),
     stage("in_progress"), CONFLICT),
    ("task.reopen", role("dev", assignee=True), Target(type="task", id="T1"),
     stage("closed"), FORBIDDEN),
    ("task.delete", human(), Target(type="task", id="T1"), stage("done"),
     ALLOWED),
    ("task.delete", role("dev", assignee=True), Target(type="task", id="T1"),
     stage("done"), FORBIDDEN),
    ("task.reassign", human(), Target(type="task", id="T1"),
     stage("in_progress"), ALLOWED),
    ("task.reassign", role("dev", assignee=True), Target(type="task", id="T1"),
     stage("in_progress"), FORBIDDEN),
    ("role.expand", human(), Target(type="role", id="new-role"), stage(),
     ALLOWED),
    ("role.expand", role("cindy"), Target(type="role", id="new-role"), stage(),
     FORBIDDEN),
    ("role.expand", system(), Target(type="role", id="new-role"), stage(),
     FORBIDDEN),
]


@pytest.mark.parametrize(
    "action,actor,obj,st,expected",
    CASES, ids=[f"{c[0]}-{c[1].role}-{getattr(c[2], 'state', None)}-{c[3].task_status}"
                for c in CASES],
)
def test_permission_matrix(action, actor, obj, st, expected):
    decision = permissions.can(actor, action, obj, st)

    assert decision.allowed is (expected == ALLOWED)
    assert decision.kind == expected
    assert decision.action == action
    assert decision.reason


def test_denied_decisions_name_the_boundary():
    denied = permissions.can(
        role("out"), "finding.edit", finding("draft"), stage())
    assert denied.kind == FORBIDDEN
    assert denied.code == permissions.REVIEWER_REQUIRED

    conflict = permissions.can(
        human(), "finding.confirm", finding("draft"), stage())
    assert conflict.kind == CONFLICT
    assert conflict.code == permissions.STATE_CONFLICT


def test_decision_is_truthy_only_when_allowed():
    ok = permissions.can(human(), "task.delete", Target(type="task"), stage())
    no = permissions.can(role("dev"), "task.delete", Target(type="task"), stage())

    assert ok
    assert not no


def test_unknown_action_is_a_programming_error():
    with pytest.raises(ValueError):
        permissions.can(human(), "not.an.action", Target(type="task"), stage())


def test_actor_and_stage_coercion_keeps_the_seam_ergonomic():
    decision = permissions.can("human", "task.delete", {"type": "task"},
                                {"task_status": "done"})
    assert decision.allowed


def test_permissions_module_is_registered():
    import anvil.services as services

    assert "permissions" in services._MODULES
    assert "permissions" in services.__all__
