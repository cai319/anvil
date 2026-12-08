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
from anvil.status_vocab_gen import FRONTEND_PATH, render_frontend_ts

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

# task_role_claims.status（见 db.py 列注释）。
EXPECTED_CLAIM_STATUSES = ("pending", "working", "submitted", "released", "approved")

# 角色运行时进程状态（daemon / runtime_process / context_engine 写入）。
EXPECTED_ROLE_RUNTIME_STATUSES = ("starting", "idle", "busy", "dead")

# TaskRoleStateOut.state（services.role_state 推导，前端 roleStatus 展示）。
EXPECTED_TASK_ROLE_STATES = (
    "working",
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


def test_backend_vocabulary_pins_the_contract():
    assert status_vocab.TASK_STATUSES == EXPECTED_TASK_STATUSES
    assert status_vocab.RUN_STATUSES == EXPECTED_RUN_STATUSES
    assert status_vocab.WORKFLOW_STATUSES == EXPECTED_WORKFLOW_STATUSES
    assert status_vocab.WORKFLOW_STEP_STATUSES == EXPECTED_WORKFLOW_STEP_STATUSES
    assert status_vocab.CLAIM_STATUSES == EXPECTED_CLAIM_STATUSES
    assert status_vocab.ROLE_RUNTIME_STATUSES == EXPECTED_ROLE_RUNTIME_STATUSES
    assert status_vocab.TASK_ROLE_STATES == EXPECTED_TASK_ROLE_STATES
    assert status_vocab.SANDBOX_JOB_STATUSES == EXPECTED_SANDBOX_JOB_STATUSES
    assert status_vocab.DISPATCH_STATUSES == EXPECTED_DISPATCH_STATUSES
    assert status_vocab.FINDING_STATUSES == EXPECTED_FINDING_STATUSES
    assert status_vocab.MENTION_STATES == EXPECTED_MENTION_STATES
    assert tuple(s.value for s in status_vocab.MentionState) == (
        EXPECTED_MENTION_STATES)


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
        + EXPECTED_CLAIM_STATUSES
        + EXPECTED_ROLE_RUNTIME_STATUSES
        + EXPECTED_TASK_ROLE_STATES
        + EXPECTED_SANDBOX_JOB_STATUSES
        + EXPECTED_DISPATCH_STATUSES
        + EXPECTED_FINDING_STATUSES
        + EXPECTED_MENTION_STATES
    ):
        assert f'"{value}"' in generated, value
