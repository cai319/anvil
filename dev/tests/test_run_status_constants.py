"""T35: single source of run-status constants (expand phase).

Legacy declarations still live in several services; T36 migrates call sites to
`anvil.run_status`. Until then this test guards that the new source agrees with
those existing declarations and with the documented status categories, so the
migration is behavior-preserving.
"""
from __future__ import annotations

from anvil import run_status
from anvil.services import clarification, governance, role_state, rsi
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service


def test_active_matches_every_legacy_declaration():
    expected = ("created", "projecting", "running", "submitted", "reviewing", "suspended")
    assert run_status.ACTIVE_RUN_STATUSES == expected
    assert run_status.ACTIVE_RUN_STATUSES == runs_service.ACTIVE_RUN_STATUSES
    assert run_status.ACTIVE_RUN_STATUSES == clarification.ACTIVE_RUN_STATUSES
    assert run_status.ACTIVE_RUN_STATUSES == role_state.ACTIVE_RUN_STATUSES
    assert run_status.ACTIVE_RUN_STATUSES == rsi.ACTIVE_RUN_STATUSES


def test_terminal_matches_legacy_declaration():
    expected = ("completed", "failed", "abandoned")
    assert run_status.TERMINAL_RUN_STATUSES == expected
    assert run_status.TERMINAL_RUN_STATUSES == runs_service.TERMINAL_RUN_STATUSES


def test_executing_matches_legacy_declarations():
    expected = ("created", "projecting", "running")
    assert run_status.EXECUTING_RUN_STATUSES == expected
    assert run_status.EXECUTING_RUN_STATUSES == governance.CONCURRENCY_RUN_STATUSES
    assert run_status.EXECUTING_RUN_STATUSES == clarification.THINKING_RUN_STATUSES
    assert run_status.EXECUTING_RUN_STATUSES == tasks_service._EXECUTING_RUN_STATUSES


def test_dispatchable_matches_legacy_declaration():
    expected = ("created", "projecting", "running", "suspended")
    assert run_status.DISPATCHABLE_RUN_STATUSES == expected
    assert run_status.DISPATCHABLE_RUN_STATUSES == runs_service.DISPATCHABLE_RUN_STATUSES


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
