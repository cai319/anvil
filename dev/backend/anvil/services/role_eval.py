"""Paired replay evaluation and statistics (v1.50 P2).

The evaluator is outside the evolving role: it reads candidate/baseline
versions, runs paired items, and writes only aggregate results to eval_runs.
Per-item data stays in the hidden suite and is never included in diagnosis.
"""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
from statistics import mean

from .. import config
from ..util import jdumps, new_id, now_iso
from . import eval_suite, role_space

MIN_PAIRS = 8
MIN_EFFECT = 0.05
MAX_COST_RATIO = 1.5
#: Version of the evaluation policy; part of ``eval_config_digest`` so a
#: policy change cannot reuse an old approval.
EVAL_POLICY_VERSION = 1


def eval_config_digest(*, noise_floor: float, minimum_effect: float,
                       seed: int = 7, runtime_id: str | None = None,
                       model_id: str | None = None) -> str:
    """Digest over the evaluation policy/config that produced a verdict.

    Covers the policy version, the acceptance thresholds (noise floor, minimum
    effect), the bootstrap seed, and execution options (runtime/model). Suite
    content is bound separately by ``suite_digest``.
    """
    body = {
        "policy": "role_eval.paired_replay",
        "version": EVAL_POLICY_VERSION,
        "noise_floor": round(float(noise_floor), 4),
        "minimum_effect": round(float(minimum_effect), 4),
        "seed": int(seed),
        "runtime_id": runtime_id,
        "model_id": model_id,
    }
    text = json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def stratified_bootstrap(by_family: dict[str, list[float]], *,
                         B: int = 2000, seed: int = 7) -> tuple[float, float, float]:
    """Return (mean, ci_low, ci_high) of paired deltas, stratified by family."""
    values = [v for group in by_family.values() for v in group]
    if not values:
        return (0.0, 0.0, 0.0)
    rng = random.Random(seed)
    families = list(by_family)
    samples: list[float] = []
    for _ in range(max(1, int(B))):
        resampled: list[float] = []
        for family in families:
            group = by_family[family]
            if not group:
                continue
            resampled.extend(rng.choice(group) for _ in group)
        samples.append(mean(resampled) if resampled else 0.0)
    return (mean(values), _percentile(samples, 0.025), _percentile(samples, 0.975))


def _replay_result(side: object) -> dict:
    if not isinstance(side, dict) or "score" not in side:
        raise ValueError("replay_fn must return {score,...}")
    return side


def _replay_identity(replay_fn: object) -> str:
    """Stable digest of the baseline replay implementation.

    The baseline cache is only valid for the same replay behavior. Tests and
    non-default runtimes can pass different ``replay_fn`` callables for the
    same suite/version; without this identity the cache would leak a baseline
    from one scenario into another.
    """
    code = getattr(replay_fn, "__code__", None)
    if code is None:
        return hashlib.sha256(
            repr(replay_fn).encode("utf-8", "replace")).hexdigest()[:16]
    constants = tuple(
        c for c in code.co_consts
        if isinstance(c, (str, int, float, bool, bytes, type(None))))
    payload = repr((
        getattr(replay_fn, "__module__", ""),
        getattr(replay_fn, "__qualname__", ""),
        code.co_code,
        constants,
        code.co_names,
        code.co_varnames,
    ))
    return hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()[:16]


def _working_set_identity(value: str | None) -> str:
    # SQLite PRIMARY KEY columns are NOT NULL; "no working set" is one identity.
    return str(value or "")


