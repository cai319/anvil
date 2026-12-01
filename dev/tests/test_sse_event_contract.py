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


def test_topics_are_pinned():
    assert sse_events.SSE_EVENT_TOPICS == EXPECTED_TOPICS


def test_task_payload_documents_every_published_field():
    # These are the fields actually emitted by api/tasks.py, api/board.py,
    # api/workflow.py, api/findings.py, api/actions.py and api/memory.py.
    expected = {
        "id", "kind", "status", "deleted", "archived", "draft_id", "action",
        "finding_id", "planner", "by", "target", "role", "step", "action_id",
        "workflow_id", "round",
    }
    assert expected.issubset(set(sse_events.TaskEventPayload.model_fields))


def test_generated_frontend_module_is_in_sync():
    rendered = sse_events.render_frontend_ts()
    assert FRONTEND_PATH.read_text(encoding="utf-8") == rendered, (
        "frontend SSE contract drifted; run "
        "`python scripts/gen_sse_events.py` from dev/"
    )


def test_union_accepts_published_events():
    ev = sse_events.parse_event(
        {"topic": "task", "payload": {"id": "T-1", "kind": "plan", "planner": "cindy"},
         "at": "2026-01-01T00:00:00+00:00"}
    )
    assert ev.topic == "task"
    assert ev.payload.id == "T-1"

    tick = sse_events.parse_event({"topic": "tick", "payload": {}, "at": "x"})
    assert tick.topic == "tick"


def test_union_rejects_unknown_topics():
    with pytest.raises(ValueError):
        sse_events.parse_event(
            {"topic": "mystery", "payload": {}, "at": "x"})
