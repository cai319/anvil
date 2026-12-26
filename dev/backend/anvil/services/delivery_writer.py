"""One fenced stdin write per role. The durable delivery row remains the queue."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
import threading
import time
from typing import Callable

from .. import diagnostics, perf_metrics
from ..db import open_conn
from . import run_delivery, runs
from .daemon_common import _DeliveryError, _Queued, _Role, logger

STDIN_TIMEOUT_SECONDS = 60.0


class StdinTimeout(_DeliveryError):
    """The child may have received a partial or complete frame."""


@dataclass
class FrameWrite:
    proc: object
    generation: int
    item: _Queued
    ack: Callable
    deadline: float
    done: threading.Event = field(default_factory=threading.Event)
    outcome: tuple[float, Exception | None] | None = None
    drained: threading.Event = field(default_factory=threading.Event)
    resume: bool = False
    timer: threading.Timer | None = None

    def retire(self, r: _Role) -> None:
        if self.timer:
            self.timer.cancel()
        if r.pending_write is self:
            r.pending_write = None
        if not self.drained.is_set():
            r.retiring_write = self
        self.done.set()


def write_frame(stream, frame: bytes) -> None:
    remaining = memoryview(frame)
    while remaining:
        n = stream.write(remaining)
        if not n:
            raise BrokenPipeError("stdin made no progress")
        remaining = remaining[n:]
    stream.flush()


class DeliveryWriterMixin:
    def delivery_in_progress(self, role: str, run_id: str) -> bool:
        r = self._roles.get(role)
        flight = r.pending_write if r else None
        return bool(flight and r.current_run_id == run_id and flight.item.run_id == run_id
                    and r.proc is flight.proc and r.proc_generation == flight.generation)

    @staticmethod
    def _wait_for_delivery(r: _Role, proc) -> None:
        # Only result/EOF waits. Keep draining all earlier output concurrently.
        flight = r.pending_write
        if flight and flight.proc is proc:
            flight.done.wait(max(0, flight.deadline - time.monotonic()) + 2)

    def _start_write_locked(self, conn, r, item, frame, ack):
        if r.pending_write or not r.proc or r.proc.stdin is None:
            raise _DeliveryError("role process is not writable")
        if item.delivery_claim:
            item.delivery_claim = run_delivery.heartbeat_delivery(
                conn, item.delivery_claim, lease_seconds=STDIN_TIMEOUT_SECONDS + 30)
        started = time.monotonic()
        flight = FrameWrite(r.proc, r.proc_generation, item, ack,
                            started + STDIN_TIMEOUT_SECONDS)
        r.pending_write = flight

        def finish():
            with r.lock:
                if r.pending_write is not flight:
                    return
                try:
                    if (r.proc is not flight.proc or r.proc_generation != flight.generation
                            or r.current_run_id != item.run_id or self._shutting_down):
                        return
                    # The writer may have drained before the timer while both
                    # callbacks waited for the role lock. Use the I/O timestamp.
                    result = flight.outcome
                    error = result[1] if result and result[0] < flight.deadline else timeout
                    with closing(open_conn(self.db_path)) as db:
                        self._finish_write_locked(db, r, flight, error)
                except Exception:
                    logger.exception("stdin completion failed role=%s run=%s", r.role, item.run_id)
                    if r.proc is flight.proc:
                        self._kill_locked(r, graceful=False)
                        self._clear_current_locked(r)
                finally:
                    flight.retire(r)

        def write():
            error = None
            try:
                write_frame(flight.proc.stdin, frame)
            except Exception as exc:
                error = _DeliveryError(f"stdin write failed: {exc}")
            finally:
                flight.outcome = (time.monotonic(), error)
                flight.drained.set()
            finish()

        timeout = StdinTimeout(f"stdin_timeout after {STDIN_TIMEOUT_SECONDS:g}s; receipt unknown")
        flight.timer = threading.Timer(STDIN_TIMEOUT_SECONDS, finish)
        flight.timer.name = f"anvil-stdin-deadline-{r.role}"
        flight.timer.daemon = True
        try:
            flight.timer.start()
            threading.Thread(target=write, name=f"anvil-stdin-{r.role}", daemon=True).start()
        except Exception:
            flight.drained.set()
            flight.retire(r)
            raise

    def _finish_write_locked(self, conn, r, flight, error):
        item = flight.item
        # Recheck cancellation and the queue fence under the same write lock
        # as the receipt. No database connection crosses the pipe boundary.
        with runs.session_transaction(conn):
            status, reason = self._delivery_status(conn, item.run_id)
            stale = bool(item.run_id and (reason or status != "running"))
            if stale and item.persistent:
                run_delivery.mark_dropped(conn, item.run_id, reason or "run_changed",
                                          claim=item.delivery_claim, commit=False)
            if not stale and item.persistent:
                if error:
                    stale = not run_delivery.claim_still_active(
                        conn, item.run_id, item.delivery_claim)
                else:
                    stale = not run_delivery.mark_delivered(
                        conn, item.run_id, claim=item.delivery_claim, commit=False)
            if not stale and not error:
                flight.ack(conn)
        if not stale and not error:
            self._observe_queue_after_change_locked(conn, r)
            return

        # Never close a BufferedWriter whose internal lock may be held by write().
        r.pending_write = None
        r.retiring_write = flight
        self._kill_locked(r, graceful=False)
        self._clear_current_locked(r)
        if stale:
            logger.warning("discarded stale stdin completion role=%s run=%s", r.role, item.run_id)
            return
        if isinstance(error, StdinTimeout):
            diagnostics.record("ERROR", "runtime", "stdin_timeout", role=r.role,
                               task_id=item.task_id, run_id=item.run_id,
                               reason="receipt_unknown", duration_ms=STDIN_TIMEOUT_SECONDS * 1000)
        elif flight.resume and flight.proc.poll() is not None:
            try:
                self._resume_fallback_locked(conn, r, item, error)
                perf_metrics.note_delivery_retry(r.role, run_id=item.run_id,
                                                 task_id=item.task_id, reason="resume_fallback")
                self._spawn(conn, r, item.spec)
                if self._send_locked(conn, r, item):
                    return
            except Exception as exc:
                error = exc
        # Killing a process can take seconds. Check again after that gap,
        # serializing the retry decision with cancellation and lease transfer.
        with runs.session_transaction(conn):
            if item.run_id and self._delivery_status(conn, item.run_id) != ("running", None):
                if item.persistent:
                    run_delivery.mark_dropped(conn, item.run_id, "run_changed",
                                              claim=item.delivery_claim, commit=False)
                return
            self._delivery_failed(conn, r, item, error)
