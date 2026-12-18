"""Unified background job service (#453).

Long-running filesystem/network/subprocess work must not occupy the HTTP request
threadpool or hold a database connection/transaction.  This deep module owns:

* a persisted job record (``background_jobs`` table): id, kind, status,
  idempotency key, payload, result, error, attempts, timeout and ownership;
* a bounded worker pool (``ThreadPoolExecutor(max_workers=...)``) independent
  from Starlette/AnyIO's request threadpool;
* per-job timeout, automatic retries, explicit retry and result/error queries;
* built-in handlers for the long operations moved off request threads:
  issue-tracker test, role/report generation, sandbox self-check, dispatch
  preparation (orchestrator wake) and task-delete cleanup.

Handlers receive :class:`JobContext` and open their own short-lived SQLite
connections via :meth:`JobContext.open_conn`; the manager never keeps a
connection open while a handler runs.
"""
from __future__ import annotations

import inspect
import json
import logging
import sqlite3
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import config
from ..db import connect, open_conn
from ..status_vocab import BackgroundJobStatus, TERMINAL_BACKGROUND_JOB_STATUSES
from ..util import now_iso, parse_utc
from . import work_queue

logger = logging.getLogger("anvil.services.background_jobs")

QUEUED = BackgroundJobStatus.queued.value
RUNNING = BackgroundJobStatus.running.value
SUCCEEDED = BackgroundJobStatus.succeeded.value
FAILED = BackgroundJobStatus.failed.value
TIMED_OUT = BackgroundJobStatus.timed_out.value
CANCELED = BackgroundJobStatus.canceled.value
ACTIVE_STATUSES = (QUEUED, RUNNING)
TERMINAL_STATUSES = TERMINAL_BACKGROUND_JOB_STATUSES
RETRYABLE_STATUSES = (FAILED, TIMED_OUT, CANCELED)

KIND_ISSUE_TRACKER_TEST = "issue_tracker.test"
KIND_ROLE_GENERATE = "role.generate"
KIND_SANDBOX_SELF_CHECK = "sandbox.self_check"
KIND_DISPATCH_PREPARE = "dispatch.prepare"
KIND_TASK_DELETE_CLEANUP = "task.delete_cleanup"

