"""REE-FACTS-2: deterministic failure attribution matrix."""
from __future__ import annotations

import pytest

from anvil.services import failure_attribution as attribution

INFRASTRUCTURE_CLASSES = (
    "system_restart",
    "lease_expired",
    "platform_env",
    "platform_timeout",
    "runtime_env_error",
    "spawn_error",
    "environment",
    "quota_exhausted",
    "rate_limited",
)

ROLE_CLASSES = (
    "agent_error",
    "agent_exit_1",
    "agent_exit_143",
    "agent_exit_process",
)


@pytest.mark.parametrize("failure_class", INFRASTRUCTURE_CLASSES)
def test_infrastructure_classes_are_not_role_failures(failure_class):
    assert attribution.attribute(failure_class) == attribution.INFRASTRUCTURE
    assert attribution.is_role_failure(failure_class) is False


def test_harness_error_is_harness_not_role():
    assert attribution.attribute("harness_error") == attribution.HARNESS
    assert attribution.is_role_failure("harness_error") is False


@pytest.mark.parametrize("failure_class", ROLE_CLASSES)
def test_agent_failures_are_role_failures(failure_class):
    assert attribution.attribute(failure_class) == attribution.ROLE
    assert attribution.is_role_failure(failure_class) is True


@pytest.mark.parametrize(
    "failure_class",
    [None, "", "   ", "mystery_failure", "human_rejected", "cancelled",
     "out_of_scope", "abandoned"],
)
def test_missing_or_unclassifiable_evidence_is_unknown(failure_class):
    # Fail-safe: absence of classifiable evidence must never be blamed on the
    # role, so it does not enter the role failure denominator.
    assert attribution.attribute(failure_class) == attribution.UNKNOWN
    assert attribution.is_role_failure(failure_class) is False


def test_suspend_kind_is_evidence():
    assert (attribution.attribute(None, suspend_kind="system_restart")
            == attribution.INFRASTRUCTURE)
    assert (attribution.attribute(None, suspend_kind="environment")
            == attribution.INFRASTRUCTURE)
    assert (attribution.attribute(None, suspend_kind="waiting_human")
            == attribution.UNKNOWN)


def test_backend_restart_overrides_agent_exit_class():
    # ADR-0007: a run interrupted by a backend restart is not an agent failure,
    # even when the raw process exit looks like one.
    assert (attribution.attribute("agent_exit_143",
                                  suspend_kind="system_restart")
            == attribution.INFRASTRUCTURE)
    assert (attribution.is_role_failure("agent_exit_143",
                                        suspend_kind="system_restart") is False)


def test_restart_and_lease_expiry_do_not_consume_role_failure():
    cases = (
        ("system_restart", None),
        (None, "system_restart"),
        ("lease_expired", None),
    )
    for failure_class, suspend_kind in cases:
        assert (attribution.is_role_failure(
                    failure_class, suspend_kind=suspend_kind) is False)


def test_class_values_are_normalized():
    assert attribution.attribute(" Platform_Timeout ") == attribution.INFRASTRUCTURE
    assert attribution.attribute("AGENT_EXIT_1") == attribution.ROLE
    assert (attribution.attribute(None, suspend_kind=" System_Restart ")
            == attribution.INFRASTRUCTURE)


def test_reuses_existing_taxonomy_class_names():
    from anvil.services import blocker_escalation, failure_taxonomy

    assert (blocker_escalation.PLATFORM_FAILURE_CLASSES
            <= attribution.INFRASTRUCTURE_FAILURE_CLASSES)
    assert (failure_taxonomy.PROVIDER_LIMIT_FAILURE_CLASSES
            <= attribution.INFRASTRUCTURE_FAILURE_CLASSES)


def test_attribute_run_reads_run_columns():
    assert (attribution.attribute_run({"failure_class": "spawn_error"})
            == attribution.INFRASTRUCTURE)
    assert (attribution.attribute_run(
                {"failure_class": None, "suspend_kind": "system_restart"})
            == attribution.INFRASTRUCTURE)
    assert (attribution.attribute_run({"failure_class": "agent_exit_1"})
            == attribution.ROLE)
    assert attribution.attribute_run(None) == attribution.UNKNOWN
    assert attribution.attribute_run({}) == attribution.UNKNOWN
