"""Read-only role scope and episode facts (REE-SCOPE / REE-FACTS).

One seam for the evaluation policies: *which* workflow steps does a role own in
the final accepted workflow, and *what are the engine facts* for those steps?
This module answers only that; scoring, persistence, APIs and UI stay outside.

Rules encoded here:

- The final accepted workflow is the latest ``status='done'`` workflow for the
  task, else the latest workflow. Every other workflow is context only, so
  retries and old terminated executions are never counted twice.
- Scope is only the role's own steps. Task-level final deliverables are not a
  role's personal output and are never read here.
- Failure classification is delegated to :mod:`failure_attribution`; only its
  ``role`` verdict enters the role failure denominator. Infrastructure,
  harness and unknown failures are reported separately.
- Planner evidence comes from the final approved draft / plan artifact, never
  from a synthetic workflow step.
- Missing owned steps, missing planner evidence, or evidence that is entirely
  infrastructure/harness/unknown yields ``insufficient_evidence`` — not zero.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from . import failure_attribution
from . import role_eval_common as common
from .workflow_common import definition_accepts_task_ids

POLICY_EXECUTOR = "executor"
POLICY_AGGREGATION = "aggregation"
POLICY_PLANNER = "planner"
POLICY_KINDS = frozenset({POLICY_EXECUTOR, POLICY_AGGREGATION, POLICY_PLANNER})

STATUS_OK = "ok"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"

#: Step states that already carry an engine-recorded role outcome.
_ATTRIBUTABLE_STATUSES = frozenset({"approved", "skipped", "submitted", "rejected"})

#: Agent-written draft kinds that represent a plan.
_PLAN_DRAFT_KINDS = ("workflow", "workflow_revision")


_loads = common.loads
_rows = common.rows


def _task(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, title, status, planner, assignee FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _final_workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, status, definition_json, execution_no, created_by, "
        "created_at, finished_at, terminated_at, termination_reason, "
        "definition_hash FROM workflows WHERE task_id=? AND status='done' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id, task_id, status, definition_json, execution_no, "
            "created_by, created_at, finished_at, terminated_at, "
            "termination_reason, definition_hash FROM workflows WHERE task_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _workflow_steps(conn: sqlite3.Connection, workflow_id: str,
                    role_slug: str | None = None) -> list[dict]:
    clauses = ["workflow_id=?"]
    params: list[Any] = [workflow_id]
    if role_slug is not None:
        clauses.append("role_slug=?")
        params.append(role_slug)
    return _rows(
        conn,
        "SELECT workflow_id, step_id, title, role_slug, status, kind, gate, "
        "reviewer, acceptance_json, contract, deliverables_json, rework_count, "
        "failure_reason, run_id, depends_on_json, started_at, ended_at, "
        "submitted_at, slice_key, cycle_key, slice_kind "
        "FROM workflow_steps WHERE " + " AND ".join(clauses) +
        " ORDER BY COALESCE(started_at, '') ASC, step_id ASC",
        params)


def _role_policy_override(conn: sqlite3.Connection, role_slug: str) -> str | None:
    row = conn.execute(
        "SELECT definition_json FROM roles WHERE slug=?", (role_slug,)).fetchone()
    if row is None:
        return None
    definition = _loads(row["definition_json"], {})
    evaluation = definition.get("evaluation") if isinstance(definition, dict) else None
    policy = evaluation.get("policy") if isinstance(evaluation, dict) else None
    policy = str(policy).strip().lower() if policy else ""
    return policy if policy in POLICY_KINDS else None


def _dependents(steps: list[dict]) -> dict[str, set[str]]:
    """step_id -> set of steps that depend on it (within the workflow)."""
    out: dict[str, set[str]] = {str(step["step_id"]): set() for step in steps}
    for step in steps:
        sid = str(step["step_id"])
        for target in _loads(step.get("depends_on_json"), []):
            if str(target) in out:
                out[str(target)].add(sid)
    return out


def _is_aggregation_step(step: dict, accepts_ids: set[str],
                         dependents: dict[str, set[str]]) -> bool:
    sid = str(step["step_id"])
    if sid in accepts_ids:
        return True
    kind = str(step.get("kind") or "")
    if kind not in ("decision", "external"):
        return False
    deliverables = _loads(step.get("deliverables_json"), [])
    return not dependents.get(sid) or bool(deliverables)


def _policy_kind(conn: sqlite3.Connection, task: dict, role_slug: str,
                 owned_steps: list[dict], workflow_steps: list[dict],
                 workflow: dict | None) -> str:
    explicit = _role_policy_override(conn, role_slug)
    if explicit is not None:
        return explicit
    if str(task.get("planner") or "") == role_slug:
        return POLICY_PLANNER
    accepts_ids = definition_accepts_task_ids(
        _loads((workflow or {}).get("definition_json"), {}))
    dependents = _dependents(workflow_steps)
    if any(_is_aggregation_step(step, accepts_ids, dependents)
           for step in owned_steps):
        return POLICY_AGGREGATION
    return POLICY_EXECUTOR


def _plan_steps_from_tree(tree: Any, *, limit: int = 200) -> list[dict]:
    """Flatten a draft/definition tree into plan step summaries."""
    out: list[dict] = []

    def walk(node: Any) -> None:
        if len(out) >= limit or not isinstance(node, dict):
            return
        steps = node.get("steps")
        if not isinstance(steps, list):
            steps = node.get("children")
        if isinstance(steps, list):
            for step in steps:
                if len(out) >= limit:
                    break
                if not isinstance(step, dict):
                    continue
                sid = step.get("step_id") or step.get("id")
                if sid:
                    acceptance = step.get("acceptance")
                    if not isinstance(acceptance, list):
                        acceptance = _loads(acceptance, [])
                    depends_on = step.get("depends_on")
                    if depends_on is None:
                        depends_on = step.get("blocked_by")
                    if not isinstance(depends_on, list):
                        depends_on = _loads(depends_on, [])
                    out.append({
                        "step_id": str(sid),
                        "title": str(step.get("title") or sid),
                        "role": str(step.get("role") or step.get("role_slug") or ""),
                        "kind": str(step.get("kind") or "task"),
                        "acceptance": acceptance,
                        "depends_on": [str(dep) for dep in depends_on if dep],
                    })
                walk(step)

    walk(tree)
    return out


def _draft_history(conn: sqlite3.Connection, task_id: str) -> dict:
    """Plan-draft revision history by status (approved / rejected / ...)."""
    marks = ",".join("?" * len(_PLAN_DRAFT_KINDS))
    history = {"total": 0, "approved": 0, "rejected": 0, "pending": 0,
               "superseded": 0}
    for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM board_drafts WHERE source_task=? "
            f"AND kind IN ({marks}) GROUP BY status",
            (task_id, *_PLAN_DRAFT_KINDS)).fetchall():
        count = int(row["n"] or 0)
        history["total"] += count
        status = str(row["status"] or "")
        if status in history:
            history[status] += count
    return history


def _executed_steps(workflow_steps: list[dict]) -> list[dict]:
    return [{
        "step_id": step.get("step_id"),
        "role": step.get("role_slug"),
        "kind": step.get("kind"),
        "status": step.get("status"),
        "rework_count": int(step.get("rework_count") or 0),
    } for step in workflow_steps]


def _downstream_steps(workflow_steps: list[dict],
                      owned_step_ids: set[str]) -> list[dict]:
    """Steps transitively depending on an owned step, excluding owned steps.

    Used by the aggregation policy's downstream-rework dimension. A terminal
    aggregation step normally has no dependents, which the policy treats as a
    neutral (no-signal) dimension.
    """
    if not owned_step_ids:
        return []
    dependents = _dependents(workflow_steps)
    downstream: set[str] = set()
    stack = list(owned_step_ids)
    while stack:
        current = stack.pop()
        for nxt in dependents.get(current, ()):
            if nxt in owned_step_ids or nxt in downstream:
                continue
            downstream.add(nxt)
            stack.append(nxt)
    return [{
        "step_id": step.get("step_id"),
        "role": step.get("role_slug"),
        "kind": step.get("kind"),
        "status": step.get("status"),
        "rework_count": int(step.get("rework_count") or 0),
    } for step in workflow_steps
        if str(step.get("step_id")) in downstream]


def planner_evidence(conn: sqlite3.Connection, task_id: str,
                     workflow: dict | None,
                     workflow_steps: list[dict] | None = None) -> dict | None:
    """Final approved draft/plan artifact for the planner; never a fake step."""
    row = conn.execute(
        "SELECT id, kind, goal, tree_json, status, created_by, created_at, "
        "decided_at FROM board_drafts WHERE source_task=? AND status='approved' "
        "AND kind IN (" + ",".join("?" * len(_PLAN_DRAFT_KINDS)) + ") "
        "ORDER BY COALESCE(decided_at, '') DESC, created_at DESC, rowid DESC "
        "LIMIT 1", (task_id, *_PLAN_DRAFT_KINDS)).fetchone()
    history = _draft_history(conn, task_id)
    revision_count = history["total"]

    if row is not None:
        draft = dict(row)
        tree = _loads(draft.get("tree_json"), {})
        approved_plan = _plan_steps_from_tree(tree)
        if approved_plan:
            return {
                "source": "draft",
                "draft_id": draft["id"],
                "draft_kind": draft["kind"],
                "goal": draft.get("goal"),
                "decided_at": draft.get("decided_at"),
                "revision_count": int(revision_count or 0),
                "draft_history": history,
                "plan_steps": approved_plan,
                "workflow_steps": _executed_steps(workflow_steps or []),
                "workflow_id": (workflow or {}).get("id"),
            }

    if workflow is None:
        return None
    definition = _loads(workflow.get("definition_json"), {})
    workflow_plan = _plan_steps_from_tree(definition)
    if not workflow_plan:
        return None
    return {
        "source": "workflow",
        "draft_id": None,
        "draft_kind": None,
        "goal": None,
        "decided_at": None,
        "revision_count": int(revision_count or 0),
        "draft_history": history,
        "plan_steps": workflow_plan,
        "workflow_steps": _executed_steps(workflow_steps or []),
        "workflow_id": workflow.get("id"),
    }


def role_scope(conn: sqlite3.Connection, task_id: str,
               role_slug: str) -> dict:
    """Resolve the role's owned steps, policy kind and planner evidence.

    Read-only: performs SELECTs only.
    """
    task = _task(conn, task_id)
    if task is None:
        return {
            "task_id": task_id, "role_slug": role_slug,
            "policy_kind": POLICY_EXECUTOR, "workflow": None,
            "owned_steps": [], "workflow_steps": [], "planner_evidence": None,
        }
    workflow = _final_workflow(conn, task_id)
    all_steps: list[dict] = []
    owned: list[dict] = []
    if workflow is not None:
        all_steps = _workflow_steps(conn, str(workflow["id"]))
        owned = [step for step in all_steps
                 if str(step.get("role_slug")) == role_slug]
    policy = _policy_kind(conn, task, role_slug, owned, all_steps, workflow)
    evidence = (planner_evidence(conn, task_id, workflow, all_steps)
                if policy == POLICY_PLANNER else None)
    return {
        "task_id": task_id,
        "role_slug": role_slug,
        "policy_kind": policy,
        "workflow": workflow,
        "owned_steps": owned,
        "workflow_steps": all_steps,
        "planner_evidence": evidence,
    }


def _run_row(conn: sqlite3.Connection, run_id: Any) -> dict | None:
    if not run_id:
        return None
    row = conn.execute(
        "SELECT id, status, failure_class, suspend_kind FROM runs WHERE id=?",
        (str(run_id),)).fetchone()
    return dict(row) if row is not None else None


def _reviews_by_step(conn: sqlite3.Connection, workflow_id: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in _rows(
            conn,
            "SELECT id, step_id, decision, decider_type, created_at "
            "FROM decisions WHERE workflow_id=? ORDER BY id",
            (workflow_id,)):
        sid = str(row.get("step_id") or "")
        bucket = out.setdefault(sid, {
            "total": 0, "approved": 0, "rejected": 0, "other": 0,
            "records": [],
        })
        bucket["total"] += 1
        decision = str(row.get("decision") or "")
        if decision == "approve":
            bucket["approved"] += 1
        elif decision == "reject":
            bucket["rejected"] += 1
        else:
            bucket["other"] += 1
        bucket["records"].append({
            "id": row.get("id"),
            "decision": decision,
            "decider_type": row.get("decider_type"),
            "created_at": row.get("created_at"),
        })
    return out


def _checks_by_step(conn: sqlite3.Connection, workflow_id: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    rows = _rows(
        conn,
        "SELECT record_type, step_id, scope_step_id, classification, "
        "verdict_status FROM check_ledger WHERE workflow_id=? ORDER BY id",
        (workflow_id,))
    for row in rows:
        sid = str(row.get("scope_step_id") or row.get("step_id") or "")
        bucket = out.setdefault(sid, {
            "runs": 0, "verdicts": 0, "passed": 0, "valid_red": 0,
            "harness_error": 0, "verdicts_by_status": {},
        })
        if row.get("record_type") == "run":
            bucket["runs"] += 1
            classification = str(row.get("classification") or "")
            if classification in ("passed", "valid_red", "harness_error"):
                bucket[classification] += 1
        elif row.get("record_type") == "verdict":
            bucket["verdicts"] += 1
            verdict = str(row.get("verdict_status") or "unknown")
            statuses = bucket["verdicts_by_status"]
            statuses[verdict] = statuses.get(verdict, 0) + 1
    return out


def _tokens_by_run(conn: sqlite3.Connection, run_ids: list[str]) -> dict[str, int]:
    if not run_ids:
        return {}
    marks = ",".join("?" * len(run_ids))
    rows = conn.execute(
        f"SELECT run_id, COALESCE(SUM(input_tokens + output_tokens + "
        f"cache_read_tokens + cache_creation_tokens), 0) AS tokens "
        f"FROM token_usage WHERE run_id IN ({marks}) GROUP BY run_id",
        run_ids).fetchall()
    return {str(row["run_id"]): int(row["tokens"] or 0) for row in rows}


def _failure_fact(step: dict, run: dict | None) -> dict | None:
    if str(step.get("status") or "") != "failed":
        return None
    failure_class = run.get("failure_class") if run else None
    suspend_kind = run.get("suspend_kind") if run else None
    if not failure_class and not suspend_kind:
        failure_class = step.get("failure_reason")
    attribution = failure_attribution.attribute(
        failure_class, suspend_kind=suspend_kind)
    return {
        "attribution": attribution,
        "failure_class": failure_class,
        "suspend_kind": suspend_kind,
        "failure_reason": step.get("failure_reason"),
        "counts_toward_role": attribution == failure_attribution.ROLE,
    }


def _step_fact(step: dict, *, run: dict | None, reviews: dict,
               checks: dict, tokens: int) -> dict:
    return {
        "step_id": step["step_id"],
        "title": step.get("title"),
        "kind": step.get("kind"),
        "status": step.get("status"),
        "rework_count": int(step.get("rework_count") or 0),
        "acceptance": _loads(step.get("acceptance_json"), []),
        "contract": step.get("contract"),
        "deliverables": _loads(step.get("deliverables_json"), []),
        "run_id": step.get("run_id"),
        "failure": _failure_fact(step, run),
        "reviews": reviews,
        "checks": checks,
        "tokens": int(tokens or 0),
    }


def _empty_reviews() -> dict:
    return {"total": 0, "approved": 0, "rejected": 0, "other": 0,
            "records": []}


def _empty_checks() -> dict:
    return {"runs": 0, "verdicts": 0, "passed": 0, "valid_red": 0,
            "harness_error": 0, "verdicts_by_status": {}}


def _has_attributable_evidence(step_fact: dict) -> bool:
    if str(step_fact.get("status") or "") in _ATTRIBUTABLE_STATUSES:
        return True
    failure = step_fact.get("failure") or {}
    return bool(failure.get("counts_toward_role"))


def episode_facts(conn: sqlite3.Connection, task_id: str,
                  role_slug: str) -> dict:
    """Assemble per-step engine facts and the insufficient-evidence verdict.

    Read-only: performs SELECTs only.
    """
    resolved = role_scope(conn, task_id, role_slug)
    task = _task(conn, task_id)
    workflow = resolved["workflow"]
    workflow_id = str(workflow["id"]) if workflow else ""
    owned = resolved["owned_steps"]

    reviews_by_step = _reviews_by_step(conn, workflow_id) if workflow_id else {}
    checks_by_step = _checks_by_step(conn, workflow_id) if workflow_id else {}
    run_ids = sorted({str(step["run_id"]) for step in owned
                      if step.get("run_id")})
    tokens_by_run = _tokens_by_run(conn, run_ids)

    step_facts = []
    for step in owned:
        sid = str(step["step_id"])
        run = _run_row(conn, step.get("run_id"))
        step_facts.append(_step_fact(
            step,
            run=run,
            reviews=reviews_by_step.get(sid) or _empty_reviews(),
            checks=checks_by_step.get(sid) or _empty_checks(),
            tokens=tokens_by_run.get(str(step.get("run_id") or ""), 0),
        ))

    failures = {"role": 0, "infrastructure": 0, "harness": 0, "unknown": 0,
                "excluded": 0, "excluded_steps": [], "denominator": 0,
                "role_failure_rate": 0.0}
    excluded_ids: set[str] = set()
    for fact in step_facts:
        failure = fact.get("failure")
        if not failure:
            continue
        attribution = failure["attribution"]
        if attribution in failures:
            failures[attribution] += 1
        if attribution != failure_attribution.ROLE:
            failures["excluded"] += 1
            excluded_ids.add(str(fact["step_id"]))
    failures["excluded_steps"] = sorted(excluded_ids)
    # REE-FACTS-3: infrastructure/harness/unknown steps are not the role's
    # failure and must not widen any acceptance denominator. Score only the
    # remaining eligible steps and report the exclusions separately.
    eligible = [f for f in step_facts if str(f["step_id"]) not in excluded_ids]
    failures["denominator"] = len(eligible)
    if failures["denominator"]:
        failures["role_failure_rate"] = round(
            failures["role"] / failures["denominator"], 4)

    review_totals = {"total": 0, "approved": 0, "rejected": 0, "other": 0}
    for fact in step_facts:
        for key in review_totals:
            review_totals[key] += int(fact["reviews"].get(key) or 0)

    attributed_runs = {str(step["run_id"]) for step in owned if step.get("run_id")}
    tokens = sum(tokens_by_run.get(run_id, 0) for run_id in attributed_runs)

    totals = {
        "owned": len(eligible),
        "owned_total": len(step_facts),
        "excluded": len(excluded_ids),
        "approved": sum(1 for f in eligible if f["status"] == "approved"),
        "skipped": sum(1 for f in eligible if f["status"] == "skipped"),
        "submitted": sum(1 for f in eligible if f["status"] == "submitted"),
        "rejected": sum(1 for f in eligible if f["status"] == "rejected"),
        "failed": sum(1 for f in eligible if f["status"] == "failed"),
        "pending": sum(1 for f in eligible if f["status"] == "pending"),
        "running": sum(1 for f in eligible if f["status"] == "running"),
        "first_pass": sum(
            1 for f in eligible
            if f["status"] == "approved" and f["rework_count"] == 0),
        "rework_steps": sum(
            1 for f in eligible if f["rework_count"] > 0),
    }

    reasons: list[str] = []
    if resolved["policy_kind"] == POLICY_PLANNER:
        if resolved["planner_evidence"] is None:
            reasons.append("no_planner_evidence")
    else:
        if not step_facts:
            reasons.append("no_owned_steps")
        elif not any(_has_attributable_evidence(f) for f in step_facts):
            reasons.append(
                "all_failures_unattributable"
                if failures["excluded"]
                else "no_engine_evidence")

    return {
        "task_id": task_id,
        "role_slug": role_slug,
        "policy_kind": resolved["policy_kind"],
        "workflow_id": workflow_id or None,
        "workflow_status": (workflow or {}).get("status"),
        "owned_steps": [step["step_id"] for step in owned],
        "status": STATUS_OK if not reasons else INSUFFICIENT_EVIDENCE,
        "insufficient_reasons": reasons,
        "steps": step_facts,
        "totals": totals,
        "reviews": review_totals,
        "failures": failures,
        "tokens": tokens,
        "planner_evidence": resolved["planner_evidence"],
        "downstream_steps": _downstream_steps(
            resolved["workflow_steps"],
            {str(step["step_id"]) for step in owned}),
        "task_context": {
            "status": (task or {}).get("status"),
            "planner": (task or {}).get("planner"),
        },
    }


__all__ = [
    "INSUFFICIENT_EVIDENCE",
    "POLICY_AGGREGATION",
    "POLICY_EXECUTOR",
    "POLICY_KINDS",
    "POLICY_PLANNER",
    "STATUS_OK",
    "episode_facts",
    "failure_attribution",
    "planner_evidence",
    "role_scope",
]
