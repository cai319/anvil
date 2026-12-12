"""Planner/Cindy execution evaluation policy (REE-SCORE-5 / REE-SCOPE-5).

The planner is scored from the final approved plan artifact and engine facts,
never from a synthetic workflow step and never with the executor weights. Every
dimension is deterministic and carries raw/normalized/weight/contribution plus
the evidence it read. Task-level status is context only: it is not a weighted
dimension and cannot substitute for plan quality.

Dimension weights (fixed in code for ``ree-v1``):

- final_plan_acceptance         30%  approved final plan + draft revisions
- decomposition_dependency      25%  well-formed steps and valid dependencies
- acceptance_coverage           20%  planned steps with acceptance criteria
- downstream_first_pass         15%  executed steps approved without rework
- planning_cost                 10%  planner tokens vs role-wide baseline

Kept in its own module so the aggregation policy (ticket 04) can land without a
shared edit to the executor policy in :mod:`role_evaluation`.
"""
from __future__ import annotations

import sqlite3

from . import role_evaluation_scope as scope

POLICY_VERSION = "ree-v1"
SCORED = "scored"

#: Planner dimension weights (REE-SCORE-5); stored on every row.
PLANNER_WEIGHTS: dict[str, float] = {
    "final_plan_acceptance": 0.30,
    "decomposition_dependency_validity": 0.25,
    "acceptance_coverage": 0.20,
    "downstream_first_pass": 0.15,
    "planning_cost": 0.10,
}

NEUTRAL_COST = 0.6
NEUTRAL_DOWNSTREAM = 0.6
#: Revisions after the first subtract 15% each, floored at 40%.
REVISION_PENALTY_STEP = 0.15
MIN_REVISION_FACTOR = 0.40
#: An implicit plan accepted through the workflow is weaker evidence than an
#: explicitly approved draft.
IMPLICIT_PLAN_ACCEPTANCE = 0.5


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _dimension(name: str, raw: float, normalized: float, evidence: dict) -> dict:
    normalized = _clamp(normalized)
    weight = PLANNER_WEIGHTS[name]
    return {
        "dimension": name,
        "weight": weight,
        "raw": round(float(raw), 4),
        "normalized": round(normalized, 4),
        "contribution": round(weight * normalized, 4),
        "evidence": evidence,
    }


def _percentile(sorted_values: list[int], fraction: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    if lower == upper:
        return float(sorted_values[lower])
    weight = position - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * weight


# ---------------------------------------------------------------------------
# Dimensions
# ---------------------------------------------------------------------------

def _final_plan_acceptance(evidence: dict) -> dict:
    source = str(evidence.get("source") or "")
    revision_count = int(evidence.get("revision_count") or 0)
    if source == "draft":
        accepted = 1.0
    elif source == "workflow":
        accepted = IMPLICIT_PLAN_ACCEPTANCE
    else:
        accepted = 0.0
    revision_factor = max(
        MIN_REVISION_FACTOR,
        1.0 - REVISION_PENALTY_STEP * max(0, revision_count - 1))
    return _dimension(
        "final_plan_acceptance", accepted, accepted * revision_factor,
        {"source": source, "draft_id": evidence.get("draft_id"),
         "draft_kind": evidence.get("draft_kind"),
         "revision_count": revision_count,
         "draft_history": dict(evidence.get("draft_history") or {}),
         "accepted": accepted, "revision_factor": round(revision_factor, 4)})


def _has_cycle(edges: dict[str, set[str]]) -> bool:
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str) -> bool:
        if node in done:
            return False
        if node in visiting:
            return True
        visiting.add(node)
        for target in edges.get(node, ()):
            if visit(target):
                return True
        visiting.remove(node)
        done.add(node)
        return False

    return any(visit(node) for node in list(edges) if node not in done)


