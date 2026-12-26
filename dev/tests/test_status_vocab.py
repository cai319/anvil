"""Ticket #169: backend is the single source of the shared status vocabularies.

The expected tuples below are the contract, copied from the DB column comments
and the public OpenAPI schema. They are intentionally written out in full here
(not recomputed from the implementation) so a vocabulary change has to update
the spec and its consumers deliberately.

The frontend generated module is checked in so the frontend can build without a
Python toolchain; this test keeps it in sync with the Python source.
"""
from __future__ import annotations

from typing import get_args

from anvil import schemas, status_vocab
from anvil import run_status
from anvil.status_vocab_gen import (
    AGENTCLI_PATH, FRONTEND_PATH, render_agentcli_py, render_frontend_ts,
)

EXPECTED_TASK_STATUSES = ("todo", "in_progress", "in_review", "done", "closed")

EXPECTED_RUN_STATUSES = (
    "created",
    "projecting",
    "running",
    "submitted",
    "reviewing",
    "suspended",
    "completed",
    "failed",
    "abandoned",
)

EXPECTED_WORKFLOW_STATUSES = ("running", "done", "terminated")

EXPECTED_WORKFLOW_STEP_STATUSES = (
    "pending",
    "running",
    "submitted",
    "approved",
    "rejected",
    "failed",
    "skipped",
)

# v1.8x Cycle / Split Plan 持久化状态（可执行性由 readiness 派生，不落库）。
EXPECTED_CYCLE_STATUSES = ("planned", "published", "rejected")
EXPECTED_SPLIT_PLAN_STATUSES = (
    "planned",
    "validated",
    "published",
    "rejected",
)

# task_role_claims.status（见 db.py 列注释）。
EXPECTED_CLAIM_STATUSES = ("pending", "working", "submitted", "released", "approved")

# 角色运行时进程状态（daemon / runtime_process / context_engine 写入）。
EXPECTED_ROLE_RUNTIME_STATUSES = ("starting", "idle", "busy", "dead")

# TaskRoleStateOut.state（services.role_state 推导，前端 roleStatus 展示）。
EXPECTED_TASK_ROLE_STATES = (
    "working",
    "busy_other_cycle",
    "closed",
    "done",
    "rework",
    "failed",
    "queued",
    "retry",
    "waiting_human",
    "not_involved",
    "released",
    "return_pending",
    "idle",
    "todo",
)

# sandbox_jobs.status（见 sandbox/job_status.py；规范取消拼写 canceled）。
EXPECTED_SANDBOX_JOB_STATUSES = (
    "queued",
    "waiting_approval",
    "running",
    "succeeded",
    "failed",
    "canceled",
    "rejected",
)

# background_jobs.status (#453 unified background jobs).
EXPECTED_BACKGROUND_JOB_STATUSES = (
    "queued",
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "canceled",
)
EXPECTED_TERMINAL_BACKGROUND_JOB_STATUSES = (
    "succeeded",
    "failed",
    "timed_out",
    "canceled",
)

# task_dispatches.status 派生视图（none 为无派遣默认值；cancelled 为历史拼写）。
EXPECTED_DISPATCH_STATUSES = (
    "none",
    "open",
    "return_ready",
    "returning",
    "returned",
    "no_return",
    "cancelled",
)

# Human mention lifecycle state exposed in timeline payloads (mention_state).
EXPECTED_MENTION_STATES = ("live", "answered", "superseded", "suppressed")

# H2: finding status vocabulary gains the terminal `withdrawn` state.
EXPECTED_FINDING_STATUSES = (
    "draft",
    "submitted",
    "confirmed",
    "false_positive",
    "changes_requested",
    "withdrawn",
)

# S5 (#315): inbox kinds are part of the shared vocabulary. The labels and
# buckets are the UI contract, pinned here independently of status_vocab.
EXPECTED_INBOX_KINDS = (
    "review",
    "delegation",
    "delegation_request",
    "mention",
    "notification",
    "draft",
    "lesson",
    "proposal",
    "gate",
    "decision",
    "action",
    "finding",
    "finding_board",
    "quality_review",
    "rsi_candidate",
    "runtime_proposal",
    "poc_job",
    "slice_decision",
    "governance_block",
    "blocker",
    "clarification",
)