def _cached_baseline(conn: sqlite3.Connection, *, role_slug: str,
                     suite_digest: str, baseline_version: int,
                     item_digest: str, eval_config_digest: str,
                     baseline_working_set_hash: str | None) -> dict | None:
    """Return a cached baseline replay for the immutable comparison identity."""
    if not item_digest:
        return None
    row = conn.execute(
        "SELECT result_json FROM eval_replay_cache WHERE role_slug=? "
        "AND suite_digest=? AND baseline_version=? AND item_digest=? "
        "AND eval_config_digest=? AND baseline_working_set_hash=?",
        (role_slug, suite_digest, int(baseline_version), item_digest,
         eval_config_digest,
         _working_set_identity(baseline_working_set_hash))).fetchone()
    if row is None:
        return None
    try:
        result = json.loads(row["result_json"] or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(result, dict) or "score" not in result:
        return None
    return result


def _store_baseline(conn: sqlite3.Connection, *, role_slug: str,
                    suite_digest: str, baseline_version: int,
                    item_digest: str, eval_config_digest: str,
                    baseline_working_set_hash: str | None,
                    result: dict) -> None:
    """Persist one baseline replay; the candidate side is never stored."""
    conn.execute(
        "INSERT OR IGNORE INTO eval_replay_cache (role_slug, suite_digest, "
        "baseline_version, item_digest, eval_config_digest, "
        "baseline_working_set_hash, result_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (role_slug, suite_digest, int(baseline_version), item_digest,
         eval_config_digest,
         _working_set_identity(baseline_working_set_hash),
         jdumps(result), now_iso()))
    conn.commit()


def _split_report(deltas: list[float], by_family: dict[str, list[float]],
                  noise_floor: float, seed: int) -> dict:
    mean_delta, low, high = stratified_bootstrap(
        by_family, B=2000, seed=seed)
    return {
        "n": len(deltas),
        "delta": round(mean_delta, 4),
        "ci95": [round(low, 4), round(high, 4)],
        "noise_floor": round(noise_floor, 4),
    }


def _insert_run(conn: sqlite3.Connection, *, role_slug: str, candidate_id: str | None,
                baseline_version: int, candidate_version: int, suite_id: str,
                suite_digest: str, held_in: dict, held_out: dict,
                diagnosis: dict, integrity: dict, cost: dict,
                verdict: str, status: str = "done", error: str | None = None,
                baseline_working_set_hash: str | None = None,
                candidate_working_set_hash: str | None = None,
                baseline_digest: str = "", candidate_digest: str = "",
                eval_config_digest: str = "",
                run_id: str | None = None,
                request_json: dict | None = None) -> str:
    now = now_iso()
    if run_id:
        conn.execute(
            "UPDATE eval_runs SET candidate_id=?, baseline_version=?, "
            "candidate_version=?, baseline_working_set_hash=?, "
            "candidate_working_set_hash=?, suite_id=?, suite_digest=?, "
            "baseline_digest=?, candidate_digest=?, eval_config_digest=?, "
            "held_in_json=?, held_out_json=?, diagnosis_json=?, integrity_json=?, "
            "cost_json=?, verdict=?, status=?, error=?, "
            "started_at=COALESCE(started_at, ?), finished_at=?, request_json=? "
            "WHERE id=?",
            (candidate_id, baseline_version, candidate_version,
             baseline_working_set_hash, candidate_working_set_hash,
             suite_id, suite_digest, baseline_digest, candidate_digest,
             eval_config_digest, jdumps(held_in), jdumps(held_out),
             jdumps(diagnosis), jdumps(integrity), jdumps(cost), verdict, status,
             error, now, now, jdumps(request_json or {}), run_id))
        conn.commit()
        return run_id
    run_id = new_id()
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, baseline_version, "
        "candidate_version, baseline_working_set_hash, candidate_working_set_hash, "
        "suite_id, suite_digest, baseline_digest, candidate_digest, "
        "eval_config_digest, held_in_json, held_out_json, "
        "diagnosis_json, integrity_json, cost_json, request_json, verdict, "
        "status, error, created_at, started_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, role_slug, candidate_id, baseline_version, candidate_version,
         baseline_working_set_hash, candidate_working_set_hash,
         suite_id, suite_digest, baseline_digest, candidate_digest,
         eval_config_digest, jdumps(held_in), jdumps(held_out),
         jdumps(diagnosis), jdumps(integrity), jdumps(cost),
         jdumps(request_json or {}), verdict, status,
         error, now, now, now))
    conn.commit()
    return run_id


