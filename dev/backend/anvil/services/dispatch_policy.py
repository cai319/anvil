"""Dispatch decision seam (#303).

One deep module answers whether a ``(task, role)`` may be woken now. The
scheduler tick, the manual claim path and the governance status surface all
call :func:`evaluate`; none of them re-derives the decision from ``runs`` rows.

The decision is intentionally a pure function of the inputs it receives:

* the current time (injected; a default clock is used only at the boundary),
* the run history for the ``(task, role)`` pair,
* the runtime identity and its recent failure history,
* optional externally supplied circuit state,
* an optional manual override.

It returns exactly one of four outcomes with a reason and evidence references:

``allow``
    Nothing blocks a new run.
``backoff``
    A short transient-failure backoff is still in effect (2m/5m by default).
``circuit_open``
    A circuit is open. ``scope`` is ``runtime`` (rate limiting) or
    ``task_role`` (three or more consecutive transient failures).
``paused_by_quota``
    The runtime is inside the provider quota cool-down.

**Shadow mode.** ``DISPATCH_CIRCUIT_BREAKER`` defaults to off. While off the
decision is audited and exposed but callers must not change dispatch or claim
behaviour. Callers gate enforcement on ``config.DISPATCH_CIRCUIT_BREAKER``;
this module never mutates run/task state.

Manual override (clearing a circuit and resuming) is *representable* here
through the ``override`` argument, but the actual resume/clear action is
deferred to #308.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence

from .. import config
from ..util import jloads, now_iso, now_utc, parse_utc
from .failure_taxonomy import (
    FAILURE_QUOTA_EXHAUSTED,
    PROVIDER_LIMIT_FAILURE_CLASSES,
)

OUTCOME_ALLOW = "allow"
OUTCOME_BACKOFF = "backoff"
OUTCOME_CIRCUIT_OPEN = "circuit_open"
OUTCOME_PAUSED_BY_QUOTA = "paused_by_quota"
OUTCOMES = frozenset({
    OUTCOME_ALLOW, OUTCOME_BACKOFF, OUTCOME_CIRCUIT_OPEN,
    OUTCOME_PAUSED_BY_QUOTA,
})

SCOPE_RUNTIME = "runtime"
SCOPE_TASK_ROLE = "task_role"

# Human/cancellation outcomes are not platform failures; they neither back off
# nor open a circuit. Everything else that terminates as ``failed`` counts.
_HUMAN_OR_CANCEL_FAILURES = frozenset({
    "human_rejected", "cancelled", "canceled", "out_of_scope",
    "abandoned_by_user",
})

_DEFAULT_BACKOFF_SECONDS = (120.0, 300.0, 600.0, 1800.0)
_DEFAULT_QUOTA_COOLDOWN_SECONDS = 1800.0
_DEFAULT_TRANSIENT_THRESHOLD = 3
_RUN_HISTORY_LIMIT = 40
_RUNTIME_HISTORY_LIMIT = 200
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class DispatchDecision:
    """Stable result of one dispatch decision (JSON-friendly)."""

    outcome: str
    reason: str
    scope: str | None = None
    task_id: str | None = None
    role: str | None = None
    runtime_id: str | None = None
    backoff_until: str | None = None
    evidence: dict = field(default_factory=dict)
    circuit: dict = field(default_factory=dict)
    observed_at: str = ""
    shadow: bool = True
    enforced: bool = False
    override_applied: bool = False

    def allows_dispatch(self) -> bool:
        return self.outcome == OUTCOME_ALLOW

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome,
            "reason": self.reason,
            "scope": self.scope,
            "task_id": self.task_id,
            "role": self.role,
            "runtime_id": self.runtime_id,
            "backoff_until": self.backoff_until,
            "evidence": self.evidence,
            "circuit": self.circuit,
            "observed_at": self.observed_at,
            "shadow": self.shadow,
            "enforced": self.enforced,
            "override_applied": self.override_applied,
        }


# ---------------------------------------------------------------------------
# Input normalisation
# ---------------------------------------------------------------------------

def _row(value: Any) -> dict:
    if isinstance(value, sqlite3.Row):
        return dict(value)
    return dict(value) if isinstance(value, Mapping) else {}


def _run_id(row: dict) -> str:
    return str(row.get("id") or "")


def _status(row: dict) -> str:
    return str(row.get("status") or "")


def _failure_class(row: dict) -> str:
    return str(row.get("failure_class") or "")


def _ended_at(row: dict) -> Any:
    return row.get("ended_at") or row.get("started_at")


def _ref(row: dict) -> dict | None:
    value = row.get("failure_log_tail_ref")
    if isinstance(value, str):
        decoded = jloads(value, None)
        return decoded if isinstance(decoded, dict) else None
    return value if isinstance(value, dict) else None


def _ordered(rows: Iterable[Any]) -> list[dict]:
    """Newest first; malformed histories are tolerated."""
    normalised = [_row(r) for r in rows or []]
    return sorted(
        normalised,
        key=lambda r: parse_utc(_ended_at(r)) or _EPOCH,
        reverse=True,
    )


def _is_circuit_failure(row: dict) -> bool:
    if _status(row) != "failed":
        return False
    return _failure_class(row) not in _HUMAN_OR_CANCEL_FAILURES


def _is_provider_failure(row: dict) -> bool:
    return (_status(row) == "failed"
            and _failure_class(row) in PROVIDER_LIMIT_FAILURE_CLASSES)


def _backoff_schedule() -> tuple[float, ...]:
    raw = getattr(
        config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", _DEFAULT_BACKOFF_SECONDS)
    try:
        schedule = tuple(float(x) for x in raw if float(x) >= 0)
    except (TypeError, ValueError):
        schedule = ()
    return schedule or _DEFAULT_BACKOFF_SECONDS


def _threshold() -> int:
    try:
        return max(1, int(getattr(
            config, "DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD",
            _DEFAULT_TRANSIENT_THRESHOLD)))
    except (TypeError, ValueError):
        return _DEFAULT_TRANSIENT_THRESHOLD


def _quota_cooldown() -> float:
    try:
        return max(0.0, float(getattr(
            config, "DISPATCH_QUOTA_COOLDOWN_SECONDS",
            _DEFAULT_QUOTA_COOLDOWN_SECONDS)))
    except (TypeError, ValueError):
        return _DEFAULT_QUOTA_COOLDOWN_SECONDS


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def _backoff_until(last_at: datetime, count: int) -> datetime:
    schedule = _backoff_schedule()
    index = min(max(count, 1) - 1, len(schedule) - 1)
    return last_at + timedelta(seconds=schedule[index])


def _consecutive_failures(history: Sequence[dict]) -> list[dict]:
    """Newest-first contiguous run of platform failures.

    A success (or any non-failed run) ends the streak, so a recovered role is
    dispatchable again. Provider-limit and human/cancel outcomes are excluded;
    provider quota is handled by the runtime circuit instead.
    """
    counted: list[dict] = []
    for row in history:
        if _status(row) != "failed":
            break
        if _failure_class(row) in PROVIDER_LIMIT_FAILURE_CLASSES:
            break
        if not _is_circuit_failure(row):
            break
        counted.append(row)
    return counted


def _latest_provider_failure(
        history: Sequence[dict], now: datetime) -> tuple[dict | None, datetime | None]:
    """Most recent provider-limit failure still inside the cool-down.

    A completed run after the failure clears the runtime circuit.
    """
    cooldown = _quota_cooldown()
    for row in history:
        status = _status(row)
        if status == "completed":
            break
        if not _is_provider_failure(row):
            continue
        at = parse_utc(_ended_at(row))
        if at is None:
            continue
        if (now - at).total_seconds() <= cooldown:
            return row, at
    return None, None


def _provider_circuit(history: Sequence[dict], now: datetime,
                      runtime_id: str | None) -> tuple[dict | None, datetime | None]:
    failure, at = _latest_provider_failure(history, now)
    if failure is None or at is None:
        return None, at
    cooldown = _quota_cooldown()
    return {
        "scope": SCOPE_RUNTIME,
        "scope_key": runtime_id,
        "state": "open",
        "reason": f"provider {_failure_class(failure)}",
        "failure_class": _failure_class(failure),
        "opened_at": _iso(at),
        "open_until": _iso(at + timedelta(seconds=cooldown)),
        "run_id": _run_id(failure),
        "log_tail_ref": _ref(failure),
    }, at


def _task_role_circuit(counted: Sequence[dict], now: datetime,
                       task_id: str, role: str) -> dict:
    last_at = parse_utc(_ended_at(counted[0])) if counted else None
    count = len(counted)
    threshold = _threshold()
    state = "closed"
    open_until: datetime | None = None
    circuit_eligible = count >= threshold and last_at is not None
    if circuit_eligible:
        open_until = _backoff_until(last_at, count)
        state = "open" if now < open_until else "closed"
    elif count and last_at is not None:
        open_until = _backoff_until(last_at, count)
        state = "backoff" if now < open_until else "closed"
    return {
        "scope": SCOPE_TASK_ROLE,
        "scope_key": f"{task_id}::{role}",
        "state": state,
        "reason": (f"{count} consecutive transient failures"
                   if count else "no failures"),
        "consecutive_failures": count,
        "threshold": threshold,
        "opened_at": _iso(last_at) if circuit_eligible else None,
        "open_until": _iso(open_until),
        "last_failure_class": _failure_class(counted[0]) if counted else None,
        "run_ids": [_run_id(r) for r in counted],
        "log_tail_refs": [ref for ref in (_ref(r) for r in counted) if ref],
    }


def _override_action(override: Any) -> tuple[str, str | None]:
    if isinstance(override, str):
        return override.strip().lower(), None
    if isinstance(override, Mapping):
        return (
            str(override.get("action") or "").strip().lower(),
            str(override.get("scope") or "").strip().lower() or None,
        )
    return "", None


def _override_clears(override: Any, scope: str) -> bool:
    action, override_scope = _override_action(override)
    if action not in {"resume", "clear", "force_allow", "allow"}:
        return False
    return override_scope in (None, "", "all", scope)


def _external_circuit(circuit_state: Any, scope: str,
                      now: datetime) -> tuple[dict | None, bool]:
    """Merge an externally supplied circuit entry and report whether it is open."""
    if not isinstance(circuit_state, Mapping):
        return None, False
    entry = circuit_state.get(scope)
    if not isinstance(entry, Mapping):
        return None, False
    merged = dict(entry)
    state = str(merged.get("state") or "").strip().lower()
    until = parse_utc(merged.get("open_until"))
    active = state == "open" and (until is None or until > now)
    return merged, active


def _load_task_history(conn: sqlite3.Connection | None, task_id: str,
                       role: str) -> list[dict]:
    if conn is None or not task_id or not role:
        return []
    rows = conn.execute(
        "SELECT id, status, failure_class, failure_log_tail_ref, "
        "recovery_exhausted, started_at, ended_at, role_slug, task_id "
        "FROM runs WHERE task_id=? AND role_slug=? "
        "ORDER BY COALESCE(ended_at, started_at) DESC, rowid DESC LIMIT ?",
        (task_id, role, _RUN_HISTORY_LIMIT)).fetchall()
    return [_row(r) for r in rows]


def _runtime_of_role(conn: sqlite3.Connection, role: str) -> str | None:
    row = conn.execute(
        "SELECT definition_json FROM roles WHERE slug=?", (role,)).fetchone()
    if row is None:
        return None
    definition = jloads(row["definition_json"], {})
    runtime = (definition or {}).get("runtime")
    if isinstance(runtime, Mapping):
        return runtime.get("id")
    return runtime or None


def _load_runtime_history(conn: sqlite3.Connection | None, runtime_id: str,
                          now: datetime) -> list[dict]:
    """Recent failed runs for every enabled role on ``runtime_id``."""
    if conn is None or not runtime_id:
        return []
    roles: list[str] = []
    for row in conn.execute(
            "SELECT slug, definition_json FROM roles WHERE enabled=1").fetchall():
        definition = jloads(row["definition_json"], {})
        runtime = (definition or {}).get("runtime")
        rt_id = runtime.get("id") if isinstance(runtime, Mapping) else runtime
        if rt_id == runtime_id:
            roles.append(str(row["slug"]))
    if not roles:
        return []
    lookback = max(_quota_cooldown() * 2, 3600.0)
    since = (now - timedelta(seconds=lookback)).isoformat()
    placeholders = ",".join("?" * len(roles))
    rows = conn.execute(
        "SELECT id, status, failure_class, failure_log_tail_ref, "
        "recovery_exhausted, started_at, ended_at, role_slug, task_id "
        "FROM runs WHERE role_slug IN (" + placeholders + ") "
        "AND COALESCE(ended_at, started_at) >= ? "
        "ORDER BY COALESCE(ended_at, started_at) DESC, rowid DESC LIMIT ?",
        (*roles, since, _RUNTIME_HISTORY_LIMIT)).fetchall()
    return [_row(r) for r in rows]


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------

def evaluate(conn: sqlite3.Connection | None = None, task: Any = None,
             role: str | None = None, *, now: Any = None,
             runtime_id: str | None = None,
             run_history: Sequence[Any] | None = None,
             runtime_history: Sequence[Any] | None = None,
             circuit_state: Any = None, override: Any = None,
             audit: bool = True, audit_allow: bool = True) -> DispatchDecision:
    """Return the dispatch decision for ``(task, role)``.

    ``conn`` is only used to load missing inputs; tests can pass
    ``run_history`` / ``runtime_history`` directly and leave ``conn`` unset.
    The function never raises for malformed histories or unknown failure
    classes: unknown failures keep their ``agent_exit_<code>`` identity and are
    treated as ordinary transient failures.

    In shadow mode (the default) callers must ignore the outcome for
    enforcement; ``audit=True`` records the decision so it is observable.
    """
    observed = parse_utc(now) or now_utc()
    task_row = _row(task)
    task_id = str(task_row.get("id") or "")
    role = str(role or "").strip()

    if runtime_id is None and conn is not None and role:
        runtime_id = _runtime_of_role(conn, role)
    runtime_id = str(runtime_id) if runtime_id else None

    history = (_ordered(run_history) if run_history is not None
               else _ordered(_load_task_history(conn, task_id, role)))
    runtime_rows = (runtime_history if runtime_history is not None
                    else _load_runtime_history(conn, runtime_id, observed)
                    if conn is not None and runtime_id else [])
    runtime_rows = _ordered(runtime_rows)

    counted = _consecutive_failures(history)
    task_circuit = _task_role_circuit(counted, observed, task_id, role)
    provider_circuit, provider_at = _provider_circuit(
        runtime_rows, observed, runtime_id)

    external_runtime, external_runtime_open = _external_circuit(
        circuit_state, SCOPE_RUNTIME, observed)
    external_task, external_task_open = _external_circuit(
        circuit_state, SCOPE_TASK_ROLE, observed)
    if external_runtime is not None:
        provider_circuit = {**(provider_circuit or {}), **external_runtime}
        if not external_runtime_open:
            provider_circuit["state"] = "closed"
    if external_task is not None:
        task_circuit = {**task_circuit, **external_task}
        if not external_task_open:
            task_circuit["state"] = "closed"

    runtime_open = bool(external_runtime_open
                        or (provider_circuit
                            and provider_circuit.get("state") == "open"))
    provider_class = (provider_circuit or {}).get("failure_class")
    if provider_class is None and external_runtime:
        provider_class = external_runtime.get("failure_class")

    task_open = bool(external_task_open
                     or task_circuit.get("state") == "open")
    task_backoff = task_circuit.get("state") == "backoff"

    provider_run = provider_circuit.get("run_id") if provider_circuit else None
    evidence = {
        "task_id": task_id or None,
        "role": role or None,
        "runtime_id": runtime_id,
        "consecutive_transient_failures": len(counted),
        "failure_classes": [_failure_class(r) for r in counted],
        "run_ids": [_run_id(r) for r in counted],
        "log_tail_refs": [ref for ref in (_ref(r) for r in counted) if ref],
        "latest_failure_class": (task_circuit.get("last_failure_class")
                                 or provider_class),
        "provider_failure": (
            {
                "run_id": provider_run,
                "failure_class": provider_class,
                "ended_at": _iso(provider_at),
                "log_tail_ref": (provider_circuit or {}).get("log_tail_ref"),
            } if provider_circuit else None
        ),
        "threshold": _threshold(),
    }
    circuit = {
        SCOPE_RUNTIME: provider_circuit,
        SCOPE_TASK_ROLE: task_circuit,
    }

    def build(outcome: str, reason: str, *, scope: str | None = None,
              backoff_until: datetime | None = None,
              override_applied: bool = False) -> DispatchDecision:
        enforced = bool(getattr(config, "DISPATCH_CIRCUIT_BREAKER", False))
        return DispatchDecision(
            outcome=outcome,
            reason=reason,
            scope=scope,
            task_id=task_id or None,
            role=role or None,
            runtime_id=runtime_id,
            backoff_until=_iso(backoff_until),
            evidence=evidence,
            circuit=circuit,
            observed_at=_iso(observed) or now_iso(),
            shadow=not enforced,
            enforced=enforced,
            override_applied=override_applied,
        )

    if runtime_open:
        if _override_clears(override, SCOPE_RUNTIME):
            decision = build(
                OUTCOME_ALLOW, "manual override clears runtime circuit",
                override_applied=True)
        elif provider_class == FAILURE_QUOTA_EXHAUSTED:
            decision = build(
                OUTCOME_PAUSED_BY_QUOTA,
                "runtime quota exhausted; waiting for provider cool-down",
                scope=SCOPE_RUNTIME,
                backoff_until=parse_utc((provider_circuit or {}).get("open_until")))
        else:
            decision = build(
                OUTCOME_CIRCUIT_OPEN,
                f"runtime circuit open ({provider_class or 'provider limit'})",
                scope=SCOPE_RUNTIME,
                backoff_until=parse_utc((provider_circuit or {}).get("open_until")))
    elif task_open:
        if _override_clears(override, SCOPE_TASK_ROLE):
            decision = build(
                OUTCOME_ALLOW, "manual override clears task/role circuit",
                override_applied=True)
        else:
            decision = build(
                OUTCOME_CIRCUIT_OPEN,
                f"{len(counted)} consecutive transient failures",
                scope=SCOPE_TASK_ROLE,
                backoff_until=parse_utc(task_circuit.get("open_until")))
    elif task_backoff:
        decision = build(
            OUTCOME_BACKOFF,
            f"transient failure backoff after {len(counted)} failure(s)",
            scope=SCOPE_TASK_ROLE,
            backoff_until=parse_utc(task_circuit.get("open_until")))
    else:
        decision = build(OUTCOME_ALLOW, "no active failure circuit")

    # The scheduler may opt out of auditing ``allow`` decisions on every tick
    # (they are still exposed by the status endpoint); actionable outcomes are
    # always observable.
    if audit and conn is not None and (audit_allow
                                       or decision.outcome != OUTCOME_ALLOW):
        _audit(conn, decision)
    return decision


def _audit(conn: sqlite3.Connection, decision: DispatchDecision) -> None:
    """Write the shadow/decision audit row; auditing must never break dispatch."""
    try:
        from . import ledger
        ledger.emit_audit(
            conn,
            role_slug=decision.role,
            task_id=decision.task_id,
            action="dispatch.decision",
            payload=json.dumps({
                "outcome": decision.outcome,
                "reason": decision.reason,
                "scope": decision.scope,
                "task_id": decision.task_id,
                "role": decision.role,
                "runtime_id": decision.runtime_id,
                "backoff_until": decision.backoff_until,
                "shadow": decision.shadow,
                "enforced": decision.enforced,
                "override_applied": decision.override_applied,
                "evidence": decision.evidence,
            }, ensure_ascii=False),
            now=decision.observed_at or now_iso(),
        )
    except Exception:  # noqa: BLE001 —— shadow audit must not affect dispatch
        pass


def load_runtime_history(conn: sqlite3.Connection, runtime_id: str, *,
                         now: Any = None) -> list[dict]:
    """Load recent runtime-scoped failures once for callers evaluating many
    candidates on the same runtime (the scheduler tick)."""
    observed = parse_utc(now) or now_utc()
    return _load_runtime_history(conn, runtime_id, observed)


__all__ = [
    "DispatchDecision",
    "OUTCOME_ALLOW",
    "OUTCOME_BACKOFF",
    "OUTCOME_CIRCUIT_OPEN",
    "OUTCOME_PAUSED_BY_QUOTA",
    "OUTCOMES",
    "SCOPE_RUNTIME",
    "SCOPE_TASK_ROLE",
    "evaluate",
    "load_runtime_history",
]
