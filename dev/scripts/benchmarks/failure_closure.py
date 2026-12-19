"""Time one in-memory 50-Cycle failure audit and readiness evaluation.

Run with PYTHONPATH pointing at the release or candidate dev/backend.
The fixture is synthetic. No DB, HTTP, scheduling or model time is included.
"""
from __future__ import annotations

import json
import platform
import statistics
import time

from anvil.services import invariant_audit, readiness


def fixture(failed):
    rows = []
    for cycle in range(50):
        for step in range(4):
            sid = f"{cycle}.{step}"
            rows.append({
                "slice_id": sid, "cycle_id": str(cycle), "loop_item_id": "loop",
                "logical_step_id": str(step),
                "depends_on": [f"{cycle}.{step - 1}"] if step else [],
                "cycle_blocked_by": [str(cycle - 1)] if cycle else [],
                "status": "failed" if failed and sid == "0.0" else "pending",
            })
    return rows


def audit(rows):
    violations = []
    invariant_audit._audit_failed_closure(
        [{"id": "w", "status": "running"}], {"w": rows}, violations)
    return violations


def main():
    report = {"python": platform.python_version(), "samples": 50, "warmup": 5}
    for case in ("healthy", "failed"):
        rows = fixture(case == "failed")
        for operation in (audit, readiness.evaluate):
            times = []
            for i in range(report["warmup"] + report["samples"]):
                start = time.perf_counter_ns()
                result = operation(rows)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if i >= report["warmup"]:
                    times.append(elapsed)
            report[f"{case}.{operation.__name__}"] = {
                "outputs": len(result),
                "p50_ms": statistics.median(times),
                "p95_ms": statistics.quantiles(times, n=100, method="inclusive")[94],
            }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
