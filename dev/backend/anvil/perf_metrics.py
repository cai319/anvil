"""Process-level runtime performance readings (#446, extended #455).

Small, dependency-free telemetry for the human-only ``GET /system/metrics``
surface: RSS, SQLite pool/request counters, scheduler last-tick timings/counts,
SSE subscriber/backpressure counters, role delivery queue depth/retries and
on-disk main/graph database + WAL sizes. This module only reads counters and
file metadata; it never opens a database connection itself.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import slo_metrics
from .util import now_iso

_lock = threading.Lock()
_requests_active = 0
_requests_peak = 0
_requests_total = 0
_delivery_queues: dict[str, dict] = {}
_delivery_backpressure_total = 0
_delivery_backpressure_last: dict | None = None
_delivery_attempts_total = 0
_delivery_retries_total = 0
_delivery_retries_by_role: dict[str, int] = {}
_delivery_retry_last: dict | None = None
_scheduler_state: dict = {
    "enabled": False,
    "running": False,
    "interval_seconds": 0.0,
    "ticks_total": 0,
    "last_tick_at": None,
    "last_tick_ms": 0.0,
    "total_ms": 0.0,
    "phase_timings_ms": {},
    "last_phase_timings_ms": {},
    "phases_run": 0,
    "phases_skipped": 0,
    "slow_phases": [],
    "skipped_phases": [],
    "dirty_phases": [],
    "changed": False,
    "metrics": {},
}
_sse_stats_provider = None


def request_started() -> None:
    global _requests_active, _requests_peak, _requests_total
    with _lock:
        _requests_active += 1
        _requests_peak = max(_requests_peak, _requests_active)
        _requests_total += 1


def request_finished() -> None:
    global _requests_active
    with _lock:
        if _requests_active > 0:
            _requests_active -= 1


def request_stats() -> dict:
    with _lock:
        return {
            "active": _requests_active,
            "peak": _requests_peak,
            "total": _requests_total,
        }


def reset_request_stats() -> None:
    """Test helper: reset concurrency counters."""
    global _requests_active, _requests_peak, _requests_total
    with _lock:
        _requests_active = 0
        _requests_peak = 0
        _requests_total = 0


def note_delivery_queue_state(role: str, *, in_memory: int, max_depth: int,
                              persisted: int | None = None,
                              saturated: bool = False) -> None:
    """Record one role's delivery-queue depth/backpressure reading (#445)."""
    with _lock:
        previous = _delivery_queues.get(role) or {}
        _delivery_queues[role] = {
            "in_memory": int(in_memory),
            "persisted": (int(persisted) if persisted is not None
                          else previous.get("persisted")),
            "max_depth": int(max_depth),
            "saturated": bool(saturated),
        }


def note_delivery_backpressure(role: str, *, run_id: str | None = None,
                               task_id: str | None = None,
                               in_memory: int = 0,
                               persisted: int | None = None,
                               max_depth: int = 0,
                               reason: str = "queue_full") -> None:
    """Increment the observable backpressure signal (#445)."""
    global _delivery_backpressure_total, _delivery_backpressure_last
    with _lock:
        _delivery_backpressure_total += 1
        _delivery_backpressure_last = {
            "at": now_iso(),
            "role": str(role),
            "run_id": run_id,
            "task_id": task_id,
            "in_memory": int(in_memory),
            "persisted": (int(persisted) if persisted is not None else None),
            "max_depth": int(max_depth),
            "reason": str(reason),
        }


def _record_retry_locked(role: str, *, attempt: int | None,
                         run_id: str | None, task_id: str | None,
                         reason: str) -> None:
    global _delivery_retries_total, _delivery_retry_last
    role_key = str(role)
    _delivery_retries_total += 1
    _delivery_retries_by_role[role_key] = (
        _delivery_retries_by_role.get(role_key, 0) + 1)
    _delivery_retry_last = {
        "at": now_iso(),
        "role": role_key,
        "run_id": run_id,
        "task_id": task_id,
        "attempt": int(attempt) if attempt is not None else None,
        "reason": str(reason),
    }


