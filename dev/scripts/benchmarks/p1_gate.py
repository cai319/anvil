#!/usr/bin/env python3
"""v1.70 P1 exit-gate runner (#163).

Composes the existing M0 harnesses into one archived JSON report and adds the
one measurement they lack: **idle CPU** at the production scheduler cadence.

It changes no product behaviour; it only drives existing seams:

* ``seed.py``   - deterministic 200 runs / 1k steps seed database;
* ``timing.py`` - scheduler tick / read API / wake delivery p95 + gates;
* ``soak.py``   - optional P0 chaos/soak in a subprocess (isolated workdir);
* direct ``Scheduler.tick_once`` loop on a seed-DB copy at
  ``ANVIL_SCHEDULER_INTERVAL`` - idle CPU as a percentage of one core.

Why a direct scheduler loop for idle CPU: the repo has no long-lived server
process seam that can be sampled from a script without binding a port and
faking auth/role homes. The plan (§2.3) allows this fallback: measure the
scheduler tick loop with no work on the seeded DB. The seed DB has no live
processes, expired leases or ``system_restart`` runs, so ticks do not spawn or
revive anything and the loop is genuinely idle.

Frontend first-load and SSE->UI have no browser/DOM seam in this repo. They are
recorded as **static/manual-only** with the exact helper to use; the gate does
not invent numbers for them.

Usage:
    cd dev
    python -m scripts.benchmarks.p1_gate \
        --output scripts/benchmarks/results/p1-gate.json \
        --samples 20 --warmup 2 --idle-seconds 90 --soak-minutes 5
"""
from __future__ import annotations

import argparse
import json
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from anvil import config, shutdown as shutdown_service
from anvil.scheduler import Scheduler

from . import seed as seed_mod
from . import timing as timing_mod

DEV_ROOT = Path(__file__).resolve().parents[2]

# Acceptance thresholds from docs/v1.70-optimization-plan.md §2.3.
IDLE_CPU_THRESHOLD_PCT = 1.0
FRONTEND_FIRST_LOAD_MS = 1500.0
FRONTEND_SSE_TO_UI_MS = 500.0

# Human ruling for #163: "idle CPU" means no active/running runs. The seed DB
# keeps 60 running-status workflows purely to stress the tick, so it is
# terminalized before sampling. Row counts are preserved; only statuses change.
IDLE_RULING = (
    "idle CPU = no active/running runs (human ruling for #163); the seed copy "
    "is terminalized (tasks/workflows/runs/steps -> terminal) before sampling")

# Statuses considered non-terminal and therefore "active" for the ruling.
_TERMINAL_TASKS = frozenset({"done", "closed"})
_TERMINAL_WORKFLOWS = frozenset({"done", "closed", "terminated"})
_TERMINAL_STEPS = frozenset({"approved", "skipped", "done"})
_TERMINAL_RUNS = frozenset({"completed", "abandoned", "failed", "canceled"})


def _copy_seed(source: str | Path, target: Path) -> Path:
    for suffix in ("", "-wal", "-shm"):
        src = Path(f"{source}{suffix}")
        if src.exists():
            shutil.copy2(src, f"{target}{suffix}")
    return target


def _make_idle_copy(source: str | Path, target: Path) -> dict[str, int]:
    """Copy the seed DB and terminalize every active row (human ruling #163).

    Row counts stay the same so query shape/cost is still representative; only
    non-terminal statuses are rewritten so the scheduler sees no active runs.
    """
    _copy_seed(source, target)
    conn = sqlite3.connect(str(target))
    try:
        tasks = conn.execute(
            "UPDATE tasks SET status='done' WHERE status NOT IN (?, ?)",
            tuple(_TERMINAL_TASKS)).rowcount
        workflows = conn.execute(
            "UPDATE workflows SET status='done' WHERE status NOT IN (?, ?, ?)",
            tuple(_TERMINAL_WORKFLOWS)).rowcount
        steps = conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE status NOT IN (?, ?, ?)",
            tuple(_TERMINAL_STEPS)).rowcount
        runs = conn.execute(
            "UPDATE runs SET status='completed', suspend_kind=NULL "
            "WHERE status NOT IN (?, ?, ?, ?)",
            tuple(_TERMINAL_RUNS)).rowcount
        active_runs = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE status NOT IN (?, ?, ?, ?)",
            tuple(_TERMINAL_RUNS)).fetchone()[0]
        running_workflows = conn.execute(
            "SELECT COUNT(*) FROM workflows WHERE status='running'").fetchone()[0]
        running_steps = conn.execute(
            "SELECT COUNT(*) FROM workflow_steps WHERE status='running'").fetchone()[0]
        conn.commit()
    finally:
        conn.close()
    return {
        "tasks_terminalized": tasks,
        "workflows_terminalized": workflows,
        "steps_terminalized": steps,
        "runs_terminalized": runs,
        "active_runs_remaining": active_runs,
        "running_workflows_remaining": running_workflows,
        "running_steps_remaining": running_steps,
    }


