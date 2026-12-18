"""Process + persisted observability/SLO metrics (#491).

Two kinds of readings live here, with an explicit restart contract:

* **Process counters/histograms** are cumulative since process start and reset
  to zero on restart. ``snapshot()['reset_semantics']`` states this explicitly;
  ``reset()`` clears them (tests/diagnostics) and stamps ``reset_at``.
* **Persisted readings** (recovery outcomes, human waits, workflow stages and
  queues) are derived read-only from the SQLite state and survive restarts.

Existing ``perf_metrics`` sectors stay untouched for backward compatibility;
this module adds the SLO sections under ``snapshot()['slo']``.

Vocabulary follows GLOSSARY: Slice/Cycle/Attempt/Run, Context Packet,
HumanTodo, WaitFact, lease/fence, scheduler phase, Stage and Queue.
"""
from __future__ import annotations

import math
import sqlite3
import threading
import time
from datetime import datetime, timezone

from . import config
from .util import now_iso

_LOCK = threading.RLock()
_STARTED_AT = now_iso()
_RESET_AT: str | None = None

# Histogram bucket boundaries. ``None`` is the +Inf bucket.
_MS_BUCKETS: tuple[float | None, ...] = (
    1.0, 2.5, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2500.0,
    5000.0, 10000.0, None)
_SECONDS_BUCKETS: tuple[float | None, ...] = (
    1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0, 1800.0, 3600.0, None)
_CHARS_BUCKETS: tuple[float | None, ...] = (
    500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0, 32000.0, 64000.0, None)
_TOKEN_BUCKETS: tuple[float | None, ...] = (
    250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0, 32000.0, 64000.0,
    None)


class Histogram:
    """Thread-safe bounded-bucket histogram with approximate percentiles."""

    def __init__(self, bounds: tuple[float | None, ...]) -> None:
        self._bounds = bounds
        self._counts = [0 for _ in bounds]
        self.count = 0
        self.total = 0.0
        self.minimum: float | None = None
        self.maximum: float | None = None

    def observe(self, value: float) -> None:
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return
        if number < 0:
            number = 0.0
        self.count += 1
        self.total += number
        self.minimum = number if self.minimum is None else min(self.minimum, number)
        self.maximum = number if self.maximum is None else max(self.maximum, number)
        for index, bound in enumerate(self._bounds):
            if bound is None or number <= bound:
                self._counts[index] += 1
                break

    def _percentile(self, fraction: float) -> float:
        if not self.count:
            return 0.0
        target = fraction * self.count
        lower_bound: float | None = None
        previous_cumulative = 0
        for index, bound in enumerate(self._bounds):
            cumulative = self._counts[index]
            if cumulative >= target:
                if bound is None:
                    return float(self.maximum or 0.0)
                bucket_count = cumulative - previous_cumulative
                if bucket_count <= 0:
                    return float(bound)
                low = 0.0 if lower_bound is None else lower_bound
                if lower_bound is None:
                    low = min(low, self.minimum or 0.0)
                return float(low + (bound - low) * (
                    (target - previous_cumulative) / bucket_count))
            previous_cumulative = cumulative
            lower_bound = bound
        return float(self.maximum or 0.0)

    def summary(self) -> dict:
        cumulative = 0
        buckets = []
        for bound, count in zip(self._bounds, self._counts):
            cumulative += count
            buckets.append({"le": bound, "count": cumulative})
        return {
            "count": self.count,
            "sum": round(self.total, 4),
            "min": round(self.minimum, 4) if self.minimum is not None else 0.0,
            "max": round(self.maximum, 4) if self.maximum is not None else 0.0,
            "avg": round(self.total / self.count, 4) if self.count else 0.0,
            "p50": round(self._percentile(0.50), 4),
            "p95": round(self._percentile(0.95), 4),
            "p99": round(self._percentile(0.99), 4),
            "buckets": buckets,
        }

    def reset(self) -> None:
        for index in range(len(self._counts)):
            self._counts[index] = 0
        self.count = 0
        self.total = 0.0
        self.minimum = None
        self.maximum = None


def _histogram_state() -> dict:
    return {
        "tick_ms": Histogram(_MS_BUCKETS),
        "phase_ms": {},
        "backoff_s": Histogram(_SECONDS_BUCKETS),
        "context_ms": Histogram(_MS_BUCKETS),
        "context_chars": Histogram(_CHARS_BUCKETS),
        "context_tokens": Histogram(_TOKEN_BUCKETS),
        "frontend_ms": Histogram(_MS_BUCKETS),
        "queue_wait_s": Histogram(_SECONDS_BUCKETS),
    }


_TICK_FAILURES = 0
_TICK_PHASE_FAILURES = 0
_PHASE_STATS: dict[str, dict] = {}
_RECOVERY = {
    "attempts": 0,
    "succeeded": 0,
    "failed": 0,
    "exhausted": 0,
    "durations": Histogram(_SECONDS_BUCKETS),
    "by_cause": {},
    "started": {},
}
_RETRY = {"total": 0, "by_cause": {}, "last": None}
_LEASE = {
    "acquired": 0,
    "conflicts": 0,
    "renewed": 0,
    "renew_rejected": 0,
    "released": 0,
    "expired": 0,
    "reaped": 0,
    "fence_violations": 0,
    "owner_mismatch": 0,
    "last_violation": None,
}
_CONTEXT = {
    "total": 0,
    "blocked": 0,
    "missing_required": 0,
    "by_path": {},
    "last": None,
}
_FRONTEND = {
    "reports": 0,
    "last_report_at": None,
    "requests_total": 0,
    "errors_total": 0,
    "first_load_ms": None,
    "by_path": {},
    "recent_request_ids": [],
    "clients": {},
}
_HISTS = _histogram_state()


