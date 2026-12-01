"""Sandbox job status literals live in one module.

The canonical cancellation spelling is ``canceled`` (one l). Replan used to
write ``cancelled`` (two l), which cleanup never collected because
``cleanup_orphans`` only selects canonical terminal statuses. This contract
keeps the write spelling in one place and keeps the legacy spelling available
for one-way normalization.
"""
from __future__ import annotations

from anvil.sandbox import job_status


def test_canonical_statuses_use_single_l_canceled():
    assert job_status.CANCELED == "canceled"
    assert "cancelled" not in job_status.ALL_JOB_STATUSES
    assert "canceled" in job_status.TERMINAL_JOB_STATUSES


def test_legacy_spelling_is_only_for_cleanup():
    assert job_status.LEGACY_CANCELLED == "cancelled"
    assert job_status.LEGACY_CANCELLED not in job_status.ACTIVE_JOB_STATUSES
    assert job_status.LEGACY_CANCELLED not in job_status.TERMINAL_JOB_STATUSES
    assert job_status.LEGACY_CANCELLED in job_status.CLEANUP_JOB_STATUSES


def test_active_statuses_are_the_cancellable_set():
    assert job_status.ACTIVE_JOB_STATUSES == (
        "queued", "waiting_approval", "running")


def test_sql_list_quotes_status_literals():
    assert job_status.sql_list(
        job_status.ACTIVE_JOB_STATUSES
    ) == "'queued','waiting_approval','running'"
