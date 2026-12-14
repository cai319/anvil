"""Pure context-fit policy: evidence, causes, decisions, flags and caps.

The other half of the old ``context_policy`` (#398). This module owns the
context-fit ladder: evidence shape, cause classification, the R0/R1/R2/R4/
PlanningFeedback decision, env flags, quotas, backoff and the R2 helpers. It
performs no DB access and no I/O; the observer and the remediation executor
call it with plain values.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum

from .context_window_policy import DEFAULT_CONTEXT_WINDOW


def _normalized(value) -> str:
    return str(value).strip().lower() if value is not None else ""

# ---- Context-fit remediation (#380 / #381) ---------------------------------

CONTEXT_FIT_MODE_SHADOW = "shadow"
CONTEXT_FIT_MODE_ENFORCE = "enforce"

CONTEXT_FIT_R0 = "R0"
CONTEXT_FIT_R1 = "R1"
CONTEXT_FIT_R2 = "R2"
CONTEXT_FIT_R4 = "R4"
CONTEXT_FIT_PLANNING_FEEDBACK = "PlanningFeedback"

DEFAULT_CONTEXT_FIT_GLOBAL_CAP = 400_000
DEFAULT_CONTEXT_FIT_STEP_CAP = 3
DEFAULT_CONTEXT_FIT_TASK_CAP = 6
DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS = 2.0
DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS = 60.0
DEFAULT_SUBAGENT_SUMMARY_MAX_TOKENS = 2_000
DEFAULT_TOOL_CATALOG_LIMIT_ITEMS = 20
R2_BUDGET_STEP_TOKENS = 40_000
R2_BUDGET_MAX_TOKENS = 280_000
R2_BUDGET_START_TOKENS = 200_000

#: Evidence below this confidence never selects a high-cost level.
MIN_CONTEXT_FIT_CONFIDENCE = 0.5
#: At/above this, the parent genuinely needs the material, so isolation (R1)
#: cannot reduce the working set.
JOINT_CONTEXT_THRESHOLD = 0.7
#: A single tool result above this fraction of the effective window is oversized.
TOOL_OUTPUT_RATIO = 0.25
#: Many acceptance items/artifacts is itself an intrinsic-scope signal.
INTRINSIC_ITEM_THRESHOLD = 8

SUBAGENT_ENABLE = "enable"
SUBAGENT_DELTA_ONLY = "delta_only"
SUBAGENT_SKIP = "skip"
SUBAGENT_EXHAUSTED = "exhausted"
SUBAGENT_ACTIONS = frozenset({
    SUBAGENT_ENABLE, SUBAGENT_DELTA_ONLY, SUBAGENT_SKIP, SUBAGENT_EXHAUSTED,
})


class ContextFitCause(str, Enum):
    """Why the working context does not fit."""

    CIC_OVERSIZE = "cic_oversize"
    TOOL_OUTPUT_OVERSIZE = "tool_output_oversize"
    REPEATED_REREAD = "repeated_reread"
    INTRINSIC_SCOPE = "intrinsic_scope"
    PAYLOAD_OVERSIZE = "payload_oversize"
    MODEL_WINDOW_MISMATCH = "model_window_mismatch"
    TOOL_CATALOG_OVERSIZE = "tool_catalog_oversize"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ContextFitEvidence:
    """Pure evidence gathered at a context-fit failure.

    Counts are raw values; the policy clamps and interprets them. Subagent
    fields describe what the *runtime* actually did, not what the plan asked
    for, so remediation can distinguish "not enabled" from "enabled but
    ineffective".
    """

    rotation_count: int = 0
    cold_cic_tokens: int = 0
    hard_threshold_tokens: int = 0
    turn_context_jump_tokens: int = 0
    tool_output_tokens: int = 0
    max_tool_output_tokens: int = 0
    payload_chars: int = 0
    payload_limit_chars: int = 0
    runtime_reported_window: int = 0
    model_window: int = 0
    effective_window: int = 0
    tool_catalog_tokens: int = 0
    tool_catalog_limit_tokens: int = 0
    tool_catalog_items: tuple[str, ...] = ()
    tool_catalog_limit_items: int = 0
    repeated_file_signatures: int = 0
    repeated_tool_signatures: int = 0
    acceptance_item_count: int = 0
    artifact_count: int = 0
    task_context_budget: int = 0
    runtime_supports_subagents: bool = False
    subagent_hint: bool = False
    subagent_protocol_present: bool = False
    subagent_run_count: int = 0
    subagent_summary_tokens: int = 0
    parent_raw_tool_output_tokens: int = 0
    parent_reread_after_subagent: int = 0
    joint_context_signal: float = 0.0


@dataclass(frozen=True, slots=True)
class ContextFitFlags:
    """Env/config switches for context-fit remediation."""

    mode: str = CONTEXT_FIT_MODE_SHADOW
    r0_enabled: bool = True
    r1_enabled: bool = True
    r2_enabled: bool = False
    r4_enabled: bool = True
    global_cap: int = DEFAULT_CONTEXT_FIT_GLOBAL_CAP
    step_cap: int = DEFAULT_CONTEXT_FIT_STEP_CAP
    task_cap: int = DEFAULT_CONTEXT_FIT_TASK_CAP
    backoff_base_seconds: float = DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS
    backoff_max_seconds: float = DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS
    subagent_summary_max_tokens: int = DEFAULT_SUBAGENT_SUMMARY_MAX_TOKENS
    tool_catalog_limit_items: int = DEFAULT_TOOL_CATALOG_LIMIT_ITEMS

    @property
    def is_shadow(self) -> bool:
        return self.mode == CONTEXT_FIT_MODE_SHADOW

    def level_enabled(self, level: str) -> bool:
        return {
            CONTEXT_FIT_R0: self.r0_enabled,
            CONTEXT_FIT_R1: self.r1_enabled,
            CONTEXT_FIT_R2: self.r2_enabled,
            CONTEXT_FIT_R4: self.r4_enabled,
        }.get(level, True)


@dataclass(frozen=True, slots=True)
class ContextFitDecision:
    """A pure recommendation; execution lives in a later seam."""

    level: str
    cause: ContextFitCause
    confidence: float
    reason: str
    parameters: Mapping[str, object] = field(default_factory=dict)

    @property
    def is_planning_feedback(self) -> bool:
        return self.level == CONTEXT_FIT_PLANNING_FEEDBACK

    @property
    def is_human_escalation(self) -> bool:
        return self.level == CONTEXT_FIT_R4

    @property
    def subagent_action(self) -> str:
        return str(self.parameters.get("subagent_action", SUBAGENT_SKIP))


@dataclass(frozen=True, slots=True)
class ContextFitState:
    """Per-attempt state passed to the policy."""

    confidence: float = 0.0
    evidence: ContextFitEvidence = field(default_factory=ContextFitEvidence)
    flags: ContextFitFlags = field(default_factory=ContextFitFlags)
    step_attempts: int = 0
    task_attempts: int = 0
    r1_attempted: bool = False
    r2_attempted: bool = False
    requires_acceptance_change: bool = False
    unattributable_ops: bool = False


def _env_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name)
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _env_int(environ: Mapping[str, str], name: str, default: int,
             *, minimum: int = 1) -> int:
    try:
        value = int(str(environ.get(name, default)).strip())
    except (TypeError, ValueError):
        value = int(default)
    return max(int(minimum), value)


def _env_float(environ: Mapping[str, str], name: str, default: float,
               *, minimum: float = 0.0) -> float:
    try:
        value = float(str(environ.get(name, default)).strip())
    except (TypeError, ValueError):
        value = float(default)
    return max(float(minimum), value)


def parse_context_fit_flags(
        environ: Mapping[str, str] | None = None) -> ContextFitFlags:
    """Parse env flags without touching the DB or the filesystem.

    ``environ`` defaults to ``os.environ`` for production callers; tests pass a
    plain mapping. Invalid values fall back to conservative defaults.
    """
    env = os.environ if environ is None else environ
    mode = _normalized(env.get("CONTEXT_FIT_REMEDIATION",
                               CONTEXT_FIT_MODE_SHADOW))
    if mode not in {CONTEXT_FIT_MODE_SHADOW, CONTEXT_FIT_MODE_ENFORCE}:
        mode = CONTEXT_FIT_MODE_SHADOW
    return ContextFitFlags(
        mode=mode,
        r0_enabled=_env_bool(env, "CONTEXT_FIT_R0", True),
        r1_enabled=_env_bool(env, "CONTEXT_FIT_R1", True),
        r2_enabled=_env_bool(env, "CONTEXT_FIT_R2", False),
        r4_enabled=_env_bool(env, "CONTEXT_FIT_R4", True),
        global_cap=_env_int(
            env, "CONTEXT_FIT_GLOBAL_CAP", DEFAULT_CONTEXT_FIT_GLOBAL_CAP),
        step_cap=_env_int(
            env, "CONTEXT_FIT_STEP_CAP", DEFAULT_CONTEXT_FIT_STEP_CAP),
        task_cap=_env_int(
            env, "CONTEXT_FIT_TASK_CAP", DEFAULT_CONTEXT_FIT_TASK_CAP),
        backoff_base_seconds=_env_float(
            env, "CONTEXT_FIT_BACKOFF_BASE_SECONDS",
            DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS),
        backoff_max_seconds=_env_float(
            env, "CONTEXT_FIT_BACKOFF_MAX_SECONDS",
            DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS),
        subagent_summary_max_tokens=_env_int(
            env, "CONTEXT_FIT_SUBAGENT_SUMMARY_MAX_TOKENS",
            DEFAULT_SUBAGENT_SUMMARY_MAX_TOKENS),
        tool_catalog_limit_items=_env_int(
            env, "CONTEXT_FIT_TOOL_CATALOG_LIMIT_ITEMS",
            DEFAULT_TOOL_CATALOG_LIMIT_ITEMS),
    )


def _cf_int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _cf_float(value) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def classify_context_fit_with_confidence(
        evidence: ContextFitEvidence | None,
) -> tuple[ContextFitCause, float]:
    """Classify the failure cause and return its evidence confidence.

    Multiple signals may fire at once. The highest-confidence signal wins;
    lower priority numbers break ties so a configuration/immediate problem
    outranks a downstream planning smell. No signal returns ``unknown``.
    """
    if evidence is None:
        return ContextFitCause.UNKNOWN, 0.0

    candidates: list[tuple[int, ContextFitCause, float]] = []

    runtime_window = _cf_int(evidence.runtime_reported_window)
    model_window_value = _cf_int(evidence.model_window)
    if (runtime_window > 0 and model_window_value > 0
            and runtime_window != model_window_value):
        candidates.append((1, ContextFitCause.MODEL_WINDOW_MISMATCH, 0.95))

    cold = _cf_int(evidence.cold_cic_tokens)
    hard = _cf_int(evidence.hard_threshold_tokens)
    if hard > 0 and cold > hard:
        candidates.append((2, ContextFitCause.CIC_OVERSIZE, 0.95))
    elif hard > 0 and cold > int(hard * 0.9):
        candidates.append((2, ContextFitCause.CIC_OVERSIZE, 0.7))

    payload = _cf_int(evidence.payload_chars)
    payload_limit = _cf_int(evidence.payload_limit_chars)
    if payload_limit > 0 and payload > payload_limit:
        candidates.append((3, ContextFitCause.PAYLOAD_OVERSIZE, 0.9))

    window = (_cf_int(evidence.effective_window)
              or _cf_int(evidence.model_window)
              or DEFAULT_CONTEXT_WINDOW)
    tool_output = max(
        _cf_int(evidence.tool_output_tokens),
        _cf_int(evidence.max_tool_output_tokens))
    tool_limit = max(1, int(window * TOOL_OUTPUT_RATIO))
    if tool_output > tool_limit:
        candidates.append((4, ContextFitCause.TOOL_OUTPUT_OVERSIZE, 0.9))
    elif tool_output > int(tool_limit * 0.75):
        candidates.append((4, ContextFitCause.TOOL_OUTPUT_OVERSIZE, 0.65))

    catalog = _cf_int(evidence.tool_catalog_tokens)
    catalog_limit = _cf_int(evidence.tool_catalog_limit_tokens)
    catalog_items = tuple(evidence.tool_catalog_items or ())
    catalog_item_limit = _cf_int(evidence.tool_catalog_limit_items)
    if catalog_item_limit > 0 and len(catalog_items) > catalog_item_limit:
        candidates.append((5, ContextFitCause.TOOL_CATALOG_OVERSIZE, 0.9))
    elif catalog_limit > 0 and catalog > catalog_limit:
        candidates.append((5, ContextFitCause.TOOL_CATALOG_OVERSIZE, 0.85))

    repeats = max(
        _cf_int(evidence.repeated_file_signatures),
        _cf_int(evidence.repeated_tool_signatures))
    if repeats >= 3:
        candidates.append((6, ContextFitCause.REPEATED_REREAD, 0.85))
    elif repeats >= 2:
        candidates.append((6, ContextFitCause.REPEATED_REREAD, 0.7))

    joint = min(1.0, _cf_float(evidence.joint_context_signal))
    item_count = (_cf_int(evidence.acceptance_item_count)
                  + _cf_int(evidence.artifact_count))
    if joint >= 0.9:
        candidates.append((7, ContextFitCause.INTRINSIC_SCOPE, 0.9))
    elif joint >= JOINT_CONTEXT_THRESHOLD:
        candidates.append((7, ContextFitCause.INTRINSIC_SCOPE, 0.85))
    elif item_count >= INTRINSIC_ITEM_THRESHOLD:
        candidates.append((7, ContextFitCause.INTRINSIC_SCOPE, 0.7))

    if not candidates:
        return ContextFitCause.UNKNOWN, 0.0
    _, cause, confidence = max(
        candidates, key=lambda item: (item[2], -item[0]))
    if confidence < MIN_CONTEXT_FIT_CONFIDENCE:
        return ContextFitCause.UNKNOWN, confidence
    return cause, confidence


def classify_context_fit(
        evidence: ContextFitEvidence | None) -> ContextFitCause:
    """Classify a context-fit failure; insufficient evidence is ``unknown``."""
    return classify_context_fit_with_confidence(evidence)[0]


def _coerce_cause(cause) -> ContextFitCause:
    if isinstance(cause, ContextFitCause):
        return cause
    try:
        return ContextFitCause(str(cause).strip().lower())
    except ValueError:
        return ContextFitCause.UNKNOWN


def _subagent_action(evidence: ContextFitEvidence) -> str:
    """What R1 should do with subagents, if anything.

    ``exhausted`` means subagents were actually used and the parent still
    carries a joint context; repeating the protocol cannot help.
    """
    if not evidence.runtime_supports_subagents:
        return SUBAGENT_SKIP
    if _cf_int(evidence.subagent_run_count) > 0:
        joint_high = (min(1.0, _cf_float(evidence.joint_context_signal))
                      >= JOINT_CONTEXT_THRESHOLD)
        if joint_high and _cf_int(evidence.parent_reread_after_subagent) == 0:
            return SUBAGENT_EXHAUSTED
        return SUBAGENT_DELTA_ONLY
    if evidence.subagent_hint and evidence.subagent_protocol_present:
        return SUBAGENT_DELTA_ONLY
    if evidence.subagent_protocol_present:
        return SUBAGENT_DELTA_ONLY
    return SUBAGENT_ENABLE


def remediation_caps_exceeded(
        step_attempts, task_attempts, *,
        step_cap: int = DEFAULT_CONTEXT_FIT_STEP_CAP,
        task_cap: int = DEFAULT_CONTEXT_FIT_TASK_CAP) -> bool:
    """Whether the per-step or per-task remediation budget is spent."""
    return (_cf_int(step_attempts) >= max(1, int(step_cap))
            or _cf_int(task_attempts) >= max(1, int(task_cap)))


def remediation_backoff_seconds(
        attempt, *,
        base_seconds: float = DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS,
        max_seconds: float = DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS,
        jitter: float = 0.0) -> float:
    """Exponential backoff with an explicit jitter fraction (0..1)."""
    attempt = max(1, _cf_int(attempt))
    base = max(0.0, float(base_seconds))
    cap = max(base, float(max_seconds))
    delay = min(cap, base * (2 ** (attempt - 1)))
    fraction = min(1.0, max(0.0, float(jitter)))
    return round(delay * (1.0 + fraction), 3)


def fit_window_override(runtime_reported_window, configured_window, *,
                        global_cap: int = DEFAULT_CONTEXT_FIT_GLOBAL_CAP) -> int:
    """Correct the effective window within the global cap.

    A positive runtime-reported window wins over the configured policy window,
    so a genuine mismatch can be corrected upward or downward. Missing evidence
    falls back to the configured window, then to the cap.
    """
    reported = _cf_int(runtime_reported_window)
    configured = _cf_int(configured_window)
    cap = _cf_int(global_cap) or DEFAULT_CONTEXT_FIT_GLOBAL_CAP
    base = reported if reported > 0 else configured
    if base <= 0:
        return cap
    return max(1, min(base, cap))


def reduce_tool_catalog(items, keep) -> tuple[str, ...]:
    """Keep an ordered, de-duplicated prefix for one retry; permissions stay."""
    limit = _cf_int(keep) or DEFAULT_TOOL_CATALOG_LIMIT_ITEMS
    out: list[str] = []
    for item in items or ():
        text = str(item)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return tuple(out)


def next_r2_budget(current_tokens, *,
                   start_tokens: int = R2_BUDGET_START_TOKENS,
                   step_tokens: int = R2_BUDGET_STEP_TOKENS,
                   max_tokens: int = R2_BUDGET_MAX_TOKENS) -> int:
    """One R2 step: 200K → 240K → 280K, then stop."""
    start = max(1, int(start_tokens))
    ceiling = max(start, int(max_tokens))
    base = max(start, _cf_int(current_tokens) or start)
    if base >= ceiling:
        return ceiling
    return min(ceiling, base + max(1, int(step_tokens)))


def _decision(level: str, cause: ContextFitCause, confidence: float,
              reason: str, flags: ContextFitFlags,
              action: str = SUBAGENT_SKIP) -> ContextFitDecision:
    return ContextFitDecision(
        level=level,
        cause=cause,
        confidence=max(0.0, min(1.0, float(confidence))),
        reason=reason,
        parameters={
            "mode": flags.mode,
            "enabled": flags.level_enabled(level),
            "subagent_action": action,
            "step_cap": flags.step_cap,
            "task_cap": flags.task_cap,
            "global_cap": flags.global_cap,
            "backoff_base_seconds": flags.backoff_base_seconds,
            "backoff_max_seconds": flags.backoff_max_seconds,
        },
    )


def _has_shaping_signal(evidence: ContextFitEvidence) -> bool:
    return any((
        _cf_int(evidence.cold_cic_tokens) > 0,
        _cf_int(evidence.tool_output_tokens) > 0,
        _cf_int(evidence.max_tool_output_tokens) > 0,
        _cf_int(evidence.payload_chars) > 0,
        _cf_int(evidence.tool_catalog_tokens) > 0,
        _cf_int(evidence.runtime_reported_window) > 0,
    ))


def choose_context_fit_remediation(
        cause, state: ContextFitState | None = None) -> ContextFitDecision:
    """Choose the cheapest correct level for a classified cause.

    The policy never guesses a high-cost level from low-confidence evidence.
    Planning/scoping exhaustion returns ``PlanningFeedback`` rather than a
    HumanTodo; human escalation is reserved for acceptance/scope changes and
    unattributable operations problems.
    """
    state = state or ContextFitState()
    resolved = _coerce_cause(cause)
    flags = state.flags
    evidence = state.evidence
    confidence = max(0.0, min(1.0, float(state.confidence)))
    action = _subagent_action(evidence)
    exhausted = remediation_caps_exceeded(
        state.step_attempts, state.task_attempts,
        step_cap=flags.step_cap, task_cap=flags.task_cap)

    if state.requires_acceptance_change or state.unattributable_ops:
        return _decision(
            CONTEXT_FIT_R4, resolved, confidence,
            "acceptance/scope change or unattributable ops requires a human",
            flags)

    if exhausted:
        if resolved in {
                ContextFitCause.INTRINSIC_SCOPE,
                ContextFitCause.REPEATED_REREAD}:
            return _decision(
                CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
                "planning/scoping remediation exhausted; send PlanningFeedback",
                flags, SUBAGENT_EXHAUSTED)
        return _decision(
            CONTEXT_FIT_R4, resolved, confidence,
            "remediation exhausted for a non-planning cause; ops decision",
            flags)

    if resolved == ContextFitCause.INTRINSIC_SCOPE:
        joint_high = (min(1.0, _cf_float(evidence.joint_context_signal))
                      >= JOINT_CONTEXT_THRESHOLD)
        repeats = max(
            _cf_int(evidence.repeated_file_signatures),
            _cf_int(evidence.repeated_tool_signatures))
        if joint_high and repeats < 2:
            if flags.r2_enabled:
                return _decision(
                    CONTEXT_FIT_R2, resolved, confidence,
                    "joint context is binding; skip R1 and raise the budget",
                    flags, action)
            return _decision(
                CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
                "joint context is binding but R2 is disabled; send PlanningFeedback",
                flags, SUBAGENT_EXHAUSTED)
        if not state.r1_attempted:
            return _decision(
                CONTEXT_FIT_R1, resolved, confidence,
                "intrinsic scope needs a strategy change before budget escalation",
                flags, action)
        if flags.r2_enabled and not state.r2_attempted:
            return _decision(
                CONTEXT_FIT_R2, resolved, confidence,
                "R1 exhausted; raise the budget one step", flags, action)
        return _decision(
            CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
            "R1/R2 exhausted or unavailable; send PlanningFeedback",
            flags, SUBAGENT_EXHAUSTED)

    if resolved == ContextFitCause.REPEATED_REREAD:
        if not state.r1_attempted:
            return _decision(
                CONTEXT_FIT_R1, resolved, confidence,
                "repeated reads need a strategy change", flags, action)
        return _decision(
            CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
            "repeated reads remain after R1; send PlanningFeedback",
            flags, SUBAGENT_EXHAUSTED)

    if resolved in {
        ContextFitCause.CIC_OVERSIZE,
        ContextFitCause.TOOL_OUTPUT_OVERSIZE,
        ContextFitCause.PAYLOAD_OVERSIZE,
        ContextFitCause.MODEL_WINDOW_MISMATCH,
        ContextFitCause.TOOL_CATALOG_OVERSIZE,
    }:
        if flags.r0_enabled:
            return _decision(
                CONTEXT_FIT_R0, resolved, confidence,
                "mechanical context shaping", flags)
        if flags.r4_enabled:
            return _decision(
                CONTEXT_FIT_R4, resolved, confidence,
                "R0 is disabled; ops decision", flags)
        return _decision(
            CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
            "R0 and R4 are disabled; send PlanningFeedback", flags)

    # Unknown or low-confidence: never guess a high-cost level.
    if (confidence >= MIN_CONTEXT_FIT_CONFIDENCE
            and _has_shaping_signal(evidence) and flags.r0_enabled):
        return _decision(
            CONTEXT_FIT_R0, resolved, confidence,
            "low-confidence fallback to shaping", flags)
    if flags.r1_enabled:
        return _decision(
            CONTEXT_FIT_R1, resolved, confidence,
            "low-confidence fallback to strategy change", flags, action)
    if flags.r0_enabled:
        return _decision(
            CONTEXT_FIT_R0, resolved, confidence,
            "low-confidence fallback to shaping", flags)
    return _decision(
        CONTEXT_FIT_PLANNING_FEEDBACK, resolved, confidence,
        "no low-cost remediation is enabled; send PlanningFeedback", flags)


__all__ = [
    "CONTEXT_FIT_MODE_ENFORCE",
    "CONTEXT_FIT_MODE_SHADOW",
    "CONTEXT_FIT_PLANNING_FEEDBACK",
    "CONTEXT_FIT_R0",
    "CONTEXT_FIT_R1",
    "CONTEXT_FIT_R2",
    "CONTEXT_FIT_R4",
    "ContextFitCause",
    "ContextFitDecision",
    "ContextFitEvidence",
    "ContextFitFlags",
    "ContextFitState",
    "DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS",
    "DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS",
    "DEFAULT_CONTEXT_FIT_GLOBAL_CAP",
    "DEFAULT_CONTEXT_FIT_STEP_CAP",
    "DEFAULT_CONTEXT_FIT_TASK_CAP",
    "DEFAULT_SUBAGENT_SUMMARY_MAX_TOKENS",
    "DEFAULT_TOOL_CATALOG_LIMIT_ITEMS",
    "INTRINSIC_ITEM_THRESHOLD",
    "JOINT_CONTEXT_THRESHOLD",
    "MIN_CONTEXT_FIT_CONFIDENCE",
    "R2_BUDGET_MAX_TOKENS",
    "R2_BUDGET_START_TOKENS",
    "R2_BUDGET_STEP_TOKENS",
    "SUBAGENT_ACTIONS",
    "SUBAGENT_DELTA_ONLY",
    "SUBAGENT_ENABLE",
    "SUBAGENT_EXHAUSTED",
    "SUBAGENT_SKIP",
    "TOOL_OUTPUT_RATIO",
    "choose_context_fit_remediation",
    "classify_context_fit",
    "classify_context_fit_with_confidence",
    "fit_window_override",
    "next_r2_budget",
    "parse_context_fit_flags",
    "reduce_tool_catalog",
    "remediation_backoff_seconds",
    "remediation_caps_exceeded",
]