def _reset_state() -> None:
    global _TICK_FAILURES, _TICK_PHASE_FAILURES, _RESET_AT
    _RESET_AT = now_iso()
    _TICK_FAILURES = 0
    _TICK_PHASE_FAILURES = 0
    _PHASE_STATS.clear()
    _RECOVERY.clear()
    _RECOVERY.update({
        "attempts": 0, "succeeded": 0, "failed": 0, "exhausted": 0,
        "durations": Histogram(_SECONDS_BUCKETS), "by_cause": {},
        "started": {},
    })
    _RETRY.clear()
    _RETRY.update({"total": 0, "by_cause": {}, "last": None})
    _LEASE.update({
        "acquired": 0, "conflicts": 0, "renewed": 0, "renew_rejected": 0,
        "released": 0, "expired": 0, "reaped": 0, "fence_violations": 0,
        "owner_mismatch": 0, "last_violation": None,
    })
    _CONTEXT.clear()
    _CONTEXT.update({
        "total": 0, "blocked": 0, "missing_required": 0, "by_path": {},
        "last": None,
    })
    _FRONTEND.clear()
    _FRONTEND.update({
        "reports": 0, "last_report_at": None, "requests_total": 0,
        "errors_total": 0, "first_load_ms": None, "by_path": {},
        "recent_request_ids": [], "clients": {},
    })
    _HISTS.clear()
    _HISTS.update(_histogram_state())


def reset() -> None:
    """Explicitly reset all process counters/histograms (restart semantics)."""
    with _LOCK:
        _reset_state()


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------


def note_scheduler_tick(*, duration_ms: float, failed: bool = False,
                        phases_run: int = 0, phases_skipped: int = 0,
                        phase_failures: int = 0) -> None:
    global _TICK_FAILURES, _TICK_PHASE_FAILURES
    with _LOCK:
        _HISTS["tick_ms"].observe(max(0.0, float(duration_ms)))
        if failed:
            _TICK_FAILURES += 1
        _TICK_PHASE_FAILURES += max(0, int(phase_failures))


def note_scheduler_phase(domain: str, name: str, *, duration_ms: float,
                         failed: bool = False, error: str | None = None) -> None:
    key = f"{domain}.{name}"
    with _LOCK:
        stats = _PHASE_STATS.setdefault(key, {
            "runs": 0, "failures": 0,
            "duration_ms": Histogram(_MS_BUCKETS),
            "last_failure_at": None, "last_error": None,
        })
        stats["runs"] += 1
        stats["duration_ms"].observe(max(0.0, float(duration_ms)))
        if failed:
            stats["failures"] += 1
            stats["last_failure_at"] = now_iso()
            stats["last_error"] = error


def _scheduler_section() -> dict:
    phases = {}
    for key, stats in sorted(_PHASE_STATS.items()):
        phases[key] = {
            "runs": stats["runs"],
            "failures": stats["failures"],
            "duration_ms": stats["duration_ms"].summary(),
            "last_failure_at": stats["last_failure_at"],
            "last_error": stats["last_error"],
        }
    return {
        "ticks": {
            "total": _HISTS["tick_ms"].count,
            "failed": _TICK_FAILURES,
            "phase_failures": _TICK_PHASE_FAILURES,
            "duration_ms": _HISTS["tick_ms"].summary(),
        },
        "phases": phases,
    }


# ---------------------------------------------------------------------------
# Thresholds + alerts
# ---------------------------------------------------------------------------


def thresholds() -> dict[str, float]:
    return {
        "scheduler_phase_p95_ms": float(getattr(
            config, "SLO_SCHEDULER_PHASE_P95_MS", 500.0)),
        "scheduler_phase_failures_max": float(getattr(
            config, "SLO_SCHEDULER_PHASE_FAILURES_MAX", 0)),
        "scheduler_tick_p95_ms": float(getattr(
            config, "SLO_SCHEDULER_TICK_P95_MS", 5000.0)),
        "recovery_success_rate_min": float(getattr(
            config, "SLO_RECOVERY_SUCCESS_RATE_MIN", 0.5)),
        "recovery_mttr_seconds_max": float(getattr(
            config, "SLO_RECOVERY_MTTR_SECONDS_MAX", 1800.0)),
        "lease_fence_violations_max": float(getattr(
            config, "SLO_LEASE_FENCE_VIOLATIONS_MAX", 0)),
        "human_wait_max_hours": float(getattr(
            config, "SLO_HUMAN_WAIT_MAX_HOURS", 24.0)),
        "context_packet_p95_ms": float(getattr(
            config, "SLO_CONTEXT_PACKET_P95_MS", 500.0)),
        "context_packet_max_tokens": float(getattr(
            config, "SLO_CONTEXT_PACKET_MAX_TOKENS", 32000)),
        "queue_max_depth": float(getattr(config, "SLO_QUEUE_MAX_DEPTH", 100)),
        "queue_max_wait_seconds": float(getattr(
            config, "SLO_QUEUE_MAX_WAIT_SECONDS", 300.0)),
        "frontend_error_rate_max": float(getattr(
            config, "SLO_FRONTEND_ERROR_RATE_MAX", 0.05)),
        "frontend_p95_ms": float(getattr(
            config, "SLO_FRONTEND_P95_MS", 1000.0)),
    }


def _alert(code: str, *, severity: str, metric: str, value: float,
           threshold: float, message: str) -> dict:
    return {
        "code": code,
        "severity": severity,
        "metric": metric,
        "value": round(float(value), 4),
        "threshold": threshold,
        "message": message,
    }


