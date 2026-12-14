"""ContextFitPolicy pure seam (#381).

Every decision here is a plain-values function: no DB, no filesystem, no
runtime process. The tests pin the classification, the cheap-first ladder,
the PlanningFeedback/R4 routing and the env-configurable guardrails.
"""
from __future__ import annotations

from dataclasses import replace

from anvil.services import context_fit_policy as policy
from anvil.services.context_fit_policy import (
    ContextFitCause,
    ContextFitEvidence,
    ContextFitFlags,
    ContextFitState,
)


def _classify(**evidence):
    return policy.classify_context_fit_with_confidence(
        ContextFitEvidence(**evidence))


def _state(*, confidence=0.8, flags=None, **kwargs):
    return ContextFitState(
        confidence=confidence,
        flags=flags or ContextFitFlags(),
        **kwargs)


# ---- Classification --------------------------------------------------------


def test_classifies_cic_oversize():
    cause, confidence = _classify(
        cold_cic_tokens=170_000, hard_threshold_tokens=148_000)
    assert cause is ContextFitCause.CIC_OVERSIZE
    assert confidence >= 0.9


def test_classifies_tool_output_oversize():
    cause, confidence = _classify(
        effective_window=200_000, max_tool_output_tokens=80_000)
    assert cause is ContextFitCause.TOOL_OUTPUT_OVERSIZE
    assert confidence >= 0.9


def test_classifies_repeated_reread():
    assert _classify(repeated_file_signatures=3)[0] is (
        ContextFitCause.REPEATED_REREAD)
    assert _classify(repeated_tool_signatures=2)[0] is (
        ContextFitCause.REPEATED_REREAD)


def test_classifies_intrinsic_scope():
    assert _classify(joint_context_signal=0.9)[0] is (
        ContextFitCause.INTRINSIC_SCOPE)
    assert _classify(
        acceptance_item_count=5, artifact_count=4)[0] is (
            ContextFitCause.INTRINSIC_SCOPE)


def test_classifies_payload_oversize():
    cause, _ = _classify(
        payload_chars=2_000_000, payload_limit_chars=1_000_000)
    assert cause is ContextFitCause.PAYLOAD_OVERSIZE


def test_classifies_model_window_mismatch():
    cause, _ = _classify(
        runtime_reported_window=1_000_000, model_window=200_000)
    assert cause is ContextFitCause.MODEL_WINDOW_MISMATCH


def test_classifies_tool_catalog_oversize():
    cause, _ = _classify(
        tool_catalog_tokens=60_000, tool_catalog_limit_tokens=40_000)
    assert cause is ContextFitCause.TOOL_CATALOG_OVERSIZE


def test_unknown_when_evidence_is_insufficient():
    assert policy.classify_context_fit(None) is ContextFitCause.UNKNOWN
    assert policy.classify_context_fit(ContextFitEvidence()) is (
        ContextFitCause.UNKNOWN)
    assert _classify()[1] == 0.0


def test_highest_confidence_wins_and_config_breaks_ties():
    cause, confidence = _classify(
        runtime_reported_window=1_000_000,
        model_window=200_000,
        cold_cic_tokens=170_000,
        hard_threshold_tokens=148_000,
    )
    assert cause is ContextFitCause.MODEL_WINDOW_MISMATCH
    assert confidence == 0.95


# ---- Ladder / routing ------------------------------------------------------


def test_mechanical_cause_shapes_first():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.CIC_OVERSIZE, _state(confidence=0.95))
    assert decision.level == policy.CONTEXT_FIT_R0
    assert decision.parameters["mode"] == policy.CONTEXT_FIT_MODE_SHADOW


def test_repeated_reread_starts_with_strategy_change():
    evidence = ContextFitEvidence(runtime_supports_subagents=True)
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD,
        _state(confidence=0.85, evidence=evidence))
    assert decision.level == policy.CONTEXT_FIT_R1
    assert decision.subagent_action == policy.SUBAGENT_ENABLE


def test_intrinsic_scope_goes_r1_then_r2_then_planning_feedback():
    flags = ContextFitFlags(r2_enabled=True)
    state = _state(confidence=0.8, flags=flags)
    first = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE, state)
    assert first.level == policy.CONTEXT_FIT_R1

    second = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE, replace(state, r1_attempted=True))
    assert second.level == policy.CONTEXT_FIT_R2

    third = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE,
        replace(state, r1_attempted=True, r2_attempted=True))
    assert third.is_planning_feedback


def test_joint_context_skips_r1_for_intrinsic_scope():
    evidence = ContextFitEvidence(
        joint_context_signal=0.9, runtime_supports_subagents=True)
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE,
        _state(confidence=0.9, evidence=evidence,
               flags=ContextFitFlags(r2_enabled=True)))
    assert decision.level == policy.CONTEXT_FIT_R2


def test_joint_context_without_r2_sends_planning_feedback():
    evidence = ContextFitEvidence(joint_context_signal=0.9)
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE,
        _state(confidence=0.9, evidence=evidence,
               flags=ContextFitFlags(r2_enabled=False)))
    assert decision.is_planning_feedback


def test_r2_is_never_selected_for_a_non_intrinsic_cause():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.CIC_OVERSIZE,
        _state(confidence=0.95, flags=ContextFitFlags(r2_enabled=True)))
    assert decision.level == policy.CONTEXT_FIT_R0


def test_low_confidence_only_returns_cheap_levels():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.UNKNOWN, _state(confidence=0.2))
    assert decision.level in {policy.CONTEXT_FIT_R0, policy.CONTEXT_FIT_R1}


def test_planning_exhaustion_is_not_a_human_todo():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE, _state(step_attempts=3))
    assert decision.is_planning_feedback
    assert decision.is_human_escalation is False