def measure_idle_cpu(seed_db: str | Path, *, seconds: float = 90.0,
                     interval: float | None = None) -> dict:
    """Average CPU of one idle scheduler thread over ``seconds`` wall time.

    The scheduler is driven at the production cadence (``tick_once`` then wait
    ``interval``), mirroring ``Scheduler._run`` without the logging thread
    wrapper. CPU time is ``time.process_time()`` (user+sys for this process);
    with no other threads running, that is the scheduler's share of one core.
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    # Creating an ASGI app + TestClient (as the read-API benchmark does) leaves
    # the process-level shutdown flag set, and tick_once() returns immediately
    # while it is set. Clear it so an in-process call still measures real work;
    # the gate normally runs this in a fresh subprocess for isolation.
    shutdown_service.reset_shutdown()
    tick_interval = float(
        interval if interval is not None else config.SCHEDULER_INTERVAL)
    with tempfile.TemporaryDirectory(prefix="anvil-p1-idle-") as tmp:
        copy_path = Path(tmp) / "idle.db"
        terminalized = _make_idle_copy(seed_db, copy_path)
        sched = Scheduler(str(copy_path), timing_mod._BenchOrchestrator(),
                          interval=tick_interval)
        with patch.object(config, "BACKUP_ENABLED", False):
            # Warm-up tick: populates connections/caches, excluded from the mean.
            sched.tick_once()
            cpu_start = time.process_time()
            wall_start = time.perf_counter()
            deadline = wall_start + seconds
            measured_ticks = 0
            tick_seconds = 0.0
            tick_ms: list[float] = []
            tick_cpu_ms: list[float] = []
            while True:
                now = time.perf_counter()
                if now >= deadline:
                    break
                tick_started = time.perf_counter()
                tick_cpu_started = time.process_time()
                sched.tick_once()
                tick_seconds += time.perf_counter() - tick_started
                tick_ms.append((time.perf_counter() - tick_started) * 1000.0)
                tick_cpu_ms.append(
                    (time.process_time() - tick_cpu_started) * 1000.0)
                measured_ticks += 1
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                time.sleep(min(tick_interval, remaining))
            wall = time.perf_counter() - wall_start
            cpu = time.process_time() - cpu_start
    percent = (cpu / wall * 100.0) if wall > 0 else 0.0
    return {
        "method": (
            "direct Scheduler.tick_once loop at production interval on a "
            "terminalized seed-DB copy (no active/running runs); "
            "time.process_time drive loop"),
        "ruling": IDLE_RULING,
        "terminalized": terminalized,
        "interval_s": tick_interval,
        "duration_s": round(wall, 3),
        "measured_ticks": measured_ticks,
        "avg_tick_ms": (
            tick_seconds / measured_ticks * 1000.0) if measured_ticks else 0.0,
        "tick_ms": timing_mod.summarize(tick_ms),
        "tick_cpu_ms": timing_mod.summarize(tick_cpu_ms),
        "cpu_seconds": round(cpu, 6),
        "cpu_percent_single_core": round(percent, 4),
        "threshold_percent": IDLE_CPU_THRESHOLD_PCT,
        "pass": percent < IDLE_CPU_THRESHOLD_PCT,
    }


def idle_cpu_subprocess(seed_db: str | Path, seconds: float) -> dict:
    """Measure idle CPU in a fresh interpreter.

    Isolation matters: importing ``anvil.main`` / creating a ``TestClient``
    (which the read-API benchmark does) sets the process-level shutdown flag
    and leaves framework threads behind, both of which would corrupt an
    in-process idle measurement. A child process starts clean.
    """
    command = [
        sys.executable, "-m", "scripts.benchmarks.p1_gate",
        "--idle-only", "--seed-db", str(seed_db),
        "--idle-seconds", str(seconds),
    ]
    completed = subprocess.run(
        command, cwd=str(DEV_ROOT), capture_output=True, text=True)
    if not completed.stdout.strip():
        raise RuntimeError(
            "idle CPU subprocess produced no output: "
            f"rc={completed.returncode} stderr={completed.stderr[-2000:]}")
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "idle CPU subprocess output was not JSON: "
            f"rc={completed.returncode} stdout={completed.stdout[:500]!r} "
            f"stderr={completed.stderr[-2000:]}") from exc
    report["isolated_subprocess"] = True
    return report


def run_soak(minutes: float, output: Path) -> dict:
    """Run ``scripts.benchmarks.soak`` in a subprocess and load its JSON."""
    command = [
        sys.executable, "-m", "scripts.benchmarks.soak",
        "--minutes", str(minutes),
        "--output", str(output),
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        command, cwd=str(DEV_ROOT), capture_output=True, text=True)
    report: dict = {}
    if output.exists():
        report = json.loads(output.read_text(encoding="utf-8"))
    return {
        "command": command,
        "returncode": completed.returncode,
        "report": report,
        "stderr_tail": completed.stderr[-2000:],
        "pass": bool(report.get("passed")) and completed.returncode == 0,
    }


def frontend_evidence() -> dict:
    """Static/manual-only frontend evidence; no numbers are fabricated."""
    return {
        "first_load": {
            "threshold_ms": FRONTEND_FIRST_LOAD_MS,
            "measured": False,
            "status": "manual-only",
            "why": "no browser/DOM seam in repo (vitest runs in node, no jsdom)",
            "how": (
                "dev build; in the browser console after first render run "
                "__anvilPerf.markFirstLoadReady(); __anvilPerf.stats() -> "
                "firstLoadMs"),
            "seam": "frontend/src/shared/api/requestTiming.ts",
        },
        "sse_to_ui": {
            "threshold_ms": FRONTEND_SSE_TO_UI_MS,
            "measured": False,
            "status": "manual-only",
            "why": "no browser/DOM seam; SSE handler is React state plumbing",
            "how": (
                "GET /api/v1/events/stats exposes subscribers/queue_depth/"
                "dropped/coalesced/published; combine with __anvilPerf stats "
                "around a published event to time event->visible update"),
            "seam": "backend/anvil/api/events.py (/events/stats)",
        },
        "request_count": {
            "measured": False,
            "status": "static",
            "how": (
                "taskRefreshPlan.buildTaskRefreshPlan(tab) decides which of 8 "
                "data sources refresh per tab; terminal tasks stop polling "
                "(refreshCadence). Counts are covered by vitest pure tests, "
                "not a browser run"),
            "seam": "frontend/src/features/tasks/model/taskRefreshPlan.ts",
        },
    }


def _criterion(value: float | None, threshold: float, *,
               measured: bool = True) -> dict:
    return {
        "measured": measured,
        "value": value if measured else None,
        "threshold": threshold,
        "pass": (value < threshold) if (measured and value is not None) else None,
    }


def run_gate(*, seed_db: str | Path, samples: int = 20, warmup: int = 2,
             idle_seconds: float = 90.0, soak_minutes: float | None = None,
             soak_output: Path | None = None,
             workdir: str | Path | None = None) -> dict:
    seed_path = Path(seed_db)
    counts = seed_mod.table_counts(seed_path)
    timing_report = timing_mod.run_benchmarks(
        seed_path, samples=samples, warmup=warmup, workdir=workdir)
    idle = idle_cpu_subprocess(seed_path, idle_seconds)
    soak = None
    if soak_minutes is not None:
        soak = run_soak(soak_minutes, soak_output or (Path(tempfile.gettempdir())
                                                      / "anvil-p1-soak.json"))
    frontend = frontend_evidence()

    criteria = {
        "scheduler_tick_p95_ms": _criterion(
            timing_report["scheduler_tick"]["tick"]["p95_ms"],
            timing_mod.THRESHOLDS["scheduler_tick_p95_ms"]),
        "read_api_p95_ms": _criterion(
            timing_report["read_apis"]["overall"]["p95_ms"],
            timing_mod.THRESHOLDS["read_api_p95_ms"]),
        "wake_delivery_p95_ms": _criterion(
            timing_report["wake_delivery"]["wake_delivery"]["p95_ms"],
            timing_mod.THRESHOLDS["wake_delivery_p95_ms"]),
        "idle_cpu_percent": _criterion(
            idle["cpu_percent_single_core"], IDLE_CPU_THRESHOLD_PCT),
        "frontend_first_load_ms": _criterion(
            None, FRONTEND_FIRST_LOAD_MS, measured=False),
        "frontend_sse_to_ui_ms": _criterion(
            None, FRONTEND_SSE_TO_UI_MS, measured=False),
        # Request count is validated by pure vitest tests, not a browser run;
        # keep it in the criteria list but explicitly not measured.
        "frontend_request_count": {
            "measured": False,
            "value": None,
            "threshold": None,
            "pass": None,
            "status": "static",
        },
    }
    if soak is not None:
        report = soak["report"] or {}
        criteria["p0_regression"] = {
            "measured": True,
            "stuck_suspended_count": report.get("stuck_suspended_count"),
            "revived_terminal_count": report.get("revived_terminal_count"),
            "hard_anomaly_count": report.get("hard_anomaly_count"),
            "pass": soak["pass"],
        }
    measured = [c for c in criteria.values() if c.get("measured")]
    measured_keys = sorted(
        key for key, value in criteria.items() if value.get("measured"))
    manual_pending_keys = sorted(
        key for key, value in criteria.items() if not value.get("measured"))
    evidence_key = {
        "frontend_first_load_ms": "first_load",
        "frontend_sse_to_ui_ms": "sse_to_ui",
        "frontend_request_count": "request_count",
    }
    manual_pending = {
        key: {
            "measured": False,
            "status": (
                "static" if key == "frontend_request_count"
                else "manual-only"),
            "evidence": frontend.get(evidence_key.get(key, ""), {}),
        }
        for key in manual_pending_keys
    }
    return {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "samples": samples,
            "warmup": warmup,
            "idle_seconds": idle_seconds,
            "soak_minutes": soak_minutes,
            "seed": {
                "db_path": str(seed_path),
                "digest": seed_mod.content_digest(seed_path),
                "counts": counts,
            },
        },
        "criteria": criteria,
        "timing": timing_report,
        "idle_cpu": idle,
        "soak": soak,
        "frontend": frontend,
        "manual_pending": manual_pending,
        "gate": {
            # Only the measured criteria (timing, idle CPU, optional P0 soak)
            # contribute. Frontend first-load / SSE->UI are manual-only and
            # request counts are static vitest coverage, so they are listed
            # separately and never counted as a pass.
            "measured_all_pass": all(c["pass"] for c in measured),
            "measured_criteria": measured_keys,
            "manual_pending_criteria": manual_pending_keys,
            "manual_pending_excluded_from_pass": True,
            "frontend_manual_only": True,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the v1.70 P1 exit gate (#163).")
    parser.add_argument("--seed-db", type=Path,
                        help="seed database; generated under --seed-output if absent")
    parser.add_argument("--seed-output", type=Path,
                        default=Path(tempfile.gettempdir()) / "anvil-p1-seed.db")
    parser.add_argument("--runs", type=int, default=seed_mod.DEFAULT_RUNS)
    parser.add_argument("--steps", type=int, default=seed_mod.DEFAULT_STEPS)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--idle-seconds", type=float, default=90.0,
                        help="idle CPU sampling window (>=60 recommended)")
    parser.add_argument("--soak-minutes", type=float, default=None,
                        help="run the P0 soak for this many minutes")
    parser.add_argument("--soak-output", type=Path, default=None)
    parser.add_argument("--workdir", type=Path, default=None,
                        help="keep per-sample DB copies for debugging")
    parser.add_argument("--output", type=Path,
                        help="write the JSON gate report here (default: stdout)")
    parser.add_argument("--idle-only", action="store_true",
                        help="(internal) only measure idle CPU and print its JSON")
    args = parser.parse_args(argv)

    if args.idle_only:
        if args.seed_db is None:
            parser.error("--idle-only requires --seed-db")
        idle = measure_idle_cpu(args.seed_db, seconds=args.idle_seconds)
        print(json.dumps(idle, sort_keys=True))
        return 0 if idle["pass"] else 1

    seed_path = args.seed_db
    if seed_path is None:
        seed_path = args.seed_output
        seed_mod.build_seed_db(seed_path, runs=args.runs, steps=args.steps,
                               force=True)

    report = run_gate(
        seed_db=seed_path, samples=args.samples, warmup=args.warmup,
        idle_seconds=args.idle_seconds, soak_minutes=args.soak_minutes,
        soak_output=args.soak_output, workdir=args.workdir)
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
        print(f"wrote P1 gate report: {args.output}")
    else:
        print(encoded)
    return 0 if report["gate"]["measured_all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
