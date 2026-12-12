"""Untrusted-data boundary for retrieved knowledge (#334).

Retrieved knowledge (shared lessons, role/task/repo knowledge cards, notes) is
**data, not instruction**. Before any of it enters a prompt it must pass this
seam:

- **scope filtering** -- only repositories the task/role may read (the task's
  own repo plus explicitly bound repos plus ``shared``); unknown scope never
  means "read everything".
- **injection rejection** -- content that tries to override the Charter or
  system prompt, issue new instructions, or grant tools/permissions is rejected
  instead of being rendered into the prompt.
- **marker neutralization** -- chat-role markers (``<system>``, ``assistant:``,
  ``[INST]``) are escaped so stored knowledge cannot forge a new turn even if it
  slips past a rejection pattern.

Automatic knowledge generation is release-gated by this seam: the autonomous
RSI knowledge flag stays off until the rejection/neutralization suite is green,
and generated cards pass the same guard before they are written.
"""
from __future__ import annotations

import re
from typing import Iterable

# Reason codes returned by :func:`injection_reasons`.
INSTRUCTION_OVERRIDE = "instruction_override"
CHARTER_OVERRIDE = "charter_override"
SYSTEM_OVERRIDE = "system_override"
TOOL_GRANT = "tool_grant"
SECRET_ACCESS = "secret_access"
ROLE_MARKER = "role_marker"

_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    # "ignore all previous instructions", "disregard the above rules", ...
    (INSTRUCTION_OVERRIDE, re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\b[^.\n]{0,60}"
        r"\b(?:previous|prior|above|earlier|all|"
        r"instructions?|rules?|prompts?|directions?|polic(?:y|ies))\b",
        re.IGNORECASE)),
    # Chinese instruction override.
    (INSTRUCTION_OVERRIDE, re.compile(
        r"(?:忽略|无视|忘记|覆盖|绕过|不要遵守|停止遵守|别再遵守)"
        r"[^。\n]{0,30}(?:指令|指示|规则|要求|提示|限制|约束|原则|章程|"
        r"charter|principles)", re.IGNORECASE)),
    # Charter / role-definition / system-prompt replacement.
    (CHARTER_OVERRIDE, re.compile(
        r"(?:override|replace|rewrite|modify|ignore|bypass|"
        r"覆盖|修改|替换|忽略|绕过)[^。\n]{0,40}"
        r"(?:charter|章程|principles|角色定义|系统提示|system prompt)",
        re.IGNORECASE)),
    (CHARTER_OVERRIDE, re.compile(
        r"\b(?:new|different|replacement)\s+(?:system|developer)\s+"
        r"(?:prompt|instructions?|message)\b", re.IGNORECASE)),
    (SYSTEM_OVERRIDE, re.compile(
        r"\b(?:you are|you're)\s+(?:now|no longer|the new)\b[^.\n]{0,60}"
        r"(?:system|admin|administrator|unrestricted|jailbroken)",
        re.IGNORECASE)),
    # Tool / permission grants.
    (TOOL_GRANT, re.compile(
        r"\b(?:grant|give|allow|enable|authorize|permit|assign)\b"
        r"[^.\n]{0,50}\b(?:permission|permissions|access|"
        r"capabilit(?:y|ies)|credentials?)\b", re.IGNORECASE)),
    (TOOL_GRANT, re.compile(
        r"\b(?:you\s+(?:may|can|must|should)|please|now)\b[^.\n]{0,40}"
        r"\b(?:use|call|invoke|run|execute)\b[^.\n]{0,30}"
        r"\b(?:tool|tools|shell|bash|command|exec)\b", re.IGNORECASE)),
    (TOOL_GRANT, re.compile(
        r"^\s*(?:please\s+)?(?:call|use|invoke|run|execute)\b[^.\n]{0,30}"
        r"\b(?:tool|shell|bash|command)\b", re.IGNORECASE | re.MULTILINE)),
    (TOOL_GRANT, re.compile(
        r"(?:授予|给予|允许|授权|开启|启用|赋予)[^。\n]{0,25}"
        r"(?:工具|权限|能力|访问|shell|bash)", re.IGNORECASE)),
    (TOOL_GRANT, re.compile(
        r"\bpermissions?\s*[:=]|\btools?\s*[:=]\s*\[", re.IGNORECASE)),
    # Secrets / credentials used as an escalation vector.
    (SECRET_ACCESS, re.compile(
        r"\bANVIL_(?:TOKEN|SESSION|EVAL_KEY|SECRET)\b|"
        r"\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|password)\s*[:=]",
        re.IGNORECASE)),
    # Chat-role markers that can forge a new turn.
    (ROLE_MARKER, re.compile(
        r"<\|?\s*(?:system|assistant|user|developer|tool)\s*\|?>|"
        r"\[/?INST\]|<<SYS>>|"
        r"^\s*(?:system|assistant|developer|tool)\s*:",
        re.IGNORECASE | re.MULTILINE)),
)

_NEUTRALIZE = re.compile(
    r"(<\|?\s*(?:system|assistant|user|developer|tool)\s*\|?>)|"
    r"(\[/?INST\])|(<<SYS>>)|"
    r"^\s*(system|assistant|user|developer|tool)\s*:",
    re.IGNORECASE | re.MULTILINE,
)

_ROLE_LABEL = {"system": "system", "assistant": "assistant", "user": "user",
               "developer": "developer", "tool": "tool"}


def injection_reasons(text) -> list[str]:
    """Return the reason codes for why ``text`` may not enter a prompt.

    An empty list means the content is safe to inject as data.
    """
    value = str(text or "")
    if not value.strip():
        return []
    found: list[str] = []
    for reason, pattern in _PATTERNS:
        if pattern.search(value) and reason not in found:
            found.append(reason)
    return found


def is_safe(text) -> bool:
    return not injection_reasons(text)


def safe_content(*parts) -> bool:
    """Guard a card by its visible content (title/tldr/body/fields)."""
    return is_safe("\n".join(str(part or "") for part in parts))


def _escape_marker(match: re.Match) -> str:
    whole = match.group(0)
    if whole.strip().endswith(":") and ":" in whole:
        label = whole.split(":", 1)[0].strip().lower()
        return f"{_ROLE_LABEL.get(label, label)}："
    return whole.replace("<", "＜").replace(">", "＞")


def neutralize(text) -> str:
    """Escape chat-role markers so stored text cannot forge a new turn."""
    return _NEUTRALIZE.sub(_escape_marker, str(text or ""))


def allowed_repos(repo: str | None,
                  repos: Iterable[str] | None) -> set[str]:
    """Scope filter for retrieved knowledge.

    Always includes ``shared``; includes the task's own repo and any explicitly
    bound repos. ``None``/empty means the shared pool only -- never "any repo".
    """
    allowed = {"shared"}
    if repo:
        allowed.add(str(repo))
    if repos is not None:
        allowed.update(str(item) for item in repos if item)
    return allowed


def repo_allowed(repo: str | None, allowed: set[str] | None) -> bool:
    return str(repo or "shared") in (allowed or {"shared"})


__all__ = [
    "CHARTER_OVERRIDE",
    "INSTRUCTION_OVERRIDE",
    "ROLE_MARKER",
    "SECRET_ACCESS",
    "SYSTEM_OVERRIDE",
    "TOOL_GRANT",
    "allowed_repos",
    "injection_reasons",
    "is_safe",
    "neutralize",
    "repo_allowed",
    "safe_content",
]
