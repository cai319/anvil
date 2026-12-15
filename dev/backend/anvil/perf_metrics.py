"""Process-level runtime performance readings (#446).

Small, dependency-free telemetry for the human-only ``GET /system/metrics``
surface. Later performance tickets extend this snapshot with scheduler phase
timings, SSE queue depth, etc. This module only reads counters and OS process
memory; it never opens a database connection itself.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading

from .util import now_iso

_lock = threading.Lock()
_requests_active = 0
_requests_peak = 0
_requests_total = 0
_delivery_queues: dict[str, dict] = {}
_delivery_backpressure_total = 0
_delivery_backpressure_last: dict | None = None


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


def reset_delivery_queue_stats() -> None:
    """Test helper: reset delivery-queue gauges and backpressure counters."""
    global _delivery_backpressure_total, _delivery_backpressure_last
    with _lock:
        _delivery_queues.clear()
        _delivery_backpressure_total = 0
        _delivery_backpressure_last = None


def delivery_queue_stats() -> dict:
    from . import config
    with _lock:
        roles = {role: dict(state)
                 for role, state in _delivery_queues.items()}
        last = (dict(_delivery_backpressure_last)
                if _delivery_backpressure_last is not None else None)
        total = _delivery_backpressure_total
    return {
        "max_depth": int(getattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 0) or 0),
        "roles": roles,
        "backpressure_total": total,
        "last_backpressure": last,
    }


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
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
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


def snapshot() -> dict:
    """Human-visible system performance snapshot."""
    from .db.connection import pool_stats

    pool = pool_stats()
    requests = request_stats()
    rss_bytes = current_rss_bytes()
    return {
        "captured_at": now_iso(),
        "rss_bytes": rss_bytes,
        "rss_mib": round(rss_bytes / (1024 * 1024), 3),
        "pool": pool,
        "requests": requests,
        "delivery_queue": delivery_queue_stats(),
        # Flat aliases for quick reads / older consumers.
        "pool_limit": pool["limit"],
        "connections_open": pool["open"],
        "connections_active": pool["active"],
        "connections_idle": pool["idle"],
        "connections_waiting": pool["waiters"],
    }
