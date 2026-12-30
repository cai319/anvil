"""Canonical run failure taxonomy (#301).

Normalizes termination evidence into canonical failure classes so dispatch and
recovery can tell a provider quota/rate-limit apart from an ordinary crash.

Provider circuits require a runtime error field or a platform-assigned class.
Run transcripts may contain examples of arbitrary errors. They are never a
source of provider-limit evidence.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

FAILURE_QUOTA_EXHAUSTED = "quota_exhausted"
FAILURE_RATE_LIMITED = "rate_limited"
#: Per-Run token budget breach (#369). A human must raise the cap or split
#: the Slice; retrying the same Run only burns budget.
FAILURE_TOKEN_BUDGET_EXCEEDED = "token_budget_exceeded"
#: Per-Slice budget breach aggregated across every Run (#376).
FAILURE_SLICE_BUDGET_EXCEEDED = "slice_token_budget_exceeded"
#: Per-Logical-Step budget breach aggregated across every Cycle (#376).
FAILURE_LOGICAL_STEP_BUDGET_EXCEEDED = "logical_step_token_budget_exceeded"
#: Step-level total wake budget breach (#370): nudges + automatic recoveries
#: exhausted the cap. A human decides how to unstick the Slice; retrying the
#: same step would only produce more wakes.
FAILURE_STEP_WAKE_BUDGET_EXHAUSTED = "step_wake_budget_exhausted"
#: Deterministic context/input failures (#495 follow-up). Retrying the same
#: delivery or respawning the same Slice cannot fix missing/invalid context
#: data; these fail fast and never consume the auto-recovery wake budget.
FAILURE_CONTEXT_INPUT_MISSING = "context_input_missing"
FAILURE_CONTEXT_INPUT_INVALID = "context_input_invalid"
FAILURE_CONTEXT_PACKET_FORBIDDEN = "context_packet_forbidden"

CONTEXT_INPUT_FAILURE_CLASSES = frozenset({
    FAILURE_CONTEXT_INPUT_MISSING,
    FAILURE_CONTEXT_INPUT_INVALID,
    FAILURE_CONTEXT_PACKET_FORBIDDEN,
})
#: Transient network/DNS outage evidence (e.g. API ENOTFOUND during a host
#: sleep or connectivity outage). Retryable infrastructure evidence, not an
#: agent failure; automatic recovery must not burn the step wake budget.
FAILURE_NETWORK_OUTAGE = "network_outage"

#: Provider limit failures that automatic recovery must not retry.
PROVIDER_LIMIT_FAILURE_CLASSES = frozenset({
    FAILURE_QUOTA_EXHAUSTED,
    FAILURE_RATE_LIMITED,
})

#: Failures that automatic recovery (run or workflow step) must not retry.
NON_RETRYABLE_FAILURE_CLASSES = frozenset({
    FAILURE_TOKEN_BUDGET_EXCEEDED,
    FAILURE_SLICE_BUDGET_EXCEEDED,
    FAILURE_LOGICAL_STEP_BUDGET_EXCEEDED,
    FAILURE_STEP_WAKE_BUDGET_EXHAUSTED,
})

# Cap how much evidence we scan; run logs can be large.
MAX_EVIDENCE_CHARS = 200_000

#: A technical-failure retry note is injected into a fresh cold CIC (#368).
#: Hard character and token ceilings; larger logs are clipped, never injected raw.
FAILURE_NOTE_MAX_CHARS = 2000
FAILURE_NOTE_MAX_TOKENS = 500

# Transient DNS/connectivity failures. Kept narrow: strong resolver/socket
# markers only, so ordinary test assertions or agent prose do not relabel a
# real agent failure as an outage.
_OUTAGE_PATTERNS = (
    re.compile(
        r"\b(?:ENOTFOUND|EAI_AGAIN|ENETUNREACH|EHOSTUNREACH|"
        r"ECONNREFUSED|ECONNRESET|ETIMEDOUT)\b", re.IGNORECASE),
    re.compile(r"\bgetaddrinfo\b", re.IGNORECASE),
    re.compile(r"\b(?:network|host)\s+(?:is\s+)?unreachable\b",
               re.IGNORECASE),
    re.compile(r"\btemporary failure in name resolution\b", re.IGNORECASE),
    re.compile(r"\bcould not resolve host\b", re.IGNORECASE),
    re.compile(r"\bsocket hang up\b", re.IGNORECASE),
    re.compile(r"\bconnection\s+(?:reset\s+by\s+peer|timed\s+out)\b",
               re.IGNORECASE),
    re.compile(r"\bdns\s+(?:lookup|resolution)\s+(?:failed|error)\b",
               re.IGNORECASE),
)


def _evidence_text(log_tail: str | None,
                   structured_evidence: Any = None) -> str:
    """Combine log tail and structured runtime output into one scannable string.

    Malformed/unknown structured evidence is ignored rather than raising; that
    keeps unknown failures on their existing ``agent_exit_<code>`` class.
    """
    parts: list[str] = []
    if log_tail:
        parts.append(str(log_tail))
    if isinstance(structured_evidence, str):
        parts.append(structured_evidence)
    elif isinstance(structured_evidence, (dict, list, tuple)):
        try:
            parts.append(json.dumps(structured_evidence, ensure_ascii=False))
        except (TypeError, ValueError):
            pass
    elif structured_evidence is not None:
        parts.append(str(structured_evidence))
    return "\n".join(parts)[-MAX_EVIDENCE_CHARS:]


def context_packet_failure_class(error: BaseException | None) -> str | None:
    """Return the deterministic context/input failure class for ``error``.

    These errors describe missing/invalid data or configuration rather than a
    transient delivery fault; retrying them cannot succeed until an operator
    or upstream step provides the missing input.
    """
    if error is None:
        return None
    from . import context_packet

    if isinstance(error, context_packet.MissingRequiredInput):
        return FAILURE_CONTEXT_INPUT_MISSING
    if isinstance(error, context_packet.InvalidContextAddress):
        return FAILURE_CONTEXT_INPUT_INVALID
    if isinstance(error, context_packet.ForbiddenBlockIncluded):
        return FAILURE_CONTEXT_PACKET_FORBIDDEN
    return None


_QUOTA_CODES = frozenset({
    "insufficient_quota", "quota_exhausted", "quota_exceeded", "daily_quota_exceeded",
    "daily_limit_exceeded", "tokens_per_day_exceeded", "tpd_exceeded",
})
_RATE_CODES = frozenset({
    "rate_limit", "rate_limited", "rate_limit_error", "rate_limit_exceeded",
    "too_many_requests", "resource_exhausted", "429",
})


def provider_limit_failure(log_tail: str | None = None,
                           structured_evidence: Any = None) -> str | None:
    """Read only machine error codes. Legacy log_tail is intentionally ignored.

    No recursion into message, content, tool results, usage, or serialized JSON.
    A specific quota code wins over the generic HTTP status.
    """
    data = structured_evidence
    if not isinstance(data, dict) or data.get("is_error") is False:
        return None
    error = data.get("error")
    codes = set()
    for obj in (data, error):
        if not isinstance(obj, dict):
            continue
        for key in ("status", "status_code", "statusCode", "http_status",
                    "code", "type", "error_code"):
            value = obj.get(key)
            if isinstance(value, (str, int)):
                codes.add(str(value).lower())
    if isinstance(error, str):
        codes.add(error.lower())
    if codes & _QUOTA_CODES:
        return FAILURE_QUOTA_EXHAUSTED
    if codes & _RATE_CODES:
        return FAILURE_RATE_LIMITED
    return None


def runtime_provider_failure(event: dict) -> str | None:
    """Only terminal, top-level runtime signals may interrupt the active run."""
    if event.get("parent_tool_use_id"):
        return None
    kind = event.get("type")
    if kind == "rate_limit_event":
        info = event.get("rate_limit_info")
        if isinstance(info, dict) and info.get("status") == "rejected":
            return FAILURE_RATE_LIMITED
        return None
    if kind == "result" and event.get("is_error") is not True:
        return None
    if kind == "assistant" and not (event.get("isApiErrorMessage") or event.get("error")):
        return None
    if kind not in ("error", "assistant", "result"):
        return None
    return provider_limit_failure(structured_evidence=event)


_STREAM_DECODE_ERROR = re.compile(
    r"API Error:\s*Stream error:\s*error decoding response body", re.IGNORECASE)


def network_outage_failure(log_tail: str | None,
                           structured_evidence: Any = None) -> str | None:
    """Return ``network_outage`` when run evidence shows DNS/socket failure."""
    evidence = _evidence_text(log_tail, structured_evidence)
    # Do not classify a quoted example or a failure earlier in a successful turn.
    tail = evidence.rstrip().rsplit("\n", 1)[-1].strip()
    if _STREAM_DECODE_ERROR.fullmatch(tail):
        return FAILURE_NETWORK_OUTAGE
    if any(pattern.search(evidence) for pattern in _OUTAGE_PATTERNS):
        return FAILURE_NETWORK_OUTAGE
    return None


def classify_failure(exit_code: int | None, *,
                     explicit: str | None = None,
                     log_tail: str | None = None,
                     structured_evidence: Any = None) -> str:
    """Return the canonical failure class for one terminated run.

    Platform-assigned classes (``platform_timeout``, ``runtime_env_error``,
    ``human_rejected``, ...) always win and are not re-interpreted from log
    text. ``agent_exit_*`` values are generic fallbacks (for example the
    resident-process ``agent_exit_process`` placeholder) and may be refined by
    evidence. Without evidence the historical ``agent_exit_<code>`` behavior is
    preserved.
    """
    explicit = str(explicit) if explicit else ""
    if (explicit and not explicit.startswith("agent_exit_")
            and explicit != "agent_error"):
        return explicit
    provider_limit = provider_limit_failure(structured_evidence=structured_evidence)
    if provider_limit is not None:
        return provider_limit
    outage = network_outage_failure(log_tail, structured_evidence)
    if outage is not None:
        return outage
    if explicit:
        return explicit
    if exit_code is None:
        return "agent_exit_process"
    return f"agent_exit_{exit_code}"


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def estimate_failure_note_tokens(text: str) -> int:
    """Deterministic conservative token estimate (CJK=1, ASCII≈4 chars/token).

    Same structural proxy as the planning evaluation path: the note must be
    bounded in tokens without needing a live tokenizer.
    """
    cjk = 0
    other = 0
    for char in text or "":
        if ord(char) >= 0x2E80:
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 4) if other else cjk


def _clip_to_tokens(text: str, max_tokens: int) -> str:
    """Trim ``text`` so its estimated token count does not exceed ``max_tokens``."""
    if max_tokens <= 0:
        return ""
    tokens = 0
    other = 0
    out: list[str] = []
    for char in text or "":
        if ord(char) >= 0x2E80:
            cost = 1
            other = 0
        else:
            # Every 4th ASCII char opens a new token.
            cost = 1 if other % 4 == 0 else 0
            other += 1
        if tokens + cost > max_tokens:
            break
        tokens += cost
        out.append(char)
    return "".join(out)


def format_failure_note(*, failure_class: Any = None, last_action: Any = "",
                        error_tail: Any = "", files: Any = (),
                        attempted_fixes: Any = "") -> str:
    """Render the bounded structured note injected into a cold retry CIC (#368).

    The note is *evidence for the next attempt*, not a transcript: failure class,
    the last recorded action, the tail of the error, involved files and what was
    already tried. It is capped at ``FAILURE_NOTE_MAX_CHARS`` and
    ``FAILURE_NOTE_MAX_TOKENS`` so a runaway log cannot refill the fresh context
    that the failure just cleared.
    """
    failure_class = _clip_to_tokens(
        _clip(failure_class or "unknown", 120), 40)
    last_action = _clip_to_tokens(
        _clip(last_action or "（未记录）", 240), 60)
    if isinstance(files, str):
        paths = [files]
    elif files is None:
        paths = []
    else:
        paths = [str(item) for item in files if str(item or "").strip()]
    files_text = _clip_to_tokens(
        _clip("、".join(paths) or "（未记录）", 320), 80)
    attempted = _clip_to_tokens(
        _clip(attempted_fixes or "（未记录）", 240), 60)
    prefix = (f"失败分类：{failure_class}\n"
              f"最后动作：{last_action}\n"
              "错误尾部：\n")
    suffix = f"\n涉及文件：{files_text}\n已尝试修复：{attempted}"
    # Reserve the fixed labels in both chars and tokens; the error tail gets
    # whatever is left of the ~500-token budget.
    fixed = prefix + suffix
    tail_chars = max(200, FAILURE_NOTE_MAX_CHARS - len(fixed))
    tail_tokens = max(50, FAILURE_NOTE_MAX_TOKENS
                      - estimate_failure_note_tokens(fixed))
    tail = _clip(error_tail or "（无日志）", tail_chars)
    tail = _clip_to_tokens(tail, tail_tokens)
    note = (prefix + tail + suffix)[:FAILURE_NOTE_MAX_CHARS]
    return _clip_to_tokens(note, FAILURE_NOTE_MAX_TOKENS)


def build_log_tail_reference(run_id: str, log_path: str | None, *,
                             limit: int = MAX_EVIDENCE_CHARS) -> dict | None:
    """Describe where the last ``limit`` bytes of a run log live.

    The reference is a pointer (path + byte offset), not the log content. It is
    persisted on the run when classification fails so humans/escalations can
    locate the evidence without loading the whole file.
    """
    if not run_id or not log_path:
        return None
    path = Path(log_path)
    try:
        size = path.stat().st_size
    except OSError:
        return None
    offset = max(0, size - max(0, int(limit)))
    return {
        "kind": "run_log",
        "run_id": run_id,
        "log_path": str(path),
        "offset": offset,
        "bytes": size - offset,
        "total_bytes": size,
        "url": f"/runs/{run_id}/log",
    }
