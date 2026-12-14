"""ContextBudget: one owner for a Run's effective window and thresholds.

Before this module, the effective-window math lived in the context engine,
the runtime invocation builder re-derived the auto-compact window, and the
per-step override was read through a separate CRUD module. Those copies could
drift, so this module owns the composition:

- the pure resolution (``resolve_context_budget``) answers "what is this Run's
  effective window, CIC threshold, hard limit, hint threshold and runtime
  auto-compact window?";
- the adapter (``get_step_override`` / ``set_step_override`` /
  ``clear_step_override`` / ``override_for_run``) owns the additive
  ``context_fit_step_overrides`` row and caches it per Run;
- the process config builder (``process_budget_config``) is the one place that
  snapshots ``anvil.config`` plus the context-fit global cap for the engine,
  status surface and graph runtime.

The resolution delegates every primitive to ``context_window_policy`` on purpose: the
policy stays the single source of truth for window, threshold and alias
semantics, while this module owns how they compose for one Run. Behaviour is
byte-equivalent to the previous engine/runtime composition for the same
inputs.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace

from .. import config
from ..util import jdumps, jloads, now_iso
from . import context_fit_policy, context_window_policy

DEFAULT_GLOBAL_CAP = context_fit_policy.DEFAULT_CONTEXT_FIT_GLOBAL_CAP


@dataclass(frozen=True, slots=True)
class ContextBudgetConfig:
    """Inputs the resolution needs, passed explicitly by the caller.

    ``model_windows`` is the explicit model-id mapping (a gateway alias is
    never inferred as a real 1M window). ``global_floor`` is the process-wide
    window floor; ``context_window_floor`` on the resolve call is the role's
    own floor. ``global_cap`` bounds a per-step override.
    """

    model_windows: dict | None = None
    default_window: int = context_window_policy.DEFAULT_CONTEXT_WINDOW
    gateway_1m_window: int = context_window_policy.GATEWAY_ALIAS_WINDOW
    global_floor: int = 0
    task_context_budget: int = 0
    cic_override: int = 0
    cic_reset_ratio: float = context_window_policy.CIC_RESET_RATIO
    hint_ratio: float = context_window_policy.HINT_RATIO
    hard_reset_ratio: float = context_window_policy.HARD_RESET_RATIO
    output_reserve: int = context_window_policy.OUTPUT_RESERVE_TOKENS
    auto_compact_default: int = context_window_policy.DEFAULT_CONTEXT_WINDOW
    auto_compact_floor: int = context_window_policy.AUTO_COMPACT_MIN_WINDOW
    global_cap: int = DEFAULT_GLOBAL_CAP


@dataclass(frozen=True, slots=True)
class ContextBudget:
    """The resolved budget for one Run; every caller reads the same values."""

    model_window: int
    model_window_known: bool
    active_window: int
    strategy_window: int
    effective_window: int
    override_window: int
    cic_threshold: int
    hint_threshold: int
    hard_threshold: int
    runtime_window: int

    @property
    def has_override(self) -> bool:
        return self.override_window > 0


def process_budget_config() -> ContextBudgetConfig:
    """Snapshot the process-wide budget inputs from config and env flags.

    Every caller that resolves a budget for a Run or status snapshot reads
    this config, so a changed window/flag cannot apply to only one surface.
    """
    return ContextBudgetConfig(
        model_windows=config.MODEL_CONTEXT_WINDOWS,
        default_window=int(config.DEFAULT_CONTEXT_WINDOW),
        global_floor=int(config.CONTEXT_WINDOW_FLOOR),
        task_context_budget=int(
            getattr(config, "TASK_CONTEXT_BUDGET_TOKENS", 0) or 0),
        cic_override=int(config.CIC_THRESHOLD_TOKENS),
        cic_reset_ratio=float(config.CIC_RESET_RATIO),
        hint_ratio=float(config.CONTEXT_HINT_RATIO),
        hard_reset_ratio=float(config.CONTEXT_HARD_RESET_RATIO),
        output_reserve=int(config.CONTEXT_OUTPUT_RESERVE_TOKENS),
        auto_compact_default=int(config.CLAUDE_AUTO_COMPACT_WINDOW),
        global_cap=context_fit_policy.parse_context_fit_flags().global_cap,
    )


def resolve_conservative_budget(
        config: ContextBudgetConfig | None = None) -> ContextBudget:
    """Conservative budget for a role with no live process or Run.

    A dead role has no model, pool, floor, task budget or override to
    consult: only the process default window and threshold ratios apply.
    """
    base = config or process_budget_config()
    conservative = replace(
        base,
        model_windows=None,
        global_floor=0,
        task_context_budget=0,
    )
    return resolve_context_budget(model_id=None, config=conservative)


def _cap(value) -> int:
    cap = context_window_policy.positive_int(value)
    return cap if cap is not None else DEFAULT_GLOBAL_CAP


def model_window_info(
        model_id: str | None, *,
        config: ContextBudgetConfig | None = None) -> tuple[int, bool]:
    """Resolve one model id's ``(window, known)`` from the process config."""
    cfg = config or process_budget_config()
    return context_window_policy.model_window_info(
        model_id,
        configured=cfg.model_windows,
        default_window=cfg.default_window,
        gateway_1m_window=cfg.gateway_1m_window)


