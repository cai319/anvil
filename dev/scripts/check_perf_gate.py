#!/usr/bin/env python3
"""#492: fixed performance/soak CI gate with committed baselines.

Runs four deterministic gates against the checked-in baselines listed in
``dev/contracts/perf_soak_gate.json``:

* ``v18x_perf`` — 200-Slice Context Packet/session fixture budgets + isolation;
* ``execution`` — scheduler tick/context/read-API/audit baseline comparison;
* ``slo`` — #491 SLO baseline comparison and alerts;
* ``soak`` — short deterministic restart/resume/cancel/reconcile soak rounds
  requiring zero stuck/revived/anomaly outcomes.

Usage (from repo root or dev/)::

    python dev/scripts/check_perf_gate.py
    python dev/scripts/check_perf_gate.py --validate-only
    python dev/scripts/check_perf_gate.py --write-baseline
    python dev/scripts/check_perf_gate.py --output /tmp/perf-soak-gate.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
if str(DEV_ROOT) not in sys.path:
    sys.path.insert(0, str(DEV_ROOT))

MANIFEST_PATH = DEV_ROOT / "contracts" / "perf_soak_gate.json"
BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "baselines" / "quality-gate.json"
)

REQUIRED_SOURCES = ("execution", "slo", "historical", "p1_gate")


def load_manifest(path: Path | str | None = None) -> dict:
    target = Path(path) if path else MANIFEST_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _resolve(path: str | Path, dev_root: Path = DEV_ROOT) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else dev_root / candidate


def load_baseline(path: Path | str | None = None) -> dict:
    target = Path(path) if path else BASELINE_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_seed_digest(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    seed = (data.get("meta") or {}).get("seed") or {}
    return seed.get("digest")


def validate_sources(manifest: dict, baseline: dict, *,
                     dev_root: Path = DEV_ROOT) -> list[str]:
    errors: list[str] = []
    sources = baseline.get("sources") or {}
    for name, rel in (manifest.get("source_baselines") or {}).items():
        path = _resolve(rel, dev_root)
        if not path.is_file():
            errors.append(f"missing source baseline {name}: {rel}")
            continue
        entry = sources.get(name)
        if not isinstance(entry, dict):
            errors.append(f"quality baseline missing source entry: {name}")
            continue
        actual_hash = _sha256(path)
        if entry.get("sha256") != actual_hash:
            errors.append(
                f"source baseline drift {name}: {rel} sha256 changed "
                "(refresh quality baseline via --write-baseline)")
        if "seed_digest" in entry:
            actual_seed = _source_seed_digest(path)
            if actual_seed != entry.get("seed_digest"):
                errors.append(
                    f"source baseline seed drift {name}: "
                    f"{actual_seed} != {entry.get('seed_digest')}")
    return errors


def validate_manifest(manifest: dict, *,
                      dev_root: Path = DEV_ROOT,
                      require_baseline: bool = True) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest must be a JSON object"]
    if manifest.get("version") != 1:
        errors.append("manifest version must be 1")
    if manifest.get("ticket") != 492:
        errors.append("manifest ticket must be 492")
    sources_cfg = manifest.get("source_baselines")
    if not isinstance(sources_cfg, dict):
        errors.append("manifest source_baselines must be an object")
        sources_cfg = {}
    for name in REQUIRED_SOURCES:
        if name not in sources_cfg:
            errors.append(f"manifest missing source baseline: {name}")
        elif not _resolve(sources_cfg[name], dev_root).is_file():
            errors.append(
                f"missing source baseline file {name}: {sources_cfg[name]}")
    perf = manifest.get("perf") or {}
    for section in ("execution", "slo"):
        cfg = perf.get(section)
        if not isinstance(cfg, dict):
            errors.append(f"perf.{section} missing")
            continue
        for field in ("runs", "steps", "samples"):
            if not isinstance(cfg.get(field), int) or cfg[field] < 1:
                errors.append(f"perf.{section}.{field} must be a positive int")
        if not isinstance(cfg.get("warmup"), int) or cfg["warmup"] < 0:
            errors.append(f"perf.{section}.warmup must be a non-negative int")
        if not isinstance(cfg.get("tolerance"), (int, float)) or cfg["tolerance"] < 0:
            errors.append(f"perf.{section}.tolerance must be >= 0")
    v18x = perf.get("v18x_perf") or {}
    budgets = v18x.get("budgets_ms")
    if not isinstance(budgets, dict) or not budgets:
        errors.append("perf.v18x_perf.budgets_ms must be a non-empty object")
    else:
        for name, value in budgets.items():
            if not name.endswith("_p95_ms"):
                errors.append(f"v18x budget key must end with _p95_ms: {name}")
            if not isinstance(value, (int, float)) or value <= 0:
                errors.append(f"v18x budget {name} must be a positive number")
    for field in ("cycles", "repeats"):
        if not isinstance(v18x.get(field), int) or v18x[field] < 1:
            errors.append(f"perf.v18x_perf.{field} must be a positive int")
    soak = manifest.get("soak") or {}
    if not isinstance(soak.get("rounds"), int) or soak["rounds"] < 1:
        errors.append("soak.rounds must be >= 1")
    if not isinstance(soak.get("ticks_per_round"), int) or \
            soak["ticks_per_round"] < 2:
        errors.append("soak.ticks_per_round must be >= 2")
    if not isinstance(soak.get("interval"), (int, float)) or soak["interval"] < 0:
        errors.append("soak.interval must be >= 0")

    if require_baseline:
        baseline_rel = manifest.get("baseline")
        if not baseline_rel:
            errors.append("manifest baseline path is required")
        else:
            baseline_path = _resolve(baseline_rel, dev_root)
            if not baseline_path.is_file():
                errors.append(f"missing quality baseline: {baseline_rel}")
            else:
                try:
                    baseline = json.loads(
                        baseline_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f"invalid quality baseline: {exc}")
                    baseline = None
                if baseline is not None:
                    if (baseline.get("meta") or {}).get("ticket") != 492:
                        errors.append(
                            "quality baseline meta.ticket must be 492")
                    recorded = baseline.get("recorded") or {}
                    for key in ("execution", "slo", "v18x", "soak"):
                        if key not in recorded:
                            errors.append(
                                f"quality baseline missing recorded.{key}")
                    errors.extend(validate_sources(
                        manifest, baseline, dev_root=dev_root))
    return errors


# ---------------------------------------------------------------------------
# Report extraction / evaluation
# ---------------------------------------------------------------------------


def _metric(report: dict, path: tuple[str, str, str]):
    current = report
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def extract_execution_recorded(report: dict) -> dict:
    from scripts.benchmarks import execution_baseline as eb

    recorded: dict = {
        "meta": {"seed": dict((report.get("meta") or {}).get("seed") or {})},
        "invariant_audit": {
            "ok": bool((report.get("invariant_audit") or {}).get("ok")),
            "total": int((report.get("invariant_audit") or {}).get("total") or 0),
        },
    }
    for section, sub, metric in eb.COMPARE_METRICS:
        value = _metric(report, (section, sub, metric))
        if value is not None:
            recorded.setdefault(section, {}).setdefault(sub, {})[metric] = value
    return recorded


def extract_slo_recorded(report: dict) -> dict:
    return {
        "metrics": dict(report.get("metrics") or {}),
        "thresholds": dict(report.get("thresholds") or {}),
        "alerts": list(report.get("alerts") or []),
    }


def extract_v18x_recorded(report: dict) -> dict:
    metrics = {
        name: {"p95_ms": float(summary.get("p95_ms") or 0.0)}
        for name, summary in (report.get("metrics") or {}).items()
    }
    isolation = report.get("isolation") or {}
    recorded = {
        "metrics": metrics,
        "isolation": {
            "leaks": int(isolation.get("leaks") or 0),
            "slices_checked": int(isolation.get("slices_checked") or 0),
        },
    }
    context = report.get("context_packet") or {}
    if context:
        profile = context.get("metrics") or {}

        def _mean(name: str) -> dict:
            summary = profile.get(name) or {}
            value = summary.get("mean")
            if value is None:
                value = summary.get("mean_ms")
            return {"mean": float(value or 0.0)}

        recorded["context_packet"] = {
            "baseline": dict(context.get("baseline") or {}),
            "targets": dict(context.get("targets") or {}),
            "comparison": dict(context.get("comparison") or {}),
            "gate": dict(context.get("gate") or {}),
            "metrics": {
                name: _mean(name)
                for name in ("packet_chars", "packet_tokens",
                             "assembly_queries")
            },
            "cold_packet_p95_ms": context.get("cold_packet_p95_ms"),
        }
    return recorded


def extract_soak_recorded(report: dict) -> dict:
    return {
        "rounds": int(report.get("rounds") or 0),
        "ticks_per_round": int(report.get("ticks_per_round") or 0),
        "scheduler_ticks": int(report.get("scheduler_ticks") or 0),
        "stuck_suspended_count": int(report.get("stuck_suspended_count") or 0),
        "revived_terminal_count": int(report.get("revived_terminal_count") or 0),
        "hard_anomaly_count": int(report.get("hard_anomaly_count") or 0),
        "orchestrator_errors": int(report.get("orchestrator_errors") or 0),
        "passed": bool(report.get("passed")),
    }


def _evaluate_v18x(report: dict, manifest: dict) -> list[str]:
    failures: list[str] = []
    config = manifest["perf"]["v18x_perf"]
    budgets = config["budgets_ms"]
    metrics = report.get("metrics") or {}
    for budget_name, budget in budgets.items():
        metric = budget_name[: -len("_p95_ms")]
        summary = metrics.get(metric)
        value = None if not isinstance(summary, dict) else summary.get("p95_ms")
        if value is None:
            failures.append(f"v18x missing metric: {metric}")
            continue
        if float(value) > float(budget):
            failures.append(
                f"v18x {metric} p95 {float(value):.3f}ms exceeds budget "
                f"{float(budget):.3f}ms")
    gate = report.get("gate") or {}
    for key, ok in gate.items():
        if not ok:
            failures.append(f"v18x gate failed: {key}")
    context = report.get("context_packet") or {}
    for key, ok in (context.get("gate") or {}).items():
        if not ok:
            failures.append(f"v18x context_packet gate failed: {key}")
    isolation = report.get("isolation") or {}
    if "leaks" in isolation and int(isolation.get("leaks") or 0) != 0:
        failures.append(
            f"v18x isolation leaks={int(isolation.get('leaks') or 0)}")
    if gate.get("isolation") is False:
        failures.append("v18x isolation gate failed")
    return failures


def _evaluate_execution(report: dict, baseline: dict, manifest: dict,
                        tolerance: float) -> list[str]:
    from scripts.benchmarks import execution_baseline as eb

    failures: list[str] = []
    recorded = baseline["recorded"]["execution"]
    compared = eb.compare_baseline(
        report, recorded, tolerance=tolerance)
    for regression in compared.get("regressions") or []:
        failures.append(f"execution regression: {regression}")
    audit = report.get("invariant_audit") or {}
    if not audit.get("ok") or int(audit.get("total") or 0) != 0:
        failures.append(
            "execution invariant audit not clean: "
            f"ok={audit.get('ok')} total={audit.get('total')}")
    current_seed = ((report.get("meta") or {}).get("seed") or {}).get("digest")
    baseline_seed = ((recorded.get("meta") or {}).get("seed") or {}).get(
        "digest")
    if baseline_seed and current_seed != baseline_seed:
        failures.append(
            "execution seed fixture drift: "
            f"{current_seed} != {baseline_seed}")
    # Query counts are deterministic (not latency): catch N+1 regressions
    # independently of the broader latency tolerance used for CI runners.
    for path in (
            ("scheduler_tick", "queries", "mean"),
            ("context_assembly", "queries", "mean"),
            ("invariant_audit", "queries", "mean")):
        current = _metric(report, path)
        base = _metric(recorded, path)
        if current is None or base is None:
            continue
        if base > 0 and float(current) > float(base) * 1.25:
            failures.append(
                f"execution deterministic query regression: {'.'.join(path)} "
                f"{float(current):.1f} > {float(base):.1f} * 1.25")
    return failures


def _evaluate_slo(report: dict, baseline: dict, manifest: dict,
                  tolerance: float) -> list[str]:
    from scripts.benchmarks import slo_baseline as sl

    failures: list[str] = []
    recorded = baseline["recorded"]["slo"]
    compared = sl.compare_baseline(
        report, {"metrics": recorded.get("metrics") or {}},
        tolerance=tolerance)
    for regression in compared.get("regressions") or []:
        failures.append(f"slo regression: {regression}")
    current_metrics = report.get("metrics") or {}
    base_metrics = recorded.get("metrics") or {}
    for key in ("context_packet_avg_chars", "context_packet_avg_tokens"):
        current = current_metrics.get(key)
        base = base_metrics.get(key)
        if current is None or base is None:
            continue
        if base > 0 and abs(float(current) - float(base)) > float(base) * 0.25:
            failures.append(
                f"slo deterministic packet drift: {key} "
                f"{float(current):.1f} vs {float(base):.1f}")
    for alert in report.get("alerts") or []:
        if str(alert.get("severity") or "").lower() == "critical":
            failures.append(
                f"slo critical alert: {alert.get('code') or alert.get('kind')}")
    return failures


def _evaluate_soak(report: dict, manifest: dict) -> list[str]:
    failures: list[str] = []
    soak_cfg = manifest["soak"]
    if not report.get("passed"):
        failures.append("soak gate did not pass")
    for field in (
            "stuck_suspended_count", "revived_terminal_count",
            "hard_anomaly_count", "orchestrator_errors"):
        value = int(report.get(field) or 0)
        if value:
            failures.append(f"soak {field}={value}")
    rounds = int(report.get("rounds") or 0)
    if rounds < int(soak_cfg["rounds"]):
        failures.append(
            f"soak rounds={rounds} below required {soak_cfg['rounds']}")
    min_ticks = rounds * int(soak_cfg["ticks_per_round"])
    if int(report.get("scheduler_ticks") or 0) < min_ticks:
        failures.append(
            f"soak scheduler_ticks={report.get('scheduler_ticks')} "
            f"below required {min_ticks}")
    return failures


def evaluate_gate(reports: dict, baseline: dict, manifest: dict) -> dict:
    checks: dict[str, bool] = {}
    failures: list[str] = []

    v18x_failures = _evaluate_v18x(reports.get("v18x") or {}, manifest)
    checks["v18x"] = not v18x_failures
    failures.extend(v18x_failures)

    execution_failures = _evaluate_execution(
        reports.get("execution") or {}, baseline, manifest,
        float(manifest["perf"]["execution"]["tolerance"]))
    checks["execution"] = not execution_failures
    failures.extend(execution_failures)

    slo_failures = _evaluate_slo(
        reports.get("slo") or {}, baseline, manifest,
        float(manifest["perf"]["slo"]["tolerance"]))
    checks["slo"] = not slo_failures
    failures.extend(slo_failures)

    soak_failures = _evaluate_soak(reports.get("soak") or {}, manifest)
    checks["soak"] = not soak_failures
    failures.extend(soak_failures)

    return {"ok": not failures, "failures": failures, "checks": checks}


# ---------------------------------------------------------------------------
# Running the gates
# ---------------------------------------------------------------------------


def _python_bin() -> str:
    configured = os.environ.get("PYTHON")
    if configured:
        return configured
    local = DEV_ROOT / ".venv" / "bin" / "python"
    if local.is_file():
        return str(local)
    return sys.executable


# Benchmark subprocesses must never read the developer's live runtime data
# (for example untracked role MEMORY.md under ``data/agents/<role>/``), which
# changes deterministic packet size/token metrics between machines.
_ISOLATED_ENV_PATHS: tuple[tuple[str, str], ...] = (
    ("ANVIL_DATA_DIR", ""),
    ("ANVIL_AGENTS_DIR", "agents"),
    ("ANVIL_REPOS_DIR", "repos"),
    ("ANVIL_TASK_WORKSPACES_DIR", "task-workspaces"),
    ("ANVIL_KNOWLEDGE_REPOS_DIR", "knowledge-repos"),
    ("ANVIL_CHANNELS_DIR", "channels"),
    ("ANVIL_ROLE_EVAL_DIR", "eval"),
    ("ANVIL_RUNTIME_PROPOSALS_DIR", "runtime-proposals"),
    ("ANVIL_ROLE_IMPORTS_DIR", "imports"),
    ("ANVIL_SQLITE_PATH", "anvil.db"),
    ("ANVIL_GRAPH_DB_PATH", "anvil-graph.db"),
)


def _prepare_isolated_data_dir(data_root: Path) -> Path:
    root = Path(data_root)
    root.mkdir(parents=True, exist_ok=True)
    for _env_name, rel in _ISOLATED_ENV_PATHS:
        if not rel:
            continue
        target = root / rel
        if rel.endswith(".db"):
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target.mkdir(parents=True, exist_ok=True)
    return root


def _subprocess_env(data_root: Path | str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    pythonpath = f"{DEV_ROOT / 'backend'}:{DEV_ROOT / 'agentcli'}"
    if env.get("PYTHONPATH"):
        pythonpath += ":" + env["PYTHONPATH"]
    env["PYTHONPATH"] = pythonpath
    if data_root is None:
        data_root = tempfile.mkdtemp(prefix="anvil-perf-data-")
    root = _prepare_isolated_data_dir(Path(data_root))
    for env_name, rel in _ISOLATED_ENV_PATHS:
        target = root / rel if rel else root
        env[env_name] = str(target)
    return env


def _run_benchmark_module(python_bin: str, module: str, args: list[str],
                          output: Path, *, timeout: int = 300,
                          label: str = "benchmark") -> dict:
    cmd = [python_bin, "-m", module, *args, "--output", str(output)]
    data_root = output.parent / f"{module.rsplit('.', 1)[-1]}-data"
    proc = subprocess.run(
        cmd, cwd=str(DEV_ROOT), env=_subprocess_env(data_root),
        capture_output=True, text=True, timeout=timeout)
    if output.is_file():
        # A gate failure still writes its report; let evaluate_gate explain it.
        return json.loads(output.read_text(encoding="utf-8"))
    raise RuntimeError(
        f"{label} failed (exit {proc.returncode}): "
        f"{(proc.stderr or proc.stdout or '')[-1000:]}")


def _default_v18x_runner(*, workdir: Path, manifest: dict,
                         python_bin: str) -> dict:
    cfg = manifest["perf"]["v18x_perf"]
    return _run_benchmark_module(
        python_bin, "scripts.benchmarks.v18x_perf", [
            "--cycles", str(int(cfg["cycles"])),
            "--repeats", str(int(cfg["repeats"])),
            "--warmup", str(int(cfg["warmup"])),
            "--workdir", str(workdir / "v18x-files"),
        ], workdir / "v18x.json", label="v18x_perf")


def _default_execution_runner(*, workdir: Path, manifest: dict,
                              python_bin: str) -> dict:
    cfg = manifest["perf"]["execution"]
    return _run_benchmark_module(
        python_bin, "scripts.benchmarks.execution_baseline", [
            "--runs", str(int(cfg["runs"])),
            "--steps", str(int(cfg["steps"])),
            "--samples", str(int(cfg["samples"])),
            "--warmup", str(int(cfg["warmup"])),
            "--workdir", str(workdir / "execution-files"),
        ], workdir / "execution.json", label="execution baseline")


def _default_slo_runner(*, workdir: Path, manifest: dict,
                        python_bin: str) -> dict:
    cfg = manifest["perf"]["slo"]
    return _run_benchmark_module(
        python_bin, "scripts.benchmarks.slo_baseline", [
            "--runs", str(int(cfg["runs"])),
            "--steps", str(int(cfg["steps"])),
            "--samples", str(int(cfg["samples"])),
            "--warmup", str(int(cfg["warmup"])),
            "--workdir", str(workdir / "slo-files"),
        ], workdir / "slo.json", label="slo baseline")


def _default_soak_runner(*, workdir: Path, manifest: dict,
                         python_bin: str) -> dict:
    soak_cfg = manifest["soak"]
    output = workdir / "soak.json"
    cmd = [
        python_bin, "-m", "scripts.benchmarks.soak",
        "--minutes", "0",
        "--max-rounds", str(int(soak_cfg["rounds"])),
        "--ticks-per-round", str(int(soak_cfg["ticks_per_round"])),
        "--interval", str(soak_cfg["interval"]),
        "--output", str(output),
    ]
    proc = subprocess.run(
        cmd, cwd=str(DEV_ROOT), env=_subprocess_env(workdir / "soak-data"),
        capture_output=True, text=True, timeout=180)
    if output.is_file():
        return json.loads(output.read_text(encoding="utf-8"))
    raise RuntimeError(
        f"soak failed (exit {proc.returncode}): "
        f"{(proc.stderr or proc.stdout or '')[-1000:]}")


def run_gate(manifest: dict, baseline: dict, *,
             workdir: Path | str | None = None,
             python_bin: str | None = None,
             v18x_runner=None, execution_runner=None,
             slo_runner=None, soak_runner=None) -> dict:
    python_bin = python_bin or _python_bin()
    v18x_runner = v18x_runner or _default_v18x_runner
    execution_runner = execution_runner or _default_execution_runner
    slo_runner = slo_runner or _default_slo_runner
    soak_runner = soak_runner or _default_soak_runner
    if workdir is None:
        with tempfile.TemporaryDirectory(prefix="anvil-quality-gate-") as tmp:
            return run_gate(
                manifest, baseline, workdir=Path(tmp),
                python_bin=python_bin, v18x_runner=v18x_runner,
                execution_runner=execution_runner, slo_runner=slo_runner,
                soak_runner=soak_runner)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    reports = {
        "v18x": v18x_runner(
            workdir=workdir, manifest=manifest, python_bin=python_bin),
        "execution": execution_runner(
            workdir=workdir, manifest=manifest, python_bin=python_bin),
        "slo": slo_runner(
            workdir=workdir, manifest=manifest, python_bin=python_bin),
        "soak": soak_runner(
            workdir=workdir, manifest=manifest, python_bin=python_bin),
    }
    evaluation = evaluate_gate(reports, baseline, manifest)
    return {
        "ok": evaluation["ok"],
        "failures": evaluation["failures"],
        "checks": evaluation["checks"],
        "reports": reports,
    }


def build_baseline(manifest: dict, reports: dict, *,
                   dev_root: Path = DEV_ROOT) -> dict:
    sources: dict[str, dict] = {}
    source_reports: dict[str, dict] = {}
    for name, rel in (manifest.get("source_baselines") or {}).items():
        path = _resolve(rel, dev_root)
        entry = {"path": rel, "sha256": _sha256(path)}
        seed = _source_seed_digest(path)
        if seed:
            entry["seed_digest"] = seed
        sources[name] = entry
        try:
            source_reports[name] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    # Record committed source-baseline values (not one noisy local run) for
    # execution/SLO so comparisons are anchored to the reviewed snapshots.
    execution_recorded = extract_execution_recorded(
        source_reports.get("execution") or reports["execution"])
    slo_recorded = extract_slo_recorded(
        source_reports.get("slo") or reports["slo"])
    return {
        "meta": {
            "ticket": 492,
            "parent_spec": 467,
            "schema_version": 1,
            "generated_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "sources": sources,
        "recorded": {
            "execution": execution_recorded,
            "slo": slo_recorded,
            "v18x": extract_v18x_recorded(reports["v18x"]),
            "soak": extract_soak_recorded(reports["soak"]),
        },
    }


def _print_summary(result: dict) -> None:
    print("perf/soak gate: " + ("PASS" if result["ok"] else "FAIL"))
    for name, ok in result["checks"].items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    for failure in result["failures"]:
        print(f"  ! {failure}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the #492 fixed performance/soak gate.")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    baseline_path = args.baseline or _resolve(manifest.get("baseline") or BASELINE_PATH)
    if args.list:
        print(f"perf/soak gate manifest: {args.manifest}")
        print(f"quality baseline: {baseline_path}")
        for name, rel in (manifest.get("source_baselines") or {}).items():
            print(f"source {name}: {rel}")
        return 0

    if args.validate_only:
        errors = validate_manifest(manifest)
        if errors:
            for error in errors:
                print(f"perf/soak gate error: {error}", file=sys.stderr)
            return 2
        print(f"perf/soak gate manifest ok: {args.manifest}")
        return 0

    if args.write_baseline:
        errors = validate_manifest(manifest, require_baseline=False)
        if errors:
            for error in errors:
                print(f"perf/soak gate error: {error}", file=sys.stderr)
            return 2
        with tempfile.TemporaryDirectory(prefix="anvil-quality-baseline-") as tmp:
            reports = {
                "v18x": _default_v18x_runner(
                    workdir=Path(tmp), manifest=manifest, python_bin=_python_bin()),
                "execution": _default_execution_runner(
                    workdir=Path(tmp), manifest=manifest, python_bin=_python_bin()),
                "slo": _default_slo_runner(
                    workdir=Path(tmp), manifest=manifest, python_bin=_python_bin()),
                "soak": _default_soak_runner(
                    workdir=Path(tmp), manifest=manifest, python_bin=_python_bin()),
            }
        baseline = build_baseline(manifest, reports)
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", encoding="utf-8")
        print(f"wrote perf/soak baseline: {baseline_path}")
        return 0

    baseline = load_baseline(baseline_path)
    errors = validate_manifest(manifest) if args.baseline is None else []
    if args.baseline is not None:
        errors = validate_sources(manifest, baseline)
    if errors:
        for error in errors:
            print(f"perf/soak gate error: {error}", file=sys.stderr)
        return 2
    result = run_gate(
        manifest, baseline, workdir=args.workdir)
    if args.output:
        payload = {key: value for key, value in result.items()
                   if key != "reports"}
        payload["baseline"] = str(baseline_path)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_summary(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