def note_delivery_attempt(role: str, *, attempt: int,
                          run_id: str | None = None,
                          task_id: str | None = None,
                          reason: str = "redelivery",
                          count_retry: bool = True) -> None:
    """Record one delivery attempt; attempts beyond the first are retries (#455).

    ``count_retry=False`` is used when the retry was already counted by
    :func:`note_delivery_retry` at failure/release time, so one queued retry is
    not double-counted as both a scheduled retry and a claim.
    """
    global _delivery_attempts_total
    with _lock:
        _delivery_attempts_total += 1
        if int(attempt) > 1 and count_retry:
            _record_retry_locked(
                role, attempt=attempt, run_id=run_id, task_id=task_id,
                reason=reason)


def note_delivery_retry(role: str, *, attempt: int | None = None,
                        run_id: str | None = None,
                        task_id: str | None = None,
                        reason: str = "retry") -> None:
    """Record a delivery retry that is not a fresh persisted attempt claim."""
    with _lock:
        _record_retry_locked(
            role, attempt=attempt, run_id=run_id, task_id=task_id,
            reason=reason)


def reset_delivery_queue_stats() -> None:
    """Test helper: reset delivery-queue gauges, backpressure and retry counters."""
    global _delivery_backpressure_total, _delivery_backpressure_last
    global _delivery_attempts_total, _delivery_retries_total
    global _delivery_retry_last
    with _lock:
        _delivery_queues.clear()
        _delivery_backpressure_total = 0
        _delivery_backpressure_last = None
        _delivery_attempts_total = 0
        _delivery_retries_total = 0
        _delivery_retries_by_role.clear()
        _delivery_retry_last = None


def delivery_queue_stats() -> dict:
    from . import config
    with _lock:
        roles = {role: dict(state)
                 for role, state in _delivery_queues.items()}
        last = (dict(_delivery_backpressure_last)
                if _delivery_backpressure_last is not None else None)
        total = _delivery_backpressure_total
        attempts_total = _delivery_attempts_total
        retries_total = _delivery_retries_total
        retries_by_role = dict(_delivery_retries_by_role)
        last_retry = (dict(_delivery_retry_last)
                      if _delivery_retry_last is not None else None)
    totals = {
        "in_memory": sum(int(state.get("in_memory") or 0)
                         for state in roles.values()),
        "persisted": sum(int(state.get("persisted") or 0)
                         for state in roles.values()),
        "saturated_roles": sum(
            1 for state in roles.values() if state.get("saturated")),
    }
    return {
        "max_depth": int(getattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 0) or 0),
        "roles": roles,
        "totals": totals,
        "backpressure_total": total,
        "last_backpressure": last,
        "retries_total": retries_total,
        "retries_by_role": retries_by_role,
        "attempts_total": attempts_total,
        "last_retry": last_retry,
    }


def note_scheduler_state(*, enabled: bool | None = None,
                         running: bool | None = None,
                         interval_seconds: float | None = None) -> None:
    """Update scheduler process state (start/stop) for metrics (#455)."""
    with _lock:
        if enabled is not None:
            _scheduler_state["enabled"] = bool(enabled)
        if running is not None:
            _scheduler_state["running"] = bool(running)
            _scheduler_state.pop("_stalled", None)
        if interval_seconds is not None:
            _scheduler_state["interval_seconds"] = float(interval_seconds)


def note_scheduler_tick(*, metrics: dict | None = None,
                        phase_timings_ms: dict[str, float] | None = None,
                        last_tick_ms: float = 0.0) -> None:
    """Record the latest scheduler tick timings/counts (#455)."""
    metrics = dict(metrics or {})
    timings = {str(key): float(value)
               for key, value in (phase_timings_ms or {}).items()}
    total_ms = float(metrics.get("total_ms", last_tick_ms))
    with _lock:
        _scheduler_state["enabled"] = True
        _scheduler_state["ticks_total"] = int(
            _scheduler_state.get("ticks_total") or 0) + 1
        _scheduler_state["last_tick_at"] = now_iso()
        _scheduler_state["last_tick_ms"] = float(last_tick_ms)
        _scheduler_state["total_ms"] = total_ms
        _scheduler_state["phase_timings_ms"] = timings
        _scheduler_state["last_phase_timings_ms"] = dict(timings)
        _scheduler_state["phases_run"] = int(metrics.get("phases_run") or 0)
        _scheduler_state["phases_skipped"] = int(
            metrics.get("phases_skipped") or 0)
        _scheduler_state["slow_phases"] = list(metrics.get("slow_phases") or [])
        _scheduler_state["skipped_phases"] = list(
            metrics.get("skipped_phases") or [])
        _scheduler_state["dirty_phases"] = list(
            metrics.get("dirty_phases") or [])
        _scheduler_state["changed"] = bool(metrics.get("changed"))
        _scheduler_state["metrics"] = metrics


