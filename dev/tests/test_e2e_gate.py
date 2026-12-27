"""Paired timing gate. Fixtures register expected requests before observations."""
import csv
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.benchmarks import e2e_gate as gate  # noqa: E402


def register(n=1, rounds=5, floor=1):
    return {"workload": "fixed", "weights": {"x": 1}, "requests": [
        {"scenario": "x", "case": str(i), "round": i % rounds + 1, "floor_ms": floor}
        for i in range(n)]}


def pair(i=0, scenario="x", base=100, candidate=1, floor=1):
    return [dict(workload="fixed", scenario=scenario, case=str(i), round=i % 5 + 1,
                 arm=arm, status="ok", accepted_ms=10, durable_ms=10+t,
                 visible_ms=11+t, stop_ms=11+t, human_intervals=[[10, 11]], floor_ms=floor,
                 quality="pass", safety="pass", equivalent="pass")
            for arm, t in zip(("base", "candidate"), (base, candidate))]


def test_samples_rounds_and_strict_threshold():
    rows = [r for i in range(1000) for r in pair(i)]
    assert not gate.evaluate(rows[:-2], register(999))["all_targets_observed"]
    report = gate.evaluate(reversed(rows), register(1000))
    assert report["all_targets_observed"]
    assert report["release_decision"] == "not_evaluated"
    assert report["mixed"]["observed_ms"]["base"]["wall"]["p95"] == 101
    assert report["mixed"]["upper_bound"] == 100
    assert not gate.evaluate([dict(r, round=1) for r in rows],
                             register(1000, rounds=1))["mixed"]["eligible"]


def test_mixed_uses_registered_proportions_and_raw_requests():
    plan = register(19)
    plan["weights"] = {"x": 19, "y": 1}
    plan["requests"].append(dict(scenario="y", round=1, case="0", floor_ms=1))
    rows = [r for i in range(19) for r in pair(i)] + pair(0, "y", 900, 80)
    report = gate.evaluate(rows, plan)
    assert report["mixed"]["observed_ms"]["base"]["T"] == {
        "p50": 100, "p95": 100, "p99": 900}
    assert not report["mixed"]["target_met"]
    plan["weights"]["x"] = 20
    with pytest.raises(ValueError, match="weight"):
        gate.evaluate(rows, plan)


def test_missing_both_arms_is_not_a_smaller_eligible_run():
    rows = [r for i in range(1000) for r in pair(i)]
    with pytest.raises(ValueError, match="missing"):
        gate.evaluate(rows, register(1001))


@pytest.mark.parametrize("change", [
    {"round": 2}, {"case": "other"}, {"scenario": "other"},
    {"workload": "other"}, {"floor_ms": 0},
])
def test_reject_drift_even_when_arms_agree(change):
    with pytest.raises(ValueError):
        gate.evaluate([dict(r, **change) for r in pair()], register())


def test_per_case_floors_cannot_be_swapped_preserving_percentiles():
    plan = register(2)
    plan["requests"][1]["floor_ms"] = 0
    with pytest.raises(ValueError, match="floor"):
        gate.evaluate(pair(floor=0) + pair(1), plan)


def test_duplicate_or_incomplete_requests():
    for rows in ([], pair()[:1], pair()+pair(), pair()+pair(2)):
        with pytest.raises(ValueError):
            gate.evaluate(rows, register())
    duplicate = register()
    duplicate["requests"] *= 2
    with pytest.raises(ValueError, match="duplicate"):
        gate.evaluate(pair(), duplicate)


@pytest.mark.parametrize("weights", [{}, {"x": 0}, {"x": True}, {"z": 1},
                                     {"x": 1, "y": 1}, {"x": -1}, {"x": 0.5}])
def test_invalid_manifest_weights(weights):
    with pytest.raises(ValueError):
        gate.evaluate(pair(), dict(register(), weights=weights))


def test_failures_and_timeouts_remain():
    rows = pair()
    rows[0].update(status="timeout", durable_ms=None, visible_ms=None)
    rows[1].update(status="failed", quality="fail", safety="fail", equivalent="fail")
    m = gate.evaluate(rows, register())["mixed"]
    assert m["violations"]["base"]["timeout"] == 1
    assert m["violations"]["candidate"]["failed"] == 1
    assert m["observed_ms"]["base"]["wall"]["p95"] == 101
    assert m["T_p95_speedup"] is None
    assert not m["eligible"]


def test_checks_independently_block_metrics():
    for key in gate.CHECKS:
        rows = pair()
        rows[1][key] = "fail"
        assert not gate.evaluate(rows, register())["mixed"]["clean"]


@pytest.mark.parametrize("invalid", [
    {"floor_ms": 200}, {"stop_ms": 8}, {"accepted_ms": "nan"},
    {"durable_ms": None}, {"visible_ms": 11}, {"quality": "unknown"},
    {"human_intervals": [[10, 11], [10, 12]]}, {"human_intervals": [[1, 10]]},
    {"round": "01"}, {"round": True}, {"extra": 1}, {"arm": "unregistered"},
])
def test_reject_invalid_inputs(invalid):
    rows = pair()
    rows[0].update(invalid)
    with pytest.raises(ValueError):
        gate.evaluate(rows, register())


def test_floor_and_gap():
    m = gate.evaluate(pair(candidate=4, floor=2), register(floor=2))["mixed"]
    assert m["additional_factor_needed"] == 4
    assert m["excess_ms"] == 3
    assert m["floor_blocks_target"]


def test_formats_agree_and_manifest_digest_can_be_pinned(tmp_path, capsys):
    a, b, m = (tmp_path / name for name in ("a.csv", "b.jsonl", "plan.json"))
    m.write_text(json.dumps(register()), encoding="utf-8")
    digest = hashlib.sha256(m.read_bytes()).hexdigest()
    rows = pair()
    b.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf-8")
    with a.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0])
        w.writeheader()
        for row in rows:
            w.writerow(dict(row, human_intervals=json.dumps(row["human_intervals"])))
    assert gate.evaluate(gate.read(a), register()) == gate.evaluate(gate.read(b), register())
    args = [str(a), "--manifest", str(m), "--workload", "fixed", "--scenarios", "x",
            "--manifest-sha256", digest]
    assert gate.main(args) == 1  # Valid input, insufficient samples.
    assert json.loads(capsys.readouterr().out)["manifest_sha256"] == digest
    for i, changed in ((4, "wrong"), (6, "wrong"), (8, "0"*64)):
        wrong = args.copy()
        wrong[i] = changed
        with pytest.raises(SystemExit) as e:
            gate.main(wrong)
        assert e.value.code == 2
    m.write_text('{"weights":{},"weights":{}}', encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        gate.main(args[:-2])
    assert e.value.code == 2
    assert "duplicate field" in capsys.readouterr().err
