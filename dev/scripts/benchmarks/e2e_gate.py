"""Audit Anvil task observations against an independent, pre-registered request list.

Example: python dev/scripts/benchmarks/e2e_gate.py observations.jsonl
  --manifest prereg.json --workload demo [--manifest-sha256 HEX]
Manifest: {"workload":"demo","weights":{"short":1},"requests":[
  {"scenario":"short","round":1,"case":"a","floor_ms":1}]}
Each request requires both base and candidate. Weights are request-count
ratios, never a post-hoc multiplier. This tool cannot authorize release.
"""
import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

FIELDS = set("""workload scenario round case arm status accepted_ms durable_ms visible_ms
                stop_ms human_intervals floor_ms quality safety equivalent""".split())
ARMS = ("base", "candidate")
CHECKS = ("quality", "safety", "equivalent")
TARGET = 100


def require(ok, why):
    if not ok:
        raise ValueError(why)


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate field")
    return obj


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        if path.suffix.lower() == ".csv":
            reader = csv.DictReader(f, strict=True)
            fields = reader.fieldnames or []
            require(len(fields) == len(FIELDS) and set(fields) == FIELDS, "invalid CSV header")
            yield from reader
        else:
            require(path.suffix.lower() == ".jsonl", "expected .csv or .jsonl")
            for line in f:
                yield json.loads(line, object_pairs_hook=unique)


def ms(value):
    require(isinstance(value, (int, float, str)) and not isinstance(value, bool), "missing time")
    n = float(value)
    require(math.isfinite(n) and n >= 0, "invalid time")
    return n


def observe(row):
    status = row["status"]
    require(status in ("ok", "failed", "timeout"), "bad status")
    require(all(row[k] in ("pass", "fail") for k in CHECKS), "unknown check outcome")
    start, end = ms(row["accepted_ms"]), ms(row["stop_ms"])
    require(end > start, "invalid stop")
    last = start
    for k in ("durable_ms", "visible_ms"):
        if row[k] in ("", None):
            require(status != "ok" and row["visible_ms"] in ("", None), "missing milestone")
        else:
            t = ms(row[k])
            require(last <= t <= end, "unordered milestone")
            last = t
    require(status != "ok" or last == end, "stop must equal visibility")
    spans = row["human_intervals"]
    if isinstance(spans, str):
        spans = json.loads(spans)
    require(isinstance(spans, list), "human_intervals must be an array")
    last, human = start, 0
    for span in spans:
        require(isinstance(span, list) and len(span) == 2, "invalid interval")
        a, b = map(ms, span)
        require(last <= a < b <= end, "overlap or invalid interval")
        last, human = b, human + b - a
    wall, floor = end - start, ms(row["floor_ms"])
    net = wall - human
    require(net > 0 and (status != "ok" or floor <= net), "invalid net time or floor")
    return {"wall": wall, "human": human, "T": net, "F": floor, "status": status,
            **{k: row[k] for k in CHECKS}}


