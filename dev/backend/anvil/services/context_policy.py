"""Pure context policy: windows, thresholds, failures, slots and delivery.

This module is the single, dependency-free seam for context cost decisions.
It performs no DB access and no I/O: callers pass the relevant config values,
which keeps every decision unit-testable with plain values.

Semantics follow ADR-0006 (per-Slice context, no Cycle slot), ADR-0007 (a
backend restart is not an agent failure) and ADR-0011/0015 (Task-level reply
slot). Callers that must temporarily preserve legacy behaviour pass an explicit
compatibility argument rather than forking the policy.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum

from .failure_attribution import (
    HARNESS, INFRASTRUCTURE, ROLE, attribute,
)
from .failure_taxonomy import (
    FAILURE_LOGICAL_STEP_BUDGET_EXCEEDED,
    FAILURE_SLICE_BUDGET_EXCEEDED,
    FAILURE_STEP_WAKE_BUDGET_EXHAUSTED,
    FAILURE_TOKEN_BUDGET_EXCEEDED,
)

# ---- Slot vocabulary -------------------------------------------------------

GLOBAL_TASK_KEY = "__global__"
CONTEXT_SEP = "::slice::"
CONTEXT_STAGE_SEP = "::stage::"
REPLY_STAGE = "reply"
AUX_STAGE_PREFIX = "aux:"

# ---- Window / budget defaults ---------------------------------------------

#: Conservative default; matches Anvil's task context budget.
DEFAULT_CONTEXT_WINDOW = 200_000
#: A gateway ``[1m]`` alias is a label, not a real 1M model window.
GATEWAY_ALIAS_WINDOW = 200_000
CIC_RESET_RATIO = 0.8
HARD_RESET_RATIO = 0.9
OUTPUT_RESERVE_TOKENS = 32_000
HINT_RATIO = 0.5
TASK_CONTEXT_BUDGET_TOKENS = 200_000
#: Native auto-compaction below this window thrashes and costs more than it saves.
AUTO_COMPACT_MIN_WINDOW = 150_000

# ---- Failure categories ----------------------------------------------------

TECHNICAL = "technical"
HUMAN = "human"
RESTART = "restart"
UNKNOWN = "unknown"

#: Human decisions preserve the Slice session; they are never technical.
HUMAN_FAILURE_CLASSES = frozenset({
    "human_rejected", "human_rework", "rework", "rejected",
    "cancelled", "canceled", "out_of_scope", "abandoned_by_user",
    "clarification", "waiting_human",
})

#: ADR-0007: backend restart is not agent failure.
RESTART_CLASSES = frozenset({"system_restart"})

# ---- Delivery modes --------------------------------------------------------

COLD = "cold"
WARM = "warm"


def _positive(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _normalized(value) -> str:
    return str(value).strip().lower() if value is not None else ""


# ---- Model window / effective window --------------------------------------


def model_window_info(model_id: str | None, *,
                      configured: dict | None = None,
                      default_window: int = DEFAULT_CONTEXT_WINDOW,
                      gateway_1m_window: int = GATEWAY_ALIAS_WINDOW,
                      ) -> tuple[int, bool]:
    """Return ``(window, known)`` for one model id.

    Explicit configuration wins. Name inference treats ``1m`` as a gateway alias
    (200K by default) rather than a real 1M window; a genuine 1M model must be
    configured explicitly. ``known`` is False only for the fallback default.
    """
    model = (model_id or "").strip()
    mapped = (configured or {}).get(model)
    if mapped:
        return int(mapped), True
    low = model.lower()
    if "1m" in low:
        return int(gateway_1m_window), True
    if "200k" in low:
        return 200_000, True
    if "128k" in low:
        return 128_000, True
    return int(default_window), False


def model_window(model_id: str | None, *, configured: dict | None = None,
                 default_window: int = DEFAULT_CONTEXT_WINDOW,
                 gateway_1m_window: int = GATEWAY_ALIAS_WINDOW) -> int:
    """Resolve a single model id's effective model window."""
    return model_window_info(
        model_id, configured=configured, default_window=default_window,
        gateway_1m_window=gateway_1m_window)[0]


