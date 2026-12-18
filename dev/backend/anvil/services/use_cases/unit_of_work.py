"""Explicit Unit-of-Work for use-case transaction boundaries.

The use-case owns commit/rollback; HTTP handlers never call ``conn.commit()``.
Domain services invoked inside may still manage their own sub-transactions
(legacy seams), so the outer Unit-of-Work only commits the request-level writes
it owns and rolls back on any uncaught failure.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .errors import Conflict, Unavailable, UseCaseError


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


class UnitOfWork:
    """Transaction scope bound to a single request connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        outer = self._depth == 0
        self._depth += 1
        try:
            yield self.conn
        except UseCaseError:
            if outer:
                self._rollback()
            raise
        except sqlite3.IntegrityError as exc:
            if outer:
                self._rollback()
            raise Conflict(
                f"concurrent state conflict: {exc}",
                detail=f"concurrent state conflict: {exc}",
            ) from exc
        except sqlite3.OperationalError as exc:
            if outer:
                self._rollback()
            if _is_busy(exc):
                raise Unavailable(
                    "database is busy; retry shortly",
                    headers={"Retry-After": "1"},
                ) from exc
            raise
        except BaseException:
            if outer:
                self._rollback()
            raise
        else:
            if outer:
                self.commit()
        finally:
            self._depth -= 1

    def commit(self) -> None:
        try:
            self.conn.commit()
        except sqlite3.OperationalError as exc:
            if _is_busy(exc):
                self._rollback()
                raise Unavailable(
                    "database is busy; retry shortly",
                    headers={"Retry-After": "1"},
                ) from exc
            raise

    def _rollback(self) -> None:
        try:
            self.conn.rollback()
        except sqlite3.Error:
            pass
