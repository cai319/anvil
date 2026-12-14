"""Pure window policy: windows, thresholds, failures, slots and delivery.

Half of the old ``context_policy`` grab bag (#398). This module owns the
decisions tied to a model/task window: the effective window, CIC/hint/hard
thresholds, per-Run budget classification, failure categories, Context Slot
names and warm-vs-cold delivery. It performs no DB access and no I/O.

Semantics follow ADR-0006 (per-Slice context, no Cycle slot), ADR-0007 (a
backend restart is not an agent failure) and ADR-0011/0015 (Task-level reply
slot).
"""
from __future__ import annotations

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


def positive_int(value) -> int | None:
    """Parse a positive integer; missing/invalid/non-positive means ``None``."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def normalized_text(value) -> str:
    """Lowercase, trimmed text for enum-like labels; ``None`` becomes ``''``."""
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
    budget = positive_int(task_context_budget)
    return min(window, budget) if budget is not None else window


def auto_compact_window(value=None, *, default_window: int = DEFAULT_CONTEXT_WINDOW,
                        floor: int = AUTO_COMPACT_MIN_WINDOW) -> int:
    """Clamp the runtime's native auto-compact window (#362).

    Missing/non-positive values fall back to the conservative 200K default.
    Values below the floor are raised to it: compacting too early is more
    expensive than a bounded 200K session.
    """
    requested = positive_int(value)
    window = int(default_window) if requested is None else requested
    return max(1, int(floor), window)


def strategy_context_window(candidates, *, floors=()) -> int:
    """Conservative window: smallest positive candidate or floor.

    The engine may route to any model in its pool, so it must budget for the
    smallest one. Non-positive / missing entries are ignored.
    """
    windows = [n for n in (positive_int(c) for c in candidates) if n is not None]
    windows.extend(n for n in (positive_int(f) for f in floors) if n is not None)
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
    budget = positive_int(task_context_budget)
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
    failure_class = normalized_text(failure_class)
    suspend_kind = normalized_text(suspend_kind)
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
    "TASK_CONTEXT_BUDGET_TOKENS",
    "TECHNICAL",
    "UNKNOWN",
    "WARM",
    "auto_compact_window",
    "aux_slot",
    "cic_threshold",
    "delivery_mode",
    "effective_context_window",
    "failure_category",
    "global_slot",
    "hard_threshold",
    "hint_threshold",
    "is_cold_delivery",
    "is_system_restart",
    "is_technical_failure",
    "model_window",
    "model_window_info",
    "normalized_text",
    "positive_int",
    "reply_slot",
    "run_budget_state",
    "step_wake_exhausted",
    "step_wake_units",
    "strategy_context_window",
]