def effective_context_window(model_window_value: int, *,
                             task_context_budget: int = 0) -> int:
    """Effective window = ``min(model_window, task_context_budget)``.

    A non-positive budget means "no task budget": the model window stands.
    """
    window = max(1, int(model_window_value))
    budget = _positive(task_context_budget)
    return min(window, budget) if budget is not None else window


def auto_compact_window(value=None, *, default_window: int = DEFAULT_CONTEXT_WINDOW,
                        floor: int = AUTO_COMPACT_MIN_WINDOW) -> int:
    """Clamp the runtime's native auto-compact window (#362).

    Missing/non-positive values fall back to the conservative 200K default.
    Values below the floor are raised to it: compacting too early is more
    expensive than a bounded 200K session.
    """
    requested = _positive(value)
    window = int(default_window) if requested is None else requested
    return max(1, int(floor), window)


def strategy_context_window(candidates, *, floors=()) -> int:
    """Conservative window: smallest positive candidate or floor.

    The engine may route to any model in its pool, so it must budget for the
    smallest one. Non-positive / missing entries are ignored.
    """
    windows = [n for n in (_positive(c) for c in candidates) if n is not None]
    windows.extend(n for n in (_positive(f) for f in floors) if n is not None)
    if not windows:
        return DEFAULT_CONTEXT_WINDOW
    return max(1, min(windows))


# ---- Thresholds ------------------------------------------------------------


def cic_threshold(window: int, *, override: int = 0,
                  reset_ratio: float = CIC_RESET_RATIO,
                  task_context_budget: int = TASK_CONTEXT_BUDGET_TOKENS) -> int:
    """Cold-wake / CIC rotation threshold.

    An explicit absolute override wins; otherwise it is ``window * ratio``.
    A positive task budget caps the result, so a 1M model still rotates at the
    200K task budget.
    """
    if override > 0:
        base = int(override)
    else:
        base = max(1, int(int(window) * float(reset_ratio)))
    budget = _positive(task_context_budget)
    return min(base, budget) if budget is not None else base


def hint_threshold(window: int, *, hint_ratio: float = HINT_RATIO) -> int:
    """Warn the role once this fraction of the window is in use."""
    return max(1, int(int(window) * float(hint_ratio)))


def hard_threshold(window: int, *, reset_ratio: float = HARD_RESET_RATIO,
                   output_reserve: int = OUTPUT_RESERVE_TOKENS) -> int:
    """Single-turn hard limit; ``0`` ratio disables it (window + 1).

    The reserve is subtracted after applying the ratio, so a 200K window at
    0.9 leaves room for the response: ``0.9 * 200K - 32K = 148K`` (#362).
    """
    window = int(window)
    if reset_ratio <= 0:
        return window + 1
    reserve = max(0, int(output_reserve))
    limit = int(window * min(float(reset_ratio), 1.0)) - reserve
    return max(1, limit)


# ---- Per-Run token budget (#369) -------------------------------------------

RUN_BUDGET_DISABLED = "disabled"
RUN_BUDGET_OK = "ok"
RUN_BUDGET_WARNING = "warning"
RUN_BUDGET_EXCEEDED = "exceeded"

#: Distinct failure class for an enforced per-Run budget breach. It is not a
#: technical failure (the role did nothing wrong), and auto-recovery must not
#: retry it: a human decides whether to raise the cap or split the Slice.
RUN_BUDGET_FAILURE_CLASS = FAILURE_TOKEN_BUDGET_EXCEEDED
#: Aggregate levels (#376). Both are non-retryable for the same reason; the
#: Slice level spans Runs, the Logical Step level spans Cycles.
SLICE_BUDGET_FAILURE_CLASS = FAILURE_SLICE_BUDGET_EXCEEDED
LOGICAL_STEP_BUDGET_FAILURE_CLASS = FAILURE_LOGICAL_STEP_BUDGET_EXCEEDED
#: Step-level total wake budget (#370). Non-retryable: another nudge or
#: automatic recovery is exactly what the budget forbids.
STEP_WAKE_BUDGET_FAILURE_CLASS = FAILURE_STEP_WAKE_BUDGET_EXHAUSTED