def _evaluate_alerts(snapshot: dict, limits: dict[str, float]) -> list[dict]:
    alerts: list[dict] = []
    sched = snapshot["scheduler"]
    phase_failures = sum(
        phase["failures"] for phase in sched["phases"].values())
    if phase_failures > limits["scheduler_phase_failures_max"]:
        alerts.append(_alert(
            "scheduler_phase_failures", severity="warning",
            metric="scheduler.phase_failures", value=phase_failures,
            threshold=limits["scheduler_phase_failures_max"],
            message=f"{phase_failures} scheduler phase failure(s)"))
    for key, phase in sched["phases"].items():
        p95 = phase["duration_ms"]["p95"]
        if phase["duration_ms"]["count"] and p95 > limits["scheduler_phase_p95_ms"]:
            alerts.append(_alert(
                "scheduler_phase_slow", severity="warning",
                metric=f"scheduler.phases.{key}.p95_ms", value=p95,
                threshold=limits["scheduler_phase_p95_ms"],
                message=f"scheduler phase {key} p95 {p95:.1f}ms"))
    tick_p95 = sched["ticks"]["duration_ms"]["p95"]
    if sched["ticks"]["duration_ms"]["count"] and tick_p95 > limits["scheduler_tick_p95_ms"]:
        alerts.append(_alert(
            "scheduler_tick_slow", severity="warning",
            metric="scheduler.ticks.p95_ms", value=tick_p95,
            threshold=limits["scheduler_tick_p95_ms"],
            message=f"scheduler tick p95 {tick_p95:.1f}ms"))

    recovery = snapshot["recovery"]
    decided = recovery["succeeded_total"] + recovery["failed_total"]
    if decided and recovery["success_rate"] < limits["recovery_success_rate_min"]:
        alerts.append(_alert(
            "recovery_success_rate_low", severity="warning",
            metric="recovery.success_rate", value=recovery["success_rate"],
            threshold=limits["recovery_success_rate_min"],
            message=f"recovery success rate {recovery['success_rate']:.2f}"))
    mttr_block = recovery["mttr_seconds"]
    if not mttr_block.get("count"):
        mttr_block = ((recovery.get("persisted") or {}).get("runs") or {}).get(
            "mttr_seconds") or {}
    mttr = mttr_block.get("avg") or 0.0
    if mttr_block.get("count") and mttr > limits["recovery_mttr_seconds_max"]:
        alerts.append(_alert(
            "recovery_mttr_high", severity="warning",
            metric="recovery.mttr_seconds.avg", value=mttr,
            threshold=limits["recovery_mttr_seconds_max"],
            message=f"recovery MTTR {mttr:.1f}s"))

    lease = snapshot["lease"]
    if lease["fence_violations_total"] > limits["lease_fence_violations_max"]:
        alerts.append(_alert(
            "lease_fence_violations", severity="critical",
            metric="lease.fence_violations_total",
            value=lease["fence_violations_total"],
            threshold=limits["lease_fence_violations_max"],
            message=f"{lease['fence_violations_total']} lease fence/owner violation(s)"))

    wait = snapshot["human_wait"]
    if wait["open_total"] and wait["max_age_hours"] > limits["human_wait_max_hours"]:
        alerts.append(_alert(
            "human_wait_long", severity="warning",
            metric="human_wait.max_age_hours", value=wait["max_age_hours"],
            threshold=limits["human_wait_max_hours"],
            message=f"oldest open human wait is {wait['max_age_hours']:.1f}h"))

    packet = snapshot["context_packet"]
    if packet["duration_ms"]["count"] and packet["duration_ms"]["p95"] > limits["context_packet_p95_ms"]:
        alerts.append(_alert(
            "context_packet_slow", severity="warning",
            metric="context_packet.duration_ms.p95",
            value=packet["duration_ms"]["p95"],
            threshold=limits["context_packet_p95_ms"],
            message=f"Context Packet p95 {packet['duration_ms']['p95']:.1f}ms"))
    if packet["tokens"]["count"] and packet["tokens"]["avg"] > limits["context_packet_max_tokens"]:
        alerts.append(_alert(
            "context_packet_large", severity="warning",
            metric="context_packet.tokens.avg", value=packet["tokens"]["avg"],
            threshold=limits["context_packet_max_tokens"],
            message=f"Context Packet avg {packet['tokens']['avg']:.0f} tokens"))

    queue = snapshot["queue"]
    delivery = queue["delivery"]
    depth = delivery["queued"] + delivery["delivering"]
    if depth > limits["queue_max_depth"]:
        alerts.append(_alert(
            "queue_depth_high", severity="warning",
            metric="queue.delivery.depth", value=depth,
            threshold=limits["queue_max_depth"],
            message=f"delivery queue depth {depth}"))
    if delivery["oldest_wait_seconds"] > limits["queue_max_wait_seconds"]:
        alerts.append(_alert(
            "queue_wait_long", severity="warning",
            metric="queue.delivery.oldest_wait_seconds",
            value=delivery["oldest_wait_seconds"],
            threshold=limits["queue_max_wait_seconds"],
            message=f"oldest queued Run waited {delivery['oldest_wait_seconds']:.1f}s"))

    frontend = snapshot["frontend_chain"]
    if frontend["reports"]:
        if frontend["error_rate"] > limits["frontend_error_rate_max"]:
            alerts.append(_alert(
                "frontend_error_rate_high", severity="warning",
                metric="frontend_chain.error_rate",
                value=frontend["error_rate"],
                threshold=limits["frontend_error_rate_max"],
                message=f"frontend error rate {frontend['error_rate']:.2f}"))
        p95 = frontend["latency_ms"]["p95"]
        if frontend["latency_ms"]["count"] and p95 > limits["frontend_p95_ms"]:
            alerts.append(_alert(
                "frontend_latency_high", severity="warning",
                metric="frontend_chain.latency_ms.p95", value=p95,
                threshold=limits["frontend_p95_ms"],
                message=f"frontend request p95 {p95:.1f}ms"))
    return alerts


# ---------------------------------------------------------------------------
# Recording APIs: recovery, retry/backoff, lease, context, frontend
# ---------------------------------------------------------------------------


def _cause_stats(cause: str) -> dict:
    return _RECOVERY["by_cause"].setdefault(str(cause), {
        "attempts": 0, "succeeded": 0, "failed": 0, "exhausted": 0,
    })