def reset_scheduler_stats() -> None:
    """Test helper: reset last scheduler tick readings."""
    with _lock:
        _scheduler_state.clear()
        _scheduler_state.update({
            "enabled": False,
            "running": False,
            "interval_seconds": 0.0,
            "ticks_total": 0,
            "last_tick_at": None,
            "last_tick_ms": 0.0,
            "total_ms": 0.0,
            "phase_timings_ms": {},
            "last_phase_timings_ms": {},
            "phases_run": 0,
            "phases_skipped": 0,
            "slow_phases": [],
            "skipped_phases": [],
            "dirty_phases": [],
            "changed": False,
            "metrics": {},
        })


def note_scheduler_stall(stalled: tuple[str, float] | None) -> None:
    """Store the monotonic start of a stall separately from completed ticks."""
    with _lock:
        if _scheduler_state.get("running"):
            _scheduler_state["_stalled"] = stalled


def scheduler_stalled_phase() -> str | None:
    with _lock:
        stalled = _scheduler_state.get("_stalled")
        return stalled[0] if stalled else None


def scheduler_stats() -> dict:
    with _lock:
        state = dict(_scheduler_state)
        stalled = state.pop("_stalled", None)
        state["stalled_phase"] = stalled[0] if stalled else None
        state["stall_seconds"] = max(0.0, time.monotonic() - stalled[1]) if stalled else 0.0
        state["phase_timings_ms"] = dict(
            state.get("phase_timings_ms") or {})
        state["last_phase_timings_ms"] = dict(
            state.get("last_phase_timings_ms") or {})
        for key in ("slow_phases", "skipped_phases", "dirty_phases"):
            state[key] = list(state.get(key) or [])
        state["metrics"] = dict(state.get("metrics") or {})
    return state


def register_sse_stats_provider(provider) -> None:
    """Register the event-bus stats callable (api.events imports this module)."""
    global _sse_stats_provider
    _sse_stats_provider = provider


def sse_stats() -> dict:
    provider = _sse_stats_provider
    if provider is not None:
        try:
            stats = provider()
            if isinstance(stats, dict):
                return {
                    "mode": str(stats.get("mode") or "event"),
                    "subscribers": int(stats.get("subscribers") or 0),
                    "queue_depth": int(stats.get("queue_depth") or 0),
                    "capacity": int(stats.get("capacity") or 0),
                    "dropped": int(stats.get("dropped") or 0),
                    "coalesced": int(stats.get("coalesced") or 0),
                    "published": int(stats.get("published") or 0),
                }
        except Exception:  # noqa: BLE001 - telemetry must not break reads
            pass
    from . import config
    return {
        "mode": "event" if getattr(config, "SSE_EVENT_DRIVEN", True)
        else "legacy_tick",
        "subscribers": 0,
        "queue_depth": 0,
        "capacity": int(getattr(config, "SSE_QUEUE_MAX_SIZE", 256) or 0),
        "dropped": 0,
        "coalesced": 0,
        "published": 0,
    }


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size) if path.is_file() else 0
    except OSError:
        return 0


def _db_file_stats(path: str | None) -> dict:
    if not path or path == ":memory:" or "mode=memory" in path:
        return {
            "path": path,
            "exists": False,
            "size_bytes": 0,
            "wal_bytes": 0,
            "shm_bytes": 0,
            "total_bytes": 0,
            "size_mib": 0.0,
            "wal_mib": 0.0,
        }
    main = Path(path)
    size = _file_size(main)
    wal = _file_size(Path(f"{path}-wal"))
    shm = _file_size(Path(f"{path}-shm"))
    total = size + wal + shm
    return {
        "path": str(path),
        "exists": main.is_file(),
        "size_bytes": size,
        "wal_bytes": wal,
        "shm_bytes": shm,
        "total_bytes": total,
        "size_mib": round(size / (1024 * 1024), 3),
        "wal_mib": round(wal / (1024 * 1024), 3),
    }


