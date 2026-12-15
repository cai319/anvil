"""Process-owned bounded SQLite connection pool (#446).

The pool is the deep module behind ``anvil.db.open_conn``. Callers keep the
existing ``conn = open_conn(path); ...; conn.close()`` lifecycle; closing a
leased connection returns it to the pool (rolling back any unfinished
transaction) instead of destroying the SQLite handle. This bounds the number of
SQLite connections in the process, bounds concurrent DB readers to the pool
size, and lets HTTP requests reuse warm connections without resurrecting the
per-request large cache / mmap memory amplification.

Design notes:

* Bounds are process-wide, not per database path: an idle connection for an old
  path is evicted to make room for a busy path so stale databases cannot pin
  file descriptors in a long running process (or test suite).
* Active connections are never closed under a caller. When the pool is full of
  active leases, new acquisitions wait (bounded by the configured timeout) and
  are visible in :meth:`ConnectionPool.stats` / the system metrics endpoint.
* Ephemeral databases (``:memory:``) are handled by the connection layer and
  never enter the pool.
* ``PooledConnection.close()`` is the lease return operation. ``_hard_close``
  is reserved for eviction/shutdown and releases the underlying OS handle.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Callable


class PoolTimeoutError(TimeoutError):
    """Raised when no connection becomes available before the pool timeout."""


class PooledConnection(sqlite3.Connection):
    """A SQLite connection whose ``close()`` returns a lease to the pool."""

    _pool: ConnectionPool | None = None
    _path: str = ""
    _state: str = "init"  # init | leased | releasing | idle | closing | closed
    _file_identity: tuple[int, int] | None = None

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._pool = None
        self._path = ""
        self._state = "init"
        self._file_identity = None

    def _require_usable(self) -> None:
        if self._state not in ("init", "leased"):
            raise sqlite3.ProgrammingError(
                "Cannot operate on a closed database.")

    # sqlite3.Connection methods raise ProgrammingError after a real close;
    # mirror that for a released/idle handle so stale references cannot run SQL
    # against a connection that now belongs to another caller.
    def execute(self, *args, **kwargs):
        self._require_usable()
        return super().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        self._require_usable()
        return super().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        self._require_usable()
        return super().executescript(*args, **kwargs)

    def cursor(self, *args, **kwargs):
        self._require_usable()
        return super().cursor(*args, **kwargs)

    def commit(self):
        self._require_usable()
        return super().commit()

    def rollback(self):
        self._require_usable()
        return super().rollback()

    def set_trace_callback(self, *args, **kwargs):
        self._require_usable()
        return super().set_trace_callback(*args, **kwargs)

    def create_function(self, *args, **kwargs):
        self._require_usable()
        return super().create_function(*args, **kwargs)

    def backup(self, *args, **kwargs):
        self._require_usable()
        return super().backup(*args, **kwargs)

    def close(self) -> None:
        pool = self._pool
        if self._state == "leased" and pool is not None:
            pool.release(self)
            return
        if self._state in ("init", "releasing", "idle", "closing"):
            return
        super().close()

    def _hard_close(self) -> None:
        """Really close the SQLite handle (pool eviction / shutdown only)."""
        if self._state == "closed":
            return
        self._state = "closed"
        self._pool = None
        try:
            sqlite3.Connection.close(self)
        except sqlite3.Error:
            pass


class ConnectionPool:
    """Bounded process-owned pool of SQLite connections."""

    def __init__(
        self,
        *,
        create_fn: Callable[[str], PooledConnection],
        configure_fn: Callable[[PooledConnection, str], None],
        settings_fn: Callable[[], tuple[int, float]],
        validate_fn: Callable[[PooledConnection, str], bool] | None = None,
    ) -> None:
        self._create = create_fn
        self._configure = configure_fn
        self._settings = settings_fn
        self._validate = validate_fn
        self._cond = threading.Condition()
        self._idle: dict[str, list[PooledConnection]] = {}
        self._all: dict[int, PooledConnection] = {}
        self._opening = 0
        self._active = 0
        self._waiters = 0
        self._wait_count = 0
        self._wait_ms = 0.0
        self._peak_active = 0
        self._acquired_total = 0
        self._evicted_total = 0
        self._evicted_for_capacity = 0
        self._closed_idle_total = 0

    def _limits(self) -> tuple[int, float]:
        limit, timeout = self._settings()
        return max(1, int(limit)), max(0.0, float(timeout))

    def acquire(self, path: str) -> PooledConnection:
        started = time.monotonic()
        limit, timeout = self._limits()
        deadline = started + timeout
        waited = False

        while True:
            victim: PooledConnection | None = None
            stale: list[PooledConnection] = []
            conn: PooledConnection | None = None
            reserved = False

            with self._cond:
                idle = self._idle.get(path)
                while idle:
                    candidate = idle.pop()
                    if not idle:
                        del self._idle[path]
                    if self._validate is not None and not self._validate(
                            candidate, path):
                        candidate._state = "closing"
                        candidate._pool = None
                        self._all.pop(id(candidate), None)
                        self._evicted_total += 1
                        stale.append(candidate)
                        continue
                    candidate._state = "leased"
                    candidate._pool = self
                    self._active += 1
                    self._peak_active = max(self._peak_active, self._active)
                    self._acquired_total += 1
                    conn = candidate
                    break

                if conn is None:
                    if len(self._all) + self._opening < limit:
                        self._opening += 1
                        reserved = True
                    else:
                        # Evict an idle connection (from any path) to make room.
                        for other_path, entries in list(self._idle.items()):
                            if entries:
                                victim = entries.pop()
                                if not entries:
                                    del self._idle[other_path]
                                self._all.pop(id(victim), None)
                                victim._state = "closing"
                                victim._pool = None
                                self._evicted_total += 1
                                self._evicted_for_capacity += 1
                                self._opening += 1
                                reserved = True
                                break
                        if not reserved:
                            now = time.monotonic()
                            remaining = deadline - now
                            if remaining <= 0:
                                if waited:
                                    self._wait_ms += (now - started) * 1000.0
                                raise PoolTimeoutError(
                                    f"timed out after {timeout:.3f}s waiting for "
                                    f"a DB connection (pool size {limit})")
                            if not waited:
                                waited = True
                                self._wait_count += 1
                            self._waiters += 1
                            self._cond.wait(remaining)
                            self._waiters -= 1
                            continue

            for candidate in stale:
                candidate._hard_close()
            if victim is not None:
                victim._hard_close()
                if conn is None and not reserved:
                    # We only dropped a stale idle connection; retry lookup.
                    continue

            if conn is not None:
                try:
                    self._configure(conn, path)
                except BaseException:
                    with self._cond:
                        self._active = max(0, self._active - 1)
                        self._all.pop(id(conn), None)
                        conn._state = "closing"
                        conn._pool = None
                        self._cond.notify_all()
                    conn._hard_close()
                    raise
                if waited:
                    with self._cond:
                        self._wait_ms += (time.monotonic() - started) * 1000.0
                return conn

            # reserved slot: create a new connection outside the lock.
            try:
                conn = self._create(path)
                conn._path = path
                self._configure(conn, path)
            except BaseException:
                if conn is not None:
                    conn._hard_close()
                with self._cond:
                    self._opening = max(0, self._opening - 1)
                    self._cond.notify_all()
                raise
            with self._cond:
                self._opening = max(0, self._opening - 1)
                conn._pool = self
                conn._path = path
                conn._state = "leased"
                self._all[id(conn)] = conn
                self._active += 1
                self._peak_active = max(self._peak_active, self._active)
                self._acquired_total += 1
                self._cond.notify_all()
            if waited:
                with self._cond:
                    self._wait_ms += (time.monotonic() - started) * 1000.0
            return conn

    def release(self, conn: PooledConnection) -> None:
        with self._cond:
            if conn._state != "leased":
                return
            conn._state = "releasing"

        broken = False
        try:
            if conn.in_transaction:
                sqlite3.Connection.rollback(conn)
        except sqlite3.Error:
            broken = True
        try:
            sqlite3.Connection.set_trace_callback(conn, None)
        except sqlite3.Error:
            pass

        hard_close = False
        with self._cond:
            self._active = max(0, self._active - 1)
            if broken or id(conn) not in self._all:
                conn._state = "closing"
                conn._pool = None
                self._all.pop(id(conn), None)
                hard_close = True
            else:
                conn._state = "idle"
                conn._pool = self
                self._idle.setdefault(conn._path, []).append(conn)
            self._cond.notify_all()
        if hard_close:
            conn._hard_close()

    def close_idle(self, path: str | None = None) -> int:
        """Close idle pooled connections (all paths or one path)."""
        to_close: list[PooledConnection] = []
        with self._cond:
            for item_path, entries in list(self._idle.items()):
                if path is not None and item_path != path:
                    continue
                while entries:
                    conn = entries.pop()
                    self._all.pop(id(conn), None)
                    conn._state = "closing"
                    conn._pool = None
                    to_close.append(conn)
                del self._idle[item_path]
            self._closed_idle_total += len(to_close)
            self._cond.notify_all()
        for conn in to_close:
            conn._hard_close()
        return len(to_close)

    def close_all(self) -> int:
        return self.close_idle(None)

    def reset_stats(self) -> None:
        """Reset cumulative diagnostics counters, keeping live leases counted.

        Used by a full ``close_pool()`` (clean process pool / test isolation).
        Current ``open``/``active``/``idle``/``waiters`` readings stay accurate;
        ``peak_active`` restarts from the currently active lease count.
        """
        with self._cond:
            self._peak_active = self._active
            self._wait_count = 0
            self._wait_ms = 0.0
            self._acquired_total = 0
            self._evicted_total = 0
            self._evicted_for_capacity = 0
            self._closed_idle_total = 0

    def stats(self) -> dict:
        limit, timeout = self._limits()
        with self._cond:
            open_count = len(self._all) + self._opening
            idle = sum(len(entries) for entries in self._idle.values())
            return {
                "limit": limit,
                "open": open_count,
                "active": self._active,
                "idle": idle,
                "waiters": self._waiters,
                "wait_count": self._wait_count,
                "wait_ms": round(self._wait_ms, 3),
                "wait_timeout_seconds": timeout,
                "peak_active": self._peak_active,
                "acquired_total": self._acquired_total,
                "evicted_total": self._evicted_total,
                "evicted_for_capacity": self._evicted_for_capacity,
                "closed_idle_total": self._closed_idle_total,
            }
