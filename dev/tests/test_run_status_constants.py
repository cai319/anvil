"""T36: `anvil.run_status` is the only source of run-status sets.

The expand phase (T35) introduced `anvil.run_status` and left the legacy
declarations in `services.runs`, `services.clarification`, `services.role_state`,
`services.rsi`, `services.governance`, `services.tasks`, and
`services.workflow_common` in place, guarded by tests that they agreed. This
contract phase migrates every call site and deletes those duplicates, so a
reintroduced duplicate set is a regression.
"""
from __future__ import annotations

from anvil import run_status
from anvil.services import clarification, governance, role_state, rsi
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow_common


def test_active_matches_documented_categories():
    expected = ("created", "projecting", "running", "submitted", "reviewing", "suspended")
    assert run_status.ACTIVE_RUN_STATUSES == expected


def test_terminal_category():
    assert run_status.TERMINAL_RUN_STATUSES == ("completed", "failed", "abandoned")


def test_executing_category():
    assert run_status.EXECUTING_RUN_STATUSES == ("created", "projecting", "running")


def test_dispatchable_category():
    expected = ("created", "projecting", "running", "suspended")
    assert run_status.DISPATCHABLE_RUN_STATUSES == expected


def test_suspended_and_review_categories():
    assert run_status.SUSPENDED_RUN_STATUSES == ("suspended",)
    assert run_status.REVIEW_RUN_STATUSES == ("submitted", "reviewing")


def test_active_is_a_disjoint_partition_of_categories():
    executing = set(run_status.EXECUTING_RUN_STATUSES)
    review = set(run_status.REVIEW_RUN_STATUSES)
    suspended = set(run_status.SUSPENDED_RUN_STATUSES)
    assert executing.isdisjoint(review)
    assert executing.isdisjoint(suspended)
    assert review.isdisjoint(suspended)
    assert executing | review | suspended == set(run_status.ACTIVE_RUN_STATUSES)


def test_all_statuses_cover_the_nine_state_lifecycle():
    assert set(run_status.ALL_RUN_STATUSES) == {
        "created", "projecting", "running", "submitted", "reviewing", "suspended",
        "completed", "failed", "abandoned",
    }
    assert set(run_status.ACTIVE_RUN_STATUSES).isdisjoint(
        run_status.TERMINAL_RUN_STATUSES)


def test_sql_list_and_placeholders():
    assert run_status.sql_list(
        run_status.REVIEW_RUN_STATUSES) == "'submitted','reviewing'"
    assert run_status.sql_list(
        run_status.TERMINAL_RUN_STATUSES) == "'completed','failed','abandoned'"
    assert run_status.sql_placeholders(
        run_status.EXECUTING_RUN_STATUSES) == "?,?,?"


def test_sql_helpers_are_shared_not_duplicated():
    """A4: run_status and sandbox.job_status import the same helper module."""
    from anvil import sql_utils
    from anvil.sandbox import job_status

    assert run_status.sql_list is sql_utils.sql_list
    assert run_status.sql_placeholders is sql_utils.sql_placeholders
    assert job_status.sql_list is sql_utils.sql_list


def test_legacy_duplicate_declarations_are_removed():
    legacy = {
        runs_service: {"ACTIVE_RUN_STATUSES", "TERMINAL_RUN_STATUSES",
                       "DISPATCHABLE_RUN_STATUSES"},
        clarification: {"ACTIVE_RUN_STATUSES", "THINKING_RUN_STATUSES"},
        role_state: {"ACTIVE_RUN_STATUSES"},
        rsi: {"ACTIVE_RUN_STATUSES"},
        governance: {"CONCURRENCY_RUN_STATUSES"},
        tasks_service: {"_EXECUTING_RUN_STATUSES"},
        workflow_common: {"RUN_ACTIVE"},
    }
    for module, names in legacy.items():
        for name in names:
            assert not hasattr(module, name), (
                f"{module.__name__}.{name} duplicates anvil.run_status")