EXPECTED_INBOX_KIND_META = {
    "review": ("评审", "decide"),
    "delegation": ("验收", "decide"),
    "delegation_request": ("待委派", "follow"),
    "mention": ("@我", "respond"),
    "notification": ("通知", "notice"),
    "draft": ("草案", "decide"),
    "lesson": ("经验", "decide"),
    "proposal": ("提案", "decide"),
    "gate": ("审核门", "decide"),
    "decision": ("决策", "decide"),
    "slice_decision": ("待决策", "decide"),
    "clarification": ("简报", "decide"),
    "action": ("操作", "decide"),
    "finding": ("问题板", "board"),
    "finding_board": ("问题板", "board"),
    "quality_review": ("决策与复核", "decide"),
    "governance_block": ("阻塞", "follow"),
    "blocker": ("阻塞升级", "follow"),
    "rsi_candidate": ("角色演化", "follow"),
    "runtime_proposal": ("运行时", "follow"),
    "poc_job": ("PoC", "decide"),
}


def test_backend_vocabulary_pins_the_contract():
    assert status_vocab.TASK_STATUSES == EXPECTED_TASK_STATUSES
    assert status_vocab.RUN_STATUSES == EXPECTED_RUN_STATUSES
    assert status_vocab.WORKFLOW_STATUSES == EXPECTED_WORKFLOW_STATUSES
    assert status_vocab.WORKFLOW_STEP_STATUSES == EXPECTED_WORKFLOW_STEP_STATUSES
    assert status_vocab.CYCLE_STATUSES == EXPECTED_CYCLE_STATUSES
    assert status_vocab.SPLIT_PLAN_STATUSES == EXPECTED_SPLIT_PLAN_STATUSES
    assert status_vocab.CLAIM_STATUSES == EXPECTED_CLAIM_STATUSES
    assert status_vocab.ROLE_RUNTIME_STATUSES == EXPECTED_ROLE_RUNTIME_STATUSES
    assert status_vocab.TASK_ROLE_STATES == EXPECTED_TASK_ROLE_STATES
    assert status_vocab.SANDBOX_JOB_STATUSES == EXPECTED_SANDBOX_JOB_STATUSES
    assert (status_vocab.BACKGROUND_JOB_STATUSES
            == EXPECTED_BACKGROUND_JOB_STATUSES)
    assert (status_vocab.TERMINAL_BACKGROUND_JOB_STATUSES
            == EXPECTED_TERMINAL_BACKGROUND_JOB_STATUSES)
    assert status_vocab.DISPATCH_STATUSES == EXPECTED_DISPATCH_STATUSES
    assert status_vocab.FINDING_STATUSES == EXPECTED_FINDING_STATUSES
    assert status_vocab.MENTION_STATES == EXPECTED_MENTION_STATES
    assert status_vocab.INBOX_KINDS == EXPECTED_INBOX_KINDS
    assert tuple(s.value for s in status_vocab.MentionState) == (
        EXPECTED_MENTION_STATES)
    assert tuple(k.value for k in status_vocab.InboxKind) == (
        EXPECTED_INBOX_KINDS)


def test_inbox_kind_metadata_pins_label_and_bucket():
    """S5: the per-kind label/bucket table lives in the backend vocabulary."""
    actual = {
        kind.value: (meta.label, meta.bucket.value)
        for kind, meta in status_vocab.INBOX_KIND_META.items()
    }
    assert actual == EXPECTED_INBOX_KIND_META
    assert set(status_vocab.INBOX_KIND_META) == set(status_vocab.InboxKind)
    assert set(status_vocab.INBOX_BUCKETS) == {
        "decide", "respond", "follow", "notice", "board"}


def test_findings_service_uses_the_single_source():
    from anvil.services import findings

    assert findings.STATUSES == EXPECTED_FINDING_STATUSES


def test_sandbox_job_status_module_derives_from_the_single_source():
    from anvil.sandbox import job_status

    assert job_status.ALL_JOB_STATUSES == EXPECTED_SANDBOX_JOB_STATUSES
    assert job_status.CANCELED == "canceled"
    assert job_status.LEGACY_CANCELLED not in job_status.ALL_JOB_STATUSES


def test_schemas_derive_their_enums_from_the_single_source():
    assert tuple(s.value for s in schemas.TaskStatus) == EXPECTED_TASK_STATUSES
    assert tuple(s.value for s in schemas.RunStatus) == EXPECTED_RUN_STATUSES
    assert (tuple(s.value for s in schemas.WorkflowStepStatus)
            == EXPECTED_WORKFLOW_STEP_STATUSES)
    assert schemas.TaskStatus is status_vocab.TaskStatus
    assert schemas.RunStatus is status_vocab.RunStatus
    assert schemas.WorkflowStepStatus is status_vocab.WorkflowStepStatus


def _literal_values(model, field: str) -> tuple[str, ...]:
    return get_args(model.model_fields[field].annotation)


