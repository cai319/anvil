"""Single source of truth for sandbox job status literals.

The canonical cancellation spelling is ``canceled`` (one l). Replan used to
write ``cancelled`` (two l) without ``finished_at``; ``cleanup_orphans`` only
selects canonical terminal statuses, so those jobs were never collected.

``LEGACY_CANCELLED`` exists only so the one-way normalization in
``services.sandbox`` can find and rewrite historical rows. New writes must use
``CANCELED``.
"""
from __future__ import annotations

from typing import Iterable

QUEUED = "queued"
WAITING_APPROVAL = "waiting_approval"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELED = "canceled"
REJECTED = "rejected"

# Historical double-l spelling written by replan before normalization.
LEGACY_CANCELLED = "cancelled"

# Jobs that may still own a directory/process and can be cancelled.
ACTIVE_JOB_STATUSES = (QUEUED, WAITING_APPROVAL, RUNNING)
# Canonical terminal states eligible for retention cleanup.
TERMINAL_JOB_STATUSES = (SUCCEEDED, FAILED, CANCELED, REJECTED)
# One-way normalization target for cleanup: canonical plus legacy spelling.
CLEANUP_JOB_STATUSES = TERMINAL_JOB_STATUSES + (LEGACY_CANCELLED,)
# Full canonical lifecycle (legacy spelling excluded).
ALL_JOB_STATUSES = ACTIVE_JOB_STATUSES + TERMINAL_JOB_STATUSES


def sql_list(statuses: Iterable[str] = ALL_JOB_STATUSES) -> str:
    """Quoted, comma-separated literals for an inline ``status IN (...)`` clause."""
    return ",".join(f"'{status}'" for status in statuses)
