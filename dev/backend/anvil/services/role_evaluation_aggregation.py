"""Aggregation / report policy for terminal roles (REE-SCOPE-3/4, REE-SCORE-4).

PM, report collector and final reviewer roles publish the task's final result,
but their personal output is only their own aggregation/report step's
deliverable contract. This policy therefore never scores task-level ``done`` /
``closed`` or ``task_deliverables``: coverage, evidence traceability, downstream
rework and review quality are all read from the role's owned step facts.

Weights (fixed in code, persisted on every row):

- contract coverage 40%: declared acceptance criteria covered by engine
  verdicts, blended with deliverable completeness;
- evidence/decision traceability 30%: deliverable refs, review decisions and
  check verdicts recorded for the step;
- downstream rework 20%: rework of the aggregation step itself (the only
  downstream signal inside the role's scope);
- review quality 10%: rejected reviews, neutral 0.6 when unreviewed.

Everything here is deterministic; no LLM judge and no writes.
"""
from __future__ import annotations

from . import role_eval_common as common
from . import role_evaluation_scope as scope

AGGREGATION_WEIGHTS: dict[str, float] = {
    "contract_coverage": 0.40,
    "evidence_traceability": 0.30,
    "downstream_rework": 0.20,
    "review_quality": 0.10,
}

POLICY_VERSION = "ree-v1"
NEUTRAL_REVIEW = 0.6
#: No dependent steps means there is no downstream-rework signal, not a zero.
NEUTRAL_DOWNSTREAM_REWORK = 0.6
_SCORED_STATUSES = frozenset({"approved", "skipped"})

#: Verdict statuses that count as a satisfied acceptance criterion.
_SATISFIED_VERDICTS = frozenset({"met", "n.a."})


def _dimension(name: str, raw: float, normalized: float, evidence: dict) -> dict:
    return common.dimension(
        name, AGGREGATION_WEIGHTS[name], raw, normalized, evidence)


def _step_coverage(step: dict) -> tuple[float, dict]:
    """Contract coverage: engine verdicts over declared acceptance + deliverables.

    Acceptance criteria are the declared contract. Coverage is the share of
    criteria with a satisfied engine verdict. When the step declares no
    criteria, deliverable presence is the only observable completeness signal.
    An approved status is not used as a substitute: the engine must record the
    verdict.
    """
    acceptance = step.get("acceptance") or []
    deliverables = step.get("deliverables") or []
    verdicts = (step.get("checks") or {}).get("verdicts_by_status") or {}
    declared = len(acceptance)
    met = sum(int(verdicts.get(status) or 0)
              for status in _SATISFIED_VERDICTS)
    components: list[float] = []
    if declared:
        components.append(min(1.0, met / declared))
    if deliverables:
        components.append(1.0)
    elif not declared:
        # Neither a declared contract nor a delivered artifact: no coverage.
        components.append(0.0)
    raw = sum(components) / len(components) if components else 0.0
    return raw, {
        "declared": declared,
        "met": min(met, declared) if declared else met,
        "deliverables": len(deliverables),
        "components": [round(value, 4) for value in components],
    }


def _step_traceability(step: dict) -> tuple[float, dict]:
    """Evidence/decision traceability: three engine-recorded channels."""
    deliverables = step.get("deliverables") or []
    reviews = step.get("reviews") or {}
    checks = step.get("checks") or {}
    channels = {
        "deliverable_refs": 1.0 if deliverables else 0.0,
        "decisions": 1.0 if int(reviews.get("total") or 0) else 0.0,
        "check_verdicts": 1.0 if int(checks.get("verdicts") or 0) else 0.0,
    }
    raw = sum(channels.values()) / len(channels)
    return raw, {
        "channels": channels,
        "reviews": int(reviews.get("total") or 0),
        "verdicts": int(checks.get("verdicts") or 0),
    }


def _downstream_rework(downstream_steps: list[dict]) -> tuple[float, dict]:
    """Share of dependent steps that ran without rework (REE-SCORE-4).

    ``downstream_steps`` are the steps that transitively depend on the role's
    aggregation step, never the aggregation step's own rework. A terminal
    aggregation step typically has no dependents, which is a neutral signal
    rather than a penalty.
    """
    if not downstream_steps:
        return NEUTRAL_DOWNSTREAM_REWORK, {
            "downstream_steps": 0, "reworked": 0, "neutral": True,
            "per_step": {}}
    reworked = sum(
        1 for step in downstream_steps if int(step.get("rework_count") or 0) > 0)
    raw = 1.0 - reworked / len(downstream_steps)
    return raw, {
        "downstream_steps": len(downstream_steps),
        "reworked": reworked,
        "neutral": False,
        "per_step": {str(step.get("step_id")): int(
            step.get("rework_count") or 0) for step in downstream_steps},
    }


