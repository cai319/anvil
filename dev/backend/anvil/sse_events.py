"""SSE event contract (ticket #172).

The event stream carries a small, stable set of topics. Historically the client
typed both the envelope and the payload as an untyped ``Record<string, unknown>``
(and the backend used ``dict``), so neither side could narrow on the topic.

This module is the single source of truth:

- ``AnvilEvent`` is a Pydantic **discriminated union** keyed on ``topic``;
- each topic has a typed payload model (extra keys are allowed because the
  payload is a refresh signal, not a full resource representation);
- :func:`render_frontend_ts` emits the matching TypeScript discriminated union,
  checked in and verified by ``tests/test_sse_event_contract.py``.

The publisher is intentionally *not* made strict: emitting a new topic must not
fail at runtime before clients ship. The contract test instead pins the topics
and payload fields so additions are deliberate.
"""
from __future__ import annotations

import types
from typing import Annotated, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .event_catalog import EVENT_SCHEMA_VERSION

SSE_EVENT_TOPICS = ("connected", "tick", "task", "proposal")


class SsePayload(BaseModel):
    """Payload base: canonical coordinates plus documented per-topic fields.

    The v1.8x contract (#231) publishes explicit coordinates on every event
    that has them. ``slice_id``/``cycle_id``/``loop_item_id`` replace the
    legacy ``step``/``slice_key``; ``attempt_id`` is run metadata, never a
    Context Address component. Extra keys still pass through because the
    payload is a refresh signal, not a full resource representation.
    """

    model_config = ConfigDict(extra="allow")

    task_id: str | None = None
    workflow_id: str | None = None
    loop_item_id: str | None = None
    cycle_id: str | None = None
    slice_id: str | None = None
    run_id: str | None = None
    attempt_id: str | None = None


class ConnectedPayload(SsePayload):
    """Handshake sent first on every (re)connect."""

    stalled_phase: str | None = None


class TickPayload(SsePayload):
    """Scheduler heartbeat; consumers treat it as a coarse refresh signal."""

    stalled_phase: str | None = None


class TaskEventPayload(SsePayload):
    """Task-scoped change signal. ``kind`` identifies the sub-event."""

    id: str | None = None
    kind: str | None = None
    status: str | None = None
    deleted: bool | None = None
    archived: bool | None = None
    draft_id: str | None = None
    action: str | None = None
    finding_id: str | None = None
    planner: str | None = None
    by: str | None = None
    target: str | None = None
    role: str | None = None
    action_id: str | None = None
    round: int | None = None
    # Per-event task revision stamp emitted by ``publish_task`` (#450);
    # clients match ``task_id`` + newer ``version`` exactly.
    version: str | int | None = None


class ProposalEventPayload(SsePayload):
    """Human-review proposals (lessons / runtime proposals)."""

    id: str | None = None
    kind: str | None = None
    status: str | None = None


class _Envelope(BaseModel):
    """Common SSE envelope; the schema version names the event contract."""

    event_schema_version: int = EVENT_SCHEMA_VERSION
    at: str


class ConnectedEvent(_Envelope):
    topic: Literal["connected"]
    payload: ConnectedPayload = Field(default_factory=ConnectedPayload)


class TickEvent(_Envelope):
    topic: Literal["tick"]
    payload: TickPayload = Field(default_factory=TickPayload)


class TaskEvent(_Envelope):
    topic: Literal["task"]
    payload: TaskEventPayload = Field(default_factory=TaskEventPayload)


class ProposalEvent(_Envelope):
    topic: Literal["proposal"]
    payload: ProposalEventPayload = Field(default_factory=ProposalEventPayload)


AnvilEvent = Annotated[
    Union[ConnectedEvent, TickEvent, TaskEvent, ProposalEvent],
    Field(discriminator="topic"),
]

_EVENT_ADAPTER = TypeAdapter(AnvilEvent)

_PAYLOAD_MODELS = {
    "connected": ConnectedPayload,
    "tick": TickPayload,
    "task": TaskEventPayload,
    "proposal": ProposalEventPayload,
}

_EVENT_MODELS = {
    "connected": ConnectedEvent,
    "tick": TickEvent,
    "task": TaskEvent,
    "proposal": ProposalEvent,
}


def parse_event(value: object) -> Union[
        ConnectedEvent, TickEvent, TaskEvent, ProposalEvent]:
    """Validate a raw JSON event against the discriminated union.

    Raises ``ValueError`` for an unknown topic or a malformed envelope so the
    client can drop junk frames instead of leaking unchecked payloads.
    """
    try:
        return _EVENT_ADAPTER.validate_python(value)
    except ValidationError as exc:  # normalize for callers that don't import pydantic
        raise ValueError(str(exc)) from exc


# ---- TypeScript generation ------------------------------------------------

_TS_TYPES: dict[type, str] = {
    str: "string",
    int: "number",
    float: "number",
    bool: "boolean",
}


def _ts_type(annotation: object) -> str:
    """Render the small annotation surface used by the payload models."""
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, types.UnionType):  # ``X | None``
        rendered = [_ts_type(arg) for arg in args if arg is not type(None)]
        if len(rendered) == 1:
            return f"{rendered[0]} | null"
        return " | ".join(rendered)
    if annotation in _TS_TYPES:
        return _TS_TYPES[annotation]
    if annotation is dict or origin is dict:
        return "Record<string, unknown>"
    if annotation is list or origin is list:
        inner = _ts_type(args[0]) if args else "unknown"
        return f"{inner}[]"
    return "unknown"


def _render_payload(name: str, model: type[SsePayload]) -> str:
    lines = [f"export interface {name} {{"]
    for field_name, field in model.model_fields.items():
        lines.append(f"  {field_name}?: {_ts_type(field.annotation)};")
    lines.append("  [key: string]: unknown;")
    lines.append("}")
    return "\n".join(lines)


def render_frontend_ts() -> str:
    topic_union = " | ".join(f'"{topic}"' for topic in SSE_EVENT_TOPICS)
    chunks = [
        "// Generated by scripts/gen_sse_events.py — do not edit by hand.",
        "// Source: dev/backend/anvil/sse_events.py (SSE discriminated union).",
        "",
        f"export type SseTopic = {topic_union};",
        "",
        f"export const EVENT_SCHEMA_VERSION = {EVENT_SCHEMA_VERSION};",
        "",
    ]
    for topic in SSE_EVENT_TOPICS:
        chunks.append(_render_payload(
            f"{_EVENT_MODELS[topic].__name__.removesuffix('Event')}Payload",
            _PAYLOAD_MODELS[topic],
        ))
        chunks.append("")
    members = [
        f'  | {{ topic: "{topic}"; '
        f"payload: {_EVENT_MODELS[topic].__name__.removesuffix('Event')}Payload; "
        f"event_schema_version: number; at: string }}"
        for topic in SSE_EVENT_TOPICS
    ]
    chunks.append("export type AnvilEvent =")
    chunks.append("\n".join(members) + ";")
    chunks.append("")
    return "\n".join(chunks)


def main() -> int:  # pragma: no cover - thin CLI wrapper
    from pathlib import Path

    target = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "api"
        / "sseEvents.generated.ts"
    )
    target.write_text(render_frontend_ts(), encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
