"""Completion-path RSI overhead guard (v1.85.1 #336).

The task-completion path records RSI observations, but it must never wait on
RSI reflection locks, queues, or workers: reflection dispatch lives in the
scheduler, and a failed observation degrades to a durable backlog instead of
blocking or undoing completion.

This module owns one small seam:

* :func:`observe_task_done` / :func:`observe_rejection` — best-effort, measured
  wrappers around :func:`anvil.services.rsi.observe_task_done`. They never
  raise, record one ``rsi.completion_overhead`` sample, and persist a
  ``rsi.completion_backlog`` row when the observation fails.
* :func:`summary` — aggregate p50/p95/max overhead against the published target
  plus backlog depth. Exposed through ``rsi.status``.
* :func:`drain_backlog` — scheduler-side retry of failed observations.

The p95 target is defined once here (configurable with
``ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS``). Disabled RSI adds no sample.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import time

from .. import config
from ..util import now_iso
from . import ledger

logger = logging.getLogger("anvil.services.rsi_completion_path")

OVERHEAD_EVENT = "rsi.completion_overhead"
BACKLOG_EVENT = "rsi.completion_backlog"
DRAINED_EVENT = "rsi.completion_backlog_drained"
OVERHEAD_SOURCE = "rsi_completion_overhead"
BACKLOG_SOURCE = "rsi_completion_backlog"
DRAINED_SOURCE = "rsi_completion_backlog_drained"
_MAX_ERROR = 500
_BACKLOG_SCAN_LIMIT = 200

# Completion-path budget, milliseconds. The single source of truth is
# ``config.ROLE_RSI_COMPLETION_P95_TARGET_MS`` (default 50 ms: matches the
# v1.70 scheduler-tick budget and stays well below the 100 ms read-API budget,
# so observability is not perceptible on task delivery).
TARGET_RATIONALE = (
    "RSI observation on the task-completion path must stay invisible to task "
    "delivery: p95 <= 50 ms matches the v1.70 scheduler-tick budget and is "
    "half the 100 ms read-API budget. Reflection work runs in the scheduler "
    "and is never awaited by completion."
)


def target_p95_ms() -> float:
    """The configured completion-path p95 budget in milliseconds."""
    return float(config.ROLE_RSI_COMPLETION_P95_TARGET_MS)


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile (``p`` in 0..100)."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    lower = int(math.floor(rank))
    upper = int(math.ceil(rank))
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _payload(row) -> dict:
    try:
        value = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _recent_overhead(conn: sqlite3.Connection, limit: int) -> list:
    return conn.execute(
        "SELECT ts, payload_json FROM events WHERE event_type=? "
        "ORDER BY id DESC LIMIT ?", (OVERHEAD_EVENT, max(1, int(limit)))).fetchall()


def _pending_backlog(conn: sqlite3.Connection) -> list[dict]:
    """Backlog events that have no matching drained marker yet."""
    drained = {
        str(_payload(row).get("backlog_key") or "")
        for row in conn.execute(
            "SELECT payload_json FROM events WHERE event_type=? "
            "ORDER BY id DESC LIMIT ?", (DRAINED_EVENT, _BACKLOG_SCAN_LIMIT)).fetchall()
    }
    pending: list[dict] = []
    for row in conn.execute(
            "SELECT id, ts, task_id, payload_json FROM events WHERE event_type=? "
            "ORDER BY id DESC LIMIT ?",
            (BACKLOG_EVENT, _BACKLOG_SCAN_LIMIT)).fetchall():
        payload = _payload(row)
        key = str(payload.get("backlog_key") or "")
        if key and key not in drained:
            pending.append({"id": int(row["id"]), "ts": row["ts"],
                            "task_id": row["task_id"], "payload": payload})
    return pending


def summary(conn: sqlite3.Connection, *, role: str | None = None,
            limit: int = 200) -> dict:
    """Aggregate completion-path overhead and backlog depth.

    A sample belongs to a role when that role is in the sample's ``roles``
    list. Failures carry no role list, so they are counted globally.
    """
    rows = _recent_overhead(conn, limit)
    values: list[float] = []
    failures = 0
    latest_at = None
    for row in rows:
        payload = _payload(row)
        roles = payload.get("roles") or []
        if (role is not None and role not in roles
                and payload.get("actor") != role):
            continue
        if payload.get("ok") is False:
            failures += 1
        try:
            values.append(float(payload.get("elapsed_ms")))
        except (TypeError, ValueError):
            continue
        if latest_at is None:
            latest_at = row["ts"]
    target = target_p95_ms()
    p95 = percentile(values, 95) if values else 0.0
    return {
        "target_p95_ms": target,
        "count": len(values),
        "p50_ms": percentile(values, 50) if values else 0.0,
        "p95_ms": p95,
        "max_ms": max(values) if values else 0.0,
        "mean_ms": (sum(values) / len(values)) if values else 0.0,
        "within_target": (p95 <= target) if values else None,
        "failures": failures,
        "backlog": len(_pending_backlog(conn)),
        "latest_at": latest_at,
    }


def evaluate_gate(summary_dict: dict) -> bool:
    """True only when samples exist and their p95 is within the target."""
    if not summary_dict.get("count"):
        return False
    return float(summary_dict.get("p95_ms") or 0.0) <= float(
        summary_dict.get("target_p95_ms") or target_p95_ms())


# ---- best-effort, measured completion hook --------------------------------


def _stable_id(text: str) -> int:
    digest = hashlib.sha1(text.encode("utf-8")).digest()[:8]
    return int.from_bytes(digest, "big", signed=True)


def _safe_rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.rollback()
    except sqlite3.Error:
        pass


def _emit(conn: sqlite3.Connection, event_type: str, *, task_id: str | None,
          actor: str | None, payload: dict,
          source: str | None = None, source_id: int | None = None) -> int:
    return ledger.emit(
        conn, event_type, task_id=task_id, actor_type="system", actor=actor,
        payload=payload, correlation_id="rsi:completion",
        source=source, source_id=source_id)


def _emit_once(conn: sqlite3.Connection, event_type: str, *, task_id: str | None,
               actor: str | None, payload: dict, source: str,
               source_id: int) -> int | None:
    try:
        return _emit(conn, event_type, task_id=task_id, actor=actor,
                     payload=payload, source=source, source_id=source_id)
    except sqlite3.IntegrityError:
        return None


def _bounded_extra(extra: dict | None) -> dict | None:
    """Keep a retry payload JSON-safe and bounded (never unbounded evidence)."""
    if not isinstance(extra, dict):
        return None
    out: dict = {}
    for key, value in list(extra.items())[:8]:
        if isinstance(value, str):
            out[str(key)] = value[:1000]
        elif isinstance(value, (int, float, bool)) or value is None:
            out[str(key)] = value
        elif isinstance(value, list):
            out[str(key)] = [str(item)[:200] for item in value[:20]]
    return out or None


def _record_sample(conn: sqlite3.Connection, *, task_id: str, source: str,
                   trigger: str, actor: str | None, roles: list[str],
                   elapsed_ms: float) -> None:
    sample = {
        "task_id": task_id, "source": source, "trigger": trigger,
        "roles": sorted(roles), "role_count": len(roles),
        "elapsed_ms": round(float(elapsed_ms), 3), "ok": True,
        "sampled_at": now_iso(),
    }
    try:
        _emit(conn, OVERHEAD_EVENT, task_id=task_id, actor=actor, payload=sample)
        conn.commit()
    except Exception:  # noqa: BLE001 —— 采样失败不影响任务完成
        _safe_rollback(conn)
        logger.exception("rsi completion overhead sample failed task=%s", task_id)


def _record_failure(conn: sqlite3.Connection, *, task_id: str, source: str,
                    trigger: str, kind: str, actor: str | None,
                    completion_key: str | None, retry: dict | None,
                    elapsed_ms: float, error: str) -> None:
    key = completion_key or ""
    backlog_key = f"{task_id}|{kind}|{source}|{trigger}|{key}"
    backlog = {
        "backlog_key": backlog_key, "kind": kind, "task_id": task_id,
        "source": source, "trigger": trigger, "actor": actor,
        "completion_key": completion_key, "retry": retry,
        "error": str(error)[:_MAX_ERROR], "recorded_at": now_iso(),
    }
    sample = {
        "task_id": task_id, "source": source, "trigger": trigger,
        "roles": [], "role_count": 0, "actor": actor,
        "elapsed_ms": round(float(elapsed_ms), 3), "ok": False,
        "error": str(error)[:_MAX_ERROR], "sampled_at": now_iso(),
    }
    try:
        _emit_once(conn, BACKLOG_EVENT, task_id=task_id, actor=actor,
                   payload=backlog, source=BACKLOG_SOURCE,
                   source_id=_stable_id(f"backlog|{backlog_key}"))
        _emit(conn, OVERHEAD_EVENT, task_id=task_id, actor=actor, payload=sample)
        conn.commit()
    except Exception:  # noqa: BLE001 —— 记录 backlog 失败也不阻断完成
        _safe_rollback(conn)
        logger.exception("rsi completion backlog write failed task=%s", task_id)


def _capture(conn: sqlite3.Connection, task_id: str, call, *, source: str,
             trigger: str, kind: str, actor: str | None,
             completion_key: str | None, retry: dict | None) -> list[dict]:
    """Run one RSI observation, measure it, and never let it block completion."""
    started = time.perf_counter()
    try:
        result = call()
    except Exception as exc:  # noqa: BLE001 —— RSI 失败降级到 backlog
        _safe_rollback(conn)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        _record_failure(
            conn, task_id=task_id, source=source, trigger=trigger, kind=kind,
            actor=actor, completion_key=completion_key, retry=retry,
            elapsed_ms=elapsed_ms, error=str(exc))
        return []
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    roles = sorted({str(item.get("role")) for item in result
                    if isinstance(item, dict) and item.get("role")})
    if roles:
        _record_sample(
            conn, task_id=task_id, source=source, trigger=trigger,
            actor=actor, roles=roles, elapsed_ms=elapsed_ms)
    return result


def observe_task_done(conn: sqlite3.Connection, task_id: str, *,
                      source: str = "task_done",
                      completion_key: str | None = None,
                      trigger: str = "task_done",
                      actor: str | None = None,
                      extra: dict | None = None) -> list[dict]:
    """Measured, non-blocking wrapper around ``rsi.observe_task_done``.

    The caller has already committed the task's terminal state. Observation
    runs on the caller's connection but is isolated: any failure is rolled
    back, recorded as a durable backlog row plus a failed sample, and returned
    as ``[]``. It never raises and never touches the reflection queue/worker.
    """
    from . import rsi as rsi_service

    retry = {"extra": _bounded_extra(extra)}
    return _capture(
        conn, task_id,
        lambda: rsi_service.observe_task_done(
            conn, task_id, source=source, completion_key=completion_key,
            trigger=trigger, actor=actor, extra=extra),
        source=source, trigger=trigger, kind="done", actor=actor,
        completion_key=completion_key, retry=retry)


def observe_rejection(conn: sqlite3.Connection, task_id: str, *,
                      reviewer: str | None = None,
                      feedback: str | None = None,
                      completion_key: str | None = None) -> list[dict]:
    """Measured, non-blocking wrapper around ``rsi.observe_rejection``."""
    from . import rsi as rsi_service

    retry = {"reviewer": reviewer, "feedback": (feedback or "")[:2000]}
    return _capture(
        conn, task_id,
        lambda: rsi_service.observe_rejection(
            conn, task_id, reviewer=reviewer, feedback=feedback,
            completion_key=completion_key),
        source="review_reject", trigger="review_reject", kind="rejection",
        actor=reviewer, completion_key=completion_key, retry=retry)


def drain_backlog(conn: sqlite3.Connection, *, limit: int = 20) -> dict:
    """Retry failed completion observations; safe to call every scheduler tick.

    A recovered observation is idempotent (business-key ``source_id``), so a
    retry can never duplicate evidence. Success writes a drained marker so the
    same backlog row is not reprocessed.
    """
    from . import rsi as rsi_service

    if not rsi_service.enabled():
        return {"attempted": 0, "recovered": 0, "failed": 0}
    pending = _pending_backlog(conn)[:max(1, int(limit))]
    recovered = failed = 0
    for item in pending:
        payload = item["payload"]
        task_id = str(payload.get("task_id") or item.get("task_id") or "")
        if not task_id:
            continue
        retry = payload.get("retry") or {}
        try:
            if payload.get("kind") == "rejection":
                rsi_service.observe_rejection(
                    conn, task_id,
                    reviewer=retry.get("reviewer") or payload.get("actor"),
                    feedback=retry.get("feedback"),
                    completion_key=payload.get("completion_key"))
            else:
                rsi_service.observe_task_done(
                    conn, task_id,
                    source=str(payload.get("source") or "task_done"),
                    trigger=str(payload.get("trigger") or "task_done"),
                    actor=payload.get("actor"),
                    completion_key=payload.get("completion_key"),
                    extra=retry.get("extra"))
        except Exception:  # noqa: BLE001 —— 保留 backlog，下个 tick 再试
            _safe_rollback(conn)
            failed += 1
            continue
        key = str(payload.get("backlog_key") or "")
        _emit_once(
            conn, DRAINED_EVENT, task_id=task_id, actor=None,
            payload={"backlog_key": key, "drained_at": now_iso()},
            source=DRAINED_SOURCE, source_id=_stable_id(f"dran|{key}"))
        conn.commit()
        recovered += 1
    return {"attempted": len(pending), "recovered": recovered, "failed": failed}
