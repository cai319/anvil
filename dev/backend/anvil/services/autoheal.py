"""Scheduler auto-heal pass (v1.87.3 follow-up).

Only self-proving stale/expired states are touched; every action is audited and
bounded by a daily cap. HITL decisions, gates and reviews are never bypassed.

Actions:
* resolve open provider-limit blocker escalation cards whose runtime incident
  is already closed/expired or was superseded by a newer incident (A3);
* requeue failed workflow steps whose failure class is a provider limit once
  the runtime/task circuit allows dispatch again (A6: quota failures do not
  consume recovery_count);
* report/reap idle step-less suspended runs that hit the TTL or consecutive
  idle-suspension cap (A5/P6).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .. import config
from ..util import jdumps, jloads, now_iso, now_utc, parse_utc
from . import dispatch_policy, failure_taxonomy, ledger
from . import runs as runs_service, runtime_quota
from . import tasks as tasks_service, workflow_state
from .failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES

DAILY_KEY = "autoheal.daily"
LEGACY_PROBE_KEY = "autoheal.legacy_probe"
LEGACY_PROBE_MAX_ENTRIES = 500
LEGACY_PROVIDER_LOG_TAIL = 32_000


def _load_legacy_probe_cache(conn: sqlite3.Connection) -> dict:
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (LEGACY_PROBE_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return {}
    if row is None:
        return {}
    data = jloads(row["value"], {})
    return dict(data) if isinstance(data, dict) else {}


def _save_legacy_probe_cache(conn: sqlite3.Connection, cache: dict) -> None:
    if len(cache) > LEGACY_PROBE_MAX_ENTRIES:
        keep = list(cache)[-LEGACY_PROBE_MAX_ENTRIES:]
        cache = {key: cache[key] for key in keep}
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (LEGACY_PROBE_KEY, jdumps(cache), now_iso()))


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


def _provider_step_candidates(conn: sqlite3.Connection, *,
                              now: str, limit: int) -> list[dict]:
    classes = sorted(PROVIDER_LIMIT_FAILURE_CLASSES)
    placeholders = ",".join("?" * len(classes))
    rows = conn.execute(
        "SELECT s.workflow_id, s.step_id, s.role_slug, s.failure_reason, "
        "w.task_id "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "JOIN tasks t ON t.id=w.task_id "
        "WHERE s.status='failed' AND s.failure_reason IN (" + placeholders + ") "
        "AND w.status='running' "
        "AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
        "ORDER BY COALESCE(s.ended_at, s.updated_at, ''), s.rowid "
        "LIMIT ?",
        (*classes, max(1, int(limit)))).fetchall()
    out: list[dict] = []
    for row in rows:
        task = tasks_service.get(conn, str(row["task_id"]))
        if task is None:
            continue
        decision = dispatch_policy.guard(
            conn, task, str(row["role_slug"] or ""), now=now,
            surface="autoheal", audit=False, audit_allow=False)
        if dispatch_policy.should_block(decision):
            continue
        out.append({
            "workflow_id": row["workflow_id"],
            "step_id": row["step_id"],
            "task_id": row["task_id"],
            "role_slug": row["role_slug"],
            "failure_reason": row["failure_reason"],
        })
    return out


def _requeue_provider_step(conn: sqlite3.Connection, item: dict, *,
                           now: str) -> bool:
    from . import step_failure

    changed = workflow_state.reset_step(
        conn, item["workflow_id"], item["step_id"],
        from_statuses=("failed",),
        fields={"run_id": None, "started_at": None, "ended_at": None,
                "summary": None, "recovery_count": 0, "next_retry_at": None,
                "nudge_count": 0, "last_nudge_at": None,
                "lease_id": None, "fence_token": 0, "failure_note": None},
        now=now)
    if not changed:
        return False
    try:
        step_failure.resolve(
            conn, workflow_id=item["workflow_id"], step_id=item["step_id"],
            by="system", note="provider_recovered_auto_retry", now=now)
    except Exception:  # noqa: BLE001 —— card close must not block requeue
        pass
    ledger.emit(
        conn, "step.retried", task_id=item.get("task_id"),
        workflow_id=item["workflow_id"], step_id=item["step_id"],
        actor_type="system", actor="autoheal",
        payload={"prev_status": "failed",
                 "failure_reason": item.get("failure_reason"),
                 "reason": "provider_recovered_auto_retry"})
    payload = {
        "workflow_id": item["workflow_id"], "step_id": item["step_id"],
        "role_slug": item.get("role_slug"),
        "failure_reason": item.get("failure_reason"),
    }
    if item.get("detected_from"):
        payload["detected_from"] = item["detected_from"]
    if item.get("evidence_class"):
        payload["evidence_class"] = item["evidence_class"]
    ledger.emit_audit(
        conn, role_slug="autoheal", task_id=item.get("task_id"),
        action="autoheal.provider_step_requeued",
        payload=jdumps(payload), now=now)
    return True


def _legacy_provider_candidates(conn: sqlite3.Connection, *, now: str,
                                cache: dict, dry_run: bool,
                                limit: int) -> tuple[list[dict], bool]:
    """Failed legacy ``agent_error``/``agent_exit_*`` steps whose last run log
    proves a provider limit failure (pre-#301 misclassification).

    Log evidence is probed once per run and cached in settings so the pass
    stays cheap; only steps with explicit provider-limit evidence are touched.
    """
    rows = conn.execute(
        "SELECT s.workflow_id, s.step_id, s.role_slug, s.failure_reason, "
        "s.summary, w.task_id "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "JOIN tasks t ON t.id=w.task_id "
        "WHERE s.status='failed' "
        "AND (s.failure_reason='agent_error' "
        "     OR s.failure_reason LIKE 'agent_exit_%') "
        "AND w.status='running' "
        "AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
        "ORDER BY COALESCE(s.ended_at, s.updated_at, ''), s.rowid LIMIT ?",
        (max(1, int(limit)),)).fetchall()
    out: list[dict] = []
    cache_changed = False
    for row in rows:
        if len(out) >= max(1, int(limit)):
            break
        run_row = conn.execute(
            "SELECT id, failure_message, log_path FROM runs "
            "WHERE workflow_id=? AND step_id=? "
            "ORDER BY COALESCE(ended_at, started_at, '') DESC, rowid DESC "
            "LIMIT 1",
            (row["workflow_id"], row["step_id"])).fetchone()
        if run_row is None:
            continue
        run_id = str(run_row["id"])
        if not dry_run and run_id in cache:
            evidence_class = str(cache.get(run_id) or "")
        else:
            evidence = "\n".join((
                str(row["summary"] or ""),
                str(run_row["failure_message"] or ""),
                runs_service.read_log_tail_text(
                    run_row["log_path"], limit=LEGACY_PROVIDER_LOG_TAIL),
            ))
            evidence_class = failure_taxonomy.provider_limit_failure(
                evidence, None) or ""
            if not dry_run:
                cache[run_id] = evidence_class
                cache_changed = True
        if not evidence_class:
            continue
        role = str(row["role_slug"] or "")
        task = tasks_service.get(conn, str(row["task_id"]))
        if task is None:
            continue
        decision = dispatch_policy.guard(
            conn, task, role, now=now, surface="autoheal",
            audit=False, audit_allow=False)
        if dispatch_policy.should_block(decision):
            continue
        out.append({
            "workflow_id": row["workflow_id"],
            "step_id": row["step_id"],
            "task_id": row["task_id"],
            "role_slug": row["role_slug"],
            "failure_reason": row["failure_reason"],
            "detected_from": "legacy_run_evidence",
            "evidence_class": evidence_class,
        })
    return out, cache_changed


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

    # 2) failed provider-limit steps whose runtime/task circuit allows dispatch
    if remaining is None or remaining > 0:
        step_limit = remaining if remaining is not None else 100
        step_candidates = _provider_step_candidates(
            conn, now=stamp, limit=step_limit)
        report["provider_steps"]["candidates"] = step_candidates
        if not dry_run:
            for item in step_candidates:
                if remaining is not None and remaining <= 0:
                    report["capped"] = True
                    break
                if _requeue_provider_step(conn, item, now=stamp):
                    report["provider_steps"]["requeued"].append(
                        f"{item['workflow_id']}:{item['step_id']}")
                    report["actions"] += 1
                    if remaining is not None:
                        remaining -= 1
        else:
            report["actions"] += len(step_candidates)

    # 2b) legacy failed steps misclassified as agent_error/agent_exit_* by the
    # pre-#301 backend; requeue only when the last run log proves a provider
    # limit failure (log probed once per run and cached).
    legacy_cache = _load_legacy_probe_cache(conn)
    legacy_cache_changed = False
    if remaining is None or remaining > 0:
        legacy_limit = remaining if remaining is not None else 50
        legacy_candidates, legacy_cache_changed = _legacy_provider_candidates(
            conn, now=stamp, cache=legacy_cache, dry_run=dry_run,
            limit=min(50, max(1, int(legacy_limit))))
        report["legacy_provider_steps"]["candidates"] = legacy_candidates
        if not dry_run:
            for item in legacy_candidates:
                if remaining is not None and remaining <= 0:
                    report["capped"] = True
                    break
                if _requeue_provider_step(conn, item, now=stamp):
                    report["legacy_provider_steps"]["requeued"].append(
                        f"{item['workflow_id']}:{item['step_id']}")
                    report["actions"] += 1
                    if remaining is not None:
                        remaining -= 1
        else:
            report["actions"] += len(legacy_candidates)
    if not dry_run and legacy_cache_changed:
        _save_legacy_probe_cache(conn, legacy_cache)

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
