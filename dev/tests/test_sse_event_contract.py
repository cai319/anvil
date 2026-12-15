"""Ticket #172: SSE events have a single-source discriminated union contract.

The event stream is a public (internal-facing but stable) contract. Its topics
and payload fields used to be an untyped ``dict`` shared between the Python
publisher and the TypeScript client. This test pins the contract in one place:

- the Python union is the source of truth for topics and payload fields;
- the checked-in frontend module is generated from it, so drift fails here;
- a real published event validates against the union.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from anvil import sse_events

FRONTEND_PATH = (
    Path(__file__).resolve().parents[1]
    / "frontend"
    / "src"
    / "api"
    / "sseEvents.generated.ts"
)


EXPECTED_TOPICS = ("connected", "tick", "task", "proposal")
EXPECTED_COORDINATES = {
    "task_id", "workflow_id", "loop_item_id", "cycle_id", "slice_id",
    "run_id", "attempt_id",
}


def test_topics_are_pinned():
    assert sse_events.SSE_EVENT_TOPICS == EXPECTED_TOPICS


def test_task_payload_documents_every_published_field():
    # These are the fields actually emitted by api/tasks.py, api/board.py,
    # api/workflow.py, api/findings.py, api/actions.py and api/memory.py.
    expected = {
        "id", "kind", "status", "deleted", "archived", "draft_id", "action",
        "finding_id", "planner", "by", "target", "role", "action_id",
        "workflow_id", "round", "version",
    }
    assert expected.issubset(set(sse_events.TaskEventPayload.model_fields))


def test_payload_documents_canonical_coordinates():
    # v1.8x #231: slice/cycle/loop/attempt coordinates are part of the
    # published payload (inherited from ``SsePayload``).
    for model in (sse_events.ConnectedPayload, sse_events.TickPayload,
                  sse_events.TaskEventPayload, sse_events.ProposalEventPayload):
        assert EXPECTED_COORDINATES.issubset(set(model.model_fields)), model


def test_execution_payload_has_no_legacy_step_or_slice_key():
    # ``step`` (the old execution alias) is replaced by ``slice_id``; the
    # legacy ``slice_key`` never appears on the SSE surface.
    fields = set(sse_events.TaskEventPayload.model_fields)
    assert "step" not in fields
    assert "slice_key" not in fields
    assert "step_id" not in fields
    assert "slice_id" in fields


def test_envelope_carries_event_schema_version():
    assert sse_events.EVENT_SCHEMA_VERSION == 2
    for event_model in (sse_events.ConnectedEvent, sse_events.TickEvent,
                        sse_events.TaskEvent, sse_events.ProposalEvent):
        assert "event_schema_version" in event_model.model_fields


def test_generated_frontend_module_is_in_sync():
    rendered = sse_events.render_frontend_ts()
    assert FRONTEND_PATH.read_text(encoding="utf-8") == rendered, (
        "frontend SSE contract drifted; run "
        "`python scripts/gen_sse_events.py` from dev/"
    )
    generated = FRONTEND_PATH.read_text(encoding="utf-8")
    assert "slice_id" in generated and "attempt_id" in generated
    assert "step?:" not in generated
    assert "event_schema_version: number" in generated


def test_union_accepts_published_events():
    ev = sse_events.parse_event(
        {"topic": "task", "payload": {
            "id": "T-1", "kind": "plan", "planner": "cindy",
            "workflow_id": "W-1", "slice_id": "S-1", "cycle_id": "C-1",
            "loop_item_id": "L-1"},
         "at": "2026-01-01T00:00:00+00:00"}
    )
    assert ev.topic == "task"
    assert ev.payload.id == "T-1"
    assert ev.payload.slice_id == "S-1"
    assert ev.payload.cycle_id == "C-1"
    assert ev.payload.loop_item_id == "L-1"
    # A legacy envelope without an explicit version validates as v2.
    assert ev.event_schema_version == 2

    tick = sse_events.parse_event({"topic": "tick", "payload": {}, "at": "x"})
    assert tick.topic == "tick"


def test_union_rejects_unknown_topics():
    with pytest.raises(ValueError):
        sse_events.parse_event(
            {"topic": "mystery", "payload": {}, "at": "x"})
