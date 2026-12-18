"""Deterministic fault injection and query counting (#468)."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass
class FaultRule:
    point: str
    match: str | None
    error: Exception
    remaining: int | None
    fired: int = 0


class FaultInjector:
    """Ordered one-shot (or persistent) fault rules at named checkpoints.

    ``point`` is either ``"sql"`` (matched against the SQL text), ``"commit"``
    (SQLite commit failure), or an application checkpoint such as ``"pump"``.
    A rule with ``remaining=None`` fires on every match; otherwise it fires the
    configured number of times.
    """

    def __init__(self) -> None:
        self.rules: list[FaultRule] = []
        self.fired = 0

    def add_rule(self, point: str, *, match: str | None = None,
                 error: BaseException | None = None,
                 times: int | None = 1) -> FaultRule:
        if times is not None and int(times) < 0:
            raise ValueError("times must be >= 0 or None")
        resolved = error or _default_error(point, match)
        rule = FaultRule(
            point=str(point), match=str(match) if match else None,
            error=resolved, remaining=None if times is None else int(times))
        self.rules.append(rule)
        return rule

    def fail_sql(self, match: str = "", *, error: BaseException | None = None,
                 times: int | None = 1) -> FaultRule:
        return self.add_rule(
            "sql", match=match,
            error=error or sqlite3.OperationalError("database is locked"),
            times=times)

    def fail_commit(self, *, error: BaseException | None = None,
                    times: int | None = 1) -> FaultRule:
        return self.add_rule(
            "commit",
            error=error or sqlite3.OperationalError("disk I/O error"),
            times=times)

    def fail_point(self, point: str, *, error: BaseException | None = None,
                   times: int | None = 1) -> FaultRule:
        return self.add_rule(point, error=error, times=times)

    def checkpoint(self, point: str, *, sql: str | None = None) -> None:
        for rule in self.rules:
            if rule.point != point:
                continue
            if rule.match is not None:
                if sql is None:
                    continue
                if rule.match.lower() not in str(sql).lower():
                    continue
            if rule.remaining is not None and rule.remaining <= 0:
                continue
            if rule.remaining is not None:
                rule.remaining -= 1
            rule.fired += 1
            self.fired += 1
            raise rule.error

    def wrap(self, conn) -> "InstrumentedConnection":
        return InstrumentedConnection(conn, self)


def _default_error(point: str, match: str | None) -> Exception:
    if point in ("sql", "commit"):
        return sqlite3.OperationalError("database is locked")
    detail = f" at {match}" if match else ""
    return RuntimeError(f"injected fault: {point}{detail}")


class InstrumentedConnection:
    """Thin SQLite connection proxy: query counter + fault checkpoints."""

    def __init__(self, conn, faults: FaultInjector | None = None) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_faults", faults or FaultInjector())
        object.__setattr__(self, "queries", [])
        object.__setattr__(self, "commits", 0)
        object.__setattr__(self, "rollbacks", 0)

    def execute(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        self._faults.checkpoint("sql", sql=str(sql))
        return self._conn.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        self._faults.checkpoint("sql", sql=str(sql))
        return self._conn.executemany(sql, *args, **kwargs)

    def executescript(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        self._faults.checkpoint("sql", sql=str(sql))
        return self._conn.executescript(sql, *args, **kwargs)

    def commit(self):
        object.__setattr__(self, "commits", self.commits + 1)
        self._faults.checkpoint("commit")
        return self._conn.commit()

    def rollback(self):
        object.__setattr__(self, "rollbacks", self.rollbacks + 1)
        return self._conn.rollback()

    def close(self):
        return self._conn.close()

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._conn.__exit__(exc_type, exc, tb)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        if name.startswith("_") or name in ("queries", "commits", "rollbacks"):
            object.__setattr__(self, name, value)
            return
        setattr(self._conn, name, value)
