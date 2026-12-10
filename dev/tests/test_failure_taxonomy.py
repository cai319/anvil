"""#301 failure taxonomy: quota/rate-limit normalization fixtures."""
from __future__ import annotations

from anvil.services import failure_taxonomy as taxonomy


def test_tpd_evidence_maps_to_quota_exhausted():
    tail = ("[assistant] 429 Too Many Requests: daily token quota exhausted "
            "for this model (TPD)")
    assert taxonomy.classify_failure(1, log_tail=tail) == "quota_exhausted"


def test_429_without_quota_maps_to_rate_limited():
    tail = "[assistant] API error 429 Too Many Requests; retry later"
    assert taxonomy.classify_failure(1, log_tail=tail) == "rate_limited"


def test_rate_limit_phrase_without_429_maps_to_rate_limited():
    assert (taxonomy.classify_failure(1, log_tail="rate_limit_error: slow down")
            == "rate_limited")


def test_ordinary_exit_keeps_agent_exit_code():
    assert taxonomy.classify_failure(1, log_tail="boom: TypeError") == "agent_exit_1"
    assert taxonomy.classify_failure(2, log_tail="") == "agent_exit_2"


def test_unknown_or_malformed_evidence_keeps_existing_behavior():
    assert taxonomy.classify_failure(1, structured_evidence={"weird": object()}) \
        == "agent_exit_1"
    assert taxonomy.classify_failure(1, structured_evidence=42) == "agent_exit_1"


def test_structured_429_evidence_is_recognized():
    assert taxonomy.classify_failure(
        1, structured_evidence={"status": 429, "type": "rate_limit_error"}) \
        == "rate_limited"
    assert taxonomy.classify_failure(
        1, structured_evidence={"error": {"type": "insufficient_quota"}}) \
        == "quota_exhausted"


def test_platform_class_wins_over_log_text():
    # A platform-assigned class must not be re-read as quota/rate-limit.
    assert taxonomy.classify_failure(
        1, explicit="platform_timeout", log_tail="429 Too Many Requests") \
        == "platform_timeout"


def test_generic_agent_exit_placeholder_can_be_refined():
    # Resident processes have no real exit code; monitor passes the generic
    # agent_exit_process placeholder, which quota evidence must refine.
    assert taxonomy.classify_failure(
        1, explicit="agent_exit_process",
        log_tail="429 Too Many Requests") == "rate_limited"
    # Without evidence the existing placeholder is preserved.
    assert taxonomy.classify_failure(1, explicit="agent_exit_process") \
        == "agent_exit_process"


def test_log_tail_reference_points_at_tail(tmp_path):
    path = tmp_path / "run.log"
    path.write_text("x" * 50 + "TPD evidence", encoding="utf-8")
    ref = taxonomy.build_log_tail_reference("R-1", str(path), limit=10)
    assert ref is not None
    assert ref["run_id"] == "R-1"
    assert ref["log_path"] == str(path)
    assert ref["total_bytes"] == len(path.read_bytes())
    assert ref["offset"] == ref["total_bytes"] - 10
    assert ref["url"] == "/runs/R-1/log"


def test_log_tail_reference_missing_file_is_none(tmp_path):
    assert taxonomy.build_log_tail_reference("R-1", str(tmp_path / "nope")) is None
    assert taxonomy.build_log_tail_reference("R-1", None) is None


def test_provider_limit_classes_are_non_retryable():
    from anvil.scheduler_phases import RecoveryHelpersMixin

    assert taxonomy.PROVIDER_LIMIT_FAILURE_CLASSES == {
        "quota_exhausted", "rate_limited"}
    assert {"quota_exhausted", "rate_limited"} <= RecoveryHelpersMixin._RUN_NON_RETRYABLE