def note_recovery_attempt(*, kind: str = "step", cause: str = "unknown",
                          key: str | None = None) -> None:
    """Record one recovery attempt (retry/requeue/restart recovery)."""
    with _LOCK:
        _RECOVERY["attempts"] += 1
        _cause_stats(cause)["attempts"] += 1
        if key:
            _RECOVERY["started"].setdefault(str(key), time.monotonic())


def note_recovery_success(*, kind: str = "step", cause: str = "recovered",
                          key: str | None = None,
                          duration_seconds: float | None = None) -> None:
    """Record a successful recovery outcome and (when known) its duration."""
    with _LOCK:
        _RECOVERY["succeeded"] += 1
        _cause_stats(cause)["succeeded"] += 1
        if duration_seconds is None and key:
            started = _RECOVERY["started"].pop(str(key), None)
            if started is not None:
                duration_seconds = max(0.0, time.monotonic() - started)
        if key:
            _RECOVERY["started"].pop(str(key), None)
        if duration_seconds is not None:
            _RECOVERY["durations"].observe(max(0.0, float(duration_seconds)))


def note_recovery_failed(*, kind: str = "step", cause: str = "failed",
                         key: str | None = None) -> None:
    with _LOCK:
        _RECOVERY["failed"] += 1
        _cause_stats(cause)["failed"] += 1
        if key:
            _RECOVERY["started"].pop(str(key), None)


def note_recovery_exhausted(*, kind: str = "step", cause: str = "exhausted",
                            key: str | None = None) -> None:
    with _LOCK:
        _RECOVERY["exhausted"] += 1
        _cause_stats(cause)["exhausted"] += 1
        if key:
            _RECOVERY["started"].pop(str(key), None)


def note_retry(cause: str, *, backoff_seconds: float | None = None,
               workflow_id: str | None = None,
               step_id: str | None = None,
               task_id: str | None = None) -> None:
    """Record one scheduled retry/backoff delay."""
    with _LOCK:
        cause_key = str(cause or "unknown")
        _RETRY["total"] += 1
        _RETRY["by_cause"][cause_key] = _RETRY["by_cause"].get(cause_key, 0) + 1
        delay = None
        if backoff_seconds is not None:
            delay = max(0.0, float(backoff_seconds))
            _HISTS["backoff_s"].observe(delay)
        _RETRY["last"] = {
            "at": now_iso(),
            "cause": cause_key,
            "backoff_seconds": round(delay, 3) if delay is not None else None,
            "workflow_id": workflow_id,
            "step_id": step_id,
            "task_id": task_id,
        }


def note_lease(action: str, *, resource_type: str | None = None,
               resource_key: str | None = None, kind: str | None = None,
               detail: str | None = None) -> None:
    """Record one lease lifecycle event/fence violation."""
    with _LOCK:
        key = str(action or "").strip()
        if key == "acquired":
            _LEASE["acquired"] += 1
        elif key == "conflict":
            _LEASE["conflicts"] += 1
        elif key == "renewed":
            _LEASE["renewed"] += 1
        elif key == "renew_rejected":
            _LEASE["renew_rejected"] += 1
        elif key == "released":
            _LEASE["released"] += 1
        elif key == "expired":
            _LEASE["expired"] += 1
        elif key == "reaped":
            _LEASE["reaped"] += 1
        elif key in ("fence_violation", "owner_mismatch"):
            if key == "fence_violation":
                _LEASE["fence_violations"] += 1
            else:
                _LEASE["owner_mismatch"] += 1
            _LEASE["last_violation"] = {
                "at": now_iso(),
                "kind": kind or key,
                "resource_type": resource_type,
                "resource_key": resource_key,
                "detail": detail,
            }


def note_context_packet(*, path: str, duration_ms: float, chars: int,
                        tokens: int, blocked: bool = False,
                        missing_required: int = 0, warm: bool = False,
                        fallback_from: str | None = None) -> None:
    """Record one delivered/built Context Packet measurement."""
    path_key = str(path or "unknown")
    with _LOCK:
        _HISTS["context_ms"].observe(max(0.0, float(duration_ms)))
        _HISTS["context_chars"].observe(max(0, int(chars)))
        _HISTS["context_tokens"].observe(max(0, int(tokens)))
        _CONTEXT["total"] += 1
        if blocked:
            _CONTEXT["blocked"] += 1
        _CONTEXT["missing_required"] += max(0, int(missing_required))
        entry = _CONTEXT["by_path"].get(path_key)
        if entry is None:
            entry = {
                "count": 0, "blocked": 0,
                "duration_ms": Histogram(_MS_BUCKETS),
                "chars": Histogram(_CHARS_BUCKETS),
                "tokens": Histogram(_TOKEN_BUCKETS),
            }
            _CONTEXT["by_path"][path_key] = entry
        entry["count"] += 1
        if blocked:
            entry["blocked"] += 1
        entry["duration_ms"].observe(max(0.0, float(duration_ms)))
        entry["chars"].observe(max(0, int(chars)))
        entry["tokens"].observe(max(0, int(tokens)))
        _CONTEXT["last"] = {
            "at": now_iso(),
            "path": path_key,
            "duration_ms": round(float(duration_ms), 3),
            "chars": int(chars),
            "tokens": int(tokens),
            "blocked": bool(blocked),
            "missing_required": int(missing_required),
            "warm": bool(warm),
            "fallback_from": fallback_from,
        }


