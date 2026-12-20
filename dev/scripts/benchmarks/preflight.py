"""Compare the same read-only preflight workloads across two checkouts.

Run this script with the target checkout's dev, dev/backend and dev/agentcli
on PYTHONPATH. Requires the dev test dependencies. Outputs JSON Lines.
"""
from __future__ import annotations

import json
import statistics
import time
from contextlib import closing

import pytest

from anvil.services import context_preflight
from scripts.benchmarks import v18x_perf
from tests import test_evidence_remediation as seed


def measure(conn, wid, task, rows, case):
    def read():
        # Older checkouts only support individual preflight.
        if len(rows) > 1 and hasattr(context_preflight, "preflight_slices"):
            return context_preflight.preflight_slices(
                conn, workflow_id=wid, task_id=task, slices=rows)
        return {r["slice_id"]: context_preflight.preflight_slice(
            conn, workflow_id=wid, task_id=task, slice_id=r["slice_id"],
            role_slug=r["role_slug"]) for r in rows}

    conn.execute("PRAGMA query_only=1")
    statements = []
    samples = []
    for i in range(13):
        conn.execute("BEGIN")
        try:
            if i == 0:
                conn.set_trace_callback(statements.append)
            start = time.perf_counter_ns()
            result = read()
            elapsed = (time.perf_counter_ns() - start) / 1e6
        finally:
            conn.set_trace_callback(None)
            conn.rollback()
        if i == 0:
            assert len(rows) == len(result)
            assert all(v["status"] == "missing_required" for v in result.values())
            expected = result
        else:
            assert result == expected
        if i >= 3:
            samples.append(elapsed)
    print(json.dumps(dict(
        case=case, sql=len(statements), samples_ms=samples,
        p50_ms=statistics.median(samples),
        p95_ms=statistics.quantiles(samples, n=100, method="inclusive")[94],
        missing_requirements=sum(len(v["missing_requirements"]) for v in result.values())
    )), flush=True)


def main():
    with v18x_perf._isolated_runtime_data() as root:
        for n in (1, 10, 50):
            fixture = v18x_perf.build_fixture(root / f"cycles{n}.db", cycles=n)
            with closing(fixture["conn"]) as conn:
                rows = [r for r in fixture["slices"] if v18x_perf._is_verify_slice(r)]
                assert len(rows) == n
                measure(conn, fixture["workflow_id"], fixture["task_id"], rows, f"cycles-{n}")
        for n in (10, 50, 200, 500):
            folder = root / f"fan{n}"
            folder.mkdir()
            with pytest.MonkeyPatch.context() as mp, closing(seed.conn.__wrapped__(folder, mp)) as db:
                conn = next(db)
                tree = seed._legacy_two_upstream()
                producer, _, verify = tree["steps"]
                ids = [f"P{i}" for i in range(n - 2)]
                tree["steps"] = [dict(producer, id=s, title=s) for s in ids] + [
                    dict(verify, depends_on=ids),
                    dict(id="D", title="决策", role="lead", kind="decision",
                         depends_on=["V"], on_reject=["V"], acceptance=["放行"])]
                wid = seed.wf_service.create_workflow(
                    conn, "T1", tree, enforce_evidence_contracts=False)["id"]
                for sid in ids:
                    seed._approve(conn, wid, sid)
                measure(conn, wid, "T1", [dict(slice_id="V", role_slug="qa")], f"fan-in-{n}")


if __name__ == "__main__":
    main()
