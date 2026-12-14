"""Repeatable shadow backfill and calibration report for role evaluations.

This is the REE-SHADOW Phase 1 tool (ticket 10): it selects the most recent
terminal tasks (default 50), runs the normal ``role_evaluation.evaluate_task``
seam with an explicit terminal completion key/status, and writes a calibration
report to the OS temp dir (or an explicit ``--output`` path). It never touches
task state, UI, RSI, soak or promotion.

Key properties:

- **Idempotent.** The completion key is the terminal status plus the task's
  persisted timestamp (``done:<task>:<updated_at>`` / ``closed:...``). If a
  task already has a persisted evaluation, the tool reuses that key, so a
  repeated run — even after an unrelated ``tasks.updated_at`` touch — never
  creates duplicate rows.
- **Flag-respecting.** When ``ROLE_EVALUATION_ENABLED`` is off the tool refuses
  to write. ``--force-enable`` overrides it only for the duration of the run and
  restores the process-level value afterwards.
- **Read-only outside ``role_evaluations``.** The only writes are the append-only
  evaluations performed by ``evaluate_task``; nothing outside that table family
  is mutated.

Usage (from ``dev/``)::

    python -m scripts.role_evaluation_backfill --db data/anvil.db
    python -m scripts.role_evaluation_backfill --limit 20 --force-enable \\
        --output /tmp/ree-shadow.json

The report is JSON with: score distribution/summary, insufficient-evidence
ratio, infrastructure/harness exclusions, policy-kind distribution,
low-confidence ratio, per-role summaries and per-task detail.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

# Allow `python -m scripts.role_evaluation_backfill` (and direct execution)
# from dev/ without an installed package; matches the other developer scripts.
_DEV_ROOT = Path(__file__).resolve().parents[1]
if str(_DEV_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(_DEV_ROOT / "backend"))

from anvil import config  # noqa: E402
from anvil.db import connect
from anvil.services import role_eval_common as common
from anvil.services import role_evaluation
from anvil.services import role_evaluation_scope as scope
from anvil.util import now_iso

logger = logging.getLogger("anvil.role_evaluation_backfill")

DEFAULT_LIMIT = 50
DEFAULT_STATUSES: tuple[str, ...] = ("done", "closed")
REPORT_DIRNAME = "anvil-role-evaluation-backfill"


class BackfillDisabled(RuntimeError):
    """Raised when the feature flag is off and the run was not forced."""


# ---------------------------------------------------------------------------
# Selection / keys
# ---------------------------------------------------------------------------

def select_terminal_tasks(conn, *, limit: int = DEFAULT_LIMIT,
                          since: str | None = None,
                          statuses: Sequence[str] = DEFAULT_STATUSES) -> list[dict]:
    """Most recent terminal tasks (``done`` / ``closed``), newest first."""
    wanted = [status for status in statuses if status in DEFAULT_STATUSES]
    limit = int(limit)
    if limit <= 0 or not wanted:
        return []
    marks = ",".join("?" * len(wanted))
    sql = (
        "SELECT id, status, updated_at, created_at FROM tasks "
        f"WHERE status IN ({marks})")
    params: list[Any] = list(wanted)
    if since:
        sql += " AND COALESCE(updated_at, created_at) >= ?"
        params.append(str(since))
    sql += " ORDER BY COALESCE(updated_at, created_at) DESC, rowid DESC LIMIT ?"
    params.append(limit)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def completion_key_for(conn, task: dict) -> str:
    """Stable per-terminal-event key; reuse a persisted key when present.

    A task that already has an evaluation keeps its key, so touching
    ``tasks.updated_at`` after completion (or a partially failed earlier run)
    cannot fork a second row set. Otherwise mirror the live transition key:
    ``<terminal_status>:<task_id>:<updated_at>``.
    """
    row = conn.execute(
        "SELECT completion_key FROM role_evaluations "
        "WHERE task_id=? AND policy_version=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task["id"], role_evaluation.POLICY_VERSION)).fetchone()
    if row is not None:
        return str(row["completion_key"])
    stamp = task.get("updated_at") or task.get("created_at") or now_iso()
    return f"{task['status']}:{task['id']}:{stamp}"


# ---------------------------------------------------------------------------
# Report helpers
# ---------------------------------------------------------------------------

def _json_dict(raw: Any) -> dict:
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _count_evaluations(conn, task_ids: Iterable[str]) -> int:
    ids = list(task_ids)
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    return int(conn.execute(
        f"SELECT COUNT(*) FROM role_evaluations WHERE task_id IN ({marks}) "
        "AND policy_version=?",
        (*ids, role_evaluation.POLICY_VERSION)).fetchone()[0])


def _latest_per_role(conn, task_ids: Iterable[str]) -> list[dict]:
    """Latest ree-v1 evaluation per (task, role), matching the read model."""
    ids = list(task_ids)
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT task_id, role_slug, completion_key, completion_status, "
        "policy_kind, policy_version, status, system_score, system_confidence, "
        "breakdown_json, evidence_json, created_at FROM role_evaluations "
        f"WHERE task_id IN ({marks}) AND policy_version=? "
        "ORDER BY created_at DESC, rowid DESC",
        (*ids, role_evaluation.POLICY_VERSION)).fetchall()
    latest: dict[tuple[str, str], dict] = {}
    for row in rows:
        item = dict(row)
        key = (str(item["task_id"]), str(item["role_slug"]))
        if key in latest:
            continue
        item["breakdown"] = _json_dict(item.pop("breakdown_json", "{}"))
        item["evidence"] = _json_dict(item.pop("evidence_json", "{}"))
        latest[key] = item
    return list(latest.values())


_mean = common.mean
_median = common.median


def _ratio(part: int, total: int) -> float:
    return round(part / total, 4) if total else 0.0


def _distribution(values: Sequence[float]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        key = f"{float(value):.1f}"
        counts[key] = counts.get(key, 0) + 1
    return {key: counts[key] for key in sorted(counts, key=float)}


def _failure_counts(evaluation: dict) -> dict[str, int]:
    failures = evaluation["evidence"].get("failures")
    if not isinstance(failures, dict):
        failures = {}
    return {
        "infrastructure": int(failures.get("infrastructure") or 0),
        "harness": int(failures.get("harness") or 0),
        "unknown": int(failures.get("unknown") or 0),
        "excluded": int(failures.get("excluded") or 0),
    }


def _facts_failure_counts(conn, task_id: str, role_slug: str) -> dict[str, int]:
    """Engine failure attribution for one (task, role) episode.

    ``_insufficient_result`` intentionally does not persist step failure counts,
    while REE-FACTS-3 still requires infrastructure/harness exclusions to be
    reported separately. Recompute the read-only facts so the calibration
    report covers insufficient roles too.
    """
    try:
        failures = scope.episode_facts(conn, task_id, role_slug).get("failures")
    except Exception:  # noqa: BLE001 - reporting must not fail the run
        failures = None
    if not isinstance(failures, dict):
        failures = {}
    return {
        "infrastructure": int(failures.get("infrastructure") or 0),
        "harness": int(failures.get("harness") or 0),
        "unknown": int(failures.get("unknown") or 0),
        "excluded": int(failures.get("excluded") or 0),
    }


def _insufficient_reasons(evaluation: dict) -> list[str]:
    reasons = evaluation["breakdown"].get("insufficient_reasons")
    return [str(reason) for reason in reasons] if isinstance(reasons, list) else []


def _role_summary(rows: list[dict]) -> dict:
    scored = [row for row in rows if row.get("status") == role_evaluation.SCORED]
    scores = [float(row["system_score"]) for row in scored
              if row.get("system_score") is not None]
    low_confidence = sum(
        1 for row in scored
        if float(row.get("system_confidence") or 0.0)
        < role_evaluation.LOW_CONFIDENCE_THRESHOLD)
    policy_kinds: dict[str, int] = {}
    exclusion = {"infrastructure": 0, "harness": 0, "unknown": 0}
    for row in rows:
        kind = str(row.get("policy_kind") or "")
        policy_kinds[kind] = policy_kinds.get(kind, 0) + 1
        counts = row.get("_exclusion") or _failure_counts(row)
        for name in exclusion:
            exclusion[name] += counts[name]
    return {
        "n": len(rows),
        "scored": len(scored),
        "insufficient": len(rows) - len(scored),
        "insufficient_ratio": _ratio(len(rows) - len(scored), len(rows)),
        "mean_score": _mean(scores),
        "median_score": _median(scores),
        "min_score": round(min(scores), 4) if scores else None,
        "max_score": round(max(scores), 4) if scores else None,
        "score_distribution": _distribution(scores),
        "low_confidence": low_confidence,
        "low_confidence_ratio": _ratio(low_confidence, len(scored)),
        "policy_kinds": {kind: policy_kinds[kind]
                         for kind in sorted(policy_kinds)},
        "exclusion": exclusion,
    }


def build_report(conn, *, tasks: list[dict], limit: int,
                 since: str | None, statuses: Sequence[str],
                 enabled_at_start: bool, forced: bool,
                 created: int, task_meta: dict[str, dict],
                 errors: list[dict]) -> dict:
    task_ids = [str(task["id"]) for task in tasks]
    rows = _latest_per_role(conn, task_ids)
    scored = [row for row in rows if row.get("status") == role_evaluation.SCORED]
    insufficient = [row for row in rows
                    if row.get("status") != role_evaluation.SCORED]
    scores = [float(row["system_score"]) for row in scored
              if row.get("system_score") is not None]
    low_confidence = sum(
        1 for row in scored
        if float(row.get("system_confidence") or 0.0)
        < role_evaluation.LOW_CONFIDENCE_THRESHOLD)

    policy_kinds: dict[str, int] = {}
    exclusion = {
        "infrastructure": 0, "harness": 0, "unknown": 0,
        "excluded": 0, "insufficient_from_exclusion": 0,
    }
    role_rows: dict[str, list[dict]] = {}
    by_task: dict[str, list[str]] = {}
    for row in rows:
        role = str(row["role_slug"])
        row["_exclusion"] = _facts_failure_counts(
            conn, str(row["task_id"]), role)
        role_rows.setdefault(role, []).append(row)
        by_task.setdefault(str(row["task_id"]), []).append(role)
        kind = str(row.get("policy_kind") or "")
        policy_kinds[kind] = policy_kinds.get(kind, 0) + 1
        counts = row["_exclusion"] or _failure_counts(row)
        for name in ("infrastructure", "harness", "unknown", "excluded"):
            exclusion[name] += counts[name]
        if (row.get("status") != role_evaluation.SCORED
                and "all_failures_unattributable" in _insufficient_reasons(row)):
            exclusion["insufficient_from_exclusion"] += 1

    status_counts: dict[str, int] = {}
    for task in tasks:
        status_counts[task["status"]] = status_counts.get(task["status"], 0) + 1

    detail: list[dict] = []
    for task in tasks:
        tid = str(task["id"])
        meta = task_meta.get(tid) or {}
        roles = sorted(by_task.get(tid) or [])
        detail.append({
            "task_id": tid,
            "status": task["status"],
            "completion_key": meta.get("completion_key"),
            "evaluations": len(roles),
            "roles": roles,
            "error": meta.get("error"),
        })

    return {
        "generated_at": now_iso(),
        "policy_version": role_evaluation.POLICY_VERSION,
        "window": {
            "limit": int(limit),
            "since": since,
            "terminal_statuses": list(statuses),
        },
        "feature_flag": {
            "enabled_at_start": bool(enabled_at_start),
            "forced": bool(forced),
            "override": "force-enable" if forced else None,
        },
        "tasks": {
            "selected": len(tasks),
            "evaluated": len(tasks) - len([e for e in errors
                                           if e.get("task_id") in task_ids]),
            "failed": len([e for e in errors if e.get("task_id") in task_ids]),
            "by_status": {status: status_counts[status]
                          for status in sorted(status_counts)},
        },
        "evaluations": {
            "created": int(created),
            "considered": len(rows),
            "scored": len(scored),
            "insufficient": len(insufficient),
            "insufficient_ratio": _ratio(len(insufficient), len(rows)),
            "low_confidence": low_confidence,
            "low_confidence_ratio": _ratio(low_confidence, len(scored)),
        },
        "score_distribution": _distribution(scores),
        "score_summary": {
            "n": len(scores),
            "mean": _mean(scores),
            "median": _median(scores),
            "min": round(min(scores), 4) if scores else None,
            "max": round(max(scores), 4) if scores else None,
        },
        "policy_kind_distribution": {
            kind: policy_kinds[kind] for kind in sorted(policy_kinds)},
        "exclusion": exclusion,
        "roles": {role: _role_summary(role_rows[role])
                  for role in sorted(role_rows)},
        "tasks_detail": detail,
        "errors": sorted(errors, key=lambda item: str(item.get("task_id"))),
    }


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def default_report_path() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return (Path(tempfile.gettempdir()) / REPORT_DIRNAME
            / f"role-evaluation-backfill-{stamp}.json")


def _write_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def run_backfill(conn, *, limit: int = DEFAULT_LIMIT,
                 since: str | None = None,
                 statuses: Sequence[str] = DEFAULT_STATUSES,
                 force_enabled: bool = False,
                 output_path: str | Path | None = None) -> dict:
    """Backfill evaluations and return/write the calibration report."""
    enabled_at_start = bool(getattr(config, "ROLE_EVALUATION_ENABLED", False))
    forced = bool(force_enabled and not enabled_at_start)
    if not enabled_at_start and not force_enabled:
        raise BackfillDisabled(
            "ROLE_EVALUATION_ENABLED is off; refusing to write shadow "
            "evaluations (use --force-enable to override for this run)")
    if force_enabled and not enabled_at_start:
        # Explicit operator override. It never persists: the process-level flag
        # is restored in ``finally`` and the report records that it was forced.
        logger.warning(
            "ROLE_EVALUATION_ENABLED=0; --force-enable applied for this "
            "backfill run only (operator override, restored afterwards)")
        config.ROLE_EVALUATION_ENABLED = True
    try:
        tasks = select_terminal_tasks(
            conn, limit=limit, since=since, statuses=statuses)
        task_ids = [str(task["id"]) for task in tasks]
        before = _count_evaluations(conn, task_ids)
        task_meta: dict[str, dict] = {}
        errors: list[dict] = []
        for task in tasks:
            tid = str(task["id"])
            key = completion_key_for(conn, task)
            try:
                role_evaluation.evaluate_task(
                    conn, tid, completion_key=key,
                    terminal_status=task["status"], commit=True)
                task_meta[tid] = {"completion_key": key, "error": None}
            except Exception as exc:  # noqa: BLE001 - one task must not stop the run
                logger.exception("role evaluation backfill failed task=%s", tid)
                task_meta[tid] = {"completion_key": key,
                                  "error": f"{type(exc).__name__}: {exc}"}
                errors.append({"task_id": tid, "error": task_meta[tid]["error"]})
        after = _count_evaluations(conn, task_ids)
        report = build_report(
            conn, tasks=tasks, limit=limit, since=since, statuses=statuses,
            enabled_at_start=enabled_at_start, forced=forced,
            created=max(0, after - before), task_meta=task_meta,
            errors=errors)
    finally:
        config.ROLE_EVALUATION_ENABLED = enabled_at_start

    path = Path(output_path) if output_path else default_report_path()
    report["report_path"] = str(path)
    _write_report(path, report)
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Shadow role-evaluation backfill and calibration report.")
    parser.add_argument("--db", default=str(config.SQLITE_PATH),
                        help="SQLite database path (default: ANVIL_SQLITE_PATH)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help=f"most recent terminal tasks (default {DEFAULT_LIMIT})")
    parser.add_argument("--since", default=None,
                        help="ISO-8601 lower bound on task updated_at")
    parser.add_argument("--status", action="append", dest="statuses",
                        choices=DEFAULT_STATUSES,
                        help="terminal status to include (repeatable; default done+closed)")
    parser.add_argument("--output", default=None,
                        help="report path (default: OS temp dir)")
    parser.add_argument("--force-enable", action="store_true",
                        help="temporarily enable ROLE_EVALUATION_ENABLED for this run")
    parser.add_argument("--json", action="store_true",
                        help="print the full report JSON to stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    db_path = Path(args.db)
    if str(db_path) != ":memory:" and not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    try:
        conn = connect(str(db_path))
    except Exception as exc:  # noqa: BLE001 - surface the open error verbatim
        print(f"cannot open database {db_path}: {exc}", file=sys.stderr)
        return 2
    try:
        report = run_backfill(
            conn, limit=args.limit, since=args.since,
            statuses=tuple(args.statuses or DEFAULT_STATUSES),
            force_enabled=args.force_enable, output_path=args.output)
    except BackfillDisabled as exc:
        print(str(exc), file=sys.stderr)
        print("hint: set ANVIL_ROLE_EVALUATION=1 or pass --force-enable",
              file=sys.stderr)
        return 2
    finally:
        conn.close()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        evals = report["evaluations"]
        print(
            f"selected {report['tasks']['selected']} terminal task(s); "
            f"{evals['scored']} scored, {evals['insufficient']} insufficient "
            f"({evals['insufficient_ratio']:.1%}), "
            f"{evals['low_confidence']} low-confidence; "
            f"created {evals['created']} new row(s)")
        print(f"report: {report['report_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
