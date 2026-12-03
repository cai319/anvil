"""v1.8x #241: isolation gate — separate from the performance gate.

Spec Appendix I / §4.15: a passing performance budget never excuses a leak.
This gate builds the same fixed 200-Slice fixture and asserts that every
Slice's inbox and warm packet contain its own raw marker only — never a
sibling Slice's marker.

Opt-in (nightly / CI) so the default suite stays fast::

    cd dev
    ANVIL_PERF=1 python3 -m pytest -m perf tests/test_v18x_isolation_gate.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# dev/tests/test_v18x_isolation_gate.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import v18x_perf as perf  # noqa: E402

PERF_REQUIRED = pytest.mark.skipif(
    os.environ.get("ANVIL_PERF") != "1",
    reason="isolation gate: set ANVIL_PERF=1 (nightly/CI) to run",
)


@pytest.mark.perf
@PERF_REQUIRED
def test_v18x_isolation_gate_has_zero_cross_slice_leaks(tmp_path):
    report = perf.run_benchmarks(
        tmp_path / "isolation.db", repeats=1, warmup=0)
    isolation = report["isolation"]
    assert isolation["slices_checked"] == perf.SLICE_COUNT
    assert isolation["leaks"] == 0, isolation["details"]
    # It is its own gate key, not folded into the performance results.
    assert report["gate"]["isolation"] is True