def step_wake_units(nudge_count, recovery_count, *,
                    nudges_per_recovery: int) -> int:
    """Wake units a step already spent.

    Each watchdog nudge costs one unit; each automatic recovery costs the
    maximum nudges of one attempt (``STEP_MAX_NUDGES``), because it respawns
    the attempt. Counts are clamped at zero so bad stored values cannot make a
    step look cheaper than it is.
    """
    nudges = max(1, int(nudges_per_recovery))
    return (max(0, int(nudge_count))
            + max(0, int(recovery_count)) * nudges)


def step_wake_exhausted(nudge_count, recovery_count, *, budget: int,
                        nudges_per_recovery: int,
                        extra_nudges: int = 0,
                        extra_recoveries: int = 0) -> bool:
    """Whether spending ``extra_nudges``/``extra_recoveries`` would exceed cap.

    A non-positive budget disables the check (legacy behaviour). The decision
    is inclusive: landing exactly on the budget is allowed; one more wake unit
    is not.
    """
    budget = int(budget)
    if budget <= 0:
        return False
    units = step_wake_units(
        max(0, int(nudge_count)) + max(0, int(extra_nudges)),
        max(0, int(recovery_count)) + max(0, int(extra_recoveries)),
        nudges_per_recovery=nudges_per_recovery)
    return units > budget


def run_budget_state(total_tokens: int, budget_tokens: int, *,
                     warn_ratio: float = 0.8) -> str:
    """Classify cumulative Run usage against a token budget.

    A non-positive budget disables the check. ``warning`` is emitted at or
    above ``budget * warn_ratio``; ``exceeded`` only once usage reaches the
    budget itself. Negative usage is treated as zero.
    """
    budget = int(budget_tokens)
    if budget <= 0:
        return RUN_BUDGET_DISABLED
    used = max(0, int(total_tokens))
    if used >= budget:
        return RUN_BUDGET_EXCEEDED
    try:
        ratio = float(warn_ratio)
    except (TypeError, ValueError):
        ratio = 0.8
    if ratio > 0 and used >= budget * ratio:
        return RUN_BUDGET_WARNING
    return RUN_BUDGET_OK


# ---- Failure classification ------------------------------------------------


def failure_category(failure_class=None, *, suspend_kind=None) -> str:
    """Classify stored failure evidence deterministically.

    Returns ``restart``, ``human``, ``technical`` or ``unknown``. Restart is
    checked first so ``system_restart`` never counts as agent failure
    (ADR-0007). Human decisions preserve the Slice session.
    """
    failure_class = _normalized(failure_class)
    suspend_kind = _normalized(suspend_kind)
    evidence = (failure_class, suspend_kind)
    if any(value in RESTART_CLASSES for value in evidence):
        return RESTART
    if any(value in HUMAN_FAILURE_CLASSES for value in evidence):
        return HUMAN
    attribution = attribute(failure_class, suspend_kind=suspend_kind)
    if attribution in (INFRASTRUCTURE, HARNESS, ROLE):
        return TECHNICAL
    return UNKNOWN


def is_technical_failure(failure_class=None, *, suspend_kind=None) -> bool:
    """Whether a failure should clear the Slice session and retry cold."""
    return failure_category(
        failure_class, suspend_kind=suspend_kind) == TECHNICAL


def is_system_restart(failure_class=None, *, suspend_kind=None) -> bool:
    """Whether the evidence is a backend restart (ADR-0007), not agent failure."""
    return failure_category(
        failure_class, suspend_kind=suspend_kind) == RESTART


# ---- Context Slot resolution ----------------------------------------------


