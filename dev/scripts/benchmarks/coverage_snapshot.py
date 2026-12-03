#!/usr/bin/env python3
"""Coverage snapshot / baseline comparison for the v1.70 M0 gate.

Requires the optional ``coverage`` package (``python -m pip install coverage``).
The snapshot is a small, diff-friendly JSON file: overall totals plus per-file
percentages. Baselines are saved explicitly with ``--save-baseline`` so a
regression run can be compared against a reviewed reference.

Usage:
    cd dev
    python -m scripts.benchmarks.coverage_snapshot \
        --targets tests/api tests/graph \
        --output /tmp/coverage.json --save-baseline
    python -m scripts.benchmarks.coverage_snapshot \
        --from-json /tmp/coverage.json --baseline baselines/coverage.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_BASELINE = Path(__file__).resolve().parent / "baselines" / "coverage.json"
DEFAULT_OUTPUT = Path("coverage-snapshot.json")


def coverage_available() -> bool:
    try:
        import coverage  # noqa: F401
    except ImportError:
        return False
    return True


def _round(value, digits: int = 2) -> float:
    return round(float(value), digits)


def _summary_into(raw: dict | None) -> dict:
    raw = raw or {}
    return {
        "percent_covered": _round(raw.get("percent_covered", 0.0)),
        "num_statements": int(raw.get("num_statements", 0) or 0),
        "missing_lines": int(raw.get("missing_lines", 0) or 0),
    }


def summarize_coverage(payload: dict) -> dict:
    """Reduce a ``coverage json`` payload to totals + per-file percentages."""
    files: dict[str, dict] = {}
    for path, entry in sorted((payload.get("files") or {}).items()):
        if not isinstance(entry, dict):
            continue
        files[path] = _summary_into(entry.get("summary"))
    return {
        "totals": _summary_into(payload.get("totals")),
        "files": files,
    }


def build_snapshot(payload: dict, *, command: str | None = None,
                   generated_at: str | None = None) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    snapshot = {
        "schema": SCHEMA_VERSION,
        "generated_at": generated_at,
        "command": command,
    }
    snapshot.update(summarize_coverage(payload))
    return snapshot


def compare_snapshots(current: dict, baseline: dict, *,
                      tolerance: float = 0.0) -> dict:
    """Return regressions vs ``baseline``; ``tolerance`` is percentage points."""
    current_totals = (current.get("totals") or {})
    baseline_totals = (baseline.get("totals") or {})
    overall_delta = _round(
        float(current_totals.get("percent_covered", 0.0))
        - float(baseline_totals.get("percent_covered", 0.0)))
    threshold = -(float(tolerance) + 1e-9)
    regressions: list[dict] = []
    baseline_files = baseline.get("files") or {}
    current_files = current.get("files") or {}
    for path, base in sorted(baseline_files.items()):
        if path not in current_files:
            regressions.append({
                "file": path,
                "baseline": _round(base.get("percent_covered", 0.0)),
                "current": None,
                "delta": None,
            })
            continue
        delta = _round(
            float(current_files[path].get("percent_covered", 0.0))
            - float(base.get("percent_covered", 0.0)))
        if delta < threshold:
            regressions.append({
                "file": path,
                "baseline": _round(base.get("percent_covered", 0.0)),
                "current": _round(current_files[path].get("percent_covered", 0.0)),
                "delta": delta,
            })
    ok = not regressions and overall_delta >= threshold
    return {
        "ok": ok,
        "overall_delta": overall_delta,
        "tolerance": float(tolerance),
        "regressions": regressions,
    }


def generate_coverage_json(targets: list[str], *, data_file: Path,
                           json_out: Path, cwd: Path,
                           source: tuple[str, ...] = ("anvil", "anvil_cli"),
                           extra_pytest_args: list[str] | None = None) -> None:
    """Run ``coverage run -m pytest`` then export ``coverage json``."""
    if not coverage_available():
        raise RuntimeError(
            "coverage is not installed; run `python -m pip install coverage`")
    data_file = data_file.resolve()
    json_out = json_out.resolve()
    run_cmd = [
        sys.executable, "-m", "coverage", "run",
        f"--data-file={data_file}",
        f"--source={','.join(source)}",
        "-m", "pytest", *(extra_pytest_args or []), *targets,
    ]
    subprocess.run(run_cmd, cwd=str(cwd), check=True)
    json_cmd = [
        sys.executable, "-m", "coverage", "json",
        f"--data-file={data_file}", "-o", str(json_out),
    ]
    subprocess.run(json_cmd, cwd=str(cwd), check=True)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a coverage snapshot and compare it to a baseline.")
    parser.add_argument("--targets", nargs="+", default=["tests"],
                        help="pytest targets (default: tests)")
    parser.add_argument("--extra-pytest-args", nargs=argparse.REMAINDER,
                        default=[], help="args passed to pytest before targets")
    parser.add_argument("--data-file", type=Path,
                        default=Path(".coverage.bench"), help="coverage data file")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help="snapshot JSON output path")
    parser.add_argument("--from-json", type=Path,
                        help="skip running pytest; snapshot an existing coverage JSON")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE,
                        help="baseline snapshot used by --compare")
    parser.add_argument("--save-baseline", action="store_true",
                        help="write the generated snapshot to --baseline")
    parser.add_argument("--compare", action="store_true",
                        help="compare the snapshot against --baseline")
    parser.add_argument("--tolerance", type=float, default=0.0,
                        help="allowed percentage-point drop (default 0)")
    args = parser.parse_args(argv)

    if args.from_json:
        payload = _load(args.from_json)
        command = f"coverage json < {args.from_json}"
    else:
        raw_json = args.output.parent / f"{args.output.stem}.coverage.raw.json"
        try:
            generate_coverage_json(
                args.targets, data_file=args.data_file, json_out=raw_json,
                cwd=Path.cwd(), extra_pytest_args=args.extra_pytest_args)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        payload = _load(raw_json)
        command = " ".join(sys.argv)

    snapshot = build_snapshot(payload, command=command)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    print(f"wrote coverage snapshot: {args.output} "
          f"({snapshot['totals']['percent_covered']:.2f}%)")

    if args.save_baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(
            json.dumps(snapshot, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        print(f"saved coverage baseline: {args.baseline}")

    if args.compare:
        if not args.baseline.exists():
            print(f"baseline not found: {args.baseline}", file=sys.stderr)
            return 2
        result = compare_snapshots(
            snapshot, _load(args.baseline), tolerance=args.tolerance)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