def resolve_context_budget(
        *,
        model_id: str | None = None,
        model_pool=(),
        adaptive_window=None,
        context_window_floor=None,
        override_window=0,
        config: ContextBudgetConfig | None = None,
) -> ContextBudget:
    """Resolve one Run's effective window, thresholds and runtime window.

    With a positive ``override_window`` the override (clamped by the global
    cap) *is* the effective window, exactly like the R2 path: it deliberately
    exceeds the model window for the next retry. Without an override, the
    effective window is ``min(strategy_window, task_context_budget)`` where the
    strategy window is the smallest of the active model, the model pool and the
    role/global floors.
    """
    cfg = config or ContextBudgetConfig()
    model_window, known = context_window_policy.model_window_info(
        model_id,
        configured=cfg.model_windows,
        default_window=cfg.default_window,
        gateway_1m_window=cfg.gateway_1m_window)
    active = model_window
    adaptive = context_window_policy.positive_int(adaptive_window)
    if adaptive is not None:
        active = min(active, adaptive)

    candidates = [active]
    candidates.extend(
        context_window_policy.model_window(
            model,
            configured=cfg.model_windows,
            default_window=cfg.default_window,
            gateway_1m_window=cfg.gateway_1m_window)
        for model in (model_pool or ()))
    strategy = context_window_policy.strategy_context_window(
        candidates, floors=(context_window_floor, cfg.global_floor))

    requested_override = context_window_policy.positive_int(override_window) or 0
    if requested_override:
        cap = _cap(cfg.global_cap)
        override = max(1, min(requested_override, cap))
        effective = override
    else:
        override = 0
        effective = context_window_policy.effective_context_window(
            strategy, task_context_budget=cfg.task_context_budget)

    # The CIC override is still bounded by the *stored* override, exactly as
    # the engine did before #395; the effective window is the clamped one.
    cic_budget = requested_override or cfg.task_context_budget
    cic = context_window_policy.cic_threshold(
        effective,
        override=cfg.cic_override,
        reset_ratio=cfg.cic_reset_ratio,
        task_context_budget=cic_budget)
    hint = context_window_policy.hint_threshold(
        effective, hint_ratio=cfg.hint_ratio)
    hard = context_window_policy.hard_threshold(
        effective,
        reset_ratio=cfg.hard_reset_ratio,
        output_reserve=cfg.output_reserve)
    runtime_base = override if override else cfg.auto_compact_default
    runtime = context_window_policy.auto_compact_window(
        runtime_base,
        default_window=cfg.auto_compact_default,
        floor=cfg.auto_compact_floor)

    return ContextBudget(
        model_window=int(model_window),
        model_window_known=bool(known),
        active_window=int(active),
        strategy_window=int(strategy),
        effective_window=int(effective),
        override_window=int(override),
        cic_threshold=int(cic),
        hint_threshold=int(hint),
        hard_threshold=int(hard),
        runtime_window=int(runtime),
    )


# ---- Per-step override adapter (#386 storage, owned here since #394) -------