def percentiles(items):
    data = sorted(items)
    return {f"p{p}": data[(p * len(data) - 1) // 100] for p in (50, 95, 99)}


def summary(items):
    rounds = {}
    for rnd, _ in items:
        rounds[rnd] = rounds.get(rnd, 0) + 1
    stats, failures = {}, {}
    for arm in ARMS:
        rows = [pair[arm] for _, pair in items]
        stats[arm] = {k: percentiles(r[k] for r in rows) for k in ("wall", "human", "T", "F")}
        failures[arm] = {k: sum(r["status"] == k for r in rows) for k in ("failed", "timeout")}
        failures[arm].update({k: sum(r[k] == "fail" for r in rows) for k in CHECKS})
    complete = not any(sum(x.values()) for x in failures.values())
    base = stats["base"]["T"]["p95"]
    after = stats["candidate"]["T"]["p95"]
    floor = stats["base"]["F"]["p95"]
    eligible = complete and len(items) >= 1000 and len(rounds) >= 5
    return dict(samples_per_arm=len(items), pairs_per_round=rounds,
                missing_samples_per_arm=max(0, 1000-len(items)), missing_rounds=max(0, 5-len(rounds)),
                violations=failures, observed_ms=stats, clean=complete, eligible=eligible,
                T_p95_speedup=base/after if complete else None,
                upper_bound=base/floor if complete and floor else None,
                target_T_p95_ms=base/TARGET if complete else None,
                additional_factor_needed=max(1.0, TARGET*after/base) if complete else None,
                excess_ms=max(0.0, after-base/TARGET) if complete else None,
                floor_blocks_target=(floor > base/TARGET) if complete else None,
                target_met=eligible and after <= base/TARGET)


def label(value):
    return isinstance(value, str) and bool(value.strip())


def request_key(row):
    rnd = str(row["round"])
    require(rnd.isascii() and rnd.isdigit() and not rnd.startswith("0"), "invalid round")
    require(label(row["case"]) and label(row["scenario"]), "invalid case or scenario")
    return row["scenario"], rnd, row["case"]


def preregistered(plan):
    require(isinstance(plan, dict) and set(plan) == {"workload", "weights", "requests"}
            and label(plan["workload"]), "invalid manifest")
    weights, requests = plan["weights"], plan["requests"]
    require(isinstance(weights, dict) and weights and
            all(label(k) and type(v) is int and v > 0 for k, v in weights.items()),
            "expected positive integer scenario weights")
    require(isinstance(requests, list) and requests, "empty request list")
    expected = {}
    for row in requests:
        require(isinstance(row, dict) and set(row) == {"scenario", "round", "case", "floor_ms"},
                "invalid manifest request")
        key = request_key(row)
        require(key not in expected, "duplicate manifest request")
        expected[key] = ms(row["floor_ms"])
    counts = Counter(k[0] for k in expected)
    total = sum(weights.values())
    require(weights.keys() == counts.keys() and all(
        counts[s] * total == len(requests) * w for s, w in weights.items()),
        "manifest scenario weight mismatch")
    return expected


def evaluate(rows, plan):
    expected = preregistered(plan)
    pairs = {key: {} for key in expected}
    for n, row in enumerate(rows, 1):
        require(isinstance(row, dict) and set(row) == FIELDS, f"record {n}: wrong fields")
        require(row["workload"] == plan["workload"], f"record {n}: workload mismatch")
        key, arm = request_key(row), row["arm"]
        require(key in expected and arm in ARMS, f"record {n}: unregistered request or arm")
        require(arm not in pairs[key], f"record {n}: duplicate arm")
        obs = observe(row)
        require(obs["F"] == expected[key], f"record {n}: external floor changed")
        pairs[key][arm] = obs

    groups = {name: [] for name in plan["weights"]}
    for (scenario, rnd, case), pair in pairs.items():
        require(len(pair) == 2, f"missing {','.join(a for a in ARMS if a not in pair)} "
                f"for {scenario}/{rnd}/{case}")
        groups[scenario].append((rnd, pair))
    reports = {name: summary(items) for name, items in groups.items()}
    mixed = summary([item for group in groups.values() for item in group])
    mixed["eligible"] &= all(s["eligible"] for s in reports.values())
    mixed["target_met"] &= mixed["eligible"]
    return dict(workload=plan["workload"], weights=plan["weights"], scenarios=reports, mixed=mixed,
                all_targets_observed=mixed["target_met"] and all(x["target_met"] for x in reports.values()),
                release_decision="not_evaluated")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path", type=Path)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--manifest-sha256", help="Optional pre-run digest of the exact manifest bytes")
    p.add_argument("--workload", required=True)
    p.add_argument("--scenarios", nargs="+", help="Optional cross-check against the manifest")
    args = p.parse_args(argv)
    try:
        data = args.manifest.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if args.manifest_sha256 is not None:
            require(digest == args.manifest_sha256.lower(), "manifest digest mismatch")
        plan = json.loads(data, object_pairs_hook=unique)
        require(isinstance(plan, dict) and plan.get("workload") == args.workload,
                "manifest workload mismatch")
        if args.scenarios:
            require(isinstance(plan.get("weights"), dict) and
                    sorted(args.scenarios) == sorted(plan["weights"]), "manifest scenarios mismatch")
        report = evaluate(read(args.path), plan)
        report["manifest_sha256"] = digest
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, TypeError, OverflowError, OSError, csv.Error) as exc:
        p.error(str(exc))
    return 0 if report["all_targets_observed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
