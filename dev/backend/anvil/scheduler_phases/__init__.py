"""Shared helpers for scheduler phase domains (#191).

Phase modules inherit from ``Scheduler`` through mixins; code in any mixin can
call the core helpers (``self._pump``, ``self._get_daemon``, ...) defined in
``anvil.scheduler``. This module only holds helpers used by more than one
domain, so the split does not change behaviour.
"""
from __future__ import annotations

import logging

from .. import config
from ..services.durable_recovery import SEMANTIC_FAILURE_CLASSES
from ..services.failure_taxonomy import (
    NON_RETRYABLE_FAILURE_CLASSES, PROVIDER_LIMIT_FAILURE_CLASSES)
from ..util import seconds_since

logger = logging.getLogger("anvil.scheduler")


def elapsed_seconds(started_at: str | None) -> float:
    elapsed = seconds_since(started_at)
    return elapsed if elapsed is not None else 0.0


class RecoveryHelpersMixin:
    """Recovery policy shared by restart recovery and failed-run recovery."""

    _RUN_NON_RETRYABLE = {
        "human_rejected", "cancelled", "canceled", "out_of_scope",
        "permission_denied", "spec_error", "contract_violation",
        "governance_denied", "abandoned_by_user",
        # #301: provider quota/rate-limit cannot recover in this window.
        *PROVIDER_LIMIT_FAILURE_CLASSES,
        # #369: a per-Run token budget breach waits for a human decision.
        *NON_RETRYABLE_FAILURE_CLASSES,
        # #470: unified semantic stops (spec/contract/permission/rework/...).
        *SEMANTIC_FAILURE_CLASSES,
    }

    @staticmethod
    def _run_recovery_backoff(attempt: int) -> float:
        base = max(1.0, float(config.AUTO_RECOVER_BACKOFF_SECONDS))
        cap = max(base, float(config.AUTO_RECOVER_MAX_BACKOFF_SECONDS))
        return min(cap, base * (2 ** max(0, int(attempt) - 1)))