def test_human_todo_is_reserved_for_acceptance_or_ops():
    acceptance = policy.choose_context_fit_remediation(
        ContextFitCause.CIC_OVERSIZE,
        _state(requires_acceptance_change=True))
    assert acceptance.level == policy.CONTEXT_FIT_R4

    ops = policy.choose_context_fit_remediation(
        ContextFitCause.UNKNOWN, _state(unattributable_ops=True))
    assert ops.level == policy.CONTEXT_FIT_R4


def test_non_planning_exhaustion_escalates_to_ops():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.TOOL_OUTPUT_OVERSIZE, _state(step_attempts=3))
    assert decision.level == policy.CONTEXT_FIT_R4


def test_shadow_mode_is_reported_without_changing_the_recommendation():
    flags = policy.parse_context_fit_flags({
        "CONTEXT_FIT_REMEDIATION": "shadow"})
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.CIC_OVERSIZE, _state(confidence=0.95, flags=flags))
    assert decision.level == policy.CONTEXT_FIT_R0
    assert decision.parameters["mode"] == policy.CONTEXT_FIT_MODE_SHADOW


# ---- Subagent evidence -----------------------------------------------------


def _subagent_state(**evidence):
    return _state(
        confidence=0.85,
        evidence=ContextFitEvidence(
            runtime_supports_subagents=True, **evidence))


def test_subagent_enable_when_step_was_not_hinted():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD, _subagent_state())
    assert decision.subagent_action == policy.SUBAGENT_ENABLE


def test_subagent_delta_only_when_protocol_is_already_projected():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD,
        _subagent_state(subagent_hint=True, subagent_protocol_present=True))
    assert decision.subagent_action == policy.SUBAGENT_DELTA_ONLY


def test_subagent_can_enable_when_hinted_but_protocol_absent():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD,
        _subagent_state(subagent_hint=True, subagent_protocol_present=False))
    assert decision.subagent_action == policy.SUBAGENT_ENABLE


def test_subagent_skips_when_runtime_does_not_support_it():
    state = _state(
        confidence=0.85,
        evidence=ContextFitEvidence(runtime_supports_subagents=False))
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD, state)
    assert decision.subagent_action == policy.SUBAGENT_SKIP


def test_subagent_delta_when_parent_rereads_after_subagents():
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.REPEATED_REREAD,
        _subagent_state(subagent_run_count=2, parent_reread_after_subagent=3))
    assert decision.subagent_action == policy.SUBAGENT_DELTA_ONLY


def test_subagent_exhausted_when_joint_context_remains():
    state = _subagent_state(
        subagent_run_count=2,
        joint_context_signal=0.9,
        parent_reread_after_subagent=0)
    state = replace(state, flags=ContextFitFlags(r2_enabled=True))
    decision = policy.choose_context_fit_remediation(
        ContextFitCause.INTRINSIC_SCOPE, state)
    assert decision.level == policy.CONTEXT_FIT_R2
    assert decision.subagent_action == policy.SUBAGENT_EXHAUSTED


# ---- Flags / caps / backoff ------------------------------------------------


def test_flags_default_to_shadow_and_r2_off():
    flags = policy.parse_context_fit_flags({})
    assert flags.mode == policy.CONTEXT_FIT_MODE_SHADOW
    assert flags.r0_enabled is True
    assert flags.r1_enabled is True
    assert flags.r2_enabled is False
    assert flags.r4_enabled is True
    assert flags.global_cap == 400_000
    assert flags.step_cap == 3
    assert flags.task_cap == 6


def test_flags_parse_overrides_and_invalid_mode():
    flags = policy.parse_context_fit_flags({
        "CONTEXT_FIT_REMEDIATION": "enforce",
        "CONTEXT_FIT_R2": "1",
        "CONTEXT_FIT_GLOBAL_CAP": "500000",
        "CONTEXT_FIT_STEP_CAP": "4",
        "CONTEXT_FIT_TASK_CAP": "8",
        "CONTEXT_FIT_BACKOFF_BASE_SECONDS": "1.5",
        "CONTEXT_FIT_BACKOFF_MAX_SECONDS": "30",
        "CONTEXT_FIT_SUBAGENT_SUMMARY_MAX_TOKENS": "1500",
    })
    assert flags.mode == policy.CONTEXT_FIT_MODE_ENFORCE
    assert flags.r2_enabled is True
    assert flags.global_cap == 500_000
    assert flags.step_cap == 4
    assert flags.task_cap == 8
    assert flags.backoff_base_seconds == 1.5
    assert flags.backoff_max_seconds == 30.0
    assert flags.subagent_summary_max_tokens == 1_500

    invalid = policy.parse_context_fit_flags({
        "CONTEXT_FIT_REMEDIATION": "bogus"})
    assert invalid.mode == policy.CONTEXT_FIT_MODE_SHADOW


def test_caps_are_inclusive_limits():
    assert policy.remediation_caps_exceeded(2, 5) is False
    assert policy.remediation_caps_exceeded(3, 0) is True
    assert policy.remediation_caps_exceeded(0, 6) is True
    assert policy.remediation_caps_exceeded(
        2, 5, step_cap=1, task_cap=1) is True


def test_backoff_is_exponential_capped_and_jittered():
    assert policy.remediation_backoff_seconds(
        1, base_seconds=2, max_seconds=60) == 2.0
    assert policy.remediation_backoff_seconds(
        2, base_seconds=2, max_seconds=60) == 4.0
    assert policy.remediation_backoff_seconds(
        10, base_seconds=2, max_seconds=60) == 60.0
    assert policy.remediation_backoff_seconds(
        2, base_seconds=2, max_seconds=60, jitter=0.5) == 6.0