def enqueue(conn: sqlite3.Connection, *, role_slug: str, suite_id: str,
            candidate_version: int, baseline_version: int,
            candidate_id: str | None = None, request: dict | None = None) -> dict:
    """Create a queued eval row; the EvalWorker fills it in-place."""
    run_id = new_id()
    now = now_iso()
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, baseline_version, "
        "candidate_version, suite_id, suite_digest, verdict, status, "
        "request_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, role_slug, candidate_id, baseline_version, candidate_version,
         suite_id, "", "inconclusive", "queued", jdumps(request or {}), now))
    conn.commit()
    return get_run(conn, run_id)  # type: ignore[return-value]


def auto_enqueue(conn: sqlite3.Connection, *, candidate_id: str,
                 role_slug: str, candidate_version: int,
                 baseline_version: int | None, suite_id: str | None = None,
                 request: dict | None = None) -> dict:
    """Queue the automatic evaluation for a newly created RSI candidate.

    A candidate with no suite or no worker still gets an ``inconclusive`` row
    when the worker runs; it must never reach HITL without a ``promote``.
    """
    existing = conn.execute(
        "SELECT id FROM eval_runs WHERE candidate_id=? AND status IN "
        "('queued','running') ORDER BY created_at DESC LIMIT 1",
        (candidate_id,)).fetchone()
    if existing is not None:
        return get_run(conn, existing["id"])  # type: ignore[return-value]
    suite = suite_id or getattr(config, "ROLE_RSI_EVAL_SUITE", "default")
    baseline = int(baseline_version or 0)
    if baseline <= 0:
        row = conn.execute(
            "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
            "AND status='active' ORDER BY version DESC LIMIT 1",
            (role_slug,)).fetchone()
        baseline = int(row["version"]) if row else 0
    run = enqueue(
        conn, role_slug=role_slug, suite_id=suite,
        candidate_version=int(candidate_version),
        baseline_version=baseline, candidate_id=candidate_id,
        request=request or {})
    try:
        from . import proposals
        proposals.attach_eval(conn, candidate_id, run["id"])
    except Exception:  # noqa: BLE001 —— 外部 candidate_id 不必是 proposal
        pass
    return run


