"""H10 dynamic permissions: actor x action x object state x workflow stage.

The module is the single table-driven policy seam. ``can`` answers whether an
actor may perform an action on an object in a stage, and -- when denied --
whether the denial is a permission boundary (HTTP 403) or a state conflict
(HTTP 409). It is pure: callers supply the actor/object/stage projection and no
database or request object is read here.

Human-only actions are the irreversible, cross-role, final sign-off and
privilege-escalation ones. Roles keep the routine corrections inside their own
responsibility: an author edits/withdraws their submitted finding until a human
disposition exists, a reviewer contests another reviewer's finding, an author
resubmits, a bound role attaches evidence, and a mention author edits/withdraws
while the mention is still live.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping

# Decision kinds (also the stable values returned by ``PermissionDecision.kind``).
ALLOWED = "allowed"
FORBIDDEN = "forbidden"
CONFLICT = "conflict"

# Stable reason codes. Callers may branch on these without parsing prose.
HUMAN_ONLY = "human_only"
REVIEWER_REQUIRED = "reviewer_required"
AUTHOR_REQUIRED = "author_required"
SELF_CONTEST = "self_contest"
STATE_CONFLICT = "state_conflict"
TERMINAL_TASK = "terminal_task"
NOT_BOUND = "not_bound"
MENTION_NOT_LIVE = "mention_not_live"
STAGE_MISMATCH = "stage_mismatch"

TERMINAL_TASK_STATUSES = frozenset({"done", "closed"})
ACTIVE_TASK_STATUSES = frozenset({"todo", "in_progress", "in_review"})
FINDING_EDITABLE_STATES = frozenset({"draft", "changes_requested"})
FINDING_DECIDABLE_STATES = frozenset({"submitted"})
FINDING_REWORK_STATES = frozenset({"submitted", "confirmed", "false_positive"})


@dataclass(frozen=True)
class Actor:
    """A human, a role-bound agent, or a system actor.

    ``role`` is the slug for role actors. ``task_id`` is the task a run-level
    token is bound to. Reviewer/assignee/step-ownership facts come from the
    caller's projection so the policy stays pure.
    """

    kind: str
    role: str | None = None
    task_id: str | None = None
    is_reviewer: bool = False
    is_assignee: bool = False
    owns_step: bool = False
    is_onboarding: bool = False


@dataclass(frozen=True)
class Target:
    """The object an action applies to (finding, mention, task, draft, ...)."""

    type: str = ""
    id: str | None = None
    state: str | None = None
    author_role: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None
    role_slug: str | None = None
    task_id: str | None = None
    live: bool = True


@dataclass(frozen=True)
class Stage:
    """Task/workflow stage used by stage-aware decisions."""

    task_id: str | None = None
    task_status: str | None = None
    workflow_status: str | None = None
    phase: str | None = None
    step_id: str | None = None
    step_role: str | None = None


@dataclass(frozen=True)
class PermissionDecision:
    action: str
    allowed: bool
    kind: str
    code: str
    reason: str

    def __bool__(self) -> bool:
        return self.allowed


# --- coercion ---------------------------------------------------------------


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value or "")


def _coerce_actor(actor: Actor | str | Mapping[str, Any]) -> Actor:
    if isinstance(actor, Actor):
        return actor
    if isinstance(actor, str):
        slug = actor.strip()
        if slug in ("", "human"):
            return Actor(kind="human", role="human")
        if slug == "system":
            return Actor(kind="system", role="system")
        return Actor(kind="role", role=slug)
    if isinstance(actor, Mapping):
        return Actor(**dict(actor))
    raise TypeError(f"unsupported actor {actor!r}")


def _coerce_target(obj: Target | Mapping[str, Any] | None) -> Target:
    if isinstance(obj, Target):
        return obj
    if obj is None:
        return Target()
    if isinstance(obj, Mapping):
        return Target(**dict(obj))
    raise TypeError(f"unsupported object {obj!r}")


def _coerce_stage(stage: Stage | Mapping[str, Any] | None) -> Stage:
    if isinstance(stage, Stage):
        return stage
    if stage is None:
        return Stage()
    if isinstance(stage, Mapping):
        return Stage(**dict(stage))
    raise TypeError(f"unsupported stage {stage!r}")


def _kind(actor: Actor) -> str:
    kind = _text(actor.kind).lower()
    if kind in ("human", "role", "system"):
        return kind
    slug = _text(actor.role).lower()
    if slug == "human":
        return "human"
    if slug == "system":
        return "system"
    return "role" if slug else "system"


def _same(left: Any, right: Any) -> bool:
    return bool(str(_text(left))) and str(_text(left)) == str(_text(right))


# --- decision constructors --------------------------------------------------


def _allow(action: str, reason: str = "allowed") -> PermissionDecision:
    return PermissionDecision(action, True, ALLOWED, ALLOWED, reason)


def _forbid(action: str, code: str, reason: str) -> PermissionDecision:
    return PermissionDecision(action, False, FORBIDDEN, code, reason)


def _conflict(action: str, code: str, reason: str) -> PermissionDecision:
    return PermissionDecision(action, False, CONFLICT, code, reason)


# --- shared predicates ------------------------------------------------------


def _terminal(stage: Stage) -> bool:
    return _text(stage.task_status).lower() in TERMINAL_TASK_STATUSES


def _task_id(obj: Target, stage: Stage) -> str | None:
    return stage.task_id or obj.task_id


def _bound(actor: Actor, obj: Target, stage: Stage) -> bool:
    task_id = _task_id(obj, stage)
    if actor.task_id and task_id and not _same(actor.task_id, task_id):
        return False
    if actor.is_assignee or actor.is_reviewer or actor.owns_step:
        return True
    return bool(actor.task_id and task_id and _same(actor.task_id, task_id))


def _reviewer_gate(action: str, actor: Actor, *,
                   message: str = "only the task's reviewers can write findings"
                   ) -> PermissionDecision | None:
    if _kind(actor) != "role" or not actor.is_reviewer:
        return _forbid(action, REVIEWER_REQUIRED, message)
    return None


def _author_gate(action: str, actor: Actor, obj: Target,
                 *, message: str = "only the finding author can perform this action"
                 ) -> PermissionDecision | None:
    if _kind(actor) != "role" or not _same(actor.role, obj.author_role):
        return _forbid(action, AUTHOR_REQUIRED, message)
    return None


# --- finding rules ----------------------------------------------------------


def _finding_create(action: str, actor: Actor, obj: Target,
                    stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    return denied if denied is not None else _allow(action)


def _finding_submit(action: str, actor: Actor, obj: Target,
                    stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    if denied is not None:
        return denied
    if obj.state == "changes_requested":
        return _finding_resubmit(action, actor, obj, stage)
    if obj.state is None or obj.state in FINDING_EDITABLE_STATES:
        return _allow(action)
    return _conflict(
        action, STATE_CONFLICT,
        f"finding is {obj.state}; cannot submit")


def _finding_edit(action: str, actor: Actor, obj: Target,
                  stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    if denied is not None:
        return denied
    state = obj.state
    if state is None:
        return _allow(action)
    if state in FINDING_EDITABLE_STATES:
        return _allow(action)
    if state == "submitted":
        denied = _author_gate(action, actor, obj)
        if denied is not None:
            return denied
        if obj.decided_by or obj.decided_at:
            return _conflict(
                action, STATE_CONFLICT,
                "finding already has a human disposition; request changes instead")
        return _allow(action)
    return _conflict(
        action, STATE_CONFLICT,
        f"finding is {state}; only draft/changes_requested/submitted "
        "without a human disposition can be edited")


def _finding_withdraw(action: str, actor: Actor, obj: Target,
                      stage: Stage) -> PermissionDecision:
    denied = _author_gate(action, actor, obj)
    if denied is not None:
        return denied
    state = obj.state
    if state is None:
        return _allow(action)
    if state == "withdrawn":
        return _allow(action)
    if state != "submitted":
        return _conflict(
            action, STATE_CONFLICT,
            f"finding is {state}; only submitted findings can be withdrawn")
    if obj.decided_by or obj.decided_at:
        return _conflict(
            action, STATE_CONFLICT,
            "finding already has a human disposition; it can no longer be withdrawn")
    return _allow(action)


def _finding_contest(action: str, actor: Actor, obj: Target,
                     stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    if denied is not None:
        return denied
    state = obj.state
    if state is None:
        return _allow(action)
    if _same(actor.role, obj.author_role):
        return _conflict(
            action, SELF_CONTEST, "reviewers cannot contest their own finding")
    if state == "changes_requested" and _same(actor.role, obj.decided_by):
        return _allow(action)  # idempotent retry by the same contesting reviewer
    if state != "submitted":
        return _conflict(
            action, STATE_CONFLICT,
            f"finding is {state}; only submitted findings can be contested")
    if _terminal(stage):
        return _conflict(
            action, TERMINAL_TASK,
            "task is terminal; reopen it before requesting finding changes")
    return _allow(action)


def _finding_resubmit(action: str, actor: Actor, obj: Target,
                      stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    if denied is not None:
        return denied
    state = obj.state
    if state is None:
        return _allow(action)
    denied = _author_gate(action, actor, obj)
    if denied is not None:
        return denied
    if state in ("submitted", "changes_requested"):
        return _allow(action)  # submitted makes retries idempotent
    return _conflict(
        action, STATE_CONFLICT,
        f"finding is {state}; only changes_requested can be resubmitted")


def _finding_decide(action: str, actor: Actor, obj: Target,
                    stage: Stage) -> PermissionDecision:
    if _kind(actor) != "human":
        return _forbid(action, HUMAN_ONLY, "only a human can decide findings")
    state = obj.state
    if state is None:
        return _allow(action)
    if state != "submitted":
        return _conflict(
            action, STATE_CONFLICT,
            f"finding is {state}; expected submitted")
    return _allow(action)


def _finding_request_changes(action: str, actor: Actor, obj: Target,
                             stage: Stage) -> PermissionDecision:
    if _kind(actor) != "human":
        return _forbid(action, HUMAN_ONLY, "only a human can decide findings")
    state = obj.state
    if state is None:
        return _allow(action)
    if state not in FINDING_REWORK_STATES:
        return _conflict(
            action, STATE_CONFLICT,
            f"finding is {state}; cannot request changes")
    if _terminal(stage):
        return _conflict(
            action, TERMINAL_TASK,
            "task is terminal; reopen it before requesting finding changes")
    return _allow(action)


def _finding_delete(action: str, actor: Actor, obj: Target,
                    stage: Stage) -> PermissionDecision:
    if _kind(actor) == "human":
        return _allow(action)
    denied = _reviewer_gate(action, actor)
    if denied is not None:
        return denied
    if obj.state is None or obj.state in FINDING_EDITABLE_STATES:
        return _allow(action)
    return _conflict(
        action, STATE_CONFLICT,
        "only draft/changes_requested findings can be deleted")


def _reviewer_only(action: str, actor: Actor, obj: Target,
                   stage: Stage) -> PermissionDecision:
    denied = _reviewer_gate(action, actor)
    return denied if denied is not None else _allow(action)


def _finding_board_complete(action: str, actor: Actor, obj: Target,
                            stage: Stage) -> PermissionDecision:
    """Reviewer flow unchanged; human fallback safety is enforced in service.

    The service owns the DB-backed safety check (no bound reviewer and all
    findings decided); this pure rule only says which actor kinds may call.
    """
    if _kind(actor) == "human":
        return _allow(action)
    denied = _reviewer_gate(
        action, actor,
        message="only task reviewers or a human can complete the issue board")
    return denied if denied is not None else _allow(action)


# --- evidence / mention / draft rules --------------------------------------


def _evidence_attach(action: str, actor: Actor, obj: Target,
                     stage: Stage) -> PermissionDecision:
    kind = _kind(actor)
    if kind == "human":
        return _allow(action)
    if kind != "role":
        return _forbid(
            action, NOT_BOUND, "only a bound role or a human can attach evidence")
    if not _bound(actor, obj, stage):
        return _forbid(
            action, NOT_BOUND,
            "role is not bound to the task/run/step this evidence belongs to")
    return _allow(action)


def _mention_mutation(action: str, actor: Actor, obj: Target,
                      stage: Stage) -> PermissionDecision:
    author = obj.author_role or obj.role_slug
    if _kind(actor) != "role" or not _same(actor.role, author):
        return _forbid(
            action, AUTHOR_REQUIRED,
            "only the mention author can edit or withdraw it")
    if not obj.live:
        return _conflict(
            action, MENTION_NOT_LIVE,
            "mention is no longer live; it cannot be edited or withdrawn")
    if _terminal(stage):
        return _conflict(
            action, TERMINAL_TASK,
            "task is terminal; mention is no longer live")
    return _allow(action)


def _mention_reply(action: str, actor: Actor, obj: Target,
                   stage: Stage) -> PermissionDecision:
    if _kind(actor) != "human":
        return _forbid(action, HUMAN_ONLY, "only a human can reply to a mention")
    if not obj.live:
        return _conflict(
            action, MENTION_NOT_LIVE, "mention is no longer live")
    return _allow(action)


def _draft_decide(action: str, actor: Actor, obj: Target,
                  stage: Stage) -> PermissionDecision:
    if _kind(actor) != "human":
        return _forbid(action, HUMAN_ONLY, "only a human can decide drafts")
    if obj.state in ("approved", "rejected"):
        return _conflict(
            action, STATE_CONFLICT,
            f"draft is already {obj.state}")
    return _allow(action)


# --- task / role rules ------------------------------------------------------


def _human_only(action: str, reason: str,
                stage_check: Callable[[Stage], bool] | None = None,
                stage_message: str = "task is not in a stage that allows this action",
                ) -> Callable[..., PermissionDecision]:
    def rule(action: str, actor: Actor, obj: Target,
             stage: Stage) -> PermissionDecision:
        if _kind(actor) != "human":
            return _forbid(action, HUMAN_ONLY, reason)
        if stage_check is not None and not stage_check(stage):
            return _conflict(action, STAGE_MISMATCH, stage_message)
        return _allow(action)

    return rule


def _task_cancel(action: str, actor: Actor, obj: Target,
                 stage: Stage) -> PermissionDecision:
    return _human_only(
        action, "only a human can cancel a task",
        lambda st: _text(st.task_status).lower() in ACTIVE_TASK_STATUSES,
        "task is already terminal",
    )(action, actor, obj, stage)


# --- routing table ----------------------------------------------------------

_RULES: dict[str, Callable[[str, Actor, Target, Stage], PermissionDecision]] = {
    # findings (H2 verbs + the board/create/submit producers they share)
    "finding.create": _finding_create,
    "finding.submit": _finding_submit,
    "finding.edit": _finding_edit,
    "finding.withdraw": _finding_withdraw,
    "finding.contest": _finding_contest,
    "finding.resubmit": _finding_resubmit,
    "finding.confirm": _finding_decide,
    "finding.false_positive": _finding_decide,
    "finding.request_changes": _finding_request_changes,
    "finding.delete": _finding_delete,
    "finding_board.write": _reviewer_only,
    "finding_board.complete": _finding_board_complete,
    # evidence
    "evidence.attach": _evidence_attach,
    # mentions (H8 consumes these; no endpoints here)
    "mention.edit": _mention_mutation,
    "mention.withdraw": _mention_mutation,
    "mention.reply": _mention_reply,
    # draft approval
    "draft.approve": _draft_decide,
    "draft.reject": _draft_decide,
    # task-level human-only boundaries
    "task.final_review": _human_only(
        "task.final_review", "only a human can perform final review",
        lambda st: _text(st.task_status).lower() == "in_review",
        "task is not awaiting final review"),
    "task.acceptance": _human_only(
        "task.acceptance", "only a human can approve acceptance",
        lambda st: _text(st.task_status).lower() in ACTIVE_TASK_STATUSES,
        "task is already terminal"),
    "task.cancel": _task_cancel,
    "task.reopen": _human_only(
        "task.reopen", "only a human can reopen a task",
        lambda st: _text(st.task_status).lower() == "closed",
        "task is not closed"),
    "task.delete": _human_only("task.delete", "only a human can delete a task"),
    "task.reassign": _human_only(
        "task.reassign", "cross-role reassignment is human-only"),
    # privilege escalation
    "role.expand": _human_only("role.expand", "role expansion is human-only"),
}


def can(actor: Actor | str | Mapping[str, Any], action: str,
        obj: Target | Mapping[str, Any] | None = None,
        stage: Stage | Mapping[str, Any] | None = None) -> PermissionDecision:
    """Return the permission decision for ``actor`` acting on ``obj``.

    ``action`` is a stable dotted code (see ``_RULES``). Unknown actions are a
    programming error, not a silent deny.
    """
    key = _text(action)
    rule = _RULES.get(key)
    if rule is None:
        raise ValueError(f"unknown permission action {action!r}")
    return rule(key, _coerce_actor(actor), _coerce_target(obj),
                _coerce_stage(stage))
