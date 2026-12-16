"""#394: ContextBudget is the single owner of a Run's effective window.

The resolution must reproduce today's engine/runtime composition for every
input: gateway-alias windows, model pools, role/global floors, the task budget
and the per-step R2 override. The adapter must own the existing
``context_fit_step_overrides`` row and cache it per Run.
"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_budget as budget
from anvil.services import context_window_policy as policy
from anvil.services import workflow as wf_service
from anvil.util import now_iso

CFG = budget.ContextBudgetConfig(
    model_windows={"big-model": 1_000_000},
    default_window=200_000,
    global_floor=0,
    task_context_budget=200_000,
    auto_compact_default=200_000,
    global_cap=400_000,
)


def _resolve(**kwargs):
    return budget.resolve_context_budget(cfg=CFG, **kwargs)


def test_gateway_alias_budget_matches_engine_thresholds():
    got = _resolve(model_id="deepseek-flash[1m]")
    assert got.model_window == 200_000
    assert got.model_window_known is True
    assert got.active_window == 200_000
    assert got.strategy_window == 200_000
    assert got.effective_window == 200_000
    assert got.has_override is False
    assert got.cic_threshold == 160_000
    assert got.hint_threshold == 100_000
    assert got.hard_threshold == 148_000
    assert got.runtime_window == 200_000


def test_small_model_in_pool_lowers_every_threshold():
    got = _resolve(
        model_id="deepseek-flash[1m]", model_pool=["model-128k"])
    assert got.model_window == 200_000
    assert got.strategy_window == 128_000
    assert got.effective_window == 128_000
    assert got.cic_threshold == 102_400
    assert got.hint_threshold == 64_000
    assert got.hard_threshold == 83_200
    # The runtime window is the native auto-compact default, not the pool.
    assert got.runtime_window == 200_000


def test_explicit_1m_configuration_is_not_capped_without_a_task_budget():
    cfg = budget.ContextBudgetConfig(
        model_windows={"big-model": 1_000_000},
        task_context_budget=0,
        auto_compact_default=200_000,
    )
    got = budget.resolve_context_budget(
        model_id="big-model", cfg=cfg)
    assert got.effective_window == 1_000_000
    assert got.cic_threshold == 800_000
    assert got.hint_threshold == 500_000
    assert got.hard_threshold == 868_000
    assert got.runtime_window == 200_000


def test_role_and_global_floors_are_the_smallest_candidate():
    got = _resolve(
        model_id="big-model", context_window_floor=64_000)
    assert got.strategy_window == 64_000
    assert got.effective_window == 64_000

    cfg = budget.ContextBudgetConfig(
        model_windows={"big-model": 1_000_000},
        global_floor=96_000,
        task_context_budget=0,
    )
    assert budget.resolve_context_budget(
        model_id="big-model", cfg=cfg).effective_window == 96_000


def test_adaptive_window_limits_the_active_model():
    got = budget.resolve_context_budget(
        model_id="big-model", adaptive_window=100_000,
        cfg=budget.ContextBudgetConfig(
            model_windows={"big-model": 1_000_000},
            task_context_budget=200_000))
    assert got.active_window == 100_000
    assert got.effective_window == 100_000


def test_task_budget_caps_effective_window_and_thresholds():
    cfg = budget.ContextBudgetConfig(task_context_budget=100_000)
    got = budget.resolve_context_budget(
        model_id="deepseek-flash[1m]", cfg=cfg)
    assert got.effective_window == 100_000
    assert got.cic_threshold == 80_000
    assert got.hint_threshold == 50_000
    assert got.hard_threshold == 58_000


def test_override_raises_the_effective_window_for_the_next_retry():
    got = _resolve(
        model_id="deepseek-flash[1m]", override_window=240_000)
    assert got.has_override is True
    assert got.override_window == 240_000
    # The override deliberately exceeds the model window for this retry.
    assert got.effective_window == 240_000
    assert got.cic_threshold == 192_000
    assert got.hint_threshold == 120_000
    assert got.hard_threshold == 184_000
    assert got.runtime_window == 240_000


def test_override_is_clamped_by_the_global_cap():
    got = _resolve(
        model_id="deepseek-flash[1m]", override_window=500_000)
    assert got.override_window == 400_000
    assert got.effective_window == 400_000
    assert got.cic_threshold == 320_000
    assert got.hard_threshold == 328_000
    assert got.runtime_window == 400_000


def test_runtime_window_respects_the_auto_compact_floor():
    got = _resolve(
        model_id="deepseek-flash[1m]", override_window=100_000)
    assert got.effective_window == 100_000
    # Compacting below 150K thrashes; the runtime floor wins.
    assert got.runtime_window == 150_000


def test_unknown_model_reports_the_default_as_unknown():
    got = _resolve(model_id="mystery")
    assert got.model_window == 200_000
    assert got.model_window_known is False


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "budget.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','running',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=? WHERE id='R1'",
        (wf["id"], "S1"))
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def test_override_adapter_roundtrip_merges_and_clears(env):
    conn, wid = env
    budget.set_step_override(
        conn, wid, "S1", window_tokens=300_000,
        skills=["a"], mcp=["m1"])
    override = budget.get_step_override(conn, wid, "S1")
    assert override["window_tokens"] == 300_000
    assert override["skills"] == ["a"]
    assert override["mcp"] == ["m1"]

    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    override = budget.get_step_override(conn, wid, "S1")
    assert override["window_tokens"] == 240_000
    assert override["skills"] == ["a"]

    budget.clear_step_override(conn, wid, "S1")
    assert budget.get_step_override(conn, wid, "S1") is None


def test_override_for_run_resolves_workflow_and_step(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    assert budget.override_for_run(conn, "R1")["window_tokens"] == 240_000
    assert budget.override_for_run(conn, "missing") is None


def test_resolve_for_run_reads_once_and_caches_per_run(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=300_000)
    cache = budget.RunOverrideCache()

    first = budget.resolve_for_run(
        conn, run_id="R1", model_id="deepseek-flash[1m]",
        cfg=CFG, cache=cache)
    assert first.effective_window == 300_000

    # A second read must not hit the DB: the cache serves the same row.
    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    cached = budget.resolve_for_run(
        conn, run_id="R1", model_id="deepseek-flash[1m]",
        cfg=CFG, cache=cache)
    assert cached.effective_window == 300_000

    cache.invalidate()
    fresh = budget.resolve_for_run(
        conn, run_id="R1", model_id="deepseek-flash[1m]",
        cfg=CFG, cache=cache)
    assert fresh.effective_window == 240_000


def test_resolve_for_run_without_override_uses_defaults(env):
    conn, _ = env
    got = budget.resolve_for_run(
        conn, run_id="R1", model_id="deepseek-flash[1m]", cfg=CFG)
    assert got.has_override is False
    assert got.effective_window == 200_000
    assert got.cic_threshold == 160_000


def test_resolution_matches_policy_primitives_for_override_paths():
    """The override path composes exactly the primitives it always did."""
    got = _resolve(
        model_id="deepseek-flash[1m]", override_window=240_000)
    window = min(240_000, 400_000)
    assert got.effective_window == policy.effective_context_window(
        window, task_context_budget=window)
    assert got.cic_threshold == policy.cic_threshold(
        got.effective_window, override=0,
        reset_ratio=policy.CIC_RESET_RATIO,
        task_context_budget=window)
    assert got.hard_threshold == policy.hard_threshold(
        got.effective_window,
        reset_ratio=policy.HARD_RESET_RATIO,
        output_reserve=policy.OUTPUT_RESERVE_TOKENS)
    assert got.runtime_window == policy.auto_compact_window(
        window, floor=policy.AUTO_COMPACT_MIN_WINDOW)


# ---- #405: one process config for engine, status and runtime -----------------


def test_process_budget_config_reads_config_and_flags(monkeypatch):
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {"big": 1_000_000})
    monkeypatch.setattr(config, "DEFAULT_CONTEXT_WINDOW", 180_000)
    monkeypatch.setattr(config, "CONTEXT_WINDOW_FLOOR", 64_000)
    monkeypatch.setattr(config, "TASK_CONTEXT_BUDGET_TOKENS", 150_000)
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 120_000)
    monkeypatch.setattr(config, "CIC_RESET_RATIO", 0.75)
    monkeypatch.setattr(config, "CONTEXT_HINT_RATIO", 0.4)
    monkeypatch.setattr(config, "CONTEXT_HARD_RESET_RATIO", 0.85)
    monkeypatch.setattr(config, "CONTEXT_OUTPUT_RESERVE_TOKENS", 16_000)
    monkeypatch.setattr(config, "CLAUDE_AUTO_COMPACT_WINDOW", 220_000)
    monkeypatch.setenv("CONTEXT_FIT_GLOBAL_CAP", "333000")

    assert budget.process_budget_config() == budget.ContextBudgetConfig(
        model_windows={"big": 1_000_000},
        default_window=180_000,
        global_floor=64_000,
        task_context_budget=150_000,
        cic_override=120_000,
        cic_reset_ratio=0.75,
        hint_ratio=0.4,
        hard_reset_ratio=0.85,
        output_reserve=16_000,
        auto_compact_default=220_000,
        global_cap=333_000,
    )


def test_engine_resolution_reads_the_process_budget_config(monkeypatch):
    from anvil.services.context_engine import ContextEngineMixin
    from anvil.services.daemon_common import _Role

    engine = ContextEngineMixin()
    engine.db_path = ":memory:"
    custom = budget.ContextBudgetConfig(
        model_windows={"m": 100_000}, task_context_budget=0, global_cap=400_000)
    monkeypatch.setattr(
        budget, "process_budget_config", lambda: custom)
    role = _Role(role="dev", model_id="m")
    assert engine._resolved_budget(role) == budget.resolve_context_budget(
        model_id="m", cfg=custom)


@pytest.mark.parametrize(
    "cfg_kwargs, resolve_kwargs, expected",
    [
        pytest.param(
            {"task_context_budget": 200_000, "global_cap": 400_000},
            {"model_id": "deepseek-flash[1m]"},
            {"active_window": 200_000, "strategy_window": 200_000,
             "effective_window": 200_000, "override_window": 0,
             "cic_threshold": 160_000, "hint_threshold": 100_000,
             "hard_threshold": 148_000, "runtime_window": 200_000,
             "model_window_known": True, "has_override": False},
            id="gateway-alias-200k"),
        pytest.param(
            {"task_context_budget": 200_000, "global_cap": 400_000},
            {"model_id": "model-128k"},
            {"active_window": 128_000, "strategy_window": 128_000,
             "effective_window": 128_000, "cic_threshold": 102_400,
             "hint_threshold": 64_000, "hard_threshold": 83_200,
             "runtime_window": 200_000},
            id="model-128k"),
        pytest.param(
            {"model_windows": {"big": 1_000_000},
             "task_context_budget": 100_000, "global_cap": 400_000},
            {"model_id": "big"},
            {"active_window": 1_000_000, "strategy_window": 1_000_000,
             "effective_window": 100_000, "cic_threshold": 80_000,
             "hint_threshold": 50_000, "hard_threshold": 58_000,
             "runtime_window": 200_000},
            id="task-budget-caps-explicit-1m"),
        pytest.param(
            {"model_windows": {"big": 1_000_000},
             "global_floor": 96_000, "task_context_budget": 0,
             "global_cap": 400_000},
            {"model_id": "big"},
            {"active_window": 1_000_000, "strategy_window": 96_000,
             "effective_window": 96_000, "cic_threshold": 76_800,
             "hint_threshold": 48_000, "hard_threshold": 54_400,
             "runtime_window": 200_000},
            id="global-floor"),
        pytest.param(
            {"task_context_budget": 200_000, "global_cap": 400_000},
            {"model_id": "deepseek-flash[1m]", "override_window": 500_000},
            {"override_window": 400_000, "effective_window": 400_000,
             "cic_threshold": 320_000, "hint_threshold": 200_000,
             "hard_threshold": 328_000, "runtime_window": 400_000,
             "has_override": True},
            id="override-clamped-by-global-cap"),
        pytest.param(
            {"task_context_budget": 200_000, "global_cap": 400_000},
            {"model_id": "deepseek-flash[1m]", "override_window": 100_000},
            {"active_window": 200_000, "override_window": 100_000,
             "effective_window": 100_000, "cic_threshold": 80_000,
             "hint_threshold": 50_000, "hard_threshold": 58_000,
             "runtime_window": 150_000, "has_override": True},
            id="override-respects-auto-compact-floor"),
        pytest.param(
            {"model_windows": {"big": 1_000_000},
             "task_context_budget": 0, "auto_compact_default": 200_000,
             "global_cap": 400_000},
            {"model_id": "big"},
            {"active_window": 1_000_000, "effective_window": 1_000_000,
             "cic_threshold": 800_000, "hint_threshold": 500_000,
             "hard_threshold": 868_000, "runtime_window": 200_000},
            id="explicit-1m-without-task-budget"),
    ],
)
def test_resolve_context_budget_table(cfg_kwargs, resolve_kwargs, expected):
    got = budget.resolve_context_budget(
        cfg=budget.ContextBudgetConfig(**cfg_kwargs), **resolve_kwargs)
    for field, value in expected.items():
        assert getattr(got, field) == value, field


def test_resolve_conservative_budget_ignores_run_and_task_shaping():
    cfg = budget.ContextBudgetConfig(
        model_windows={"": 1_000_000, "big": 1_000_000},
        default_window=300_000,
        global_floor=64_000,
        task_context_budget=100_000,
        cic_override=128_000,
        cic_reset_ratio=0.7,
        hint_ratio=0.5,
        hard_reset_ratio=0.9,
        output_reserve=32_000,
    )
    got = budget.resolve_conservative_budget(cfg=cfg)
    assert got.active_window == 300_000
    assert got.effective_window == 300_000
    assert got.cic_threshold == 128_000
    assert got.hint_threshold == 150_000
    assert got.hard_threshold == 238_000


def test_dead_role_status_uses_the_conservative_default():
    from anvil.services.context_engine import ContextEngineMixin

    engine = ContextEngineMixin()
    engine._roles = {}
    st = engine.status("ghost")
    assert st["alive"] is False
    assert st["status"] == "dead"
    assert st["active_context_window"] == 200_000
    assert st["context_window"] == 200_000
    assert st["cic_threshold_tokens"] == 160_000
    assert st["hint_tokens"] == 100_000
    assert st["hard_limit_tokens"] == 148_000
    # #454 memory-governance fields must default safely on bare mixins.
    assert st["rss_budget_mib"] == 0
    assert st["max_consecutive_turns"] == 0
    assert st["recycle_count"] == 0


def test_dead_role_status_preserves_explicit_config(monkeypatch):
    from anvil.services.context_engine import ContextEngineMixin

    monkeypatch.setattr(config, "DEFAULT_CONTEXT_WINDOW", 300_000)
    monkeypatch.setattr(config, "CONTEXT_WINDOW_FLOOR", 64_000)
    monkeypatch.setattr(config, "TASK_CONTEXT_BUDGET_TOKENS", 100_000)
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {"": 1_000_000})
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 128_000)
    monkeypatch.setattr(config, "CIC_RESET_RATIO", 0.7)
    monkeypatch.setattr(config, "CONTEXT_HINT_RATIO", 0.5)
    monkeypatch.setattr(config, "CONTEXT_HARD_RESET_RATIO", 0.9)
    monkeypatch.setattr(config, "CONTEXT_OUTPUT_RESERVE_TOKENS", 32_000)

    engine = ContextEngineMixin()
    engine._roles = {}
    st = engine.status("ghost")
    assert st["active_context_window"] == 300_000
    assert st["context_window"] == 300_000
    assert st["cic_threshold_tokens"] == 128_000
    assert st["hint_tokens"] == 150_000
    assert st["hard_limit_tokens"] == 238_000


def test_live_status_reports_the_resolved_budget(env):
    conn, wid = env
    engine, Role = _engine(conn)
    role = Role(role="dev", model_id="deepseek-flash[1m]",
                current_run_id="R1")
    engine._roles = {"dev": role}

    st = engine.status("dev")
    resolved = engine._resolved_budget(role)
    assert st["active_context_window"] == resolved.active_window == 200_000
    assert st["context_window"] == resolved.effective_window == 200_000
    assert st["cic_threshold_tokens"] == resolved.cic_threshold == 160_000
    assert st["hint_tokens"] == resolved.hint_threshold == 100_000
    assert st["hard_limit_tokens"] == resolved.hard_threshold == 148_000

    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    conn.commit()
    role.context_budget_cache.invalidate()
    st = engine.status("dev")
    resolved = engine._resolved_budget(role)
    assert st["active_context_window"] == resolved.active_window == 200_000
    assert st["context_window"] == resolved.effective_window == 240_000
    assert st["cic_threshold_tokens"] == resolved.cic_threshold == 192_000
    assert st["hint_tokens"] == resolved.hint_threshold == 120_000
    assert st["hard_limit_tokens"] == resolved.hard_threshold == 184_000


def test_live_status_model_pool_windows_use_the_process_config(env, monkeypatch):
    conn, _ = env
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {"custom": 100_000})
    engine, Role = _engine(conn)
    role = Role(role="dev", model_id="deepseek-flash[1m]",
                model_pool=["model-128k", "custom"])
    engine._roles = {"dev": role}

    st = engine.status("dev")
    assert st["model_pool_windows"] == [
        {"model": "model-128k", "context_window": 128_000, "fits": True},
        {"model": "custom", "context_window": 100_000, "fits": True},
    ]
    assert st["context_window"] == 100_000


# ---- #395: the engine consumes ContextBudget, not its own math -------------


def _engine(conn):
    from anvil.services.context_engine import ContextEngineMixin
    from anvil.services.daemon_common import _Role

    engine = ContextEngineMixin()
    engine.db_path = str(
        conn.execute("PRAGMA database_list").fetchone()["file"])
    return engine, _Role


def test_engine_without_override_uses_the_resolved_budget(env):
    conn, _ = env
    engine, Role = _engine(conn)
    role = Role(role="dev", model_id="deepseek-flash[1m]")

    assert engine._resolved_budget(role) == budget.resolve_context_budget(
        model_id="deepseek-flash[1m]", cfg=budget.process_budget_config())
    assert engine._context_window(role) == 200_000
    assert engine._cic_threshold(role) == 160_000
    assert engine._hard_threshold(role) == 148_000
    assert engine._hint_threshold(role) == 100_000


def test_engine_with_override_uses_the_resolved_budget(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    conn.commit()
    engine, Role = _engine(conn)
    role = Role(role="dev", model_id="deepseek-flash[1m]",
                current_run_id="R1")

    resolved = engine._resolved_budget(role)
    assert resolved.override_window == 240_000
    assert resolved.effective_window == 240_000
    assert engine._context_window(role) == 240_000
    assert engine._cic_threshold(role) == 192_000
    assert engine._hard_threshold(role) == 184_000
    assert engine._hint_threshold(role) == 120_000
    # The adapter read is cached per Run; a second resolution is identical.
    assert engine._resolved_budget(role) == resolved


def test_override_above_the_cap_keeps_the_legacy_cic_budget():
    """The effective window is clamped; the CIC bound still sees the row.

    Before #395 the engine clamped the effective window but passed the stored
    override to the CIC threshold. A hand-edited row must resolve the same way.
    """
    cfg = budget.ContextBudgetConfig(
        task_context_budget=200_000,
        cic_override=450_000,
        global_cap=400_000,
    )
    got = budget.resolve_context_budget(
        model_id="deepseek-flash[1m]", override_window=500_000, cfg=cfg)
    assert got.override_window == 400_000
    assert got.effective_window == 400_000
    assert got.cic_threshold == 450_000