def note_frontend_chain(payload: dict) -> dict:
    """Record one frontend chain delta batch (request latency + request ids)."""
    data = payload if isinstance(payload, dict) else {}
    try:
        requests_total = max(0, int(data.get("requests_total") or 0))
        errors_total = max(0, int(data.get("errors_total") or 0))
    except (TypeError, ValueError):
        requests_total = errors_total = 0
    latencies = data.get("latencies_ms") if isinstance(
        data.get("latencies_ms"), list) else []
    samples = data.get("samples") if isinstance(data.get("samples"), list) else []
    if latencies:
        for value in latencies[:1000]:
            try:
                _HISTS["frontend_ms"].observe(float(value))
            except (TypeError, ValueError):
                continue
    elif samples:
        for sample in samples[:1000]:
            if isinstance(sample, dict):
                try:
                    _HISTS["frontend_ms"].observe(
                        float(sample.get("duration_ms") or 0.0))
                except (TypeError, ValueError):
                    continue
    with _LOCK:
        _FRONTEND["reports"] += 1
        captured = data.get("captured_at") or now_iso()
        _FRONTEND["last_report_at"] = str(captured)
        _FRONTEND["requests_total"] += requests_total
        _FRONTEND["errors_total"] += min(errors_total, max(requests_total, errors_total))
        first_load = data.get("first_load_ms")
        if first_load is not None:
            try:
                _FRONTEND["first_load_ms"] = float(first_load)
            except (TypeError, ValueError):
                pass
        by_path = data.get("by_path") if isinstance(data.get("by_path"), dict) else {}
        for path, count in list(by_path.items())[:200]:
            try:
                key = str(path)[:200]
                _FRONTEND["by_path"][key] = _FRONTEND["by_path"].get(key, 0) + max(
                    0, int(count))
            except (TypeError, ValueError):
                continue
        for sample in samples[:100]:
            if not isinstance(sample, dict):
                continue
            request_id = str(sample.get("request_id") or "").strip()
            if request_id:
                _FRONTEND["recent_request_ids"].append(request_id[:64])
        if len(_FRONTEND["recent_request_ids"]) > 50:
            _FRONTEND["recent_request_ids"] = _FRONTEND["recent_request_ids"][-50:]
        client_id = str(data.get("client_id") or "").strip()[:64] or "anonymous"
        if len(_FRONTEND["clients"]) < 64 or client_id in _FRONTEND["clients"]:
            _FRONTEND["clients"][client_id] = {
                "reports": _FRONTEND["clients"].get(client_id, {}).get("reports", 0) + 1,
                "last_report_at": _FRONTEND["last_report_at"],
            }
    return {"ok": True, "reports": _FRONTEND["reports"]}


# ---------------------------------------------------------------------------
# Snapshot sections
# ---------------------------------------------------------------------------


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _seconds_between(start, end) -> float | None:
    a, b = _parse_dt(start), _parse_dt(end)
    if a is None or b is None:
        return None
    return max(0.0, (b - a).total_seconds())


def _pct(numerator: int, denominator: int) -> float:
    return round(float(numerator) / float(denominator), 4) if denominator else 0.0


def _recovery_section(conn: sqlite3.Connection | None) -> dict:
    with _LOCK:
        mttr = _RECOVERY["durations"].summary()
        by_cause = {
            cause: dict(stats)
            for cause, stats in sorted(_RECOVERY["by_cause"].items())
        }
        attempts = _RECOVERY["attempts"]
        succeeded = _RECOVERY["succeeded"]
        failed = _RECOVERY["failed"]
        exhausted = _RECOVERY["exhausted"]
    persisted = {
        "runs": {
            "recovered": 0, "succeeded": 0, "failed": 0, "exhausted": 0,
            "in_progress": 0, "success_rate": 0.0,
            "mttr_seconds": {"count": 0, "avg": 0.0, "p95": 0.0, "max": 0.0},
        },
        "steps": {
            "recovered": 0, "succeeded": 0, "failed": 0, "active": 0,
            "success_rate": 0.0,
        },
        "events": {
            "run_auto_recovery": 0, "run_recovery_exhausted": 0,
            "step_retried": 0,
        },
    }
    if conn is not None:
        persisted = _persisted_recovery(conn)
    return {
        "attempts_total": attempts,
        "succeeded_total": succeeded,
        "failed_total": failed,
        "exhausted_total": exhausted,
        "success_rate": _pct(succeeded, succeeded + failed),
        "mttr_seconds": {
            "count": mttr["count"], "avg": mttr["avg"],
            "p95": mttr["p95"], "max": mttr["max"],
        },
        "by_cause": by_cause,
        "persisted": persisted,
    }


