"""Machine-readable event catalog for the v1.8x event contract (#231).

This module is the single source of truth for *published* event types. Every
event type declares:

- a **surface** (``execution`` / ``definition`` / ``planning`` / ``message`` /
  ``reply`` / ``evidence`` / ``context`` / ``admin``);
- the coordinates it must carry and the coordinates it may carry;
- the coordinates it must **not** carry (``step_id``/``slice_key`` on execution
  events; slice/cycle/loop/attempt on definition events);
- a JSON-schema-like payload schema.

The catalog is published as ``dev/contracts/event_catalog.json`` by
``scripts/gen_event_catalog.py`` and checked for drift by
``tests/test_event_catalog_contract.py``.

Rules (spec §4.3, §4.12, Appendix D/E):

- ``event_schema_version`` is ``2`` for every event on the new surface.
- A stable Context Address is ``(task_id, workflow_id, loop_item_id, cycle_id,
  slice_id, stage)``; ``attempt_id`` is run metadata and never part of the
  address or a slot key.
- Execution events carry ``slice_id`` (and ``cycle_id``/``loop_item_id`` when
  the Slice lives in a cycle). They never carry ``step_id`` or ``slice_key``.
- Definition events may carry ``step_id`` (definition node) but no physical
  execution coordinates.
- Legacy DB columns may remain during the expand phase; this catalog only
  governs the published surface.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

EVENT_SCHEMA_VERSION = 2
CATALOG_VERSION = 1

#: Canonical coordinate fields. ``attempt_id`` is run/attempt metadata.
COORDINATE_FIELDS = (
    "task_id",
    "workflow_id",
    "loop_item_id",
    "cycle_id",
    "slice_id",
    "logical_step_id",
    "run_id",
    "attempt_id",
)

#: Keys that must never appear on the published surface for the given surface.
EXECUTION_FORBIDDEN_PAYLOAD = ("step_id", "slice_key")
DEFINITION_FORBIDDEN_COORDINATES = (
    "slice_id", "cycle_id", "loop_item_id", "attempt_id")
LEGACY_PAYLOAD_KEYS = ("slice_key",)

_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


class EventContractError(ValueError):
    """A published event violates the catalog contract."""


@dataclass(frozen=True)
class EventSpec:
    """One event type (or ``prefix.*`` family) in the catalog."""

    name: str
    surface: str
    description: str = ""
    payload: Mapping[str, str] = field(default_factory=dict)
    required_payload: tuple[str, ...] = ()
    required_coordinates: tuple[str, ...] = ()
    optional_coordinates: tuple[str, ...] = ()
    additional_payload: bool = True
    family: bool = False

    def forbidden_payload(self) -> tuple[str, ...]:
        forbidden = list(LEGACY_PAYLOAD_KEYS)
        if self.surface == "execution":
            forbidden.extend(EXECUTION_FORBIDDEN_PAYLOAD)
        # Keep order stable and unique.
        return tuple(dict.fromkeys(forbidden))

    def forbidden_coordinates(self) -> tuple[str, ...]:
        if self.surface == "definition":
            return DEFINITION_FORBIDDEN_COORDINATES
        return ()

    def payload_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                name: {"type": kind}
                for name, kind in self.payload.items()
            },
            "required": list(self.required_payload),
            "additionalProperties": bool(self.additional_payload),
        }

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "surface": self.surface,
            "description": self.description,
            "required_coordinates": list(self.required_coordinates),
            "optional_coordinates": list(self.optional_coordinates),
            "forbidden_coordinates": list(self.forbidden_coordinates()),
            "forbidden_payload": list(self.forbidden_payload()),
            "payload_schema": self.payload_schema(),
        }


# ---------------------------------------------------------------------------
# Surfaces and coordinate defaults
# ---------------------------------------------------------------------------

SURFACES = (
    "execution",
    "definition",
    "planning",
    "message",
    "reply",
    "evidence",
    "context",
    "admin",
)

_DEFAULT_COORDINATES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # surface: (required, optional)
    "execution": (("task_id", "workflow_id", "slice_id"),
                  ("loop_item_id", "cycle_id", "logical_step_id", "run_id",
                   "attempt_id")),
    "definition": (("task_id", "workflow_id"), ()),
    "planning": (("task_id",), ("workflow_id",)),
    "message": (("task_id",), ("workflow_id", "slice_id", "cycle_id",
                               "loop_item_id", "run_id")),
    "reply": (("task_id",), ("workflow_id", "slice_id", "cycle_id",
                             "loop_item_id", "run_id")),
    "evidence": (("task_id", "workflow_id", "slice_id"),
                 ("cycle_id", "loop_item_id", "run_id", "attempt_id")),
    "context": ((), ("task_id", "workflow_id", "slice_id", "cycle_id",
                     "loop_item_id", "run_id")),
    "admin": ((), ("task_id", "workflow_id", "slice_id", "cycle_id",
                   "loop_item_id", "run_id", "attempt_id")),
}

_SPECS: dict[str, EventSpec] = {}
_FAMILIES: list[EventSpec] = []


def _add(names: Iterable[str] | str, surface: str, *,
         description: str = "",
         payload: Mapping[str, str] | None = None,
         required_payload: tuple[str, ...] = (),
         required_coordinates: tuple[str, ...] | None = None,
         optional_coordinates: tuple[str, ...] | None = None,
         additional_payload: bool = True) -> None:
    if isinstance(names, str):
        names = (names,)
    if surface not in SURFACES:
        raise ValueError(f"unknown event surface: {surface}")
    default_required, default_optional = _DEFAULT_COORDINATES[surface]
    req = default_required if required_coordinates is None else required_coordinates
    opt = default_optional if optional_coordinates is None else optional_coordinates
    for name in names:
        if name.endswith(".*"):
            _FAMILIES.append(EventSpec(
                name=name, surface=surface, description=description,
                payload=payload or {}, required_payload=required_payload,
                required_coordinates=req, optional_coordinates=opt,
                additional_payload=additional_payload, family=True))
        else:
            if name in _SPECS:
                raise ValueError(f"duplicate event type: {name}")
            _SPECS[name] = EventSpec(
                name=name, surface=surface, description=description,
                payload=payload or {}, required_payload=required_payload,
                required_coordinates=req, optional_coordinates=opt,
                additional_payload=additional_payload)


# Reusable payload fragments -------------------------------------------------

_STEP_PAYLOAD = {
    "slice_id": "string",
    "title": "string",
    "status": "string",
    "summary": "string",
    "reason": "string",
    "failure_reason": "string",
    "prev_status": "string",
    "lease_id": "string",
    "fence": "integer",
    "prev_run_id": "string",
    "role": "string",
    "rework_count": "integer",
}
_RUN_PAYLOAD = {
    "status": "string",
    "prev_status": "string",
    "suspend_kind": "string",
    "reason": "string",
    "failure_class": "string",
    "attempt_id": "string",
    "recovery_count": "integer",
    "recovery_reason": "string",
}
_DECISION_PAYLOAD = {
    "decision": "string",
    "feedback": "string",
    "reasons": "array",
    "rework_targets": "array",
}
_DISPATCH_PAYLOAD = {
    "role": "string",
    "reason": "string",
    "run_id": "string",
    "slice_id": "string",
    "deferred": "string",
}
_DELEGATION_PAYLOAD = {
    "children": "array",
    "reason": "string",
    "role": "string",
    "task_id": "string",
}
_CLARIFICATION_PAYLOAD = {
    "round": "integer",
    "question": "string",
    "reason": "string",
    "planner": "string",
}
_MESSAGE_PAYLOAD = {
    "body": "string",
    "message": "string",
    "target": "string",
    "source": "string",
    "reply_scope": "string",
}
# A mention is one channel message addressed to a set of recipients.  The
# legacy single ``target`` key stays valid; new rows additionally publish the
# structured recipient list plus thread/delivery projections.
_MENTION_MESSAGE_PAYLOAD = {
    **_MESSAGE_PAYLOAD,
    "recipients": "array",
    "thread_id": "string",
    "reply_to": "string",
    "delivery_states": "object",
}
_ADMIN_PAYLOAD = {
    "reason": "string",
    "status": "string",
    "version": "integer",
    "candidate": "string",
}

# ---------------------------------------------------------------------------
# Execution events (physical Slice / run / attempt / cycle / working set)
# ---------------------------------------------------------------------------

_add(("step.started", "step.running", "step.paused", "step.completed",
      "step.submitted", "step.approved", "step.rejected", "step.failed",
      "step.blocked", "step.skipped"),
     "execution", description="Slice state transition; one physical Slice.",
     payload=_STEP_PAYLOAD, required_payload=("status",))
_add("step.*", "execution",
     description="Generic Slice state/run transition emitted by the scheduler.",
     payload=_STEP_PAYLOAD)
_add("step.retried", "execution",
     description="Same Slice starts a new work Attempt after a retry.",
     payload=_STEP_PAYLOAD)
_add("step.run_rebound", "execution",
     description="Lease recovery rebinds a Slice to a new work run/Attempt.",
     payload=_STEP_PAYLOAD, required_payload=("lease_id",))
_add("step.run_cap_exceeded", "execution",
     description="Run cap hit for a Slice; no new Attempt is created.",
     payload=_STEP_PAYLOAD)
_add("run.started", "execution",
     description="Work or reply run started; work runs carry an Attempt.",
     payload=_RUN_PAYLOAD,
     required_coordinates=("task_id", "workflow_id", "slice_id", "run_id"),
     optional_coordinates=("loop_item_id", "cycle_id", "logical_step_id",
                           "attempt_id"))
_add("run.suspended", "execution",
     description="Run suspended; ``suspend_kind`` explains the wait.",
     payload=_RUN_PAYLOAD,
     required_coordinates=("task_id", "workflow_id", "slice_id", "run_id"),
     optional_coordinates=("loop_item_id", "cycle_id", "logical_step_id",
                           "attempt_id"))
_add("run.status_changed", "execution",
     description="Run lifecycle transition (work or reply).",
     payload=_RUN_PAYLOAD)
_add("run.brief_changed", "planning",
     description="Planner run stopped because its pinned brief version no longer "
                 "matches the live confirmed brief; no brief is rendered.",
     payload=_RUN_PAYLOAD,
     required_payload=("reason",),
     required_coordinates=("task_id", "run_id"))
_add(("run.auto_recovery", "run.restart_recovery",
      "run.recovery_exhausted"), "execution",
     description="Recovery path for an interrupted work Attempt.",
     payload=_RUN_PAYLOAD)
_add(("slice.ready", "slice.replanned", "slice.human_approval_required"),
     "execution", description="Slice scheduling/replan signal.",
     payload=_STEP_PAYLOAD)
_add(("dispatch.created", "dispatch.deferred", "dispatch.completed"),
     "execution", description="Role dispatch lifecycle for a Slice.",
     payload=_DISPATCH_PAYLOAD)
_add(("delegation.created", "delegation.create_blocked",
      "delegation.create_deduped", "delegation.closed_by_workflow"), "execution",
     description="Delegation (child task) lifecycle tied to a parent Slice.",
     payload=_DELEGATION_PAYLOAD)
_add("gate.packet_created", "execution",
     description="Human review packet created for a Slice gate.",
     payload={"packet_id": "string", "gate": "string"})
_add(("execution.started", "execution.finished", "execution.terminated"),
     "execution", description="Workflow execution generation lifecycle.",
     payload={"execution_no": "integer", "reason": "string"})
_add("closeout.recovery", "admin",
     description="Task closeout dispatched an agent/platform recovery.",
     payload={"code": "string", "roles": "array", "steps": "array",
              "refs": "array"},
     required_payload=("code",),
     required_coordinates=("task_id",),
     optional_coordinates=("workflow_id",))
_add("decision.recorded", "execution",
     description="Human/agent decision recorded on a Slice gate.",
     payload=_DECISION_PAYLOAD)
_add("cycle.activated", "execution",
     description="Cycle activation (published materials + first Slice).",
     payload={"state": "string", "blocked_by": "array"},
     required_coordinates=("task_id", "workflow_id", "cycle_id"),
     optional_coordinates=("loop_item_id", "slice_id"))
_add("cycle_split_plan.published", "execution",
     description="Cycle Split Plan published into immutable cycles/materials.",
     payload={"plan_id": "string", "cycles": "array"},
     required_coordinates=("task_id", "workflow_id", "loop_item_id"),
     optional_coordinates=("cycle_id",))
_add("working_set.published", "execution",
     description="First Slice published a versioned Cycle Working Set.",
     payload={"working_set_id": "string", "working_set_version": "integer"},
     required_coordinates=("task_id", "workflow_id", "cycle_id"),
     optional_coordinates=("loop_item_id", "slice_id"))
_add("working_set.bound", "execution",
     description="A subsequent Slice bound a published Working Set version.",
     payload={"working_set_id": "string", "working_set_version": "integer"},
     required_coordinates=("task_id", "workflow_id", "slice_id"),
     optional_coordinates=("cycle_id", "loop_item_id"))

# ---------------------------------------------------------------------------
# Definition events (no physical execution coordinates)
# ---------------------------------------------------------------------------

_add("workflow.template.published", "definition",
     description="Workflow template version published.",
     payload={"template_id": "string", "template_version": "integer"},
     required_coordinates=(), optional_coordinates=("task_id",))
_add("workflow.revision.approved", "definition",
     description="Human approved an immutable workflow revision.",
     payload={"approved_revision_id": "string"})
_add("workflow.revised", "definition",
     description="Workflow definition revised (new revision candidate).",
     payload={"revision_id": "string", "reason": "string"})
_add("workflow.participants_synced", "definition",
     description="Workflow participants (roster) synchronized.",
     payload={"participants": "array"})

# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------

_add("acceptance_evidence.recorded", "evidence",
     description="Engine acceptance evidence recorded against a candidate.",
     payload={"candidate_version_id": "string", "rule_id": "string",
              "result": "string"})
_add("agent_evidence.submitted", "evidence",
     description="Agent check material submitted as input, not a gate.",
     payload={"candidate_version_id": "string", "kind": "string"})

_add(
    ("evidence.remediation.started", "evidence.remediation.attempt",
     "evidence.remediation.escalated", "evidence.remediation.scheduled",
     "evidence.remediation.round_exhausted", "evidence.remediation.completed"),
    "evidence",
    description=(
        "Automatic evidence remediation fallback (#505/#506): a same-Slice "
        "new Attempt fills missing upstream Agent Evidence / requirements / "
        "candidate, then escalates to upstream dependency closure/earlier "
        "producers with a cold handoff and persisted capped exponential "
        "backoff; never fabricates evidence, rewrites the approved definition "
        "or creates an exhausted HumanTodo."),
    payload={
        "remediation_id": "string",
        "strategy": "string",
        "strategy_level": "integer",
        "round": "integer",
        "attempt": "integer",
        "outcome": "string",
        "trigger": "string",
        "target_slice_ids": "array",
        "source_slice_ids": "array",
        "expanded_slice_ids": "array",
        "missing_requirement_ids": "array",
        "missing_blocks": "array",
        "fallback_origin": "string",
        "candidate_changed": "boolean",
        "attempt_runs": "object",
        "rebuild_actions": "array",
        "rebuilt_blocks": "array",
        "next_at": "string",
        "failed_strategy": "string",
        "failed_strategy_level": "integer",
        "previous_strategy": "string",
        "exhausted_round": "integer",
        "exhausted_target_slice_ids": "array",
        "backoff_seconds": "number",
        "backoff_attempts": "integer",
        "reason": "string",
        "slice_id": "string",
        "cycle_id": "string",
        "cycle_key": "string",
        "loop_item_id": "string",
        "logical_step_id": "string",
    },
    required_payload=("remediation_id", "strategy", "fallback_origin"),
)

_add(
    ("context.remediation.started", "context.remediation.attempt",
     "context.remediation.escalated", "context.remediation.scheduled",
     "context.remediation.round_exhausted", "context.remediation.completed"),
    "context",
    description=(
        "Automatic non-evidence context remediation (#507): missing split_plan "
        "/ working_set / entry_materials / derived blocks are rebuilt "
        "idempotently from canonical data or by rerunning the split planner / "
        "prior cycle entry producer, reusing the escalation ladder and capped "
        "backoff; never fabricates inputs, rewrites the approved definition, "
        "bypasses human gates or creates a HumanTodo."),
    payload={
        "remediation_id": "string",
        "strategy": "string",
        "strategy_level": "integer",
        "round": "integer",
        "attempt": "integer",
        "outcome": "string",
        "trigger": "string",
        "target_slice_ids": "array",
        "source_slice_ids": "array",
        "expanded_slice_ids": "array",
        "missing_requirement_ids": "array",
        "missing_blocks": "array",
        "rebuild_actions": "array",
        "rebuilt_blocks": "array",
        "fallback_origin": "string",
        "candidate_changed": "boolean",
        "attempt_runs": "object",
        "next_at": "string",
        "failed_strategy": "string",
        "failed_strategy_level": "integer",
        "previous_strategy": "string",
        "exhausted_round": "integer",
        "exhausted_target_slice_ids": "array",
        "backoff_seconds": "number",
        "backoff_attempts": "integer",
        "reason": "string",
        "slice_id": "string",
        "cycle_id": "string",
        "cycle_key": "string",
        "loop_item_id": "string",
        "logical_step_id": "string",
    },
    required_payload=("remediation_id", "strategy", "fallback_origin"),
)

# ---------------------------------------------------------------------------
# Planning / clarification
# ---------------------------------------------------------------------------

_add("clarification.*", "planning",
     description="Clarification / planning phase lifecycle.",
     payload=_CLARIFICATION_PAYLOAD)
_add("brief.verification_bypassed", "planning",
     description="Human acknowledged uncovered brief acceptance; the D11 "
                 "acceptance-landing check is bypassed and recorded.",
     payload={"check": "string", "uncovered": "array"},
     required_payload=("check",))

# ---------------------------------------------------------------------------
# Message / mention / reply
# ---------------------------------------------------------------------------

_add(("message.comment", "message.context_note"),
     "message", description="Task/slice conversation message.",
     payload=_MESSAGE_PAYLOAD)
_add("message.mention", "message",
     description=(
         "Task/slice conversation message addressed to one or more recipients; "
         "``target`` is the legacy single address, ``recipients`` the structured "
         "list, and ``delivery_states`` projects per-recipient delivery state."),
     payload=_MENTION_MESSAGE_PAYLOAD)
_add("mention.routed", "reply",
     description="Mention routed to an authorized, idle target context.",
     payload={"target": "string", "reply_scope": "string", "queued": "boolean"})
_add("reply.completed", "reply",
     description="Reply run completed; does not advance Slice progress.",
     payload={"reply_scope": "string", "run_id": "string"})

# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

_add("context_slot.reaped", "context",
     description="A TTL-expired context slot binding was reclaimed.",
     payload={"role_slug": "string", "slot_id": "string",
              "scope": "string"})

# ---------------------------------------------------------------------------
# Admin / audit / RSI
# ---------------------------------------------------------------------------

_add("audit.*", "admin",
     description="Human/system audit action projected into the event ledger.",
     payload={"action": "string"})
_add(("role.config_restored", "role_version.purged"), "admin",
     description="Role configuration governance.",
     payload=_ADMIN_PAYLOAD)
_add(("rsi.auto_rollback", "rsi.candidate_applied",
      "rsi.version_switched"), "admin",
     description="RSI candidate/version governance.",
     payload=_ADMIN_PAYLOAD)
_add(("rsi.observation", "rsi.harvest_seed", "rsi.reflection_started",
      "rsi.preempted", "rsi.reflection_ingested", "rsi.reflection_output",
      "rsi.deferred", "rsi.retrospective", "rsi.completion_overhead",
      "rsi.completion_backlog", "rsi.completion_backlog_drained"), "admin",
     description="Role RSI observation/reflection lifecycle.",
     payload={"role": "string", "trigger": "string", "cycle_key": "string",
              "run_id": "string", "outcome": "string",
              "roles": "array", "elapsed_ms": "number", "ok": "boolean",
              "backlog_key": "string"})
_add("runtime_proposal.evidence", "admin",
     description="Runtime proposal evidence recorded.",
     payload=_ADMIN_PAYLOAD)
_add(("subagent_hint.downgraded", "subagent_hint.skipped"), "admin",
     description="Subagent hint could not be honored; recorded for audit.",
     payload={"reason": "string", "role": "string"})
_add("migration.quarantined", "admin",
     description="Ambiguous migrated row quarantined read-only (never guessed).",
     payload={"source_table": "string", "source_pk": "string",
              "reason": "string"})


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def spec_for(event_type: str) -> EventSpec | None:
    """Return the exact spec, else the first matching ``prefix.*`` family."""
    spec = _SPECS.get(event_type)
    if spec is not None:
        return spec
    for family in _FAMILIES:
        prefix = family.name[:-1]  # drop '*'
        if event_type.startswith(prefix):
            # Materialize a concrete, non-family view for validation.
            return EventSpec(
                name=event_type, surface=family.surface,
                description=family.description, payload=family.payload,
                required_payload=family.required_payload,
                required_coordinates=family.required_coordinates,
                optional_coordinates=family.optional_coordinates,
                additional_payload=family.additional_payload, family=False)
    return None


def surface_for(event_type: str) -> str | None:
    spec = spec_for(event_type)
    return spec.surface if spec is not None else None


def is_execution(event_type: str) -> bool:
    return surface_for(event_type) == "execution"


def is_definition(event_type: str) -> bool:
    return surface_for(event_type) == "definition"


def required_coordinates(event_type: str) -> tuple[str, ...]:
    spec = spec_for(event_type)
    return spec.required_coordinates if spec is not None else ()


def optional_coordinates(event_type: str) -> tuple[str, ...]:
    spec = spec_for(event_type)
    return spec.optional_coordinates if spec is not None else ()


def all_event_types() -> tuple[str, ...]:
    return tuple(sorted(_SPECS))


def family_names() -> tuple[str, ...]:
    return tuple(family.name for family in _FAMILIES)


def _check_json_type(name: str, value, kind: str) -> None:
    expected = _JSON_TYPES.get(kind)
    if expected is None:
        return
    # ``bool`` is a subclass of ``int``; reject it for integer/number fields.
    if kind in ("integer", "number") and isinstance(value, bool):
        raise EventContractError(
            f"payload field {name!r} must be {kind}, got boolean")
    if not isinstance(value, expected):
        raise EventContractError(
            f"payload field {name!r} must be {kind}, got "
            f"{type(value).__name__}")


def validate_event(event_type: str, *, payload: Mapping | None = None,
                   coordinates: Mapping | None = None,
                   require_coordinates: bool = True) -> EventSpec:
    """Validate one published event; return its spec.

    ``coordinates`` maps canonical coordinate names to values. Missing/None
    values count as absent. Raises :class:`EventContractError` on the first
    violation so callers fail closed instead of publishing an ambiguous event.
    """
    spec = spec_for(event_type)
    if spec is None:
        raise EventContractError(f"unknown event type: {event_type!r}")
    payload = dict(payload or {})
    coordinates = dict(coordinates or {})

    for key in spec.forbidden_payload():
        if key in payload:
            raise EventContractError(
                f"{event_type} ({spec.surface}) must not publish payload key "
                f"{key!r}")
    if spec.surface == "execution":
        for key in EXECUTION_FORBIDDEN_PAYLOAD:
            if key in payload:
                raise EventContractError(
                    f"execution event {event_type} must not carry {key!r}")
    for key in spec.forbidden_coordinates():
        value = coordinates.get(key)
        if value not in (None, ""):
            raise EventContractError(
                f"{spec.surface} event {event_type} must not carry "
                f"coordinate {key!r}")

    if require_coordinates:
        missing = [
            key for key in spec.required_coordinates
            if coordinates.get(key) in (None, "")
        ]
        if missing:
            raise EventContractError(
                f"{event_type} requires coordinates: {', '.join(missing)}")

    for name in spec.required_payload:
        if payload.get(name) in (None, ""):
            raise EventContractError(
                f"{event_type} requires payload field {name!r}")
    if not spec.additional_payload:
        extra = set(payload) - set(spec.payload)
        if extra:
            raise EventContractError(
                f"{event_type} payload has undocumented fields: "
                f"{', '.join(sorted(extra))}")
    for name, kind in spec.payload.items():
        if name in payload and payload[name] is not None:
            _check_json_type(name, payload[name], kind)
    return spec


def catalog_document() -> dict:
    """Render the published, machine-readable catalog document."""
    events = [spec.as_dict() for spec in
              sorted(_SPECS.values(), key=lambda item: item.name)]
    families = [family.as_dict() for family in
                sorted(_FAMILIES, key=lambda item: item.name)]
    return {
        "version": CATALOG_VERSION,
        "event_schema_version": EVENT_SCHEMA_VERSION,
        "description": (
            "v1.8x published event catalog. Coordinates are canonical; "
            "step_id is definition-only and slice_key is never published."),
        "coordinate_fields": list(COORDINATE_FIELDS),
        "surfaces": list(SURFACES),
        "events": events,
        "families": families,
    }


def render_json() -> str:
    return json.dumps(catalog_document(), indent=2, ensure_ascii=False) + "\n"


CATALOG_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "event_catalog.json")


def write_catalog(path: Path | str | None = None) -> Path:
    target = Path(path) if path else CATALOG_PATH
    target.write_text(render_json(), encoding="utf-8")
    return target


def main() -> int:  # pragma: no cover - thin CLI wrapper
    target = write_catalog()
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "CATALOG_PATH",
    "CATALOG_VERSION",
    "COORDINATE_FIELDS",
    "DEFINITION_FORBIDDEN_COORDINATES",
    "EVENT_SCHEMA_VERSION",
    "EXECUTION_FORBIDDEN_PAYLOAD",
    "EventContractError",
    "EventSpec",
    "LEGACY_PAYLOAD_KEYS",
    "SURFACES",
    "all_event_types",
    "catalog_document",
    "family_names",
    "is_definition",
    "is_execution",
    "optional_coordinates",
    "render_json",
    "required_coordinates",
    "spec_for",
    "surface_for",
    "validate_event",
    "write_catalog",
]
