#!/usr/bin/env python3
"""P0 soak harness (#149): repeated restart / resume / cancel / reconcile cycles.

This is a *verification* tool for the v1.70 P0 exit gate. It never touches the
real Anvil data directory: every invocation creates (or reuses) an isolated
workdir whose SQLite file is initialised from the current schema. A caller may
also bulk-seed it with ``--seed-runs/--seed-steps`` (deterministic benchmark
rows) to add realistic table volume.

Each round performs the P0 chaos scenarios against that database, drives real
``Scheduler.tick_once`` phases with a recording orchestrator, and then checks
the two gate invariants:

* no run is left permanently ``suspended`` (``waiting_human`` and the explicit
  ``recovery_exhausted`` environment state are excluded);
* no terminal run (``completed|failed|abandoned``) is ever revived into an
  active state, and a cancelled run stays cancelled.

Scenario coverage per round:

1. restart recovery with a busy role (the run skipped in tick 1 must recover in
   a later tick — the original P0-1 bug);
2. plain ``suspended/system_restart`` recovery for idle roles;
3. suspend -> resume -> complete for an idle-context run (AC 2);
4. concurrent cancel (CAS winning) plus forbidden post-cancel transitions;
5. reconcile ``report`` -> run completes/becomes waiting_human -> ``repair``
   (must skip changed rows, exclude waiting_human by default);
6. terminal seeds plus an attempted revival via CAS;
7. a ``waiting_human`` suspended run that must survive every tick.

Usage (from ``dev/``)::

    python -m scripts.benchmarks.soak --minutes 10
    python -m scripts.benchmarks.soak --minutes 60 --output /tmp/soak.json
    python -m scripts.benchmarks.soak --minutes 1 --ticks-per-round 4 --interval 0

Exit code 0 means both invariants held for the whole run; 1 means at least one
invariant was violated (details are printed and written to ``--output``).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

TERMINAL = ("completed", "failed", "abandoned")
WAITING_HUMAN = "waiting_human"


def _iso(seconds_ago: float = 0.0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="P0 soak: restart/resume, cancel, reconcile, terminal checks")
    parser.add_argument("--minutes", type=float, default=10.0,
                        help="soak duration in minutes (default: 10)")
    parser.add_argument("--ticks-per-round", type=int, default=3,
                        help="scheduler ticks after seeding one round (>=2)")
    parser.add_argument("--interval", type=float, default=0.25,
                        help="sleep between rounds in seconds (default: 0.25)")
    parser.add_argument("--workdir",
                        help="isolated workdir (default: a fresh temp dir)")
    parser.add_argument("--keep", action="store_true",
                        help="keep the temp workdir after a successful run")
    parser.add_argument("--seed-runs", type=int, default=0,
                        help="bulk-seed N deterministic benchmark tasks/runs")
    parser.add_argument("--seed-steps", type=int, default=0,
                        help="benchmark steps for --seed-runs (default: runs*5)")
    parser.add_argument("--retain-rounds", type=int, default=30,
                        help="keep tracked terminal/waiting rows this many rounds")
    parser.add_argument("--report-every", type=float, default=15.0,
                        help="progress report interval in seconds")
    parser.add_argument("--max-rounds", type=int, default=0,
                        help="stop after N rounds (0 = until --minutes elapse)")
    parser.add_argument("--output", help="write the final JSON report to this path")
    args = parser.parse_args(argv)
    if args.ticks_per_round < 2:
        parser.error("--ticks-per-round must be >= 2 (busy-skip retry spans ticks)")
    if args.minutes <= 0 and args.max_rounds <= 0:
        parser.error("either --minutes or --max-rounds must be positive")
    return args


def _prepare_env(workdir: Path) -> Path:
    """Point Anvil at an isolated data dir *before* importing ``anvil``."""
    data_dir = workdir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = workdir / "anvil.db"
    os.environ["ANVIL_DATA_DIR"] = str(data_dir)
    os.environ["ANVIL_SQLITE_PATH"] = str(db_path)
    os.environ.setdefault("ANVIL_RUN_AUTO_RECOVER", "1")
    os.environ.setdefault("ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS", "3")
    # Retries must be observable within a few ticks; the production-style
    # backoff itself is covered by tests/api/test_restart_auto_resume.py.
    os.environ.setdefault("ANVIL_AUTO_RECOVER_BACKOFF_SECONDS", "0")
    os.environ.setdefault("ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS", "0")
    return db_path


def _chunks(items: list[str], size: int):
    for index in range(0, len(items), size):
        yield items[index:index + size]


class SoakOrchestrator:
    """Recording orchestrator: a successful pump completes the run.

    Restart recovery and created-run pumping call ``pump`` while the scheduler
    connection is open; the fake uses its own short-lived connection, mirroring
    the real graph worker. Any failure is counted and re-raised so the existing
    retry/backoff path is exercised.
    """

    def __init__(self, open_conn, runs_service, now_iso):
        self._open_conn = open_conn
        self._runs = runs_service
        self._now_iso = now_iso
        self.events: list[tuple[str, str]] = []
        self.errors = 0

    def pump(self, db_path, run_id, event, payload) -> None:
        self.events.append((run_id, event))
        if event not in ("resume", "wake"):
            return
        conn = None
        try:
            conn = self._open_conn(db_path)
            self._runs.set_status(
                conn, run_id, "running",
                from_statuses=("created", "projecting", "suspended"))
            self._runs.set_status(
                conn, run_id, "completed", ended_at=self._now_iso(),
                from_statuses=("running", "projecting"))
        except Exception:
            self.errors += 1
            raise
        finally:
            if conn is not None:
                conn.close()


class Tracker:
    """Tracks seeded runs and evaluates the two soak invariants."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.terminal: set[str] = set()
        self.waiting: set[str] = set()
        self.stuck: set[str] = set()
        self.revived: set[str] = set()
        self.exhausted: set[str] = set()
        self.hard_anomalies: dict[tuple[str, str], str] = {}
        self.checks = {
            "restart_recovery": 0,
            "busy_skip": 0,
            "suspend_resume": 0,
            "cancel": 0,
            "reconcile_skipped_completed": 0,
            "reconcile_repaired": 0,
            "reconcile_waiting_human_preserved": 0,
            "waiting_human_preserved": 0,
            "terminal_seeded": 0,
            "terminal_revival_attempts": 0,
        }

    def track(self, run_id: str, round_no: int, *, kind: str,
              terminal: bool = False, waiting: bool = False) -> None:
        self.runs[run_id] = {"round": round_no, "kind": kind}
        if terminal:
            self.terminal.add(run_id)
        if waiting:
            self.waiting.add(run_id)

    def anomaly(self, kind: str, run_id: str, message: str) -> None:
        key = (kind, run_id)
        if key not in self.hard_anomalies and len(self.hard_anomalies) < 200:
            self.hard_anomalies[key] = message

    def rows(self, conn) -> dict:
        ids = list(self.runs)
        out: dict[str, dict] = {}
        for chunk in _chunks(ids, 400):
            placeholders = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    "SELECT id, status, suspend_kind, recovery_exhausted, "
                    f"role_slug FROM runs WHERE id IN ({placeholders})", chunk):
                out[row["id"]] = {
                    "status": row["status"],
                    "suspend_kind": row["suspend_kind"] or "",
                    "recovery_exhausted": int(row["recovery_exhausted"] or 0),
                    "role_slug": row["role_slug"],
                }
        return out

    def audit(self, conn) -> None:
        rows = self.rows(conn)
        for run_id, meta in self.runs.items():
            row = rows.get(run_id)
            if row is None:
                continue
            status = row["status"]
            suspend_kind = row["suspend_kind"]
            exhausted = row["recovery_exhausted"]

            if run_id in self.terminal and status not in TERMINAL:
                self.revived.add(run_id)
                self.anomaly("revived", run_id,
                             f"terminal {meta['kind']} run became {status!r}")

            if run_id in self.waiting:
                if status != "suspended":
                    self.anomaly("waiting_left", run_id,
                                 f"waiting_human run became {status!r}")
                else:
                    self.checks["waiting_human_preserved"] += 1

            if run_id in self.waiting:
                continue
            if status == "suspended":
                if suspend_kind == WAITING_HUMAN:
                    continue
                if exhausted:
                    self.exhausted.add(run_id)
                else:
                    self.stuck.add(run_id)
                    # Record once for the report, but final counts come from the
                    # resolved set so a later successful tick clears it.
                    self.hard_anomalies.setdefault(
                        ("stuck", run_id),
                        f"suspended/{suspend_kind or '-'} never recovered "
                        f"(kind={meta['kind']}, round={meta['round']})")
            else:
                self.stuck.discard(run_id)
                if exhausted:
                    self.exhausted.discard(run_id)
        self._audit_ledger(conn)

    def _audit_ledger(self, conn) -> None:
        """Catch a terminal -> active transition even if it later reverts.

        ``set_status`` emits ``run.status_changed`` with ``prev``/``status``;
        a terminal ``prev`` is by definition an illegal revival.
        """
        ids = list(self.terminal)
        for chunk in _chunks(ids, 400):
            placeholders = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    "SELECT run_id, payload_json FROM events "
                    "WHERE event_type='run.status_changed' "
                    f"AND run_id IN ({placeholders})", chunk):
                try:
                    payload = json.loads(row["payload_json"] or "{}")
                except (TypeError, ValueError):
                    continue
                prev = str(payload.get("prev") or "")
                status = str(payload.get("status") or "")
                if prev in TERMINAL and status not in TERMINAL:
                    self.revived.add(row["run_id"])
                    self.anomaly(
                        "revived_ledger", row["run_id"],
                        f"ledger shows terminal {prev!r} -> active {status!r}")

    def prune(self, conn, round_no: int, retain_rounds: int) -> None:
        """Bound DB growth: drop verified terminal/waiting rows after retention."""
        if retain_rounds <= 0:
            return
        cutoff = round_no - retain_rounds
        rows = self.rows(conn)
        doomed = []
        for run_id, meta in list(self.runs.items()):
            if meta["round"] > cutoff:
                continue
            if run_id in self.stuck or run_id in self.revived:
                continue
            row = rows.get(run_id)
            if row is None:
                doomed.append(run_id)
                continue
            if row["status"] in TERMINAL or run_id in self.waiting:
                doomed.append(run_id)
        for run_id in doomed:
            conn.execute("DELETE FROM activities WHERE run_id=?", (run_id,))
            conn.execute("DELETE FROM events WHERE run_id=?", (run_id,))
            conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
            self.runs.pop(run_id, None)
            self.terminal.discard(run_id)
            self.waiting.discard(run_id)
            self.exhausted.discard(run_id)
        if doomed:
            conn.commit()