def _persisted_recovery(conn: sqlite3.Connection) -> dict:
    out = {
        "runs": {
            "recovered": 0, "succeeded": 0, "failed": 0, "exhausted": 0,
            "in_progress": 0, "success_rate": 0.0,
            "mttr_seconds": {"count": 0, "avg": 0.0, "p95": 0.0, "max": 0.0},
        },
        "steps": {
            "recovered": 0, "succeeded": 0, "failed": 0, "active": 0,
            "success_rate": 0.0,
        },
        "events": {
            "run_auto_recovery": 0, "run_recovery_exhausted": 0,
            "step_retried": 0,
        },
    }
    try:
        rows = [dict(row) for row in conn.execute(
            "SELECT id, status, ended_at, recovery_count, recovery_of_run_id, "
            "recovery_exhausted, recovered_by FROM runs "
            "WHERE recovery_of_run_id IS NOT NULL OR recovery_count > 0 "
            "OR recovered_by IS NOT NULL").fetchall()]
    except sqlite3.OperationalError:
        rows = []
    parent_ids = sorted({
        str(row["recovery_of_run_id"]) for row in rows
        if row.get("recovery_of_run_id")})
    parent_ended: dict[str, str] = {}
    if parent_ids:
        placeholders = ",".join("?" for _ in parent_ids)
        try:
            for parent in conn.execute(
                    f"SELECT id, ended_at FROM runs WHERE id IN ({placeholders})",
                    parent_ids).fetchall():
                parent_ended[str(parent["id"])] = parent["ended_at"]
        except sqlite3.OperationalError:
            pass
    durations = Histogram(_SECONDS_BUCKETS)
    runs = out["runs"]
    for row in rows:
        runs["recovered"] += 1
        status = str(row.get("status") or "")
        exhausted = bool(int(row.get("recovery_exhausted") or 0))
        if exhausted:
            runs["exhausted"] += 1
        if status == "completed":
            runs["succeeded"] += 1
            parent = str(row.get("recovery_of_run_id") or "")
            if parent and row.get("ended_at") and parent_ended.get(parent):
                elapsed = _seconds_between(parent_ended.get(parent),
                                           row.get("ended_at"))
                if elapsed is not None:
                    durations.observe(elapsed)
        elif exhausted or status in ("failed", "abandoned"):
            runs["failed"] += 1
        else:
            runs["in_progress"] += 1
    runs["success_rate"] = _pct(runs["succeeded"], runs["succeeded"] + runs["failed"])
    summary = durations.summary()
    runs["mttr_seconds"] = {
        "count": summary["count"], "avg": summary["avg"],
        "p95": summary["p95"], "max": summary["max"],
    }
    try:
        step_rows = conn.execute(
            "SELECT status FROM workflow_steps WHERE recovery_count > 0"
        ).fetchall()
    except sqlite3.OperationalError:
        step_rows = []
    steps = out["steps"]
    for row in step_rows:
        steps["recovered"] += 1
        status = str(row["status"] or "")
        if status == "approved":
            steps["succeeded"] += 1
        elif status in ("failed", "rejected"):
            steps["failed"] += 1
        else:
            steps["active"] += 1
    steps["success_rate"] = _pct(
        steps["succeeded"], steps["succeeded"] + steps["failed"])
    try:
        event_rows = conn.execute(
            "SELECT event_type, COUNT(*) AS n FROM events WHERE event_type IN "
            "('run.auto_recovery','run.recovery_exhausted','step.retried') "
            "GROUP BY event_type").fetchall()
        mapping = {
            "run.auto_recovery": "run_auto_recovery",
            "run.recovery_exhausted": "run_recovery_exhausted",
            "step.retried": "step_retried",
        }
        for row in event_rows:
            key = mapping.get(str(row["event_type"]))
            if key:
                out["events"][key] = int(row["n"] or 0)
    except sqlite3.OperationalError:
        pass
    return out


def _retry_section() -> dict:
    with _LOCK:
        hist = _HISTS["backoff_s"].summary()
        return {
            "total": _RETRY["total"],
            "by_cause": dict(_RETRY["by_cause"]),
            "backoff_seconds": {
                "count": hist["count"], "avg": hist["avg"],
                "p95": hist["p95"], "max": hist["max"],
            },
            "last": dict(_RETRY["last"]) if _RETRY["last"] else None,
        }


def _lease_section(conn: sqlite3.Connection | None) -> dict:
    active = 0
    active_by_resource: dict[str, int] = {}
    expired_unreaped = 0
    if conn is not None:
        try:
            rows = conn.execute(
                "SELECT resource_type, expires_at FROM leases WHERE status='active'"
            ).fetchall()
            now_dt = datetime.now(timezone.utc)
            for row in rows:
                expires = _parse_dt(row["expires_at"])
                if expires is not None and expires <= now_dt:
                    expired_unreaped += 1
                    continue
                active += 1
                resource = str(row["resource_type"] or "unknown")
                active_by_resource[resource] = active_by_resource.get(resource, 0) + 1
        except sqlite3.OperationalError:
            pass
    with _LOCK:
        return {
            "active": active,
            "expired_unreaped": expired_unreaped,
            "active_by_resource": active_by_resource,
            "acquired_total": _LEASE["acquired"],
            "conflicts_total": _LEASE["conflicts"],
            "renewed_total": _LEASE["renewed"],
            "renew_rejected_total": _LEASE["renew_rejected"],
            "released_total": _LEASE["released"],
            "expired_total": _LEASE["expired"],
            "reaped_total": _LEASE["reaped"],
            "fence_violations_total": _LEASE["fence_violations"],
            "owner_mismatch_total": _LEASE["owner_mismatch"],
            "last_violation": (dict(_LEASE["last_violation"])
                               if _LEASE["last_violation"] else None),
        }


