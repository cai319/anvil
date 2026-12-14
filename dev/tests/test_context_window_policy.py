"""ContextPolicy pure seam: windows, thresholds, failures, slots and delivery.

The module must stay free of DB/IO so every budgeting decision can be tested
with plain values. Existing engine/queue code routes its decisions here.
"""
from __future__ import annotations

from anvil.services import context_window_policy as policy


def test_gateway_1m_alias_resolves_to_200k_not_1m():
    """A gateway ``[1m]`` alias is a marketing label, not a real 1M window."""
    assert policy.model_window_info("deepseek-flash[1m]") == (200_000, True)
    assert policy.model_window("deepseek-flash[1m]") == 200_000
    # Explicit configuration is the only way to opt into a real 1M window.
    assert policy.model_window_info(
        "deepseek-flash[1m]",
        configured={"deepseek-flash[1m]": 1_000_000}) == (1_000_000, True)
    assert policy.model_window_info("model-200k") == (200_000, True)
    assert policy.model_window_info("model-128k") == (128_000, True)
    assert policy.model_window_info("unknown-model") == (200_000, False)


def test_effective_window_is_min_of_model_window_and_task_budget():
    alias = policy.model_window("deepseek-flash[1m]")
    assert policy.effective_context_window(
        alias, task_context_budget=200_000) == 200_000
    assert policy.effective_context_window(
        128_000, task_context_budget=200_000) == 128_000
    assert policy.effective_context_window(
        1_000_000, task_context_budget=0) == 1_000_000


def test_strategy_window_uses_smallest_candidate_and_floor():
    assert policy.strategy_context_window([1_000_000, 128_000]) == 128_000
    assert policy.strategy_context_window([1_000_000], floors=[64_000]) == 64_000
    assert policy.strategy_context_window(
        [1_000_000], floors=[0, None, 128_000]) == 128_000
    assert policy.strategy_context_window([1_000_000]) == 1_000_000


def test_cic_hint_and_hard_thresholds():
    assert policy.cic_threshold(200_000) == 160_000
    assert policy.cic_threshold(1_000_000, task_context_budget=200_000) == 200_000
    assert policy.cic_threshold(
        1_000_000, override=128_000, task_context_budget=200_000) == 128_000
    assert policy.cic_threshold(1_000_000, task_context_budget=0) == 800_000

    assert policy.hint_threshold(1_000_000) == 500_000
    # hard = ratio*window - output_reserve (#362: 148K at a 200K effective window)
    assert policy.hard_threshold(200_000) == 148_000
    assert policy.hard_threshold(1_000_000) == 868_000
    # A zero ratio disables the hard limit (window + 1 reproduces the legacy).
    assert policy.hard_threshold(200_000, reset_ratio=0) == 200_001


def test_gateway_alias_budget_yields_160k_cic_and_148k_hard():
    """#362 acceptance: a gateway ``[1m]`` alias is a 200K budgeted window."""
    effective = policy.effective_context_window(
        policy.model_window("deepseek-flash[1m]"),
        task_context_budget=policy.TASK_CONTEXT_BUDGET_TOKENS)
    assert effective == 200_000
    assert policy.cic_threshold(effective) == 160_000
    assert policy.hard_threshold(effective) == 148_000
    # Explicit configuration still wins over the alias label.
    big = policy.effective_context_window(
        policy.model_window(
            "deepseek-flash[1m]",
            configured={"deepseek-flash[1m]": 1_000_000}),
        task_context_budget=policy.TASK_CONTEXT_BUDGET_TOKENS)
    assert big == 200_000


def test_auto_compact_window_has_150k_floor():
    """#362: native auto-compact may be configured, never below 150K."""
    assert policy.auto_compact_window(200_000) == 200_000
    assert policy.auto_compact_window(1_000_000) == 1_000_000
    assert policy.auto_compact_window(120_000) == 150_000
    assert policy.auto_compact_window(0) == policy.DEFAULT_CONTEXT_WINDOW
    assert policy.auto_compact_window(None) == policy.DEFAULT_CONTEXT_WINDOW


def test_failure_classification_separates_restart_technical_and_human():
    for failure_class in (
            "platform_timeout", "runtime_env_error", "environment",
            "platform_env", "spawn_error", "lease_expired",
            "agent_exit_process", "agent_exit_1", "agent_error",
            "quota_exhausted", "rate_limited"):
        assert policy.failure_category(failure_class) == policy.TECHNICAL
        assert policy.is_technical_failure(failure_class) is True

    for failure_class in (
            "human_rejected", "human_rework", "cancelled",
            "abandoned_by_user", "clarification"):
        assert policy.failure_category(failure_class) == policy.HUMAN
        assert policy.is_technical_failure(failure_class) is False

    # ADR-0007: a backend restart is not an agent failure.
    assert policy.failure_category("system_restart") == policy.RESTART
    assert policy.failure_category(suspend_kind="system_restart") == policy.RESTART
    assert policy.is_system_restart("system_restart") is True
    assert policy.is_system_restart(suspend_kind="system_restart") is True
    assert policy.is_technical_failure("system_restart") is False

    assert policy.failure_category(None) == policy.UNKNOWN
    assert policy.is_technical_failure("") is False


def test_aux_slots_are_taskless_and_fresh_per_run():
    assert policy.global_slot() == "__global__"
    assert policy.global_slot(stage="idle") == "__global__::stage::idle"
    assert policy.aux_slot("run-1") == "__global__::stage::aux:run-1"
    assert policy.aux_slot("run-2") == "__global__::stage::aux:run-2"
    assert policy.aux_slot("run-1") != policy.aux_slot("run-2")
    assert policy.aux_slot("run-1", stage="cleanup") == (
        "__global__::stage::cleanup")


def test_reply_slot_is_task_level_and_ignores_cycles():
    """ADR-0011/0015: no Cycle-level reply slot; reply is Task-level."""
    assert policy.reply_slot("T1") == "T1::stage::reply"
    assert "::slice::" not in policy.reply_slot("T1")
    assert policy.reply_slot("T1") != policy.reply_slot("T2")


def test_slot_constants_match_daemon_context_key_format():
    from anvil.services import daemon_common

    assert daemon_common.GLOBAL_TASK_KEY == policy.GLOBAL_TASK_KEY
    assert daemon_common.CONTEXT_SEP == policy.CONTEXT_SEP
    assert daemon_common.CONTEXT_STAGE_SEP == policy.CONTEXT_STAGE_SEP
    assert daemon_common.context_key(
        "T1", stage=policy.REPLY_STAGE) == policy.reply_slot("T1")


def test_warm_and_cold_delivery_decision():
    # Cold whenever a new session is pending or no native session exists.
    assert policy.delivery_mode(
        cic_pending=True, has_native_session=True) == policy.COLD
    assert policy.delivery_mode(
        cic_pending=True, has_native_session=False) == policy.COLD
    assert policy.delivery_mode(
        cic_pending=False, has_native_session=False) == policy.COLD
    # Warm only when the native session is reused and no CIC is pending.
    assert policy.delivery_mode(
        cic_pending=False, has_native_session=True) == policy.WARM
    assert policy.is_cold_delivery(True) is True
    assert policy.is_cold_delivery(False) is False
