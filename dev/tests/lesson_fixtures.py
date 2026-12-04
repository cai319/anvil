"""Shared lesson-card field fixtures for tests.

Kept in one module so the five shared-lesson suites do not drift as the
insight-card completeness gate evolves.
"""
from __future__ import annotations

# Minimal complete insight card used by most shared-lesson tests.
LESSON_FIELDS = {
    "use_when": "同类任务",
    "expected_effect": "减少返工",
    "evidence": "任务记录",
    "observation": "测试观察",
    "lesson": "测试经验",
    "applicability": "同类任务",
    "counterexamples": "暂无",
}

# Longer, realistic card used by the knowledge-detail suite.
COMPLETE_LESSON_FIELDS = {
    "use_when": "任务涉及 X509 且使用发行版 OpenSSL 时。",
    "expected_effect": "避免把环境差异误判为漏洞，减少一轮返工。",
    "evidence": "T-1 / run r-1 的两组复现记录。",
    "observation": "发行版 OpenSSL 与自编译版本在 X509 校验上行为不同。",
    "lesson": "先核对 OpenSSL 版本与编译选项，再判断是否为漏洞。",
    "applicability": "使用发行版 OpenSSL 的 X509 审计任务。",
    "counterexamples": "自编译且关闭 ASan 的环境不适用。",
}


def lesson_fields(**overrides) -> dict:
    """Return a complete card with specific fields overridden."""
    return {**LESSON_FIELDS, **overrides}


__all__ = ["COMPLETE_LESSON_FIELDS", "LESSON_FIELDS", "lesson_fields"]