def _review_quality(reviews: dict) -> tuple[float, dict]:
    total = int(reviews.get("total") or 0)
    rejected = int(reviews.get("rejected") or 0)
    if not total:
        return NEUTRAL_REVIEW, {"total": 0, "rejected": 0, "neutral": True}
    return 1.0 - rejected / total, {
        "total": total, "rejected": rejected, "neutral": False}


def _mean(values: list[float]) -> float:
    return common.mean(values) or 0.0


def _review_coverage(steps: list[dict]) -> float:
    if not steps:
        return 0.0
    reviewed = sum(
        1 for step in steps
        if int((step.get("reviews") or {}).get("total") or 0))
    return reviewed / len(steps)


def aggregation_policy(facts: dict) -> dict:
    """Score an aggregation role from its own step facts (SCRD-compatible)."""
    steps = list(facts.get("steps") or [])
    owned = len(steps)
    reviews = dict(facts.get("reviews") or {})

    coverages = [_step_coverage(step) for step in steps]
    traceabilities = [_step_traceability(step) for step in steps]
    coverage_raw = _mean([value for value, _ in coverages])
    traceability_raw = _mean([value for value, _ in traceabilities])
    rework_raw, rework_evidence = _downstream_rework(
        list(facts.get("downstream_steps") or []))
    review_raw, review_evidence = _review_quality(reviews)

    dimensions = [
        _dimension(
            "contract_coverage", coverage_raw, coverage_raw, {
                "steps": {str(step.get("step_id")): evidence
                          for step, (_, evidence) in zip(steps, coverages)},
            }),
        _dimension(
            "evidence_traceability", traceability_raw, traceability_raw, {
                "steps": {str(step.get("step_id")): evidence
                          for step, (_, evidence) in zip(
                              steps, traceabilities)},
            }),
        _dimension(
            "downstream_rework", rework_raw, rework_raw, rework_evidence),
        _dimension(
            "review_quality", review_raw, review_raw, review_evidence),
    ]
    raw_score = sum(dim["contribution"] for dim in dimensions)
    system_score = round(max(1.0, min(5.0, 1.0 + 4.0 * raw_score)), 1)

    confidence = (min(1.0, owned / 4.0)
                  * (0.6 + 0.4 * _review_coverage(steps))) if owned else 0.0

    breakdown = {
        "policy_kind": scope.POLICY_AGGREGATION,
        "policy_version": POLICY_VERSION,
        "weights": dict(AGGREGATION_WEIGHTS),
        "dimensions": dimensions,
        "insufficient_reasons": [],
    }
    evidence = {
        "policy_version": POLICY_VERSION,
        "workflow_id": facts.get("workflow_id"),
        "owned_steps": list(facts.get("owned_steps") or []),
        "step_evidence": [{
            "step_id": step.get("step_id"),
            "status": step.get("status"),
            "kind": step.get("kind"),
            "contract": step.get("contract"),
            "deliverables": step.get("deliverables"),
            "rework_count": step.get("rework_count"),
            "reviews": {
                "total": (step.get("reviews") or {}).get("total"),
                "approved": (step.get("reviews") or {}).get("approved"),
                "rejected": (step.get("reviews") or {}).get("rejected"),
            },
            "checks": step.get("checks"),
            "failure": step.get("failure"),
        } for step in steps],
        "reviews": dict(reviews),
        "failures": dict(facts.get("failures") or {}),
        "tokens": facts.get("tokens"),
        # Task status/ownership is context only; it never enters the score.
        "task_context": dict(facts.get("task_context") or {}),
    }
    return {
        "status": "scored",
        "system_score": system_score,
        "system_confidence": round(confidence, 4),
        "breakdown": breakdown,
        "evidence": evidence,
    }


def aggregation_insufficient_result(facts: dict) -> dict:
    """Insufficient evidence for an aggregation role: no score, not zero."""
    return {
        "status": scope.INSUFFICIENT_EVIDENCE,
        "system_score": None,
        "system_confidence": 0.0,
        "breakdown": {
            "policy_kind": scope.POLICY_AGGREGATION,
            "policy_version": POLICY_VERSION,
            "weights": dict(AGGREGATION_WEIGHTS),
            "dimensions": [],
            "insufficient_reasons": list(
                facts.get("insufficient_reasons") or []),
        },
        "evidence": {
            "policy_version": POLICY_VERSION,
            "workflow_id": facts.get("workflow_id"),
            "owned_steps": list(facts.get("owned_steps") or []),
            "task_context": dict(facts.get("task_context") or {}),
        },
    }


__all__ = [
    "AGGREGATION_WEIGHTS",
    "aggregation_insufficient_result",
    "aggregation_policy",
]