def _decomposition_dependency(plan_steps: list[dict]) -> dict:
    ids = [str(step.get("step_id") or "") for step in plan_steps]
    counts: dict[str, int] = {}
    for sid in ids:
        counts[sid] = counts.get(sid, 0) + 1
    well_formed = sum(
        1 for step, sid in zip(plan_steps, ids)
        if sid and str(step.get("title") or "").strip()
        and str(step.get("role") or "").strip() and counts[sid] == 1)
    decomposition = well_formed / len(plan_steps) if plan_steps else 0.0

    known = {sid for sid in ids if sid}
    edges: dict[str, set[str]] = {sid: set() for sid in known}
    declared = 0
    valid = 0
    for step, sid in zip(plan_steps, ids):
        for dep in step.get("depends_on") or []:
            declared += 1
            dep = str(dep)
            if dep in known and dep != sid:
                valid += 1
                edges[sid].add(dep)
    cycle = _has_cycle(edges)
    if not declared:
        dependency = 1.0
    elif cycle:
        dependency = 0.0
    else:
        dependency = valid / declared

    return _dimension(
        "decomposition_dependency_validity", (decomposition + dependency) / 2,
        (decomposition + dependency) / 2,
        {"plan_steps": len(plan_steps), "well_formed_steps": well_formed,
         "unique_step_ids": len(known), "dependencies_declared": declared,
         "valid_dependencies": valid, "cycle_detected": cycle})


def _acceptance_coverage(plan_steps: list[dict]) -> dict:
    covered = sum(
        1 for step in plan_steps
        if isinstance(step.get("acceptance"), list) and step["acceptance"])
    coverage = covered / len(plan_steps) if plan_steps else 0.0
    return _dimension(
        "acceptance_coverage", coverage, coverage,
        {"covered_steps": covered, "plan_steps": len(plan_steps)})


def _downstream_first_pass(evidence: dict, role_slug: str) -> dict:
    downstream = [
        step for step in (evidence.get("workflow_steps") or [])
        if str(step.get("role") or "") != role_slug
        and str(step.get("status") or "") == "approved"]
    if not downstream:
        return _dimension(
            "downstream_first_pass", NEUTRAL_DOWNSTREAM, NEUTRAL_DOWNSTREAM,
            {"approved": 0, "first_pass": 0, "step_ids": []})
    first_pass = sum(
        1 for step in downstream if int(step.get("rework_count") or 0) == 0)
    rate = first_pass / len(downstream)
    return _dimension(
        "downstream_first_pass", rate, rate,
        {"approved": len(downstream), "first_pass": first_pass,
         "step_ids": [step.get("step_id") for step in downstream]})