def _resolve_metric_paths(db_path: str | Path | None,
                          graph_db_path: str | Path | None
                          ) -> tuple[str | None, str | None]:
    from . import config
    if db_path is None:
        raw_db = getattr(config, "SQLITE_PATH", None)
        db_text = str(raw_db) if raw_db is not None else None
    else:
        db_text = str(db_path)
    if graph_db_path is not None:
        return db_text, str(graph_db_path)
    configured_db = getattr(config, "SQLITE_PATH", None)
    if db_text and db_text != ":memory:":
        same_as_config = False
        if configured_db is not None:
            try:
                same_as_config = (
                    Path(db_text).resolve() == Path(str(configured_db)).resolve())
            except OSError:
                same_as_config = db_text == str(configured_db)
        if same_as_config:
            configured_graph = getattr(config, "GRAPH_DB_PATH", None)
            if configured_graph is not None:
                return db_text, str(configured_graph)
        path = Path(db_text)
        return db_text, str(path.with_name(path.stem + "-graph.db"))
    configured_graph = getattr(config, "GRAPH_DB_PATH", None)
    return db_text, (str(configured_graph) if configured_graph is not None
                     else None)


def current_rss_bytes() -> int:
    """Best-effort current resident set size in bytes for this process."""
    # Linux: /proc/self/statm (resident pages) is cheap and authoritative.
    try:
        with open("/proc/self/statm", encoding="utf-8") as handle:
            fields = handle.read().split()
        if len(fields) >= 2:
            pages = int(fields[1])
            if pages > 0:
                return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        pass

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.argtypes = []
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_ProcessMemoryCounters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            process = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(
                    process, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        except Exception:  # noqa: BLE001 - best effort only
            pass
    else:
        # macOS/BSD (and most POSIX with ps): current RSS is not exposed by
        # resource.getrusage (that's peak), so ask ps.
        try:
            out = subprocess.check_output(
                ["ps", "-o", "rss=", "-p", str(os.getpid())],
                text=True, stderr=subprocess.DEVNULL, timeout=1.0).strip()
            if out:
                return int(out) * 1024
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    try:
        import resource

        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return value if sys.platform == "darwin" else value * 1024
    except Exception:  # noqa: BLE001
        return 0


def snapshot(*, db_path: str | Path | None = None,
             graph_db_path: str | Path | None = None,
             conn=None, work_queue: dict | None = None) -> dict:
    """Human-visible system performance snapshot.

    ``db_path``/``graph_db_path`` come from the serving app; when omitted the
    configured paths are used. Sizes are read with ``stat`` only (no DB open).
    """
    from .db.connection import pool_stats

    resolved_db, resolved_graph = _resolve_metric_paths(db_path, graph_db_path)
    database = _db_file_stats(resolved_db)
    graph_database = _db_file_stats(resolved_graph)
    pool = pool_stats()
    requests = request_stats()
    rss_bytes = current_rss_bytes()
    return {
        "captured_at": now_iso(),
        "rss_bytes": rss_bytes,
        "rss_mib": round(rss_bytes / (1024 * 1024), 3),
        "pool": pool,
        "requests": requests,
        "scheduler": scheduler_stats(),
        "sse": sse_stats(),
        "delivery_queue": delivery_queue_stats(),
        # #487: unified durable queue contract stats (layered: the API
        # composition adapter passes them in; core metrics stays layer 0).
        "work_queue": dict(work_queue or {}),
        "slo": slo_metrics.snapshot(conn=conn),
        "database": database,
        "graph_database": graph_database,
        # Flat aliases for quick reads / older consumers.
        "pool_limit": pool["limit"],
        "connections_open": pool["open"],
        "connections_active": pool["active"],
        "connections_idle": pool["idle"],
        "connections_waiting": pool["waiters"],
        "db_size_bytes": database["size_bytes"],
        "db_wal_bytes": database["wal_bytes"],
        "graph_db_size_bytes": graph_database["size_bytes"],
        "graph_db_wal_bytes": graph_database["wal_bytes"],
    }