_SCHEMA_SQL = (
    """CREATE TABLE IF NOT EXISTS background_jobs (
        id               TEXT PRIMARY KEY,
        kind             TEXT NOT NULL,
        status           TEXT NOT NULL,
        idempotency_key  TEXT,
        payload_json     TEXT NOT NULL DEFAULT '{}',
        result_json      TEXT,
        error            TEXT,
        attempts         INTEGER NOT NULL DEFAULT 0,
        max_attempts     INTEGER NOT NULL DEFAULT 1,
        timeout_seconds  REAL,
        owner_role       TEXT,
        owner_task_id    TEXT,
        created_at       TEXT NOT NULL,
        started_at       TEXT,
        finished_at      TEXT,
        updated_at       TEXT NOT NULL,
        claim_token      TEXT,
        fence            INTEGER NOT NULL DEFAULT 0,
        heartbeat_at     TEXT,
        lease_expires_at TEXT,
        next_available_at TEXT
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_background_jobs_idempotency "
    "ON background_jobs(kind, idempotency_key) "
    "WHERE idempotency_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_background_jobs_status "
    "ON background_jobs(status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_background_jobs_owner "
    "ON background_jobs(owner_role, created_at DESC)",
)

_CONTRACT_COLUMNS = (
    "claim_token TEXT",
    "fence INTEGER NOT NULL DEFAULT 0",
    "heartbeat_at TEXT",
    "lease_expires_at TEXT",
    "next_available_at TEXT",
)


_MANAGERS: "weakref.WeakValueDictionary[str, BackgroundJobManager]" = (
    weakref.WeakValueDictionary())
_MANAGERS_LOCK = threading.Lock()


def manager_for_path(db_path: str | None) -> "BackgroundJobManager | None":
    """Return the live manager registered for ``db_path`` (scheduler wiring)."""
    key = str(db_path or "")
    with _MANAGERS_LOCK:
        return _MANAGERS.get(key)


def _register_manager(manager: "BackgroundJobManager") -> None:
    with _MANAGERS_LOCK:
        _MANAGERS[str(manager.db_path)] = manager


def _unregister_manager(manager: "BackgroundJobManager") -> None:
    with _MANAGERS_LOCK:
        if _MANAGERS.get(str(manager.db_path)) is manager:
            _MANAGERS.pop(str(manager.db_path), None)


class BackgroundJobError(RuntimeError):
    """Base error for background job operations."""


class UnknownJobKind(BackgroundJobError):
    """Raised when submitting a job with no registered handler."""


class JobQueueFullError(BackgroundJobError):
    """Raised when the bounded job queue is at capacity."""


class JobStateError(BackgroundJobError):
    """Raised when a job cannot transition (e.g. retry while running)."""


class JobWaitTimeout(BackgroundJobError):
    """Raised by :meth:`BackgroundJobManager.wait` on timeout."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure the additive background_jobs table exists."""
    for stmt in _SCHEMA_SQL:
        conn.execute(stmt)
    existing = {str(row["name"]) for row in conn.execute(
        "PRAGMA table_info(background_jobs)").fetchall()}
    for ddl in _CONTRACT_COLUMNS:
        if ddl.split()[0] not in existing:
            conn.execute(f"ALTER TABLE background_jobs ADD COLUMN {ddl}")
    conn.execute(
        "UPDATE background_jobs SET next_available_at="
        "COALESCE(next_available_at, created_at) "
        "WHERE next_available_at IS NULL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_queue_due "
        "ON background_jobs(status, next_available_at, lease_expires_at)")
    conn.commit()


def _safe_close(conn: sqlite3.Connection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except sqlite3.Error:
        pass


def _json(text: str | None, default: Any) -> Any:
    if text in (None, ""):
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _runtime_attr(runtime: Any, name: str, default: Any = None) -> Any:
    if runtime is None:
        return default
    if isinstance(runtime, dict):
        return runtime.get(name, default)
    return getattr(runtime, name, default)


@dataclass
class JobContext:
    """Per-attempt execution context handed to a job handler.

    Handlers must not keep this context's DB connection open across long
    operations: use :meth:`open_conn` for short scoped reads/writes.
    """

    job_id: str
    kind: str
    attempt: int
    payload: dict
    timeout_seconds: float | None
    cancel_event: threading.Event
    timed_out_event: threading.Event
    deadline_monotonic: float | None
    manager: "BackgroundJobManager"
    _backoff: Callable[[float], bool] | None = None
    claim: work_queue.Claim | None = None
    claim_token: str | None = None
    fence: int = 0
    worker_id: str = ""
    lease_seconds: float | None = None
    lost_event: threading.Event = field(default_factory=threading.Event)

    def heartbeat(self) -> work_queue.Claim | None:
        """Extend this attempt's lease; returns None once the claim is lost."""
        if self.claim is None or self.manager is None:
            return None
        try:
            with self.manager._db() as conn:
                beat = work_queue.heartbeat(
                    conn, self.claim,
                    lease_seconds=self.lease_seconds, commit=True)
            self.claim = beat
            self.claim_token = beat.claim_token
            self.fence = beat.fence
            return beat
        except work_queue.ClaimLostError:
            self.lost_event.set()
            return None

    def remaining_seconds(self) -> float | None:
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def expired(self) -> bool:
        if self.timed_out_event.is_set() or self.cancel_event.is_set():
            return True
        return (self.deadline_monotonic is not None
                and time.monotonic() >= self.deadline_monotonic)

    def check_timeout(self) -> None:
        if self.expired():
            raise TimeoutError(f"background job {self.job_id} timeout")

    def open_conn(self) -> sqlite3.Connection:
        return self.manager.open_connection()


class _MemoryStore:
    """Guard one shared connection for ``:memory:`` databases."""

    def __init__(self) -> None:
        self.conn = connect(":memory:")
        ensure_schema(self.conn)
        self.lock = threading.RLock()


class BackgroundJobManager:
    """Bounded, persisted background job runner."""

    def __init__(
        self,
        db_path: str | None = None,
        *,
        max_workers: int | None = None,
        max_pending: int | None = None,
        default_timeout: float | None = None,
        retry_delay: float | None = None,
        runtime_provider: Callable[[], Any] | None = None,
        lease_seconds: float | None = None,
    ) -> None:
        path = str(db_path or config.SQLITE_PATH)
        self.db_path = path
        self.max_workers = max(
            1, int(max_workers if max_workers is not None
                   else config.BACKGROUND_JOB_WORKERS))
        self.max_pending = max(
            1, int(max_pending if max_pending is not None
                   else config.BACKGROUND_JOB_MAX_PENDING))
        self.default_timeout = float(
            default_timeout if default_timeout is not None
            else config.BACKGROUND_JOB_TIMEOUT_SECONDS)
        self.retry_delay = max(
            0.0, float(retry_delay if retry_delay is not None
                       else config.BACKGROUND_JOB_RETRY_DELAY_SECONDS))
        self.lease_seconds = max(0.05, float(
            lease_seconds if lease_seconds is not None
            else getattr(config, "WORK_QUEUE_LEASE_SECONDS", 60.0)))
        self.worker_id = f"bgjob:{uuid.uuid4().hex[:12]}"
        self._runtime_provider = runtime_provider
        self._handlers: dict[str, Callable[..., Any]] = {}
        self._shutdown = False
        self._memory: _MemoryStore | None = None
        self._pool_lock = threading.Lock()
        self._sched_lock = threading.Lock()
        self._scheduled: set[str] = set()
        self._initialized = False
        if path == ":memory:":
            self._memory = _MemoryStore()
        else:
            conn = open_conn(path)
            try:
                ensure_schema(conn)
            finally:
                _safe_close(conn)
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="anvil-bgjob",
        )
        self._register_builtin_handlers()
        # #487: a new process has no surviving workers. Requeue any in-flight
        # claims from the previous process; queued jobs are scheduled once a
        # handler for their kind is registered (builtins already are).
        self._recover_startup()
        self._initialized = True
        _register_manager(self)

    # -- wiring -------------------------------------------------------------

    def set_runtime_provider(self, provider: Callable[[], Any] | None) -> None:
        self._runtime_provider = provider

    def get_runtime(self) -> Any:
        provider = self._runtime_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception:  # noqa: BLE001 —— runtime provider must not crash jobs
            logger.debug("background job runtime provider failed", exc_info=True)
            return None

    def register(self, kind: str, handler: Callable[..., Any]) -> None:
        self._handlers[str(kind)] = handler
        if self._initialized:
            self._schedule_pending_for_kind(str(kind))

    def _register_builtin_handlers(self) -> None:
        self.register(KIND_ISSUE_TRACKER_TEST, _handle_issue_tracker_test)
        self.register(KIND_ROLE_GENERATE, _handle_role_generate)
        self.register(KIND_SANDBOX_SELF_CHECK, _handle_sandbox_self_check)
        self.register(KIND_DISPATCH_PREPARE, _handle_dispatch_prepare)
        self.register(KIND_TASK_DELETE_CLEANUP, _handle_task_delete_cleanup)

    # -- connections --------------------------------------------------------

    @contextmanager
    def _db(self):
        if self._memory is not None:
            with self._memory.lock:
                yield self._memory.conn
            return
        conn = open_conn(self.db_path)
        try:
            yield conn
        finally:
            _safe_close(conn)

    def open_connection(self) -> sqlite3.Connection:
        """Return a connection for handler use (caller closes it)."""
        if self._memory is not None:
            # In-memory DBs cannot be shared across connections; tests using
            # handlers with DB access should use a file-backed database.
            return open_conn(self.db_path)
        return open_conn(self.db_path)

    # -- views --------------------------------------------------------------

    def _view(self, row: sqlite3.Row) -> dict:
        status = str(row["status"])
        return {
            "id": str(row["id"]),
            "job_id": str(row["id"]),
            "kind": str(row["kind"]),
            "status": status,
            "idempotency_key": row["idempotency_key"],
            "payload": _json(row["payload_json"], {}),
            "result": _json(row["result_json"], None),
            "error": row["error"],
            "attempts": int(row["attempts"] or 0),
            "max_attempts": int(row["max_attempts"] or 1),
            "timeout_seconds": row["timeout_seconds"],
            "owner_role": row["owner_role"],
            "owner_task_id": row["owner_task_id"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "updated_at": row["updated_at"],
            "claim_token": row["claim_token"] if "claim_token" in row.keys() else None,
            "fence": int(row["fence"] or 0) if "fence" in row.keys() else 0,
            "heartbeat_at": row["heartbeat_at"] if "heartbeat_at" in row.keys() else None,
            "lease_expires_at": (
                row["lease_expires_at"] if "lease_expires_at" in row.keys() else None),
            "next_available_at": (
                row["next_available_at"] if "next_available_at" in row.keys() else None),
            "retryable": status in RETRYABLE_STATUSES,
            "reused": False,
        }

    # -- public API ---------------------------------------------------------

    def submit(
        self,
        kind: str,
        payload: dict | None = None,
        *,
        idempotency_key: str | None = None,
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
        owner_role: str | None = None,
        owner_task_id: str | None = None,
    ) -> dict:
        """Persist a job and enqueue it; returns the job handle immediately."""
        kind = str(kind or "").strip()
        if kind not in self._handlers:
            raise UnknownJobKind(f"unknown background job kind: {kind!r}")
        if self._shutdown:
            raise BackgroundJobError("background job manager is shut down")
        payload = payload if isinstance(payload, dict) else {}
        key = str(idempotency_key).strip() if idempotency_key else None
        timeout = (self.default_timeout if timeout_seconds is None
                   else float(timeout_seconds))
        if timeout is not None and timeout <= 0:
            timeout = None
        attempts_limit = max(1, int(max_attempts or 1))
        now = now_iso()
        job_id = "job_" + uuid.uuid4().hex[:16]
        with self._db() as conn:
            if key:
                existing = conn.execute(
                    "SELECT * FROM background_jobs WHERE kind=? "
                    "AND idempotency_key=?", (kind, key)).fetchone()
                if existing is not None:
                    view = self._view(existing)
                    view["reused"] = True
                    return view
            pending = int(conn.execute(
                "SELECT COUNT(*) AS n FROM background_jobs "
                "WHERE status IN ('queued','running')").fetchone()["n"] or 0)
            if pending >= self.max_pending:
                raise JobQueueFullError(
                    f"background job queue full ({self.max_pending} pending)")
            try:
                conn.execute(
                    "INSERT INTO background_jobs "
                    "(id, kind, status, idempotency_key, payload_json, attempts, "
                    " max_attempts, timeout_seconds, owner_role, owner_task_id, "
                    " fence, next_available_at, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,0,?,?,?,?,0,?,?,?)",
                    (job_id, kind, QUEUED, key, _dumps(payload), attempts_limit,
                     timeout, owner_role, owner_task_id, now, now, now))
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                if key:
                    existing = conn.execute(
                        "SELECT * FROM background_jobs WHERE kind=? "
                        "AND idempotency_key=?", (kind, key)).fetchone()
                    if existing is not None:
                        view = self._view(existing)
                        view["reused"] = True
                        return view
                raise
            row = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (job_id,)).fetchone()
            view = self._view(row)
        self._schedule(job_id, raise_on_error=True)
        return view

    def _schedule(self, job_id: str, *, delay: float = 0.0,
                  raise_on_error: bool = False) -> None:
        job_id = str(job_id)
        with self._sched_lock:
            if self._shutdown or job_id in self._scheduled:
                return
            self._scheduled.add(job_id)
        if delay and delay > 0:
            timer = threading.Timer(
                float(delay), self._submit_executor, args=(job_id,))
            timer.daemon = True
            timer.start()
            return
        self._submit_executor(job_id, raise_on_error=raise_on_error)

    def _submit_executor(self, job_id: str, *, raise_on_error: bool = False) -> None:
        if self._shutdown:
            self._unschedule(job_id)
            return
        try:
            self._executor.submit(self._run, job_id)
        except RuntimeError as exc:
            self._unschedule(job_id)
            self._mark_failed(job_id, f"executor unavailable: {exc}")
            if raise_on_error:
                raise BackgroundJobError(
                    "background job executor unavailable") from exc

    def _unschedule(self, job_id: str) -> None:
        with self._sched_lock:
            self._scheduled.discard(str(job_id))

    def _schedule_pending_for_kind(self, kind: str) -> None:
        if self._shutdown:
            return
        try:
            with self._db() as conn:
                rows = conn.execute(
                    "SELECT id, next_available_at, created_at FROM background_jobs "
                    "WHERE status=? AND kind=? ORDER BY created_at, id",
                    (QUEUED, kind)).fetchall()
        except sqlite3.Error:
            return
        now_dt = parse_utc(now_iso())
        for row in rows:
            due = parse_utc(row["next_available_at"] or row["created_at"])
            delay = 0.0
            if due is not None and now_dt is not None:
                delay = max(0.0, (due - now_dt).total_seconds())
            self._schedule(row["id"], delay=delay)

    def _schedule_due_pending(self) -> None:
        for kind in list(self._handlers):
            self._schedule_pending_for_kind(kind)

    def _recover_startup(self) -> None:
        """Reclaim prior-process claims and resume queued work for known kinds."""
        try:
            with self._db() as conn:
                work_queue.reconcile_expired(
                    conn, work_queue.QUEUE_BACKGROUND, force=True, commit=True)
        except sqlite3.Error:
            logger.debug("background job startup recovery skipped", exc_info=True)
            return
        self._schedule_due_pending()

    def reconcile(self, conn: sqlite3.Connection | None = None) -> dict:
        """Scheduler/periodic reconcile: reclaim expired leases, resume due work."""
        if self._shutdown:
            return {"requeued": 0, "superseded": 0, "scheduled": 0}
        try:
            if conn is not None:
                report = work_queue.reconcile_expired(
                    conn, work_queue.QUEUE_BACKGROUND, commit=True)
            else:
                with self._db() as own:
                    report = work_queue.reconcile_expired(
                        own, work_queue.QUEUE_BACKGROUND, commit=True)
        except sqlite3.Error:
            logger.debug("background job reconcile failed", exc_info=True)
            report = {"requeued": 0, "superseded": 0}
        self._schedule_due_pending()
        report = dict(report)
        report["scheduled"] = len(self._scheduled)
        return report

    def get(self, job_id: str) -> dict | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (str(job_id),)
            ).fetchone()
            return self._view(row) if row is not None else None

    def list_jobs(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        owner_role: str | None = None,
        owner_task_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if status:
            clauses.append("status=?")
            params.append(status)
        if owner_role:
            clauses.append("owner_role=?")
            params.append(owner_role)
        if owner_task_id:
            clauses.append("owner_task_id=?")
            params.append(owner_task_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(500, int(limit or 100)))
        with self._db() as conn:
            rows = conn.execute(
                f"SELECT * FROM background_jobs{where} "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (*params, limit)).fetchall()
            return [self._view(row) for row in rows]

    def wait(
        self,
        job_id: str,
        timeout: float | None = None,
        *,
        poll_interval: float = 0.02,
    ) -> dict:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            job = self.get(job_id)
            if job is None:
                raise BackgroundJobError(f"job not found: {job_id}")
            if job["status"] in TERMINAL_STATUSES:
                return job
            if deadline is not None and time.monotonic() >= deadline:
                raise JobWaitTimeout(f"job {job_id} did not finish in time")
            time.sleep(max(0.001, float(poll_interval)))

    def retry(self, job_id: str) -> dict:
        job_id = str(job_id)
        stamp = now_iso()
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise BackgroundJobError(f"job not found: {job_id}")
            status = str(row["status"])
            if status not in RETRYABLE_STATUSES:
                raise JobStateError(
                    f"job {job_id} is {status}; only failed/timed_out/canceled "
                    "jobs can be retried")
            attempts = int(row["attempts"] or 0)
            max_attempts = max(int(row["max_attempts"] or 1), attempts + 1)
            conn.execute(
                "UPDATE background_jobs SET status=?, result_json=NULL, "
                "error=NULL, finished_at=NULL, max_attempts=?, "
                "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
                "next_available_at=?, fence=COALESCE(fence,0)+1, updated_at=? "
                "WHERE id=? AND status=?",
                (QUEUED, max_attempts, stamp, stamp, job_id, status))
            conn.commit()
            refreshed = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (job_id,)).fetchone()
            view = self._view(refreshed)
        if view["status"] == QUEUED:
            self._unschedule(job_id)
            self._schedule(job_id)
        return view

    def cancel(self, job_id: str) -> dict:
        """Best-effort cancel: queued jobs never start; running handlers see
        ``ctx.cancel_event`` (cooperative) and their late completion is fenced."""
        job_id = str(job_id)
        stamp = now_iso()
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise BackgroundJobError(f"job not found: {job_id}")
            status = str(row["status"])
            if status in TERMINAL_STATUSES:
                return self._view(row)
            conn.execute(
                "UPDATE background_jobs SET status=?, error=?, finished_at=?, "
                "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
                "fence=COALESCE(fence,0)+1, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (CANCELED, "canceled", stamp, stamp, job_id))
            conn.commit()
            refreshed = conn.execute(
                "SELECT * FROM background_jobs WHERE id=?", (job_id,)).fetchone()
            return self._view(refreshed)

    # -- worker loop --------------------------------------------------------

    def _run(self, job_id: str) -> None:
        retry_delay_timer: float | None = None
        timer: threading.Timer | None = None
        hb_stop = threading.Event()
        hb_thread: threading.Thread | None = None
        try:
            with self._db() as conn:
                claim = work_queue.claim_item(
                    conn, work_queue.QUEUE_BACKGROUND, job_id,
                    worker_id=self.worker_id,
                    lease_seconds=self.lease_seconds)
            if claim is None:
                return
            with self._db() as conn:
                row = conn.execute(
                    "SELECT * FROM background_jobs WHERE id=?", (job_id,)
                ).fetchone()
            if row is None:
                return
            kind = str(row["kind"])
            payload = _json(row["payload_json"], {})
            timeout = row["timeout_seconds"]
            timeout = float(timeout) if timeout is not None else None
            max_attempts = max(1, int(row["max_attempts"] or 1))
            handler = self._handlers.get(kind)
            if claim.claim_token:
                stamp = now_iso()
                with self._db() as conn:
                    conn.execute(
                        "UPDATE background_jobs SET started_at=COALESCE(started_at,?), "
                        "updated_at=? WHERE id=? AND status=? AND claim_token=?",
                        (stamp, stamp, job_id, RUNNING, claim.claim_token))
                    conn.commit()
        except Exception:  # noqa: BLE001
            logger.exception("background job %s bootstrap failed", job_id)
            self._unschedule(job_id)
            return

        ctx = JobContext(
            job_id=job_id,
            kind=kind,
            attempt=claim.attempt,
            payload=payload,
            timeout_seconds=timeout,
            cancel_event=threading.Event(),
            timed_out_event=threading.Event(),
            deadline_monotonic=(
                time.monotonic() + timeout if timeout is not None else None),
            manager=self,
            claim=claim,
            claim_token=claim.claim_token,
            fence=claim.fence,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if timeout is not None and timeout > 0:
            timer = threading.Timer(timeout, self._expire_job, args=(job_id, ctx))
            timer.daemon = True
            timer.start()

        def _heartbeat_loop() -> None:
            interval = max(0.02, min(self.lease_seconds / 3.0, 5.0))
            while not hb_stop.wait(interval):
                if ctx.heartbeat() is None:
                    return

        hb_thread = threading.Thread(
            target=_heartbeat_loop, daemon=True,
            name=f"anvil-bgjob-hb-{job_id[:8]}")
        hb_thread.start()
        try:
            if handler is None:
                try:
                    with self._db() as conn:
                        outcome = work_queue.fail(
                            conn, claim,
                            error=f"no handler registered for kind {kind!r}",
                            max_attempts=max_attempts,
                            retry_base=self.retry_delay,
                            retry_cap=self.retry_delay, commit=True)
                    retry_delay_timer = self._retry_delay_from(outcome)
                except work_queue.ClaimLostError:
                    logger.info("background job %s claim lost", job_id)
                return
            try:
                result = self._invoke(handler, ctx, payload)
            except Exception as exc:  # noqa: BLE001
                if (ctx.timed_out_event.is_set()
                        or (ctx.deadline_monotonic is not None
                            and time.monotonic() >= ctx.deadline_monotonic)):
                    self._expire_job(job_id, ctx)
                    return
                if ctx.cancel_event.is_set():
                    return
                error = f"{type(exc).__name__}: {exc}"
                try:
                    with self._db() as conn:
                        outcome = work_queue.fail(
                            conn, ctx.claim, error=error,
                            max_attempts=max_attempts,
                            retry_base=self.retry_delay,
                            retry_cap=self.retry_delay, commit=True)
                    retry_delay_timer = self._retry_delay_from(outcome)
                except work_queue.ClaimLostError:
                    logger.info(
                        "background job %s claim lost before failure recorded",
                        job_id)
                return
            if (ctx.timed_out_event.is_set()
                    or (ctx.deadline_monotonic is not None
                        and time.monotonic() >= ctx.deadline_monotonic)):
                self._expire_job(job_id, ctx)
                return
            if ctx.lost_event.is_set():
                return
            try:
                with self._db() as conn:
                    work_queue.complete(
                        conn, ctx.claim, status=SUCCEEDED, result=result,
                        values={"error": None}, commit=True)
            except work_queue.ClaimLostError:
                logger.info(
                    "background job %s late result ignored (claim lost)", job_id)
        except Exception:  # noqa: BLE001 —— worker must never die
            logger.exception("background job %s crashed", job_id)
            self._mark_failed(job_id, "background job worker crashed")
        finally:
            hb_stop.set()
            if hb_thread is not None:
                hb_thread.join(timeout=1.0)
            if timer is not None:
                timer.cancel()
            self._unschedule(job_id)
            if retry_delay_timer is not None and not self._shutdown:
                self._schedule(job_id, delay=retry_delay_timer)

    @staticmethod
    def _retry_delay_from(outcome: dict | None) -> float | None:
        if not outcome or str(outcome.get("status") or "") != QUEUED:
            return None
        due = parse_utc(outcome.get("next_available_at"))
        now_dt = parse_utc(now_iso())
        if due is None or now_dt is None:
            return 0.0
        return max(0.0, (due - now_dt).total_seconds())

    @staticmethod
    def _invoke(handler: Callable[..., Any], ctx: JobContext,
                payload: dict) -> Any:
        try:
            sig = inspect.signature(handler)
        except (TypeError, ValueError):
            return handler(ctx, payload)
        for args in ((ctx, payload), (payload,), (ctx,), ()):
            try:
                sig.bind(*args)
            except TypeError:
                continue
            return handler(*args)
        return handler(ctx, payload)

    def _mark_failed(self, job_id: str, error: str) -> None:
        now = now_iso()
        try:
            with self._db() as conn:
                conn.execute(
                    "UPDATE background_jobs SET status=?, error=?, finished_at=?, "
                    "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
                    "updated_at=? WHERE id=? AND status IN ('queued','running')",
                    (FAILED, error, now, now, job_id))
                conn.commit()
        except sqlite3.Error:
            logger.debug("failed to mark job %s failed", job_id, exc_info=True)

    def _expire_job(self, job_id: str, ctx: JobContext) -> None:
        if ctx.timed_out_event.is_set() or ctx.cancel_event.is_set():
            return
        ctx.timed_out_event.set()
        ctx.cancel_event.set()
        message = f"job timeout after {ctx.timeout_seconds}s"
        if ctx.claim is None:
            return
        try:
            with self._db() as conn:
                work_queue.complete(
                    conn, ctx.claim, status=TIMED_OUT, error=message,
                    commit=True)
        except work_queue.ClaimLostError:
            logger.debug("job %s timeout could not override fenced row", job_id,
                         exc_info=True)
        except sqlite3.Error:
            logger.debug("failed to mark job %s timed out", job_id, exc_info=True)

    def shutdown(self, *, wait: bool = False) -> None:
        self._shutdown = True
        _unregister_manager(self)
        self._executor.shutdown(wait=wait, cancel_futures=False)


# ---------------------------------------------------------------------------
# Built-in handlers
# ---------------------------------------------------------------------------


def _handle_issue_tracker_test(ctx: JobContext, payload: dict) -> dict:
    from . import issue_tracker

    timeout = payload.get("timeout")
    if timeout is None:
        timeout = config.ISSUE_TRACKER_TEST_TIMEOUT_SECONDS
    return issue_tracker.test_connection(
        None,
        payload.get("server_url"),
        timeout=float(timeout),
        actor=str(payload.get("actor") or "human"),
        db_path=ctx.manager.db_path,
    )


def _handle_role_generate(ctx: JobContext, payload: dict) -> dict:
    from . import role_generation

    conn = ctx.open_conn()
    try:
        timeout = payload.get("timeout")
        return role_generation.generate_profile(
            conn,
            str(payload.get("slug") or ""),
            str(payload.get("brief") or ""),
            timeout=float(timeout) if timeout is not None else None,
            close_conn_during_generation=True,
        )
    finally:
        _safe_close(conn)


def _handle_sandbox_self_check(ctx: JobContext, payload: dict) -> dict:
    from . import ledger as ledger_service
    from . import sandbox as sandbox_service

    conn = ctx.open_conn()
    try:
        result = sandbox_service.self_check(
            conn,
            force=bool(payload.get("force")),
            runtime_id=payload.get("runtime_id") or None,
        )
        ledger_service.emit_audit(
            conn,
            role_slug=str(payload.get("actor") or "human"),
            task_id=None,
            action="sandbox.self_check",
            payload=result,
        )
        conn.commit()
        return result
    finally:
        _safe_close(conn)


def _handle_dispatch_prepare(ctx: JobContext, payload: dict) -> dict:
    runtime = ctx.manager.get_runtime()
    orchestrator = _runtime_attr(runtime, "orchestrator")
    db_path = (
        payload.get("db_path")
        or _runtime_attr(runtime, "db_path")
        or ctx.manager.db_path
    )
    run_id = str(payload.get("run_id") or "")
    event = str(payload.get("event") or "wake")
    if not run_id:
        raise ValueError("dispatch.prepare requires run_id")
    # Respect a concurrent status transition: if the run was already
    # suspended/canceled/started between submission and background execution,
    # do not spawn or overwrite it.
    try:
        probe = open_conn(db_path)
        try:
            row = probe.execute(
                "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        finally:
            _safe_close(probe)
    except sqlite3.Error:
        row = None
    if row is None:
        return {"pumped": False, "run_id": run_id, "event": event,
                "reason": "run_not_found"}
    if str(row["status"]) not in ("created", "projecting"):
        return {"pumped": False, "run_id": run_id, "event": event,
                "reason": "run_not_ready", "status": str(row["status"])}
    if orchestrator is None:
        return {"pumped": False, "run_id": run_id, "event": event,
                "reason": "no_orchestrator"}
    body = dict(payload.get("body") or {})
    body.setdefault("_dispatch_prepare", True)
    orchestrator.pump(db_path, run_id, event, body)
    return {"pumped": True, "run_id": run_id, "event": event}


def _handle_task_delete_cleanup(ctx: JobContext, payload: dict) -> dict:
    from . import task_cleanup

    return task_cleanup.execute_delete_cleanup_plan(
        payload,
        db_path=ctx.manager.db_path,
        graph_db_path=payload.get("graph_db_path"),
        timeout_check=ctx.check_timeout,
    )
