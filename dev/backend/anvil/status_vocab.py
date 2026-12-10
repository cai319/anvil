"""Single source of the status vocabularies shared by backend and frontend.

Ticket #169 (expand phase). Every status string the API exposes is declared
here exactly once. ``anvil.schemas`` derives its Pydantic enums / ``Literal``
fields from these constants, and ``anvil.status_vocab_gen`` renders the checked
in frontend enums (``dev/frontend/src/generated/statusVocabulary.ts``).

This module must stay dependency-free (stdlib only) so the generator can run
without importing the FastAPI/pydantic application.
"""
from __future__ import annotations

from enum import Enum

# ---- enums (the wire vocabulary) -----------------------------------------


class TaskStatus(str, Enum):
    todo = "todo"
    in_progress = "in_progress"
    in_review = "in_review"
    done = "done"
    closed = "closed"


class RunStatus(str, Enum):
    created = "created"
    projecting = "projecting"
    running = "running"
    submitted = "submitted"
    reviewing = "reviewing"
    suspended = "suspended"
    completed = "completed"
    failed = "failed"
    abandoned = "abandoned"


class WorkflowStatus(str, Enum):
    running = "running"
    done = "done"
    terminated = "terminated"


class WorkflowStepStatus(str, Enum):
    """workflow_steps.status（见 db.py 列注释）。

    ``rejected`` 仅为历史打回态保留读兼容，新写入不再产生。
    """

    pending = "pending"
    running = "running"
    submitted = "submitted"
    approved = "approved"
    rejected = "rejected"
    failed = "failed"
    skipped = "skipped"


#: Step/Slice statuses that count as done for progress, aggregation and
#: readiness. ``skipped`` is a deliberate completion, not an omission.
STEP_DONE_STATUSES: tuple[str, ...] = (
    WorkflowStepStatus.approved.value,
    WorkflowStepStatus.skipped.value,
)


class ClaimStatus(str, Enum):
    """task_role_claims.status（见 db.py 列注释）。"""

    pending = "pending"
    working = "working"
    submitted = "submitted"
    released = "released"
    approved = "approved"


class RoleRuntimeStatus(str, Enum):
    """角色运行时进程状态（daemon / runtime_process / context_engine 写入）。"""

    starting = "starting"
    idle = "idle"
    busy = "busy"
    dead = "dead"


class TaskRoleState(str, Enum):
    """任务内角色状态（services.role_state 推导，前端 roleStatus 展示）。"""

    working = "working"
    closed = "closed"
    done = "done"
    rework = "rework"
    failed = "failed"
    queued = "queued"
    retry = "retry"
    waiting_human = "waiting_human"
    not_involved = "not_involved"
    released = "released"
    return_pending = "return_pending"
    idle = "idle"
    todo = "todo"


class SandboxJobStatus(str, Enum):
    """sandbox_jobs.status（见 ``anvil.sandbox.job_status``）。

    规范取消拼写是 ``canceled``（单 l）；历史双 l 值仅用于清理归一，不在公开
    词表内。
    """

    queued = "queued"
    waiting_approval = "waiting_approval"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    canceled = "canceled"
    rejected = "rejected"


class DispatchStatus(str, Enum):
    """task_dispatches.status 的派生视图（``_attach_dispatch_status``）。

    ``none`` 表示没有派遣记录的派生默认值；``cancelled`` 是历史取消拼写，
    仍可能出现在旧行和公开的 ``dispatch_status`` 字段中。
    """

    none = "none"
    open = "open"
    return_ready = "return_ready"
    returning = "returning"
    returned = "returned"
    no_return = "no_return"
    cancelled = "cancelled"


class FindingStatus(str, Enum):
    """task_findings.status（H2 adds the terminal ``withdrawn`` state）。

    ``withdrawn`` is author-retraction before a human disposition: retained for
    history but excluded from board totals, gating, S7 and final review.
    """

    draft = "draft"
    submitted = "submitted"
    confirmed = "confirmed"
    false_positive = "false_positive"
    changes_requested = "changes_requested"
    withdrawn = "withdrawn"


class MentionState(str, Enum):
    """``@human`` 提醒的生命周期状态（timeline payload 的 ``mention_state``）。

    由 ``services.mention_lifecycle`` 解析；带 ``decision_id`` 的决策提及归
    ADR-0008 的状态机，不产生本字段。成员名沿用 lifecycle 模块既有的
    ``MentionState.LIVE`` 等写法，字符串值才是 API 契约。
    """

    LIVE = "live"
    ANSWERED = "answered"
    SUPERSEDED = "superseded"
    SUPPRESSED = "suppressed"


# ---- ordered tuples (stable for codegen and tests) -----------------------

TASK_STATUSES: tuple[str, ...] = tuple(status.value for status in TaskStatus)
RUN_STATUSES: tuple[str, ...] = tuple(status.value for status in RunStatus)
WORKFLOW_STATUSES: tuple[str, ...] = tuple(status.value for status in WorkflowStatus)
WORKFLOW_STEP_STATUSES: tuple[str, ...] = tuple(
    status.value for status in WorkflowStepStatus)
CLAIM_STATUSES: tuple[str, ...] = tuple(status.value for status in ClaimStatus)
ROLE_RUNTIME_STATUSES: tuple[str, ...] = tuple(
    status.value for status in RoleRuntimeStatus)
TASK_ROLE_STATES: tuple[str, ...] = tuple(state.value for state in TaskRoleState)
SANDBOX_JOB_STATUSES: tuple[str, ...] = tuple(
    status.value for status in SandboxJobStatus)
DISPATCH_STATUSES: tuple[str, ...] = tuple(
    status.value for status in DispatchStatus)
FINDING_STATUSES: tuple[str, ...] = tuple(
    status.value for status in FindingStatus)
MENTION_STATES: tuple[str, ...] = tuple(
    state.value for state in MentionState)
