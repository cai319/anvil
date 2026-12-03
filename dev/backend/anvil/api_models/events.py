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
    """Canonical published event row (v1.8x #231).

    Execution events carry ``slice_id``/``cycle_id``/``loop_item_id``/
    ``attempt_id`` and never ``step_id``/``slice_key``. ``step_id`` is only
    present for definition-surface events.
    """

    id: int | str
    ts: str | None = None
    event_type: str | None = None
    event_schema_version: int = 2
    task_id: str | None = None
    workflow_id: str | None = None
    execution_no: int | None = None
    run_id: str | None = None
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    attempt_id: str | None = None
    # Definition-only coordinate; absent on execution events.
    step_id: str | None = None
    actor_type: str | None = None
    actor: str | None = None
    causation_id: int | None = None
    correlation_id: str | None = None
    source: str | None = None
    source_id: int | None = None
    payload: dict | None = None