class RoundIds:
    """Sequence generator shared by all rounds of one soak run."""

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._seq = 0

    def next(self) -> str:
        self._seq += 1
        return f"{self._prefix}-{self._seq:08d}"


def _insert_created(conn, run_id: str, role: str, *, started_ago: float = 0.0) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, status, started_at) VALUES (?,?,?,?)",
        (run_id, role, "created", _iso(started_ago)))
    conn.commit()


def _row(conn, run_id: str) -> dict | None:
    row = conn.execute(
        "SELECT status, suspend_kind, recovery_exhausted FROM runs WHERE id=?",
        (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _status(conn, run_id: str) -> str | None:
    row = _row(conn, run_id)
    return row["status"] if row else None


def _run_round(conn, tracker: Tracker, sched, runs_service, reconcile,
               ids: RoundIds, round_no: int, args) -> None:
    from anvil import run_status
    active = tuple(run_status.ACTIVE_RUN_STATUSES)
    call = runs_service.set_status

    role_base = f"soak{round_no:05d}"

    # --- 1. busy-skip restart pair -------------------------------------
    busy_role = f"{role_base}-busy"
    busy_id = ids.next()
    _insert_created(conn, busy_id, busy_role)
    assert call(conn, busy_id, "running", from_statuses=("created",))

    skip_id = ids.next()
    _insert_created(conn, skip_id, busy_role)
    assert call(conn, skip_id, "suspended", from_statuses=("created",),
                suspend_kind=runs_service.SUSPEND_SYSTEM_RESTART)
    conn.execute("UPDATE runs SET started_at=?, recovery_count=0 WHERE id=?",
                 (_iso(), skip_id))
    conn.commit()
    tracker.track(skip_id, round_no, kind="restart_busy")
    tracker.checks["busy_skip"] += 1

    # --- 2. plain restart recovery (idle roles) ------------------------
    for index in range(3):
        run_id = ids.next()
        _insert_created(conn, run_id, f"{role_base}-restart-{index}")
        assert call(conn, run_id, "suspended", from_statuses=("created",),
                    suspend_kind=runs_service.SUSPEND_SYSTEM_RESTART)
        conn.execute("UPDATE runs SET started_at=?, recovery_count=0 WHERE id=?",
                     (_iso(), run_id))
        conn.commit()
        tracker.track(run_id, round_no, kind="restart")
        tracker.checks["restart_recovery"] += 1

    # --- 3. suspend -> resume -> complete ------------------------------
    resume_id = ids.next()
    _insert_created(conn, resume_id, f"{role_base}-resume")
    assert call(conn, resume_id, "running", from_statuses=("created",))
    assert call(conn, resume_id, "suspended", from_statuses=("running",),
                suspend_kind=runs_service.SUSPEND_IDLE)
    assert call(conn, resume_id, "running", from_statuses=("suspended",))
    assert call(conn, resume_id, "completed", from_statuses=("running",),
                ended_at=_iso())
    tracker.track(resume_id, round_no, kind="suspend_resume", terminal=True)
    tracker.checks["suspend_resume"] += 1

    # --- 4. cancel wins (CAS), then forbidden post-cancel transitions --
    cancel_ids = []
    for index in range(2):
        run_id = ids.next()
        _insert_created(conn, run_id, f"{role_base}-cancel-{index}")
        assert call(conn, run_id, "running", from_statuses=("created",))
        assert call(conn, run_id, "abandoned", from_statuses=active,
                    ended_at=_iso())
        tracker.track(run_id, round_no, kind="cancel", terminal=True)
        cancel_ids.append(run_id)
        # Concurrency guard: a submit/projection racing after cancel must lose.
        if call(conn, run_id, "submitted", from_statuses=active):
            tracker.anomaly("cancel_revived", run_id,
                            "submit CAS revived a cancelled run")
        if _status(conn, run_id) != "abandoned":
            tracker.anomaly("cancel_revived", run_id,
                            "cancelled run left abandoned state")
        tracker.checks["cancel"] += 1

    # --- 5. reconcile: report -> state changes -> repair ----------------
    reconcile_ids = []
    complete_after_report = set()
    waiting_after_report = set()
    stale_after_report = set()
    for index in range(4):
        run_id = ids.next()
        _insert_created(conn, run_id, f"{role_base}-reconcile-{index}",
                        started_ago=48 * 3600)
        assert call(conn, run_id, "running", from_statuses=("created",))
        conn.execute("UPDATE runs SET started_at=? WHERE id=?",
                     (_iso(48 * 3600), run_id))
        conn.commit()
        reconcile_ids.append(run_id)
        if index == 0:
            complete_after_report.add(run_id)
        elif index == 1:
            waiting_after_report.add(run_id)
        else:
            stale_after_report.add(run_id)

    waiting_id = ids.next()
    _insert_created(conn, waiting_id, f"{role_base}-reconcile-wait",
                    started_ago=48 * 3600)
    assert call(conn, waiting_id, "suspended", from_statuses=("created",),
                suspend_kind=WAITING_HUMAN)
    conn.execute("UPDATE runs SET started_at=? WHERE id=?",
                 (_iso(48 * 3600), waiting_id))
    conn.commit()
    reconcile_ids.append(waiting_id)
    stale_after_report.add(waiting_id)

    snapshot = reconcile.report(conn, include_waiting_human=True)
    mine = {row["run_id"] for row in snapshot["stale_runs"]}
    if not set(reconcile_ids).issubset(mine):
        tracker.anomaly("reconcile_report", ",".join(reconcile_ids),
                        "seeded stale runs missing from reconcile report")
    filtered = dict(snapshot)
    filtered["stale_runs"] = [
        row for row in snapshot["stale_runs"] if row["run_id"] in reconcile_ids]
    filtered["counts"] = dict(snapshot["counts"])
    filtered["counts"]["stale_runs"] = len(filtered["stale_runs"])

    # Rows change between report and repair: the completed run must be skipped,
    # the waiting_human run must be preserved without explicit confirmation.
    for run_id in complete_after_report:
        assert call(conn, run_id, "completed", from_statuses=("running",),
                    ended_at=_iso())
    for run_id in waiting_after_report:
        assert call(conn, run_id, "suspended", from_statuses=("running",),
                    suspend_kind=WAITING_HUMAN)

    repaired = reconcile.repair(conn, "stale_runs", snapshot=filtered)
    expected_abandon = len(stale_after_report) - 1  # waiting_human excluded
    if int(repaired.get("changed") or 0) != expected_abandon:
        tracker.anomaly(
            "reconcile_count", f"round-{round_no}",
            f"repair changed={repaired.get('changed')} expected={expected_abandon}")
    for run_id in complete_after_report:
        if _status(conn, run_id) != "completed":
            tracker.anomaly("reconcile_overwrote", run_id,
                            "completed-after-report run was overwritten")
        else:
            tracker.checks["reconcile_skipped_completed"] += 1
        tracker.track(run_id, round_no, kind="reconcile_completed", terminal=True)
    for run_id in stale_after_report - {waiting_id}:
        if _status(conn, run_id) != "abandoned":
            tracker.anomaly("reconcile_repair", run_id,
                            "stale run was not repaired to abandoned")
        else:
            tracker.checks["reconcile_repaired"] += 1
        tracker.track(run_id, round_no, kind="reconcile_abandoned", terminal=True)
    for run_id in waiting_after_report | {waiting_id}:
        if _status(conn, run_id) != "suspended":
            tracker.anomaly("reconcile_waiting", run_id,
                            "waiting_human run was repaired")
        else:
            tracker.checks["reconcile_waiting_human_preserved"] += 1
        tracker.track(run_id, round_no, kind="reconcile_waiting", waiting=True)

    # --- 6. terminal seeds + forbidden revival -------------------------
    for status in TERMINAL:
        run_id = ids.next()
        _insert_created(conn, run_id, f"{role_base}-terminal-{status}")
        assert call(conn, run_id, status, ended_at=_iso())
        tracker.track(run_id, round_no, kind=f"terminal_{status}", terminal=True)
        tracker.checks["terminal_seeded"] += 1
        # CAS guard: terminal -> active must never succeed.
        tracker.checks["terminal_revival_attempts"] += 1
        if call(conn, run_id, "running", from_statuses=active):
            tracker.anomaly("forbidden_transition", run_id,
                            "terminal run was revived to running")
        if _status(conn, run_id) != status:
            tracker.anomaly("forbidden_transition", run_id,
                            f"terminal run left {status!r}")

    # --- 7. dedicated waiting_human run --------------------------------
    human_id = ids.next()
    _insert_created(conn, human_id, f"{role_base}-human")
    assert call(conn, human_id, "suspended", from_statuses=("created",),
                suspend_kind=WAITING_HUMAN)
    tracker.track(human_id, round_no, kind="waiting_human", waiting=True)

    # --- drive real scheduler ticks ------------------------------------
    sched.tick_once()
    row = _row(conn, skip_id)
    if row is None or row["status"] != "suspended":
        tracker.anomaly("busy_skip", skip_id,
                        "restart run resumed while its role was busy "
                        "(same-role serialization breach)")
    # Role becomes free; the previously skipped run must recover now.
    assert call(conn, busy_id, "completed", from_statuses=("running",),
                ended_at=_iso())
    for _ in range(args.ticks_per_round - 1):
        sched.tick_once()

    # --- post-tick assertions ------------------------------------------
    for run_id in cancel_ids:
        if _status(conn, run_id) != "abandoned":
            tracker.anomaly("cancel_revived", run_id,
                            "cancel did not survive scheduler ticks")
    for run_id in complete_after_report:
        if _status(conn, run_id) != "completed":
            tracker.anomaly("reconcile_overwrote", run_id,
                            "completed run changed after repair + ticks")
    if _status(conn, human_id) != "suspended":
        tracker.anomaly("waiting_left", human_id,
                        "waiting_human run left suspended after ticks")

    tracker.audit(conn)


def _delete_db_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    workdir = (Path(args.workdir).expanduser() if args.workdir
               else Path(tempfile.mkdtemp(prefix="anvil-soak-")))
    workdir.mkdir(parents=True, exist_ok=True)
    db_path = _prepare_env(workdir)
    _delete_db_files(db_path)

    # Import after the environment is pinned so config paths are isolated.
    from anvil import run_status  # noqa: F401  (contract sanity check)
    from anvil.db import connect, open_conn
    from anvil.scheduler import Scheduler
    from anvil.services import reconcile
    from anvil.services import runs as runs_service
    from anvil.util import now_iso

    logging.getLogger().setLevel(logging.CRITICAL)
    logging.getLogger("anvil").setLevel(logging.CRITICAL)

    if args.seed_runs > 0:
        from scripts.benchmarks.seed import build_seed_db
        steps = args.seed_steps or args.seed_runs * 5
        build_seed_db(db_path, runs=args.seed_runs, steps=steps, force=True)
    else:
        connect(str(db_path)).close()

    conn = connect(str(db_path))
    try:
        orchestrator = SoakOrchestrator(open_conn, runs_service, now_iso)
        sched = Scheduler(str(db_path), orchestrator)
        tracker = Tracker()
        ids = RoundIds(f"soak-{uuid.uuid4().hex[:8]}")

        started = time.monotonic()
        deadline = started + max(0.0, args.minutes) * 60.0
        last_report = started
        round_no = 0
        while True:
            if args.max_rounds > 0 and round_no >= args.max_rounds:
                break
            if args.minutes > 0 and time.monotonic() >= deadline:
                break
            round_no += 1
            _run_round(conn, tracker, sched, runs_service, reconcile,
                       ids, round_no, args)
            if args.retain_rounds > 0 and round_no % max(1, args.retain_rounds // 3) == 0:
                tracker.prune(conn, round_no, args.retain_rounds)
            now = time.monotonic()
            if now - last_report >= args.report_every:
                last_report = now
                elapsed_min = (now - started) / 60.0
                print(
                    f"[soak] {elapsed_min:6.1f}m rounds={round_no} "
                    f"ticks={round_no * args.ticks_per_round} "
                    f"tracked={len(tracker.runs)} stuck={len(tracker.stuck)} "
                    f"revived={len(tracker.revived)} "
                    f"anomalies={len(tracker.hard_anomalies)}",
                    flush=True)
            remaining = deadline - time.monotonic()
            if args.interval > 0 and remaining > 0:
                time.sleep(min(args.interval, remaining))

        tracker.audit(conn)
        elapsed_seconds = time.monotonic() - started
        hard = list(tracker.hard_anomalies.values())
        failed = bool(tracker.stuck or tracker.revived or hard)
        report = {
            "gate": "P0 soak (#149)",
            "workdir": str(workdir),
            "db_path": str(db_path),
            "minutes_requested": args.minutes,
            "minutes_actual": round(elapsed_seconds / 60.0, 3),
            "ticks_per_round": args.ticks_per_round,
            "seed_runs": args.seed_runs,
            "rounds": round_no,
            "scheduler_ticks": round_no * args.ticks_per_round,
            "orchestrator_events": len(orchestrator.events),
            "orchestrator_errors": orchestrator.errors,
            "tracked_runs": len(tracker.runs),
            "checks": tracker.checks,
            "stuck_suspended_count": len(tracker.stuck),
            "stuck_suspended": sorted(tracker.stuck)[:50],
            "revived_terminal_count": len(tracker.revived),
            "revived_terminal": sorted(tracker.revived)[:50],
            "exhausted_suspended_count": len(tracker.exhausted),
            "hard_anomaly_count": len(hard),
            "hard_anomalies": hard[:50],
            "passed": not failed,
        }
        if args.output:
            Path(args.output).write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
        if not failed and not args.keep and not args.workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        return 0 if not failed else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
