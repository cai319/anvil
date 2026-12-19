"""Scheduler auto-heal pass (v1.87.3 follow-up).

Only self-proving stale/expired states are touched; every action is audited and
bounded by a daily cap. HITL decisions, gates and reviews are never bypassed.

Actions:
* resolve open provider-limit blocker escalation cards whose runtime incident
  is already closed/expired or was superseded by a newer incident (A3);
* report/reap idle step-less suspended runs that hit the TTL or consecutive
  idle-suspension cap (A5/P6).

Provider-limit Step/Slice retries are owned by the unified durable recovery
policy/queue (``services.durable_recovery``); this pass only reaps stale
provider incident cards so they do not misfire as a second recovery owner.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .. import config
from ..util import jdumps, jloads, now_iso, now_utc, parse_utc
from . import runs as runs_service, runtime_quota

DAILY_KEY = "autoheal.daily"


def _load_daily(conn: sqlite3.Connection, day: str) -> int:
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (DAILY_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return 0
    if row is None:
        return 0
    data = jloads(row["value"], {})
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return 0
    try:
        return max(0, int(data.get("count") or 0))
    except (TypeError, ValueError):
        return 0


def _save_daily(conn: sqlite3.Connection, day: str, count: int) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (DAILY_KEY, jdumps({"date": day, "count": int(count)}), now_iso()))


def run(conn: sqlite3.Connection, *, now: str | datetime | None = None,
        dry_run: bool = False, limit: int | None = None) -> dict:
    """Run one bounded auto-heal pass. The caller owns the transaction."""
    stamp_dt = parse_utc(now) or now_utc()
    stamp = stamp_dt.isoformat()
    report: dict = {
        "enabled": bool(getattr(config, "AUTO_HEAL_ENABLED", True)),
        "dry_run": bool(dry_run),
        "date": stamp[:10],
        "daily_limit": int(getattr(config, "AUTO_HEAL_DAILY_LIMIT", 200)),
        "daily_used": 0,
        "actions": 0,
        "capped": False,
        "stale_cards": {"candidates": [], "resolved": []},
        "provider_steps": {"candidates": [], "requeued": []},
        "legacy_provider_steps": {"candidates": [], "requeued": []},
        "idle_runs": {"candidates": [], "reaped": 0},
    }
    if not report["enabled"]:
        return report
    daily_limit = report["daily_limit"]
    used = _load_daily(conn, report["date"])
    report["daily_used"] = used
    if daily_limit > 0:
        remaining = max(0, daily_limit - used)
        if limit is not None:
            remaining = min(remaining, max(0, int(limit)))
    else:
        remaining = max(0, int(limit)) if limit is not None else None
    if remaining == 0:
        report["capped"] = True
        return report

    # 1) stale provider-limit escalation cards (A3)
    card_candidates = runtime_quota.stale_provider_escalations(
        conn, now=stamp_dt,
        limit=(remaining if remaining is not None else None))
    report["stale_cards"]["candidates"] = card_candidates
    if not dry_run:
        from . import blocker_escalation
        for item in card_candidates:
            if remaining is not None and remaining <= 0:
                report["capped"] = True
                break
            try:
                if blocker_escalation.resolve_escalation_todo(
                        conn, item["todo_id"], by="system",
                        note="stale_provider_incident", now=stamp):
                    report["stale_cards"]["resolved"].append(item["todo_id"])
                    report["actions"] += 1
                    if remaining is not None:
                        remaining -= 1
            except (LookupError, ValueError, sqlite3.Error):
                continue
    else:
        report["actions"] += len(card_candidates)

    # 3) idle step-less suspended runs (TTL / consecutive idle suspension cap)
    if remaining is None or remaining > 0:
        idle_limit = remaining if remaining is not None else 200
        idle_candidates = runs_service.idle_suspended_run_candidates(
            conn, now=stamp, limit=idle_limit)
        report["idle_runs"]["candidates"] = idle_candidates
        if not dry_run and idle_candidates:
            report["idle_runs"]["reaped"] = runs_service.reap_idle_suspended_runs(
                conn, now=stamp, limit=idle_limit)
            report["actions"] += report["idle_runs"]["reaped"]
            if remaining is not None:
                remaining = max(0, remaining - report["idle_runs"]["reaped"])
        elif dry_run:
            report["actions"] += len(idle_candidates)

    if not dry_run and report["actions"]:
        _save_daily(conn, report["date"], used + report["actions"])
        report["daily_used"] = used + report["actions"]
    return report