def evaluate(conn: sqlite3.Connection, *, role_slug: str, suite_id: str,
             candidate_version: int, baseline_version: int,
             replay_fn, candidate_id: str | None = None,
             noise_floor: float = 0.10, minimum_effect: float = MIN_EFFECT,
             seed: int = 7, runtime_id: str | None = None,
             model_id: str | None = None,
             baseline_working_set_hash: str | None = None,
             candidate_working_set_hash: str | None = None,
             run_id: str | None = None,
             request_json: dict | None = None) -> dict:
    """Run paired replay and return verdict + diagnosis; write one eval_runs row."""
    # #342: bind the evaluation to the immutable baselines/config it used.
    # The baseline digest is the content identity so a no-op republish does not
    # invalidate an approval, while a real baseline change does.
    baseline_digest = role_space.version_content_digest(
        conn, role_slug, baseline_version)
    candidate_digest = role_space.version_digest(
        conn, role_slug, candidate_version)
    config_digest = eval_config_digest(
        noise_floor=noise_floor, minimum_effect=minimum_effect, seed=seed,
        runtime_id=runtime_id, model_id=model_id)
    try:
        suite = eval_suite.load_suite(suite_id)
    except ValueError as exc:
        integrity = {
            "suite_digest": "", "suite_id": suite_id,
            "suite_gate": None, "promotion_qualified": False,
            "baseline_digest": baseline_digest,
            "candidate_digest": candidate_digest,
            "eval_config_digest": config_digest,
            "runtime_id": runtime_id,
            "model_id": model_id, "noise_floor": round(float(noise_floor), 4),
            "judge": None, "error": str(exc)[:500],
            "baseline_working_set_hash": baseline_working_set_hash,
            "candidate_working_set_hash": candidate_working_set_hash,
        }
        diagnosis = {
            "verdict": "inconclusive", "reason": "suite_not_found",
            "splits": {}, "dimensions": [], "regressions": [],
            "integrity": integrity, "recommended_actions": [],
        }
        run_id = _insert_run(
            conn, role_slug=role_slug, candidate_id=candidate_id,
            baseline_version=baseline_version, candidate_version=candidate_version,
            suite_id=suite_id, suite_digest="", held_in={}, held_out={},
            diagnosis=diagnosis, integrity=integrity, cost={},
            verdict="inconclusive",
            baseline_working_set_hash=baseline_working_set_hash,
            candidate_working_set_hash=candidate_working_set_hash,
            baseline_digest=baseline_digest, candidate_digest=candidate_digest,
            eval_config_digest=config_digest,
            run_id=run_id, request_json=request_json)
        _attach_eval(conn, candidate_id, run_id, "inconclusive")
        return {"run_id": run_id, "verdict": "inconclusive",
                "reason": "suite_not_found", "splits": {}, "dimensions": [],
                "diagnosis": diagnosis, "integrity": integrity, "cost": {}}
    integrity = {
        "suite_digest": suite["digest"],
        "suite_id": suite_id,
        "suite_gate": suite.get("gate", eval_suite.GATE_SMOKE),
        "promotion_qualified": bool(suite.get("qualified")),
        "baseline_digest": baseline_digest,
        "candidate_digest": candidate_digest,
        "eval_config_digest": config_digest,
        "runtime_id": runtime_id,
        "model_id": model_id,
        "noise_floor": round(float(noise_floor), 4),
        "judge": None,
        "baseline_working_set_hash": baseline_working_set_hash,
        "candidate_working_set_hash": candidate_working_set_hash,
    }
    if not suite.get("ready"):
        diagnosis = {
            "verdict": "inconclusive", "reason": "suite_not_ready",
            "splits": {}, "dimensions": [], "regressions": [],
            "integrity": integrity, "recommended_actions": [],
        }
        run_id = _insert_run(
            conn, role_slug=role_slug, candidate_id=candidate_id,
            baseline_version=baseline_version, candidate_version=candidate_version,
            suite_id=suite_id, suite_digest=suite["digest"], held_in={}, held_out={},
            diagnosis=diagnosis, integrity=integrity, cost={}, verdict="inconclusive",
            baseline_working_set_hash=baseline_working_set_hash,
            candidate_working_set_hash=candidate_working_set_hash,
            baseline_digest=baseline_digest, candidate_digest=candidate_digest,
            eval_config_digest=config_digest,
            run_id=run_id, request_json=request_json)
        _attach_eval(conn, candidate_id, run_id, "inconclusive")
        return {"run_id": run_id, "verdict": "inconclusive",
                "reason": "suite_not_ready", "splits": {}, "dimensions": [],
                "diagnosis": diagnosis, "integrity": integrity, "cost": {}}

    per_split: dict[str, list[float]] = {"held_in": [], "held_out": []}
    by_family: dict[str, dict[str, list[float]]] = {"held_in": {}, "held_out": {}}
    baseline_tokens = 0
    candidate_tokens = 0
    hard_failure = False
    forbidden = False
    cache_enabled = bool(getattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", False))
    item_digests = suite.get("item_digests") or {}
    replay_identity = _replay_identity(replay_fn)
    baseline_cache_hits = 0
    baseline_cache_misses = 0
    baseline_cached_tokens = 0
    for item in suite["items"]:
        split = item["split"]
        item_digest = str(item_digests.get(item.get("item_id")) or "")
        if item_digest:
            # Replay behavior is part of the cache identity; the same
            # suite/version replay can differ by runtime or test scenario.
            item_digest = f"{item_digest}:{replay_identity}"
        cache_key_ok = cache_enabled and bool(item_digest)
        baseline = None
        if cache_key_ok:
            baseline = _cached_baseline(
                conn, role_slug=role_slug, suite_digest=suite["digest"],
                baseline_version=baseline_version, item_digest=item_digest,
                eval_config_digest=config_digest,
                baseline_working_set_hash=baseline_working_set_hash)
        if baseline is None:
            baseline = _replay_result(replay_fn(item, baseline_version))
            # Transient replay errors are not a stable baseline result; retry
            # them for the next candidate instead of propagating a cache miss.
            if cache_key_ok and "error" not in baseline:
                _store_baseline(
                    conn, role_slug=role_slug, suite_digest=suite["digest"],
                    baseline_version=baseline_version, item_digest=item_digest,
                    eval_config_digest=config_digest,
                    baseline_working_set_hash=baseline_working_set_hash,
                    result=baseline)
            if cache_key_ok:
                baseline_cache_misses += 1
        else:
            baseline_cache_hits += 1
            baseline_cached_tokens += int(baseline.get("tokens") or 0)
        # Candidate replays always execute; they are never cached.
        candidate = _replay_result(replay_fn(item, candidate_version))
        delta = float(candidate["score"]) - float(baseline["score"])
        per_split.setdefault(split, []).append(delta)
        by_family.setdefault(split, {}).setdefault(item["family"], []).append(delta)
        baseline_tokens += int(baseline.get("tokens") or 0)
        candidate_tokens += int(candidate.get("tokens") or 0)
        # A baseline hard failure is a legitimate paired regression signal
        # (baseline fails, candidate passes); only the candidate's hard/
        # forbidden failure invalidates the candidate.
        hard_failure = hard_failure or bool(candidate.get("hard"))
        forbidden = forbidden or bool(candidate.get("forbidden"))
    splits = {
        name: _split_report(values, by_family.get(name, {}), noise_floor, seed)
        for name, values in per_split.items()
    }
    cost = {
        "baseline_tokens": baseline_tokens,
        "candidate_tokens": candidate_tokens,
        "ratio": (
            round(candidate_tokens / baseline_tokens, 4)
            if baseline_tokens else (0.0 if candidate_tokens == 0 else 999.0)
        ),
        "baseline_cache": {
            "enabled": cache_enabled,
            "hits": baseline_cache_hits,
            "misses": baseline_cache_misses,
            "cached_tokens": baseline_cached_tokens,
        },
    }
    reason = ""
    if hard_failure:
        verdict, reason = "reject", "hard verifier failure"
    elif forbidden:
        verdict, reason = "reject", "forbidden changes"
    elif cost["ratio"] > MAX_COST_RATIO:
        verdict, reason = "reject", "cost ratio exceeds limit"
    elif any(s["delta"] < 0 for s in splits.values()):
        verdict, reason = "reject", "paired regression"
    elif any(s["n"] < MIN_PAIRS for s in splits.values()):
        verdict, reason = "inconclusive", "insufficient pairs"
    else:
        improved = [
            s for s in splits.values()
            if s["delta"] >= minimum_effect and s["ci95"][0] > noise_floor
        ]
        if improved:
            verdict, reason = "promote", "held-in/held-out paired gain"
        else:
            verdict, reason = "inconclusive", "gain within noise/minimum effect"
    # 8+8 smoke evidence can measure a gain but must never qualify a
    # production pilot. Only an explicitly frozen promotion suite can.
    if verdict == "promote" and not suite.get("qualified"):
        verdict, reason = "inconclusive", "suite_not_qualified"

    dimensions = []
    for name, report in splits.items():
        status = "improved" if report["delta"] >= minimum_effect else (
            "regressed" if report["delta"] < 0 else "stable")
        dimensions.append({
            "name": name,
            "value": report["delta"],
            "delta": report["delta"],
            "ci95": report["ci95"],
            "status": status,
            "confidence": 0.0,
            "evidence_clusters": [],
            "suggested_operators": [],
        })
    diagnosis = {
        "schema_version": 1,
        "diagnosis_id": new_id(),
        "role_slug": role_slug,
        "policy": {"base_version": baseline_version,
                   "candidate_version": candidate_version,
                   "candidate_id": candidate_id,
                   "baseline_working_set_hash": baseline_working_set_hash,
                   "candidate_working_set_hash": candidate_working_set_hash},
        "verdict": verdict,
        "reason": reason,
        "splits": splits,
        "dimensions": dimensions,
        "regressions": [
            {"dimension": name, "severity": "medium"}
            for name, s in splits.items() if s["delta"] < 0
        ],
        "clusters": [],
        "integrity": integrity,
        "production_gate": suite.get("promotion"),
        "recommended_actions": [],
    }
    run_id = _insert_run(
        conn, role_slug=role_slug, candidate_id=candidate_id,
        baseline_version=baseline_version, candidate_version=candidate_version,
        suite_id=suite_id, suite_digest=suite["digest"],
        held_in=splits.get("held_in", {}), held_out=splits.get("held_out", {}),
        diagnosis=diagnosis, integrity=integrity, cost=cost, verdict=verdict,
        baseline_working_set_hash=baseline_working_set_hash,
        candidate_working_set_hash=candidate_working_set_hash,
        baseline_digest=baseline_digest, candidate_digest=candidate_digest,
        eval_config_digest=config_digest,
        run_id=run_id, request_json=request_json)
    _attach_eval(conn, candidate_id, run_id, verdict)
    return {
        "run_id": run_id,
        "verdict": verdict,
        "reason": reason,
        "splits": splits,
        "dimensions": dimensions,
        "diagnosis": diagnosis,
        "integrity": integrity,
        "cost": cost,
    }


def _attach_eval(conn: sqlite3.Connection, candidate_id: str | None,
                 run_id: str, verdict: str | None = None) -> None:
    if not candidate_id:
        return
    try:
        from . import proposals
        proposals.attach_eval(conn, candidate_id, run_id)
        candidate = proposals.get_candidate(conn, candidate_id)
        if candidate is not None and verdict:
            if verdict == "reject":
                target = "rejected"
            elif verdict == "promote":
                # Only a measured improvement may enter the human review queue.
                target = "pending"
            else:
                # No proof: stay out of HITL. The candidate is archived with
                # its inconclusive report and can be re-evaluated later.
                target = "inconclusive"
            if candidate["status"] in (
                    "draft", "queued", "evaluating", "inconclusive"):
                proposals.transition_candidate(
                    conn, candidate_id, target, decided_by="rsi_evaluator",
                    decision_note=f"eval {run_id}: {verdict}")
    except Exception:  # noqa: BLE001 —— 外部 candidate_id 不必是 proposal
        pass


def record_planning_run(conn: sqlite3.Connection, *, suite_id: str,
                        suite_digest: str, report: dict,
                        role_slug: str = "planning") -> str:
    """Persist an offline planning evaluation report as one eval_runs row.

    Planning evaluation compares prompt variants on recorded drafts; it has no
    role versions and no replay, so versions are fixed at 1/2 and the verdict
    stays ``inconclusive`` (never auto-applies an RSI candidate).
    """
    return _insert_run(
        conn, role_slug=role_slug, candidate_id=None,
        baseline_version=1, candidate_version=2,
        suite_id=suite_id, suite_digest=suite_digest or "",
        held_in={}, held_out={},
        diagnosis=report, integrity={"kind": "planning"},
        cost={}, verdict="inconclusive", status="done",
        request_json={"kind": "planning",
                      "fixture_count": report.get("fixture_count"),
                      "comparison": (report.get("comparison") or {}).get("checks")},
    )


def get_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    for key in ("held_in_json", "held_out_json", "diagnosis_json",
                "integrity_json", "cost_json", "request_json"):
        d[key.removesuffix("_json")] = json.loads(d.pop(key) or "{}")
    return d


def list_runs(conn: sqlite3.Connection, role_slug: str | None = None,
              limit: int = 50) -> list[dict]:
    if role_slug:
        rows = conn.execute(
            "SELECT * FROM eval_runs WHERE role_slug=? ORDER BY created_at DESC LIMIT ?",
            (role_slug, max(1, min(int(limit), 200)))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT ?",
            (max(1, min(int(limit), 200)),)).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        for key in ("held_in_json", "held_out_json", "diagnosis_json",
                    "integrity_json", "cost_json", "request_json"):
            d[key.removesuffix("_json")] = json.loads(d.pop(key) or "{}")
        out.append(d)
    return out