def get_step_override(conn: sqlite3.Connection, workflow_id,
                      step_id) -> dict | None:
    """Read one step's override; missing workflow/step means "use defaults"."""
    if not workflow_id or not step_id:
        return None
    row = conn.execute(
        "SELECT * FROM context_fit_step_overrides "
        "WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()
    if row is None:
        return None
    catalog = jloads(row["catalog_json"], {})
    if not isinstance(catalog, dict):
        catalog = {}
    return {
        "workflow_id": row["workflow_id"],
        "step_id": row["step_id"],
        "window_tokens": row["window_tokens"],
        "skills": catalog.get("skills"),
        "mcp": catalog.get("mcp"),
        "updated_at": row["updated_at"],
    }


def set_step_override(conn: sqlite3.Connection, workflow_id: str,
                      step_id: str, *, window_tokens=None,
                      skills=None, mcp=None,
                      now: str | None = None) -> dict:
    """Merge an override for one step; ``None`` keeps the existing value."""
    existing = get_step_override(conn, workflow_id, step_id) or {}
    window = (int(window_tokens) if window_tokens is not None
              else existing.get("window_tokens"))
    catalog_skills = (list(skills) if skills is not None
                      else existing.get("skills"))
    catalog_mcp = (list(mcp) if mcp is not None else existing.get("mcp"))
    stamp = now or now_iso()
    catalog = {"skills": catalog_skills or [], "mcp": catalog_mcp or []}
    conn.execute(
        "INSERT INTO context_fit_step_overrides "
        "(workflow_id, step_id, window_tokens, catalog_json, updated_at) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT(workflow_id, step_id) DO UPDATE SET "
        "window_tokens=excluded.window_tokens, "
        "catalog_json=excluded.catalog_json, updated_at=excluded.updated_at",
        (workflow_id, step_id, window, jdumps(catalog), stamp))
    return {"window_tokens": window, **catalog, "updated_at": stamp}


def clear_step_override(conn: sqlite3.Connection, workflow_id: str,
                        step_id: str) -> None:
    """Drop one step's override; the next Run falls back to the defaults."""
    conn.execute(
        "DELETE FROM context_fit_step_overrides "
        "WHERE workflow_id=? AND step_id=?", (workflow_id, step_id))


def override_for_run(conn: sqlite3.Connection, run_id) -> dict | None:
    """Resolve a Run's workflow/step and read that step's override."""
    if not run_id:
        return None
    row = conn.execute(
        "SELECT workflow_id, step_id FROM runs WHERE id=?",
        (run_id,)).fetchone()
    if row is None:
        return None
    return get_step_override(conn, row["workflow_id"], row["step_id"])


class RunOverrideCache:
    """Run-scoped override cache, mirroring the role's previous memo fields.

    Threshold checks run many times per wake; this keeps the adapter to one
    query per Run. Re-assignment to a different Run reloads; ``invalidate``
    forces a reload after remediation writes an override.
    """

    def __init__(self) -> None:
        self._run_id: str | None = None
        self._override: dict | None = None
        self._loaded = False

    def load(self, conn: sqlite3.Connection, run_id) -> dict | None:
        key = str(run_id) if run_id else None
        if key is not None and self.is_loaded(key):
            return self._override
        override = override_for_run(conn, key) if key else None
        self._run_id = key
        self._override = override
        self._loaded = True
        return override

    def is_loaded(self, run_id) -> bool:
        return self._loaded and self._run_id == (
            str(run_id) if run_id else None)

    def peek(self, run_id) -> dict | None:
        """Return the cached override; raise ``KeyError`` if not loaded."""
        if not self.is_loaded(run_id):
            raise KeyError(f"override for run {run_id!r} is not cached")
        return self._override

    def store(self, run_id, override: dict | None) -> None:
        self._run_id = str(run_id) if run_id else None
        self._override = override
        self._loaded = True

    def invalidate(self) -> None:
        self._run_id = None
        self._override = None
        self._loaded = False


def resolve_for_run(
        conn: sqlite3.Connection,
        *,
        run_id,
        model_id: str | None = None,
        model_pool=(),
        adaptive_window=None,
        context_window_floor=None,
        config: ContextBudgetConfig | None = None,
        cache: RunOverrideCache | None = None,
) -> ContextBudget:
    """Adapter: read the Run's override once, then resolve its budget."""
    override = (cache.load(conn, run_id) if cache is not None
                else override_for_run(conn, run_id)) or {}
    return resolve_context_budget(
        model_id=model_id,
        model_pool=model_pool,
        adaptive_window=adaptive_window,
        context_window_floor=context_window_floor,
        override_window=override.get("window_tokens") or 0,
        config=config)