def global_slot(*, stage: str | None = None) -> str:
    """No-task slot; byte-identical to ``__global__`` when no stage is given."""
    stage_text = str(stage or "").strip()
    if stage_text:
        return f"{GLOBAL_TASK_KEY}{CONTEXT_STAGE_SEP}{stage_text}"
    return GLOBAL_TASK_KEY


def aux_slot(run_id: str, *, stage: str | None = None) -> str:
    """Fresh no-task aux slot: ``aux:<run_id>`` stage on ``__global__``."""
    stage_text = str(stage or "").strip()
    if not stage_text:
        stage_text = f"{AUX_STAGE_PREFIX}{run_id}"
    return global_slot(stage=stage_text)


def reply_slot(task_id: str) -> str:
    """Task-level reply slot ``(task_id, stage='reply')``.

    Slice/cycle identity is intentionally ignored: there is no Cycle-level
    reply slot (ADR-0006/0011/0015).
    """
    text = str(task_id or "").strip()
    if not text:
        return global_slot(stage=REPLY_STAGE)
    return f"{text}{CONTEXT_STAGE_SEP}{REPLY_STAGE}"


# ---- Warm vs cold delivery -------------------------------------------------


def delivery_mode(*, cic_pending: bool, has_native_session: bool) -> str:
    """Cold when a new session is pending or the session cannot be resumed."""
    return COLD if (cic_pending or not has_native_session) else WARM


def is_cold_delivery(cic_pending: bool) -> bool:
    """Legacy queue branch: a pending CIC always means a cold delivery."""
    return bool(cic_pending)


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
    "AUTO_COMPACT_MIN_WINDOW",
    "AUX_STAGE_PREFIX",
    "CIC_RESET_RATIO",
    "COLD",
    "CONTEXT_SEP",
    "CONTEXT_STAGE_SEP",
    "DEFAULT_CONTEXT_WINDOW",
    "GATEWAY_ALIAS_WINDOW",
    "GLOBAL_TASK_KEY",
    "HARD_RESET_RATIO",
    "HINT_RATIO",
    "HUMAN",
    "HUMAN_FAILURE_CLASSES",
    "LOGICAL_STEP_BUDGET_FAILURE_CLASS",
    "OUTPUT_RESERVE_TOKENS",
    "RESTART",
    "RESTART_CLASSES",
    "REPLY_STAGE",
    "RUN_BUDGET_DISABLED",
    "RUN_BUDGET_EXCEEDED",
    "RUN_BUDGET_FAILURE_CLASS",
    "RUN_BUDGET_OK",
    "RUN_BUDGET_WARNING",
    "SLICE_BUDGET_FAILURE_CLASS",
    "STEP_WAKE_BUDGET_FAILURE_CLASS",
    "step_wake_exhausted",
    "step_wake_units",
    "TASK_CONTEXT_BUDGET_TOKENS",
    "TECHNICAL",
    "UNKNOWN",
    "WARM",
    "auto_compact_window",
    "aux_slot",
    "cic_threshold",
    "delivery_mode",
    "effective_context_window",
    "fit_window_override",
    "failure_category",
    "global_slot",
    "hard_threshold",
    "hint_threshold",
    "is_cold_delivery",
    "is_system_restart",
    "is_technical_failure",
    "model_window",
    "model_window_info",
    "reply_slot",
    "run_budget_state",
    "strategy_context_window",
    # Context-fit remediation (#380/#381)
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
    "SUBAGENT_ACTIONS",
    "SUBAGENT_DELTA_ONLY",
    "SUBAGENT_ENABLE",
    "SUBAGENT_EXHAUSTED",
    "SUBAGENT_SKIP",
    "TOOL_OUTPUT_RATIO",
    "choose_context_fit_remediation",
    "classify_context_fit",
    "classify_context_fit_with_confidence",
    "parse_context_fit_flags",
    "reduce_tool_catalog",
    "remediation_backoff_seconds",
    "remediation_caps_exceeded",
    "R2_BUDGET_MAX_TOKENS",
    "R2_BUDGET_START_TOKENS",
    "R2_BUDGET_STEP_TOKENS",
    "next_r2_budget",
]