def test_schemas_literals_derive_from_the_single_source():
    assert _literal_values(schemas.WorkflowOut, "status") == EXPECTED_WORKFLOW_STATUSES
    assert (_literal_values(schemas.TaskRoleClaimOut, "status")
            == EXPECTED_CLAIM_STATUSES)
    assert (_literal_values(schemas.RoleRuntimeStatusOut, "status")
            == EXPECTED_ROLE_RUNTIME_STATUSES)
    assert (_literal_values(schemas.TaskRoleStateOut, "state")
            == EXPECTED_TASK_ROLE_STATES)
    assert (_literal_values(schemas.FindingOut, "status")
            == EXPECTED_FINDING_STATUSES)


def test_run_status_categories_are_a_partition_of_the_vocabulary():
    assert run_status.ALL_RUN_STATUSES == EXPECTED_RUN_STATUSES
    assert set(run_status.ACTIVE_RUN_STATUSES) | set(
        run_status.TERMINAL_RUN_STATUSES) == set(EXPECTED_RUN_STATUSES)
    assert set(run_status.ACTIVE_RUN_STATUSES).isdisjoint(
        run_status.TERMINAL_RUN_STATUSES)
    assert set(run_status.EXECUTING_RUN_STATUSES) | set(
        run_status.REVIEW_RUN_STATUSES) | set(
        run_status.SUSPENDED_RUN_STATUSES) == set(run_status.ACTIVE_RUN_STATUSES)


def test_workflow_payload_reuses_the_shared_workflow_statuses():
    """Ticket #171 (contract): the legacy ``_WORKFLOW_STATUSES`` duplicate is
    gone and the payload normalizer validates against the single source."""
    from anvil import workflow_payload

    assert not hasattr(workflow_payload, "_WORKFLOW_STATUSES")
    assert workflow_payload.WORKFLOW_STATUSES is status_vocab.WORKFLOW_STATUSES


def test_generated_frontend_vocabulary_is_checked_in_and_current():
    generated = FRONTEND_PATH.read_text(encoding="utf-8")
    assert generated == render_frontend_ts(), (
        "frontend status vocabulary is stale; run "
        "`cd dev && .venv/bin/python scripts/gen_status_vocab.py`")
    for value in (
        EXPECTED_TASK_STATUSES
        + EXPECTED_RUN_STATUSES
        + EXPECTED_WORKFLOW_STATUSES
        + EXPECTED_WORKFLOW_STEP_STATUSES
        + EXPECTED_CYCLE_STATUSES
        + EXPECTED_SPLIT_PLAN_STATUSES
        + EXPECTED_CLAIM_STATUSES
        + EXPECTED_ROLE_RUNTIME_STATUSES
        + EXPECTED_TASK_ROLE_STATES
        + EXPECTED_SANDBOX_JOB_STATUSES
        + EXPECTED_BACKGROUND_JOB_STATUSES
        + EXPECTED_TERMINAL_BACKGROUND_JOB_STATUSES
        + EXPECTED_DISPATCH_STATUSES
        + EXPECTED_FINDING_STATUSES
        + EXPECTED_MENTION_STATES
        + EXPECTED_INBOX_KINDS
    ):
        assert f'"{value}"' in generated, value


def test_generated_frontend_inbox_kind_metadata_is_checked_in_and_current():
    generated = FRONTEND_PATH.read_text(encoding="utf-8")
    for kind, (label, bucket) in EXPECTED_INBOX_KIND_META.items():
        assert f'"label": "{label}"' in generated, kind
        assert f'"bucket": "{bucket}"' in generated, kind
        assert generated.count(f'"{kind}": {{') == 1, kind


def test_generated_agentcli_vocabulary_is_checked_in_and_current():
    generated = AGENTCLI_PATH.read_text(encoding="utf-8")
    assert generated == render_agentcli_py(), (
        "agentcli status vocabulary is stale; run "
        "`cd dev && .venv/bin/python scripts/gen_status_vocab.py`")
    from anvil_cli import job_cmds

    assert tuple(job_cmds.TERMINAL_BACKGROUND_JOB_STATUSES) == (
        EXPECTED_TERMINAL_BACKGROUND_JOB_STATUSES)
    assert "后台作业" in job_cmds.job_app.info.help
    assert "后台任务" not in job_cmds.job_app.info.help


def test_background_job_service_terminal_statuses_use_single_source():
    from anvil.services import background_jobs

    assert (tuple(background_jobs.TERMINAL_STATUSES)
            == EXPECTED_TERMINAL_BACKGROUND_JOB_STATUSES)
