"""#301 failure taxonomy: quota/rate-limit normalization fixtures."""
from __future__ import annotations

from anvil.services import failure_taxonomy as taxonomy


def test_tpd_evidence_maps_to_quota_exhausted():
    assert taxonomy.classify_failure(
        1, structured_evidence={"status": 429, "code": "tpd_exceeded"}) == "quota_exhausted"


def test_429_without_quota_maps_to_rate_limited():
    assert taxonomy.classify_failure(1, structured_evidence={"status": 429}) == "rate_limited"


def test_rate_limit_code_without_429_maps_to_rate_limited():
    assert taxonomy.classify_failure(
        1, structured_evidence={"type": "rate_limit_error"}) == "rate_limited"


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
        structured_evidence={"status": 429}) == "rate_limited"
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


def test_provider_limit_helper_recognizes_quota_and_rate_limit():
    """P3: the extracted helper returns the real class or None (no fallback)."""
    assert taxonomy.provider_limit_failure(None, {"code": "quota_exceeded"}) == "quota_exhausted"
    assert taxonomy.provider_limit_failure(None, {"code": "rate_limit"}) == "rate_limited"
    assert taxonomy.provider_limit_failure("boom: TypeError") is None
    assert taxonomy.provider_limit_failure(None) is None
    # Structured evidence is accepted just like classify_failure.
    assert taxonomy.provider_limit_failure(
        None, {"error": {"type": "insufficient_quota"}}) == "quota_exhausted"
    assert taxonomy.provider_limit_failure(None, {"weird": object()}) is None


def test_provider_limit_classes_are_non_retryable():
    from anvil.scheduler_phases import RecoveryHelpersMixin

    assert taxonomy.PROVIDER_LIMIT_FAILURE_CLASSES == {
        "quota_exhausted", "rate_limited"}
    assert {"quota_exhausted", "rate_limited"} <= RecoveryHelpersMixin._RUN_NON_RETRYABLE


def test_technical_failure_note_is_structured_and_bounded():
    """#368: the retry note carries the failure evidence in <=500 tokens."""
    note = taxonomy.format_failure_note(
        failure_class="platform_timeout",
        last_action="verify: pytest -q",
        error_tail="Error: connect timed out after 60s",
        files=["src/auth/login.py", "tests/test_login.py"],
        attempted_fixes="自动恢复 2 次；返工 1 次")
    assert "platform_timeout" in note
    assert "verify: pytest -q" in note
    assert "connect timed out" in note
    assert "src/auth/login.py" in note
    assert "自动恢复 2 次" in note
    assert len(note) <= taxonomy.FAILURE_NOTE_MAX_CHARS
    # ≤500 tokens: never let runaway logs flood the fresh context.
    assert taxonomy.estimate_failure_note_tokens(note) <= (
        taxonomy.FAILURE_NOTE_MAX_TOKENS)
    assert taxonomy.FAILURE_NOTE_MAX_TOKENS == 500


def test_technical_failure_note_truncates_oversized_log_tail():
    note = taxonomy.format_failure_note(
        failure_class="agent_exit_1",
        last_action="x" * 5000,
        error_tail="y" * 50_000,
        files=["z" * 5000],
        attempted_fixes="w" * 5000)
    assert len(note) <= taxonomy.FAILURE_NOTE_MAX_CHARS
    assert taxonomy.estimate_failure_note_tokens(note) <= (
        taxonomy.FAILURE_NOTE_MAX_TOKENS)
    assert "失败分类：" in note
    assert "错误尾部：" in note
    assert "涉及文件：" in note
    assert "已尝试修复：" in note


def test_technical_failure_note_bounds_cjk_fields_and_log_tail_in_tokens():
    note = taxonomy.format_failure_note(
        failure_class="超时错误" * 200,
        last_action="验证" * 500,
        error_tail="错" * 5000,
        files=["文件" * 500],
        attempted_fixes="已尝试" * 500)
    assert len(note) <= taxonomy.FAILURE_NOTE_MAX_CHARS
    assert taxonomy.estimate_failure_note_tokens(note) <= (
        taxonomy.FAILURE_NOTE_MAX_TOKENS)
    assert "失败分类：" in note
    assert "涉及文件：" in note
    assert "已尝试修复：" in note


def test_source_lines_and_tool_transcripts_are_not_provider_errors():
    from anvil.services.blocker_escalation import normalize_fingerprint

    for text in ("429", "module.c:429", "429 修改记录 :", "HTTP 4290",
                 'usage={"output_tokens":429}', "status=1429", "status=429.5",
                 "[tool_use] Read HTTP 429\n[tool_result] source\nAPI Error: 429\n"
                 "[assistant] done\n[result] usage={\"input_tokens\":429}"):
        assert taxonomy.provider_limit_failure(text) is None, text
        assert taxonomy.classify_failure(1, log_tail=text) == "agent_exit_1"
    assert normalize_fingerprint("module.c:429") != "provider_limit"


def test_only_structured_transport_errors_open_provider_protection():
    for text in ("HTTP 429", "HTTP/2 429", "HTTP Error 429:", "API Error: 429",
                 "status=429", 'status_code: "429"', "429 Too Many Requests",
                 "[tool_result] example\n[assistant] API Error: 429",
                 "quota exhausted", "TPD", "rate_limit_error", '{"status":429}'):
        assert taxonomy.provider_limit_failure(text) is None
        assert taxonomy.provider_limit_failure(None, {"message": text}) is None
    for field in ("status", "statusCode", "status_code", "code"):
        assert taxonomy.provider_limit_failure(
            None, {"error": {field: 429}}) == "rate_limited"


def test_runtime_error_envelope_does_not_inspect_agent_content():
    for event in [
        {"type": "user", "is_error": True, "error": {"status": 429}},
        {"type": "result", "is_error": False, "status": 429},
        {"type": "assistant", "message": {"error": {"status": 429}}},
        {"type": "result", "is_error": True, "error": "API Error: 429"},
        {"type": "result", "is_error": True, "result": '{"status":429}'},
        {"type": "error", "parent_tool_use_id": "x", "status": 429},
        {"type": "error", "error": {"code": [429], "message": "quota_exhausted"}},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning"}},
    ]:
        assert taxonomy.runtime_provider_failure(event) is None
    assert taxonomy.runtime_provider_failure({
        "type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}
    }) == "rate_limited"
