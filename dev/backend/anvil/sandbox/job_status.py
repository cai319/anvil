"""Single source of truth for sandbox job status literals.

The canonical values are declared once in ``anvil.status_vocab.SandboxJobStatus``
and re-exported here as module constants for the sandbox service's inline SQL.
The canonical cancellation spelling is ``canceled`` (one l). Replan used to write
``cancelled`` (two l) without ``finished_at``; ``cleanup_orphans`` only selects
canonical terminal statuses, so those jobs were never collected.

``LEGACY_CANCELLED`` exists only so the one-way normalization in
``services.sandbox`` can find and rewrite historical rows. New writes must use
``CANCELED``.
"""
from __future__ import annotations

from ..sql_utils import sql_list
from ..status_vocab import SANDBOX_JOB_STATUSES, SandboxJobStatus

QUEUED = SandboxJobStatus.queued.value
WAITING_APPROVAL = SandboxJobStatus.waiting_approval.value
RUNNING = SandboxJobStatus.running.value
SUCCEEDED = SandboxJobStatus.succeeded.value
FAILED = SandboxJobStatus.failed.value
CANCELED = SandboxJobStatus.canceled.value
REJECTED = SandboxJobStatus.rejected.value

# Historical double-l spelling written by replan before normalization.
LEGACY_CANCELLED = "cancelled"

# Jobs that may still own a directory/process and can be cancelled.
ACTIVE_JOB_STATUSES = (QUEUED, WAITING_APPROVAL, RUNNING)
# Canonical terminal states eligible for retention cleanup.
TERMINAL_JOB_STATUSES = (SUCCEEDED, FAILED, CANCELED, REJECTED)
# One-way normalization target for cleanup: canonical plus legacy spelling.
CLEANUP_JOB_STATUSES = TERMINAL_JOB_STATUSES + (LEGACY_CANCELLED,)
# Full canonical lifecycle (legacy spelling excluded).
ALL_JOB_STATUSES = SANDBOX_JOB_STATUSES

# ``sql_list`` is shared with run_status via ``anvil.sql_utils``.
