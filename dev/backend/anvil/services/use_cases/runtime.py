"""Adapter-injected runtime side effects for use cases (events, pumps)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class RuntimeHooks:
    """Side-effect ports supplied by the HTTP/CLI adapter.

    ``publish_task`` is the existing ``anvil.api.events.publish_task`` bound at
    request time, so test monkeypatches on ``events.publish`` keep working.
    """

    db_path: str | None = None
    orchestrator: Any = None
    publish_task: Callable[..., None] | None = None
    on_job: Callable[[dict | None], None] | None = None
    dispatch_pump_job: Callable[[str, str, str], dict | None] | None = None
    deferred: bool = False

    def publish(self, conn, payload: dict) -> None:
        if self.publish_task is None:
            return
        try:
            self.publish_task(conn, payload)
        except Exception:  # noqa: BLE001 —— realtime notification is best effort
            pass

    def pump(self, run_id: str | None, event: str,
             payload: dict | None = None) -> None:
        if not run_id or self.orchestrator is None or not self.db_path:
            return
        try:
            self.orchestrator.pump(self.db_path, run_id, event, payload or {})
        except Exception:  # noqa: BLE001 —— wake failure is retried by scheduler
            pass

    def job(self, job: dict | None) -> None:
        if job and self.on_job is not None:
            try:
                self.on_job(job)
            except Exception:  # noqa: BLE001
                pass

    def pump_or_job(self, run_id: str | None, event: str,
                    task_id: str | None = None) -> bool:
        """Prefer the background-job pump; fall back to a direct pump."""
        if not run_id or self.orchestrator is None:
            return False
        if self.dispatch_pump_job is not None:
            try:
                job = self.dispatch_pump_job(run_id, event, task_id or "")
            except Exception:  # noqa: BLE001
                job = None
            if job is not None:
                self.job(job)
                return True
        self.pump(run_id, event)
        return False

    def resume_review(self, run_id: str | None, approve: bool) -> None:
        if not run_id or self.orchestrator is None or not self.db_path:
            return
        resume = getattr(self.orchestrator, "resume_review", None)
        if resume is None:
            return
        try:
            resume(self.db_path, run_id, approve)
        except Exception:  # noqa: BLE001 —— graph resume is best effort
            pass
