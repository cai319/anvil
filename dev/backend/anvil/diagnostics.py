"""Bounded operational events for the current server, separate from business audit.

Only fixed event names and structured identifiers enter the read model. Never
pass exception messages, request bodies, prompts or agent output here.
"""
from __future__ import annotations

import atexit
import json
import logging
import queue
import re
from collections import deque
from datetime import datetime, timezone
from logging.handlers import QueueListener, RotatingFileHandler
from pathlib import Path
from threading import Lock

from . import config, request_context

# Bound the backlog even on a stalled disk. Reserve the last 4096 slots for
# failures, and prevent verbose debug traffic from starving warnings.
_queue: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=8192)
_BACKLOG_LIMITS = {"DEBUG": 1024, "INFO": 1024, "WARNING": 4096}
_listener: QueueListener | None = None
_archive: RotatingFileHandler | None = None
_dropped = 0


def close_archive() -> None:
    global _listener, _archive
    listener, archive = _listener, _archive
    _listener = _archive = None
    if listener is not None:
        # QueueListener.stop uses put_nowait for the sentinel. Leave room even
        # during a burst at shutdown, without ever blocking a producer.
        try:
            listener.stop()
        except queue.Full:
            _queue.join()
            listener.stop()
    if archive is not None:
        archive.close()


atexit.register(close_archive)


class _ArchiveHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # A full disk or a Windows sharing violation must not recursively log.
        global _dropped
        with _lock:
            _dropped += 1


def configure_archive(directory: Path) -> None:
    """Only the production logging bootstrap starts the file writer."""
    global _listener, _archive
    close_archive()
    try:
        _archive = _ArchiveHandler(
            directory / "diagnostics.jsonl", encoding="utf-8",
            maxBytes=max(1024, int(config.LOG_MAX_BYTES)),
            backupCount=max(1, int(config.LOG_BACKUPS)))
        _listener = QueueListener(_queue, _archive)
        _listener.start()
    except (OSError, RuntimeError):
        _listener = None
        close_archive()
        logging.getLogger(__name__).warning("Diagnostic archive unavailable")

_LEVELS = {name: getattr(logging, name)
           for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")}
_ID = re.compile(r"[\w.:-]{1,128}")
_lock = Lock()
_recent: deque[dict] = deque(maxlen=2000)
_sequence = 0


def level() -> str:
    return config.LOG_LEVEL if config.LOG_LEVEL in _LEVELS else "INFO"


def record(severity: str, source: str, event: str, *,
           task_id=None, run_id=None, role=None, step=None, request_id=None,
           state=None, reason=None, phase=None, duration_ms=None, status=None,
           operation=None, runtime=None, workflow_id=None) -> None:
    """Low-cost, best-effort telemetry. Never affect transactions or dispatch."""
    global _sequence, _dropped
    try:
        priority = _LEVELS[severity]
        if priority < _LEVELS[level()]:
            return
        fields = dict(task_id=task_id, run_id=run_id, role=role, step=step,
                      request_id=request_id or request_context.get_request_id(),
                      state=state, reason=reason, phase=phase,
                      operation=operation, runtime=runtime, workflow_id=workflow_id)
        context = {k: v for k, v in fields.items()
                   if isinstance(v, str) and _ID.fullmatch(v)}
        if status is not None:
            context["status"] = str(int(status))
        if duration_ms is not None:
            context["duration_ms"] = str(round(float(duration_ms), 1))
        entry = dict(level=severity, source=source, event=event, context=context,
                     at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        with _lock:
            _sequence += 1
            entry["id"] = _sequence
            _recent.append(entry)
        if _listener is not None:
            try:
                if severity in _BACKLOG_LIMITS and _queue.qsize() >= _BACKLOG_LIMITS[severity]:
                    raise queue.Full
                _queue.put_nowait(logging.LogRecord(
                    "anvil.diagnostics", priority, __file__, 0,
                    json.dumps(entry, ensure_ascii=False), (), None))
            except queue.Full:
                with _lock:
                    _dropped += 1
    except Exception:  # noqa: BLE001 - no recursive logging on handler failure
        return


def snapshot(minimum: str, source: str | None, q: str, limit: int) -> dict:
    with _lock:
        rows = list(reversed(_recent))
    needle = q.strip().casefold()
    items = []
    for row in rows:
        if _LEVELS[row["level"]] < _LEVELS[minimum]:
            continue
        if source and row["source"] != source:
            continue
        if needle and not any(needle in value.casefold()
                              for value in (row["event"], *row["context"].values())):
            continue
        items.append(row)
        if len(items) >= limit:
            break
    return {"level": level(), "capacity": _recent.maxlen, "items": items,
            "archiving": _listener is not None, "dropped": _dropped}


_FRONTEND_LEVELS = {
    "render_failed": "ERROR", "script_error": "ERROR",
    "unhandled_rejection": "ERROR", "network_error": "WARNING",
    "http_error": "ERROR", "http_rejected": "WARNING",
    "request_ok": "DEBUG", "stream_disconnected": "WARNING",
    "stream_connected": "DEBUG",
}


def ingest(events) -> None:
    for item in events:
        record(_FRONTEND_LEVELS[item.event], "frontend", item.event,
               status=item.status, request_id=item.request_id, duration_ms=item.duration_ms,
               operation=item.operation)
