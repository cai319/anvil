"""Shared SQL fragment helpers for status list literals.

Status vocabularies live in ``anvil.status_vocab``; several modules need to
embed a fixed status list in an inline ``IN (...)`` clause. Keeping the
formatting in one place avoids the copy/paste variants that previously drifted
between ``run_status`` and ``sandbox.job_status``.
"""
from __future__ import annotations

from typing import Iterable


def sql_list(statuses: Iterable[str]) -> str:
    """Quoted, comma-separated literals for an inline ``status IN (...)`` clause."""
    return ",".join(f"'{status}'" for status in statuses)


def sql_placeholders(statuses: Iterable[str]) -> str:
    """Comma-separated ``?`` placeholders for a parameterized ``IN (...)`` clause."""
    return ",".join("?" for _ in statuses)