def _task_planning_tokens(conn: sqlite3.Connection, role_slug: str,
                          task_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(input_tokens + output_tokens + "
        "cache_read_tokens + cache_creation_tokens), 0) AS tokens "
        "FROM token_usage WHERE role_slug=? AND task_id=?",
        (role_slug, task_id)).fetchone()
    return int(row["tokens"] or 0) if row is not None else 0


def _planning_token_samples(conn: sqlite3.Connection,
                            role_slug: str) -> list[int]:
    rows = conn.execute(
        "SELECT COALESCE(SUM(input_tokens + output_tokens + "
        "cache_read_tokens + cache_creation_tokens), 0) AS tokens "
        "FROM token_usage WHERE role_slug=? GROUP BY task_id",
        (role_slug,)).fetchall()
    return sorted(int(row["tokens"] or 0) for row in rows
                  if int(row["tokens"] or 0) > 0)


def _planning_cost(conn: sqlite3.Connection, role_slug: str,
                   task_id: str) -> dict:
    tokens = _task_planning_tokens(conn, role_slug, task_id)
    samples = _planning_token_samples(conn, role_slug)
    if tokens <= 0 or not samples:
        return _dimension(
            "planning_cost", NEUTRAL_COST, NEUTRAL_COST,
            {"tokens": tokens, "samples": len(samples)})
    p50 = _percentile(samples, 0.50)
    p75 = _percentile(samples, 0.75)
    p90 = _percentile(samples, 0.90)
    if tokens <= (p50 or 0):
        tier = 1.0
    elif tokens <= (p75 or 0):
        tier = 0.8
    elif tokens <= (p90 or 0):
        tier = 0.5
    else:
        tier = 0.3
    return _dimension(
        "planning_cost", tier, tier,
        {"tokens": tokens, "samples": len(samples), "tier": tier,
         "p50": p50, "p75": p75, "p90": p90})


# ---------------------------------------------------------------------------
# Policy entry points
# ---------------------------------------------------------------------------

def score(conn: sqlite3.Connection, facts: dict) -> dict:
    """Score one planner episode from approved-plan and engine evidence."""
    role_slug = str(facts.get("role_slug") or "")
    evidence = facts.get("planner_evidence") or {}
    plan_steps = evidence.get("plan_steps") or []

    dimensions = [
        _final_plan_acceptance(evidence),
        _decomposition_dependency(plan_steps),
        _acceptance_coverage(plan_steps),
        _downstream_first_pass(evidence, role_slug),
        _planning_cost(conn, role_slug, str(facts.get("task_id") or "")),
    ]
    raw_score = sum(d["contribution"] for d in dimensions)
    system_score = round(max(1.0, min(5.0, 1.0 + 4.0 * raw_score)), 1)

    # Same shape as the executor confidence (REE-SCORE-6), using plan steps as
    # the sample size and acceptance coverage as the quality factor.
    acceptance = next(
        d for d in dimensions if d["dimension"] == "acceptance_coverage")
    confidence = (min(1.0, len(plan_steps) / 4.0)
                  * (0.6 + 0.4 * acceptance["normalized"])) if plan_steps else 0.0

    breakdown = {
        "policy_kind": scope.POLICY_PLANNER,
        "policy_version": POLICY_VERSION,
        "weights": dict(PLANNER_WEIGHTS),
        "dimensions": dimensions,
        "insufficient_reasons": [],
    }
    return {
        "status": SCORED,
        "system_score": system_score,
        "system_confidence": round(confidence, 4),
        "breakdown": breakdown,
        "evidence": _policy_evidence(conn, facts, evidence),
    }


def insufficient(facts: dict) -> dict:
    """Insufficient planner evidence is reported, never scored as 0/1."""
    return {
        "status": scope.INSUFFICIENT_EVIDENCE,
        "system_score": None,
        "system_confidence": 0.0,
        "breakdown": {
            "policy_kind": scope.POLICY_PLANNER,
            "policy_version": POLICY_VERSION,
            "weights": dict(PLANNER_WEIGHTS),
            "dimensions": [],
            "insufficient_reasons": list(
                facts.get("insufficient_reasons") or []),
        },
        "evidence": {
            "policy_version": POLICY_VERSION,
            "workflow_id": facts.get("workflow_id"),
            "planner_evidence": facts.get("planner_evidence"),
            "plan_steps": [],
            "downstream_steps": [],
            "task_context": dict(facts.get("task_context") or {}),
        },
    }


def _policy_evidence(conn: sqlite3.Connection, facts: dict,
                     planner: dict) -> dict:
    role_slug = str(facts.get("role_slug") or "")
    return {
        "policy_version": POLICY_VERSION,
        "workflow_id": facts.get("workflow_id"),
        "planner_evidence": {
            "source": planner.get("source"),
            "draft_id": planner.get("draft_id"),
            "draft_kind": planner.get("draft_kind"),
            "revision_count": planner.get("revision_count"),
            "draft_history": planner.get("draft_history"),
            "workflow_id": planner.get("workflow_id"),
        },
        "plan_steps": [step.get("step_id")
                       for step in (planner.get("plan_steps") or [])],
        "downstream_steps": [
            {"step_id": step.get("step_id"), "role": step.get("role"),
             "kind": step.get("kind"), "status": step.get("status"),
             "rework_count": step.get("rework_count")}
            for step in (planner.get("workflow_steps") or [])
            if str(step.get("role") or "") != role_slug],
        "tokens": _task_planning_tokens(
            conn, role_slug, str(facts.get("task_id") or "")),
        "task_context": dict(facts.get("task_context") or {}),
    }


__all__ = [
    "PLANNER_WEIGHTS",
    "POLICY_VERSION",
    "insufficient",
    "score",
]
