"""Event stream and ledger response models."""
from __future__ import annotations

from .base import ApiModel


class EventsStatsOut(ApiModel):
    subscribers: int = 0
    queue_depth: int = 0
    capacity: int = 0
    dropped: int = 0
    coalesced: int = 0
    published: int = 0


class EventLedgerRowOut(ApiModel):
    id: int | str
    task_id: str | None = None
    workflow_id: str | None = None
    event_type: str | None = None
    payload: dict | None = None
    created_at: str | None = None
