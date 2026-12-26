"""Process-local observation of the scheduler, independent of database access."""
from __future__ import annotations

from collections.abc import Callable
import threading
import time

from . import diagnostics, perf_metrics, shutdown

# Six normal 5s intervals without even a phase transition warrants attention.
# This never cancels work or changes any retry/lease budget.
STALL_SECONDS = 30.0
POLL_SECONDS = 1.0


class SchedulerWatchdog(threading.Thread):
    """The scheduler publishes a single immutable sample, no I/O or role locks."""

    def __init__(self, stopping: threading.Event, notify: Callable[[], None]) -> None:
        super().__init__(daemon=True, name="anvil-scheduler-watchdog")
        self._stopping = stopping
        self._notify = notify
        self._stalled: tuple[str, float] | None = None
        self.mark("startup")

    def mark(self, phase: str, *, sleep_seconds: float = 0.0) -> None:
        self._progress = (phase, time.monotonic() + sleep_seconds)

    def run(self) -> None:
        while not self._stopping.wait(POLL_SECONDS):
            if shutdown.is_shutting_down():
                return
            self._check()

    def _check(self) -> None:
        progress = self._progress
        now = time.monotonic()
        # Identity distinguishes consecutive ticks blocked on the same phase.
        if self._stalled is progress:
            return
        if self._stalled:
            phase, since = self._stalled
            diagnostics.record("WARNING", "scheduler", "scheduler_recovered",
                               phase=phase, duration_ms=(now - since) * 1000)
        elif now - progress[1] < STALL_SECONDS:
            return
        self._stalled = progress if now - progress[1] >= STALL_SECONDS else None
        if self._stalled:
            diagnostics.record("ERROR", "scheduler", "scheduler_stalled",
                               phase=progress[0], duration_ms=(now - progress[1]) * 1000)
        perf_metrics.note_scheduler_stall(self._stalled)
        # One refresh per transition. Connecting clients get current state too.
        self._notify()