def _human_wait_section(conn: sqlite3.Connection | None) -> dict:
    out = {
        "open_total": 0, "blocking": 0, "by_kind": {},
        "avg_age_hours": 0.0, "max_age_hours": 0.0, "oldest_since": None,
        "sla_overdue": 0, "pending_decision_packets": 0,
        "waiting_runs": 0,
    }
    if conn is None:
        return out
    now_dt = datetime.now(timezone.utc)
    try:
        rows = conn.execute(
            "SELECT kind, blocking, created_at, due_at FROM human_todos "
            "WHERE state='open'").fetchall()
    except sqlite3.OperationalError:
        rows = []
    ages: list[float] = []
    for row in rows:
        out["open_total"] += 1
        kind = str(row["kind"] or "unknown")
        out["by_kind"][kind] = out["by_kind"].get(kind, 0) + 1
        if int(row["blocking"] or 0):
            out["blocking"] += 1
        created = _parse_dt(row["created_at"])
        if created is not None:
            age = max(0.0, (now_dt - created).total_seconds() / 3600.0)
            ages.append(age)
            if out["oldest_since"] is None or str(row["created_at"]) < out["oldest_since"]:
                out["oldest_since"] = row["created_at"]
        due = _parse_dt(row["due_at"])
        if due is not None and due <= now_dt:
            out["sla_overdue"] += 1
    if ages:
        out["avg_age_hours"] = round(sum(ages) / len(ages), 2)
        out["max_age_hours"] = round(max(ages), 2)
    try:
        out["pending_decision_packets"] = int(conn.execute(
            "SELECT COUNT(*) FROM gate_packets WHERE status='pending_human'"
        ).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        pass
    try:
        out["waiting_runs"] = int(conn.execute(
            "SELECT COUNT(*) FROM runs WHERE status='suspended' "
            "AND suspend_kind='waiting_human'").fetchone()[0] or 0)
    except sqlite3.OperationalError:
        pass
    return out


def _context_section() -> dict:
    with _LOCK:
        by_path = {}
        for path, entry in sorted(_CONTEXT["by_path"].items()):
            by_path[path] = {
                "count": entry["count"],
                "blocked": entry["blocked"],
                "duration_ms": entry["duration_ms"].summary(),
                "chars": entry["chars"].summary(),
                "tokens": entry["tokens"].summary(),
            }
        return {
            "total": _CONTEXT["total"],
            "blocked_total": _CONTEXT["blocked"],
            "missing_required_total": _CONTEXT["missing_required"],
            "by_path": by_path,
            "duration_ms": _HISTS["context_ms"].summary(),
            "chars": _HISTS["context_chars"].summary(),
            "tokens": _HISTS["context_tokens"].summary(),
            "last": (dict(_CONTEXT["last"]) if _CONTEXT["last"] else None),
        }


def _workflow_section(conn: sqlite3.Connection | None) -> dict:
    out = {
        "workflows_by_status": {}, "steps_by_status": {},
        "slices_by_status": {}, "runs_by_status": {},
        "stage_histogram": {},
    }
    if conn is None:
        return out
    for key, table, column in (
            ("workflows_by_status", "workflows", "status"),
            ("steps_by_status", "workflow_steps", "status"),
            ("slices_by_status", "workflow_slices", "status"),
            ("runs_by_status", "runs", "status")):
        try:
            out[key] = {
                str(row[0] or "unknown"): int(row[1] or 0)
                for row in conn.execute(
                    f"SELECT {column}, COUNT(*) FROM {table} "
                    f"GROUP BY {column}").fetchall()
            }
        except sqlite3.OperationalError:
            out[key] = {}
    try:
        rows = conn.execute(
            "SELECT stage, status, started_at, ended_at FROM runs "
            "WHERE started_at IS NOT NULL AND ended_at IS NOT NULL "
            "ORDER BY ended_at DESC LIMIT 1000").fetchall()
    except sqlite3.OperationalError:
        rows = []
    stages: dict[str, dict] = {}
    for row in rows:
        elapsed = _seconds_between(row["started_at"], row["ended_at"])
        if elapsed is None:
            continue
        stage = str(row["stage"] or "(none)")
        entry = stages.setdefault(stage, {
            "count": 0, "by_status": {},
            "duration_ms": Histogram(_MS_BUCKETS),
        })
        entry["count"] += 1
        status = str(row["status"] or "unknown")
        entry["by_status"][status] = entry["by_status"].get(status, 0) + 1
        entry["duration_ms"].observe(elapsed * 1000.0)
    out["stage_histogram"] = {
        stage: {
            "count": entry["count"],
            "by_status": entry["by_status"],
            "duration_ms": entry["duration_ms"].summary(),
        }
        for stage, entry in sorted(stages.items())
    }
    return out


def _queue_section(conn: sqlite3.Connection | None) -> dict:
    out = {
        "delivery": {
            "queued": 0, "delivering": 0, "by_role": {},
            "oldest_wait_seconds": 0.0,
            "wait_seconds": {
                "count": 0, "avg": 0.0, "p95": 0.0, "max": 0.0},
        },
        "wake_requests": {"pending": 0, "oldest_wait_seconds": 0.0},
        "created_runs": 0,
        "retry_backoff_pending": 0,
    }
    if conn is None:
        return out
    now_dt = datetime.now(timezone.utc)
    waits = Histogram(_SECONDS_BUCKETS)
    try:
        rows = conn.execute(
            "SELECT status, role_slug, enqueued_at FROM run_deliveries "
            "WHERE status IN ('queued','delivering')").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        status = str(row["status"] or "queued")
        if status == "delivering":
            out["delivery"]["delivering"] += 1
        else:
            out["delivery"]["queued"] += 1
        role = str(row["role_slug"] or "unknown")
        if status == "queued":
            out["delivery"]["by_role"][role] = (
                out["delivery"]["by_role"].get(role, 0) + 1)
        enqueued = _parse_dt(row["enqueued_at"])
        if enqueued is not None:
            wait = max(0.0, (now_dt - enqueued).total_seconds())
            waits.observe(wait)
            out["delivery"]["oldest_wait_seconds"] = max(
                out["delivery"]["oldest_wait_seconds"], round(wait, 2))
    summary = waits.summary()
    out["delivery"]["wait_seconds"] = {
        "count": summary["count"], "avg": summary["avg"],
        "p95": summary["p95"], "max": summary["max"],
    }
    try:
        rows = conn.execute(
            "SELECT created_at FROM wake_requests WHERE status='pending'"
        ).fetchall()
        out["wake_requests"]["pending"] = len(rows)
        for row in rows:
            created = _parse_dt(row["created_at"])
            if created is not None:
                wait = max(0.0, (now_dt - created).total_seconds())
                out["wake_requests"]["oldest_wait_seconds"] = max(
                    out["wake_requests"]["oldest_wait_seconds"], round(wait, 2))
    except sqlite3.OperationalError:
        pass
    try:
        out["created_runs"] = int(conn.execute(
            "SELECT COUNT(*) FROM runs WHERE status='created'").fetchone()[0] or 0)
    except sqlite3.OperationalError:
        pass
    try:
        out["retry_backoff_pending"] = int(conn.execute(
            "SELECT COUNT(*) FROM workflow_steps WHERE status='pending' "
            "AND next_retry_at IS NOT NULL AND next_retry_at > ?",
            (now_dt.isoformat(),)).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        pass
    return out


def _frontend_section() -> dict:
    with _LOCK:
        hist = _HISTS["frontend_ms"].summary()
        requests = _FRONTEND["requests_total"]
        errors = _FRONTEND["errors_total"]
        return {
            "reports": _FRONTEND["reports"],
            "last_report_at": _FRONTEND["last_report_at"],
            "requests_total": requests,
            "errors_total": errors,
            "error_rate": _pct(errors, requests),
            "latency_ms": {
                "count": hist["count"], "avg": hist["avg"],
                "p95": hist["p95"], "max": hist["max"],
            },
            "first_load_ms": _FRONTEND["first_load_ms"],
            "by_path": dict(_FRONTEND["by_path"]),
            "recent_request_ids": list(_FRONTEND["recent_request_ids"]),
            "clients": dict(_FRONTEND["clients"]),
        }


def snapshot(conn: sqlite3.Connection | None = None) -> dict:
    """Return the full SLO snapshot (process counters + DB-derived readings)."""
    with _LOCK:
        scheduler = _scheduler_section()
        recovery = _recovery_section(conn)
        retry = _retry_section()
        lease = _lease_section(conn)
        human_wait = _human_wait_section(conn)
        context = _context_section()
        workflow = _workflow_section(conn)
        queue = _queue_section(conn)
        frontend = _frontend_section()
        limits = thresholds()
        captured_at = now_iso()
        data = {
            "captured_at": captured_at,
            "process_started_at": _STARTED_AT,
            "since": _RESET_AT or _STARTED_AT,
            "reset_at": _RESET_AT,
            "reset_semantics": {
                "counters": "process_cumulative_since_process_start",
                "histograms": "process_lifetime",
                "gauges": "live",
                "resets_on_restart": True,
                "reset_at": _RESET_AT,
                "explicit_reset": "slo_metrics.reset()",
                "derived_from_db_survive_restart": True,
                "persisted_sections": [
                    "recovery.persisted", "human_wait", "workflow", "queue",
                    "lease.active",
                ],
            },
            "scheduler": scheduler,
            "recovery": recovery,
            "retry_backoff": retry,
            "lease": lease,
            "human_wait": human_wait,
            "context_packet": context,
            "workflow": workflow,
            "queue": queue,
            "frontend_chain": frontend,
            "thresholds": limits,
        }
        data["alerts"] = _evaluate_alerts(data, limits)
        return data


# ---------------------------------------------------------------------------
# Baseline comparison (#491)
# ---------------------------------------------------------------------------

_HIGHER_IS_BETTER = frozenset({"recovery_success_rate"})


def extract_baseline_metrics(snapshot: dict) -> dict[str, float]:
    """Flatten the stable SLO numbers captured into a baseline snapshot."""
    sched = snapshot.get("scheduler") or {}
    ticks = sched.get("ticks") or {}
    phases = sched.get("phases") or {}
    recovery = snapshot.get("recovery") or {}
    lease = snapshot.get("lease") or {}
    wait = snapshot.get("human_wait") or {}
    context = snapshot.get("context_packet") or {}
    queue = snapshot.get("queue") or {}
    delivery = queue.get("delivery") or {}
    frontend = snapshot.get("frontend_chain") or {}

    def number(value: object) -> float:
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    return {
        "scheduler_tick_p95_ms": number(
            (ticks.get("duration_ms") or {}).get("p95")),
        "scheduler_phase_failures": float(sum(
            int(phase.get("failures") or 0)
            for phase in phases.values() if isinstance(phase, dict))),
        "recovery_success_rate": number(recovery.get("success_rate")),
        "recovery_mttr_avg_seconds": number(
            (recovery.get("mttr_seconds") or {}).get("avg")),
        "lease_fence_violations": number(lease.get("fence_violations_total")),
        "human_wait_open_total": number(wait.get("open_total")),
        "human_wait_max_age_hours": number(wait.get("max_age_hours")),
        "context_packet_p95_ms": number(
            (context.get("duration_ms") or {}).get("p95")),
        "context_packet_avg_chars": number(
            (context.get("chars") or {}).get("avg")),
        "context_packet_avg_tokens": number(
            (context.get("tokens") or {}).get("avg")),
        "queue_delivery_depth": float(
            int(delivery.get("queued") or 0)
            + int(delivery.get("delivering") or 0)),
        "queue_delivery_oldest_wait_seconds": number(
            delivery.get("oldest_wait_seconds")),
        "frontend_p95_ms": number(
            (frontend.get("latency_ms") or {}).get("p95")),
        "frontend_error_rate": number(frontend.get("error_rate")),
    }


def compare_baseline(current: dict, baseline: dict, *,
                     tolerance: float = 0.5) -> dict:
    """Compare flattened baseline metrics with the saved snapshot.

    Lower-is-better metrics regress above ``baseline * (1 + tolerance)``;
    higher-is-better metrics (``recovery_success_rate``) regress below
    ``baseline * (1 - tolerance)``. A non-positive baseline regresses when
    the current value becomes positive (for lower-is-better metrics).
    """
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    if isinstance(current, dict) and isinstance(current.get("metrics"), dict):
        current = current["metrics"]
    if isinstance(baseline, dict) and isinstance(baseline.get("metrics"), dict):
        baseline = baseline["metrics"]
    allowed = 1.0 + float(tolerance)
    deltas: dict[str, float | None] = {}
    regressions: list[str] = []
    current_values: dict[str, float] = {}
    baseline_values: dict[str, float] = {}
    keys = sorted(set(current) | set(baseline))
    for name in keys:
        if name not in current or name not in baseline:
            continue
        try:
            current_value = float(current[name])
            baseline_value = float(baseline[name])
        except (TypeError, ValueError):
            continue
        current_values[name] = current_value
        baseline_values[name] = baseline_value
        if name in _HIGHER_IS_BETTER:
            if baseline_value <= 0:
                deltas[name] = None
                continue
            ratio = current_value / baseline_value
            deltas[name] = ratio
            if ratio < 1.0 - float(tolerance):
                regressions.append(name)
            continue
        if baseline_value <= 0:
            deltas[name] = None
            if current_value > 0:
                regressions.append(name)
            continue
        ratio = current_value / baseline_value
        deltas[name] = ratio
        if ratio > allowed:
            regressions.append(name)
    return {
        "ok": not regressions,
        "tolerance": tolerance,
        "deltas": deltas,
        "regressions": regressions,
        "current": current_values,
        "baseline": baseline_values,
    }
