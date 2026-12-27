"""Shadow role execution evaluation (REE-COMPLETE / REE-SCORE / REE-PERSIST).

At a task terminal event (``done`` / ``closed``) this module computes one
deterministic executor score per evidence-backed role, from engine facts only,
and appends it to ``role_evaluations``. It never writes task/workflow state,
never blocks completion, and never feeds soak / promotion / readiness.

Policies are per role kind: executor (this module, weights 35/25/20/10/10),
planner (``role_evaluation_planner``, weights 30/25/20/15/10) and
aggregation/report (``role_evaluation_aggregation``). Unknown kinds are skipped,
never scored with the wrong policy.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from typing import Any

from .. import config
from ..util import now_iso
from . import canonical_steps
from . import role_eval_common as common
from . import role_evaluation_aggregation as aggregation
from . import role_evaluation_planner as planner_policy
from . import role_evaluation_scope as scope
from . import role_space

logger = logging.getLogger("anvil.role_evaluation")

POLICY_VERSION = "ree-v1"

SCORED = "scored"

#: Human calibration actions (REE-HUMAN-3 / REE-PERSIST-3).
ANNOTATION_ACCEPTED = "accepted"
ANNOTATION_ADJUSTED = "adjusted"
ANNOTATION_SKIPPED = "skipped"
ANNOTATION_KINDS = frozenset(
    {ANNOTATION_ACCEPTED, ANNOTATION_ADJUSTED, ANNOTATION_SKIPPED})

#: Optional human comment length cap (REE-HUMAN-6).
ANNOTATION_COMMENT_MAX = 2000


class AnnotationError(ValueError):
    """A human annotation the spec rejects (422 at the API seam)."""


#: Executor dimension weights (REE-SCORE-2); stored on every row, fixed in code.
EXECUTOR_WEIGHTS: dict[str, float] = {
    "own_step_acceptance": 0.35,
    "first_pass": 0.25,
    "process_stability": 0.20,
    "review_quality": 0.10,
    "cost": 0.10,
}

NEUTRAL_REVIEW = 0.6
NEUTRAL_COST = 0.6
LOW_CONFIDENCE_THRESHOLD = 0.4

_EXCLUDED_ROLES = frozenset({"", "human", "system", "workflow"})

#: REE-BOUNDARY-2 consumer allowlist: only these modules may call the read
#: models. Decision surfaces (soak/promotion/readiness) are deliberately absent.
READ_MODEL_CONSUMERS = frozenset({
    "anvil.api.tasks.evaluations",
    "anvil.api.roles",
    "anvil.services.rsi",
    "anvil.services.rsi_episodes",
})


def enabled() -> bool:
    return bool(getattr(config, "ROLE_EVALUATION_ENABLED", False))


#: Audit actions that mark a task as terminated rather than completed.
TERMINATION_ACTIONS = ("cancel", "close_after_termination")


def task_terminated(conn: sqlite3.Connection, task_id: str) -> bool:
    """A human/operator-terminated task has no meaningful execution score.

    Termination is the *latest* lifecycle decision: a task that was cancelled
    and later reopened is no longer terminated, even though the historical
    ``cancel`` audit row remains.
    """
    task = conn.execute(
        "SELECT status FROM tasks WHERE id=?", (str(task_id),)).fetchone()
    if task is None or str(task["status"]) != "closed":
        return False
    row = conn.execute(
        "SELECT action FROM audit WHERE task_id=? AND action IN "
        "('cancel','close_after_termination','reopen') "
        "ORDER BY id DESC LIMIT 1", (str(task_id),)).fetchone()
    return row is not None and str(row["action"]) in TERMINATION_ACTIONS


def ui_enabled() -> bool:
    return bool(getattr(config, "ROLE_EVALUATION_UI", False))


def rsi_evidence_enabled() -> bool:
    """Phase 4 gate: expose the redacted aggregate to RSI evidence (ticket 11)."""
    return bool(getattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", False))


_loads = common.loads
_rows = common.rows


# ---------------------------------------------------------------------------
# Candidate roles
# ---------------------------------------------------------------------------

def _final_workflow_id(conn: sqlite3.Connection, task_id: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='done' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,)).fetchone()
    return str(row["id"]) if row is not None else None


def _candidate_roles(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Roles with a reason to be evaluated at this task's terminal event.

    Evidence-backed executor roles own steps in the final accepted workflow.
    Task-level participants (assignee / assignees / planner) are included so a
    missing step is reported as ``insufficient_evidence`` rather than silently
    dropped.
    """
    task = conn.execute(
        "SELECT id, assignee, planner FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None:
        return []
    roles: set[str] = set()
    for value in (task["assignee"], task["planner"]):
        if value:
            roles.add(str(value))
    roles.update(
        str(row["role_slug"]) for row in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?",
            (task_id,)).fetchall() if row["role_slug"])
    workflow_id = _final_workflow_id(conn, task_id)
    if workflow_id:
        roles.update(str(row["role_slug"])
                     for row in canonical_steps.load_step_rows(conn, workflow_id)
                     if row["role_slug"])
    return sorted(role for role in roles if role not in _EXCLUDED_ROLES)


# ---------------------------------------------------------------------------
# Executor policy
# ---------------------------------------------------------------------------

_percentile = common.percentile


def _role_approved_token_samples(conn: sqlite3.Connection,
                                 role_slug: str) -> list[int]:
    """Tokens per approved step run for a role (role-wide cost baseline)."""
    # Resolve ownership before filtering legacy rows by approval. IN keeps a
    # shared run's token events single-counted across multiple physical steps.
    rows = conn.execute(
        """
        SELECT SUM(input_tokens + output_tokens + cache_read_tokens + cache_creation_tokens) AS tokens
        FROM token_usage WHERE run_id IN (
            SELECT run_id FROM workflow_slices
            WHERE role_slug=?1 AND status='approved' AND run_id IS NOT NULL
              AND slice_kind IS NOT 'loop_header'
            UNION ALL
            SELECT s.run_id FROM workflow_steps s
            WHERE s.role_slug=?1 AND s.status='approved' AND s.run_id IS NOT NULL
              AND s.slice_kind IS NOT 'loop_header'
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_slices c
                  WHERE c.workflow_id=s.workflow_id AND c.slice_id=s.step_id
                    AND c.slice_kind IS NOT 'loop_header')
        ) GROUP BY run_id
        """, (role_slug,))
    return sorted(int(row["tokens"] or 0) for row in rows
                  if int(row["tokens"] or 0) > 0)


def _cost_normalized(conn: sqlite3.Connection, role_slug: str,
                     steps: list[dict]) -> tuple[float, dict]:
    approved = [step for step in steps
                if step.get("status") == "approved" and int(step.get("tokens") or 0) > 0]
    if not approved:
        return NEUTRAL_COST, {"samples": 0, "tiers": []}
    samples = _role_approved_token_samples(conn, role_slug)
    if not samples:
        return NEUTRAL_COST, {"samples": 0, "tiers": []}
    p50 = _percentile(samples, 0.50)
    p75 = _percentile(samples, 0.75)
    p90 = _percentile(samples, 0.90)
    tiers: list[float] = []
    for step in approved:
        tokens = int(step.get("tokens") or 0)
        if tokens <= (p50 or 0):
            tier = 1.0
        elif tokens <= (p75 or 0):
            tier = 0.8
        elif tokens <= (p90 or 0):
            tier = 0.5
        else:
            tier = 0.3
        tiers.append(tier)
    return round(sum(tiers) / len(tiers), 4), {
        "samples": len(samples), "tiers": tiers,
        "p50": p50, "p75": p75, "p90": p90,
    }


_dimension = common.dimension


def _executor_policy(conn: sqlite3.Connection, facts: dict) -> dict:
    totals = facts["totals"]
    failures = facts["failures"]
    reviews = facts["reviews"]
    steps = facts["steps"]

    owned = int(totals.get("owned") or 0)
    approved = int(totals.get("approved") or 0)
    first_pass = int(totals.get("first_pass") or 0)
    rework_steps = int(totals.get("rework_steps") or 0)

    acceptance_raw = approved / owned if owned else 0.0
    first_pass_raw = first_pass / approved if approved else 0.0
    stability_raw = max(
        0.0,
        1.0 - 0.5 * float(failures.get("role_failure_rate") or 0.0)
        - 0.15 * rework_steps)
    review_total = int(reviews.get("total") or 0)
    review_rejected = int(reviews.get("rejected") or 0)
    review_raw = (1.0 - review_rejected / review_total
                  if review_total else NEUTRAL_REVIEW)
    cost_raw, cost_evidence = _cost_normalized(
        conn, str(facts["role_slug"]), steps)

    dimensions = [
        _dimension(
            "own_step_acceptance", EXECUTOR_WEIGHTS["own_step_acceptance"],
            acceptance_raw, acceptance_raw,
            {"approved": approved, "owned": owned}),
        _dimension(
            "first_pass", EXECUTOR_WEIGHTS["first_pass"],
            first_pass_raw, first_pass_raw,
            {"first_pass": first_pass, "approved": approved}),
        _dimension(
            "process_stability", EXECUTOR_WEIGHTS["process_stability"],
            stability_raw, stability_raw,
            {"role_failure_rate": failures.get("role_failure_rate"),
             "rework_steps": rework_steps,
             "denominator": failures.get("denominator")}),
        _dimension(
            "review_quality", EXECUTOR_WEIGHTS["review_quality"],
            review_raw, review_raw,
            {"total": review_total, "rejected": review_rejected}),
        _dimension(
            "cost", EXECUTOR_WEIGHTS["cost"],
            cost_raw, cost_raw, cost_evidence),
    ]
    raw_score = sum(d["contribution"] for d in dimensions)
    system_score = round(max(1.0, min(5.0, 1.0 + 4.0 * raw_score)), 1)

    reviewed_steps = sum(
        1 for step in steps if int((step.get("reviews") or {}).get("total") or 0))
    review_coverage = reviewed_steps / owned if owned else 0.0
    confidence = (min(1.0, owned / 4.0)
                  * (0.6 + 0.4 * review_coverage)) if owned else 0.0

    breakdown = {
        "policy_kind": scope.POLICY_EXECUTOR,
        "policy_version": POLICY_VERSION,
        "weights": dict(EXECUTOR_WEIGHTS),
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
            "rework_count": step.get("rework_count"),
            "tokens": step.get("tokens"),
            "reviews": {
                "total": (step.get("reviews") or {}).get("total"),
                "approved": (step.get("reviews") or {}).get("approved"),
                "rejected": (step.get("reviews") or {}).get("rejected"),
            },
            "failure": step.get("failure"),
        } for step in steps],
        "reviews": dict(reviews),
        "failures": dict(failures),
        "tokens": facts.get("tokens"),
        "task_context": dict(facts.get("task_context") or {}),
    }
    return {
        "status": SCORED,
        "system_score": system_score,
        "system_confidence": round(confidence, 4),
        "breakdown": breakdown,
        "evidence": evidence,
    }


def _insufficient_result(facts: dict) -> dict:
    return {
        "status": scope.INSUFFICIENT_EVIDENCE,
        "system_score": None,
        "system_confidence": 0.0,
        "breakdown": {
            "policy_kind": facts.get("policy_kind"),
            "policy_version": POLICY_VERSION,
            "weights": dict(EXECUTOR_WEIGHTS),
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


#: Policy-kind dispatch (REE-SCORE): one adapter table instead of an if/elif
#: ladder. Unknown kinds are absent and therefore skipped, never mis-scored.
_POLICY_SCORERS = {
    scope.POLICY_PLANNER: lambda conn, facts: planner_policy.score(conn, facts),
    scope.POLICY_AGGREGATION: lambda conn, facts: aggregation.aggregation_policy(
        facts),
    scope.POLICY_EXECUTOR: lambda conn, facts: _executor_policy(conn, facts),
}
_POLICY_INSUFFICIENT = {
    scope.POLICY_PLANNER: planner_policy.insufficient,
    scope.POLICY_AGGREGATION: aggregation.aggregation_insufficient_result,
    scope.POLICY_EXECUTOR: _insufficient_result,
}


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _role_space_version(conn: sqlite3.Connection, facts: dict) -> int | None:
    """Role space version for this evaluation (REE-PERSIST column).

    Prefer the role's step run(s) in the final accepted workflow (most common
    value, latest version on a tie), then the role's active evolution version.
    """
    run_ids = sorted({str(step["run_id"]) for step in facts.get("steps") or []
                      if step.get("run_id")})
    if run_ids:
        marks = ",".join("?" * len(run_ids))
        row = conn.execute(
            f"SELECT role_space_version, COUNT(*) AS n FROM runs "
            f"WHERE id IN ({marks}) AND role_space_version IS NOT NULL "
            "GROUP BY role_space_version "
            "ORDER BY n DESC, role_space_version DESC LIMIT 1",
            run_ids).fetchone()
        if row is not None:
            return int(row["role_space_version"])
    row = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1",
        (str(facts.get("role_slug") or ""),)).fetchone()
    return int(row["version"]) if row is not None else None


def _evaluation_snapshot_status(conn: sqlite3.Connection, facts: dict) -> str:
    """Whether this evaluation can be attributed to a published snapshot.

    An evaluation is evidence only when the final workflow was pinned and every
    run it scores was itself pinned. Legacy workflows (no fixed map), explicit
    unpinned role entries, and pre-#337 runs are marked ``unpinned`` so the
    read models can exclude them without deleting the diagnostic row.
    """
    workflow_id = facts.get("workflow_id")
    workflow_pinned = False
    if workflow_id:
        row = conn.execute(
            "SELECT role_snapshot_map, role_snapshot_status FROM workflows "
            "WHERE id=?", (str(workflow_id),)).fetchone()
        if row is None:
            return role_space.SNAPSHOT_UNPINNED
        status = row["role_snapshot_status"]
        if status is None:
            snapshot_map = common.loads(row["role_snapshot_map"], None)
            status = role_space.workflow_snapshot_status(snapshot_map)
        if status != role_space.SNAPSHOT_PINNED:
            return role_space.SNAPSHOT_UNPINNED
        workflow_pinned = True

    run_ids = sorted({str(step["run_id"]) for step in facts.get("steps") or []
                      if step.get("run_id")})
    if not run_ids and facts.get("policy_kind") == scope.POLICY_PLANNER:
        row = conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
            "AND stage='planning' "
            "ORDER BY COALESCE(started_at, '') DESC, rowid DESC LIMIT 1",
            (str(facts.get("task_id") or ""),
             str(facts.get("role_slug") or ""))).fetchone()
        if row is not None:
            run_ids = [str(row["id"])]
    if run_ids:
        marks = ",".join("?" * len(run_ids))
        statuses = {
            str(row["id"]): str(row["role_snapshot_status"] or "")
            for row in conn.execute(
                f"SELECT id, role_snapshot_status FROM runs WHERE id IN "
                f"({marks})", run_ids).fetchall()}
        if (len(statuses) == len(run_ids)
                and all(status == role_space.SNAPSHOT_PINNED
                        for status in statuses.values())):
            return role_space.SNAPSHOT_PINNED
        return role_space.SNAPSHOT_UNPINNED
    return (role_space.SNAPSHOT_PINNED if workflow_pinned
            else role_space.SNAPSHOT_UNPINNED)


def _store(conn: sqlite3.Connection, *, task_id: str, role_slug: str,
           completion_key: str, terminal_status: str,
           policy_kind: str, result: dict,
           role_space_version: int | None,
           role_snapshot_status: str) -> dict:
    existing = conn.execute(
        "SELECT * FROM role_evaluations WHERE task_id=? AND role_slug=? "
        "AND completion_key=? AND policy_version=?",
        (task_id, role_slug, completion_key, POLICY_VERSION)).fetchone()
    if existing is not None:
        return _render(dict(existing))
    evaluation_id = uuid.uuid4().hex
    conn.execute(
        "INSERT OR IGNORE INTO role_evaluations ("
        "id, task_id, role_slug, completion_key, completion_status, "
        "policy_kind, policy_version, status, system_score, system_confidence, "
        "breakdown_json, evidence_json, role_space_version, "
        "role_snapshot_status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (evaluation_id, task_id, role_slug, completion_key, terminal_status,
         policy_kind, POLICY_VERSION, result["status"], result["system_score"],
         result["system_confidence"],
         json.dumps(result["breakdown"], ensure_ascii=False, sort_keys=True),
         json.dumps(result["evidence"], ensure_ascii=False, sort_keys=True),
         role_space_version, role_snapshot_status, now_iso()))
    row = conn.execute(
        "SELECT * FROM role_evaluations WHERE task_id=? AND role_slug=? "
        "AND completion_key=? AND policy_version=?",
        (task_id, role_slug, completion_key, POLICY_VERSION)).fetchone()
    if row is None:  # pragma: no cover - INSERT OR IGNORE always resolves a row
        raise RuntimeError("role evaluation insert did not persist")
    return _render(dict(row))


def _render(row: dict) -> dict:
    row["evaluation_id"] = row.pop("id")
    row["breakdown"] = _loads(row.pop("breakdown_json", "{}"), {})
    row["evidence"] = _loads(row.pop("evidence_json", "{}"), {})
    row["insufficient_evidence"] = (
        str(row.get("status")) == scope.INSUFFICIENT_EVIDENCE)
    row["low_confidence"] = (
        float(row.get("system_confidence") or 0.0) < LOW_CONFIDENCE_THRESHOLD)
    return row


def evaluate_task(conn: sqlite3.Connection, task_id: str, *,
                  completion_key: str, terminal_status: str,
                  commit: bool = True) -> list[dict]:
    """Idempotently compute system evaluations for evidence-backed roles.

    ``completion_key`` is explicit and stable per terminal event (reopen + a
    second completion produces a different key and a new row). This function is
    best-effort: a single role's failure is logged and skipped, and callers
    additionally wrap the whole call so completion is never blocked.

    ``commit=False`` stages the rows inside the caller's transaction (a
    savepoint keeps a failed evaluation from leaking partial rows). Callers that
    need the terminal closeout to stay atomic use this and commit themselves;
    every other caller gets an independent commit after the savepoint releases.

    Executor, planner and aggregation roles are scored with their own policy.
    Unknown policy kinds are skipped entirely (no row): the table is append-only
    keyed by ``(task, role, completion_key, policy_version)``, so an immutable
    placeholder row would block a later policy from writing the real scored row
    under ``ree-v1``.
    """
    if not enabled():
        return []
    if task_terminated(conn, task_id):
        # A human/operator termination is not a completion; never score it.
        return []
    if terminal_status not in ("done", "closed"):
        raise ValueError(f"unsupported terminal status: {terminal_status!r}")
    if not completion_key:
        raise ValueError("completion_key is required")
    savepoint = "role_evaluation_write"
    # In SQLite, releasing the outermost savepoint commits. Open an explicit
    # transaction first so ``commit=False`` genuinely stages the rows for the
    # caller instead of leaking an implicit commit (and flushing unrelated
    # in-flight writes).
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN")
    conn.execute(f"SAVEPOINT {savepoint}")
    stored: list[dict] = []
    try:
        for role_slug in _candidate_roles(conn, task_id):
            try:
                facts = scope.episode_facts(conn, task_id, role_slug)
                policy_kind = facts.get("policy_kind")
                score_fn = _POLICY_SCORERS.get(policy_kind)
                insufficient_fn = _POLICY_INSUFFICIENT.get(policy_kind)
                if score_fn is None or insufficient_fn is None:
                    # Unknown policy kind: skip entirely (no placeholder row)
                    # so the append-only unique key stays free for a later
                    # policy's real scored row.
                    continue
                result = (score_fn(conn, facts)
                          if facts.get("status") == scope.STATUS_OK
                          else insufficient_fn(facts))
                # #339: an unpinned evaluation keeps its diagnostic row but
                # gets no version attribution, so it can never feed evidence.
                snapshot_status = _evaluation_snapshot_status(conn, facts)
                role_space_version = (
                    _role_space_version(conn, facts)
                    if snapshot_status == role_space.SNAPSHOT_PINNED else None)
                stored.append(_store(
                    conn, task_id=task_id, role_slug=role_slug,
                    completion_key=completion_key,
                    terminal_status=terminal_status,
                    policy_kind=policy_kind, result=result,
                    role_space_version=role_space_version,
                    role_snapshot_status=snapshot_status))
            except Exception:  # noqa: BLE001 — one role must not block the rest
                logger.exception(
                    "role evaluation failed task=%s role=%s key=%s",
                    task_id, role_slug, completion_key)
    except BaseException:
        conn.execute(f"ROLLBACK TO {savepoint}")
        conn.execute(f"RELEASE {savepoint}")
        if owns_transaction:
            conn.rollback()
        raise
    conn.execute(f"RELEASE {savepoint}")
    # Never commit a caller-owned transaction that produced no evaluation rows.
    if commit and (stored or owns_transaction):
        conn.commit()
    return stored


def annotate(conn: sqlite3.Connection, evaluation_id: str, *, kind: str,
             score: int | None = None, comment: str | None = None,
             rater: str = "human", supersedes_id: str | None = None,
             commit: bool = True) -> dict:
    """Append a human calibration annotation (REE-HUMAN-3 / REE-PERSIST-3/4).

    The system evaluation row is never updated: ``accepted`` copies its score
    into the annotation, ``adjusted`` stores the human 1–5 score, and
    ``skipped`` stores no score. Closed evaluations reject calibration (422 at
    the API seam). This writes only ``role_evaluation_annotations``; it never
    creates a HumanTodo, enters review, or changes task state.
    """
    evaluation = conn.execute(
        "SELECT id, completion_status, system_score FROM role_evaluations "
        "WHERE id=?", (evaluation_id,)).fetchone()
    if evaluation is None:
        raise LookupError("evaluation not found")
    if evaluation["completion_status"] == "closed":
        raise AnnotationError(
            "human calibration is not allowed on closed evaluations")
    if kind not in ANNOTATION_KINDS:
        raise AnnotationError(
            f"kind must be one of {sorted(ANNOTATION_KINDS)}")
    if comment is not None:
        if not isinstance(comment, str):
            raise AnnotationError("comment must be a string")
        if len(comment) > ANNOTATION_COMMENT_MAX:
            raise AnnotationError(
                f"comment must be at most {ANNOTATION_COMMENT_MAX} characters")
    if supersedes_id is not None:
        if not isinstance(supersedes_id, str):
            raise AnnotationError("supersedes_id must be a string")
        prior = conn.execute(
            "SELECT evaluation_id FROM role_evaluation_annotations WHERE id=?",
            (supersedes_id,)).fetchone()
        if prior is None:
            raise AnnotationError(
                "supersedes_id does not reference an existing annotation")
        if str(prior["evaluation_id"]) != str(evaluation_id):
            raise AnnotationError(
                "supersedes_id must reference an annotation of the same "
                "evaluation")

    if kind == ANNOTATION_ACCEPTED:
        if evaluation["system_score"] is None:
            raise AnnotationError(
                "accepted annotations require a scored evaluation; "
                "use adjusted or skipped for insufficient_evidence")
        stored_score = evaluation["system_score"]
    elif kind == ANNOTATION_ADJUSTED:
        if (isinstance(score, bool) or not isinstance(score, int)
                or not 1 <= score <= 5):
            raise AnnotationError(
                "adjusted annotations require an integer score between 1 and 5")
        stored_score = score
    else:  # skipped
        stored_score = None

    annotation_id = uuid.uuid4().hex
    created_at = now_iso()
    conn.execute(
        "INSERT INTO role_evaluation_annotations "
        "(id, evaluation_id, rater, kind, score, comment, supersedes_id, "
        "created_at) VALUES (?,?,?,?,?,?,?,?)",
        (annotation_id, evaluation_id, rater or "human", kind, stored_score,
         comment, supersedes_id, created_at))
    if commit:
        conn.commit()
    return {
        "id": annotation_id,
        "evaluation_id": evaluation_id,
        "rater": rater or "human",
        "kind": kind,
        "score": stored_score,
        "comment": comment,
        "supersedes_id": supersedes_id,
        "created_at": created_at,
    }


def _latest_annotation(conn: sqlite3.Connection,
                       evaluation_id: str) -> dict | None:
    """Latest annotation per rater; only ``human`` can write today."""
    row = conn.execute(
        "SELECT id, evaluation_id, rater, kind, score, comment, supersedes_id, "
        "created_at FROM role_evaluation_annotations "
        "WHERE evaluation_id=? AND rater=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (evaluation_id, "human")).fetchone()
    return dict(row) if row is not None else None


def for_task(conn: sqlite3.Connection, task_id: str, *,
             include_closed: bool = True,
             include_human: bool = True) -> list[dict]:
    """Read model: latest evaluation per role + latest human annotation.

    Reads historical rows even when the feature flag is off (shadow rollback
    keeps past records readable). ``include_human=False`` projects out every
    per-task human calibration field: role tokens may see system scores but not
    comments, rater identity or human scores (REE-READ-4 / invariant 12). The
    human caller keeps the full read model. A terminated task reads as empty:
    termination is not a completion and any historical rows are not evidence.
    """
    if task_terminated(conn, task_id):
        return []
    rows = _rows(
        conn,
        "SELECT * FROM role_evaluations WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC", (task_id,))
    latest: dict[str, dict] = {}
    for row in rows:
        if not include_closed and row.get("completion_status") == "closed":
            continue
        role = str(row.get("role_slug") or "")
        if role in latest:
            continue
        rendered = _render(dict(row))
        annotation = (_latest_annotation(conn, str(rendered["evaluation_id"]))
                      if include_human else None)
        rendered["human_annotation"] = annotation
        human_score = annotation["score"] if annotation else None
        rendered["human_score"] = human_score
        system_score = rendered.get("system_score")
        rendered["delta"] = (
            round(human_score - system_score, 1)
            if human_score is not None and system_score is not None else None)
        latest[role] = rendered
    return [latest[role] for role in sorted(latest)]


# ---------------------------------------------------------------------------
# Role aggregate read model (REE-READ-2 / REE-READ-4)
# ---------------------------------------------------------------------------

_DISTRIBUTION_BUCKETS = ("1", "2", "3", "4", "5")


_mean = common.mean
_median = common.median


def _score_bucket(score: float) -> str:
    """Nearest integer 1–5 bucket (half-up; human anchors are integers)."""
    bucket = int(float(score) + 0.5)
    bucket = max(1, min(5, bucket))
    return str(bucket)


def _distribution(scores: list[float]) -> dict[str, int]:
    buckets = {key: 0 for key in _DISTRIBUTION_BUCKETS}
    for score in scores:
        buckets[_score_bucket(score)] += 1
    return buckets


def _score_summary(rows: list[dict]) -> dict:
    """Aggregate one set of evaluation rows (n includes insufficient rows)."""
    scored = [row for row in rows if row.get("system_score") is not None]
    scores = [float(row["system_score"]) for row in scored]
    low_confidence = sum(
        1 for row in scored
        if float(row.get("system_confidence") or 0.0) < LOW_CONFIDENCE_THRESHOLD)
    return {
        "n": len(rows),
        "scored": len(scored),
        "mean": _mean(scores),
        "median": _median(scores),
        "distribution": _distribution(scores),
        "insufficient": sum(
            1 for row in rows
            if str(row.get("status")) == scope.INSUFFICIENT_EVIDENCE),
        "low_confidence": low_confidence,
    }


def _trend(rows: list[dict]) -> list[dict]:
    """Daily mean of scored rows, ascending; last 30 periods for display."""
    periods: dict[str, list[float]] = {}
    for row in rows:
        if row.get("system_score") is None:
            continue
        period = str(row.get("created_at") or "")[:10]
        periods.setdefault(period, []).append(float(row["system_score"]))
    points = [
        {"period": period, "n": len(values), "mean": _mean(values)}
        for period, values in sorted(periods.items())
        if period
    ]
    return points[-30:]


def _human_override(conn: sqlite3.Connection, role_slug: str,
                    since: str | None, until: str | None) -> dict | None:
    """Latest annotation per (evaluation, rater); never returns comments.

    ``override_rate`` is the share of annotated evaluations whose latest human
    decision is ``adjusted`` (skipped is an abstention, not an override).
    """
    sql = (
        "SELECT a.evaluation_id, a.rater, a.kind, a.score, a.created_at, "
        "e.system_score FROM role_evaluation_annotations a "
        "JOIN role_evaluations e ON e.id = a.evaluation_id "
        "WHERE e.role_slug=? "
        "AND (e.role_snapshot_status IS NULL "
        "OR e.role_snapshot_status != 'unpinned')")
    params: list[Any] = [role_slug]
    if since:
        sql += " AND e.created_at >= ?"
        params.append(since)
    if until:
        sql += " AND e.created_at <= ?"
        params.append(until)
    sql += " ORDER BY a.created_at ASC, a.rowid ASC"
    latest: dict[tuple[str, str], dict] = {}
    for row in _rows(conn, sql, params):
        latest[(str(row["evaluation_id"]), str(row["rater"]))] = row
    if not latest:
        return None
    annotations = list(latest.values())
    accepted = sum(1 for row in annotations if row["kind"] == "accepted")
    adjusted = sum(1 for row in annotations if row["kind"] == "adjusted")
    skipped = sum(1 for row in annotations if row["kind"] == "skipped")
    human_scores = [float(row["score"]) for row in annotations
                    if row["kind"] == "adjusted" and row.get("score") is not None]
    deltas = [
        float(row["score"]) - float(row["system_score"])
        for row in annotations
        if row["kind"] == "adjusted" and row.get("score") is not None
        and row.get("system_score") is not None
    ]
    return {
        "annotated": len(annotations),
        "accepted": accepted,
        "adjusted": adjusted,
        "skipped": skipped,
        "override_rate": round(adjusted / len(annotations), 4),
        "mean_human_score": _mean(human_scores),
        "mean_delta": _mean(deltas),
    }


def for_role(conn: sqlite3.Connection, role_slug: str, *,
             since: str | None = None, until: str | None = None) -> dict:
    """Read-only aggregate for one role (REE-READ-2), never cross-role.

    ``n`` counts every row in range (scored + ``insufficient_evidence``); mean,
    median, distribution and trend use scored rows only. ``n < 5`` sets
    ``insufficient_sample`` so the UI can suppress misleading trends. Human
    comments are never selected into the response (REE-READ-4).
    """
    sql = "SELECT * FROM role_evaluations WHERE role_slug=?"
    params: list[Any] = [role_slug]
    if since:
        sql += " AND created_at >= ?"
        params.append(since)
    if until:
        sql += " AND created_at <= ?"
        params.append(until)
    sql += " ORDER BY created_at ASC, rowid ASC"
    all_rows = _rows(conn, sql, params)
    # A terminated task is not a completion: its rows are not evidence. Reopened
    # tasks are no longer terminated (the helper checks the latest decision).
    all_rows = [row for row in all_rows
                if not task_terminated(conn, str(row.get("task_id") or ""))]
    # #339: exclude unpinned/migration samples at the query seam; the rows stay
    # available for per-task diagnosis.
    rows = [row for row in all_rows
            if str(row.get("role_snapshot_status") or "")
            != role_space.SNAPSHOT_UNPINNED]
    excluded_unpinned = len(all_rows) - len(rows)

    summary = _score_summary(rows)
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("policy_kind") or ""), []).append(row)
    return {
        "role_slug": role_slug,
        "enabled": enabled(),
        "ui_enabled": ui_enabled(),
        "since": since,
        "until": until,
        **summary,
        "excluded_unpinned": excluded_unpinned,
        "insufficient_sample": summary["n"] < 5,
        "by_policy_kind": {
            kind: _score_summary(kind_rows)
            for kind, kind_rows in sorted(grouped.items())
        },
        "trend": _trend(rows),
        "human_override": _human_override(conn, role_slug, since, until),
    }


def rsi_evidence_block(conn: sqlite3.Connection, role_slug: str) -> dict:
    """Redacted evaluation aggregate for RSI evidence and ``rsi show``.

    REE-SHADOW-4 / REE-BOUNDARY-3: roles see aggregate trends only. Per-task
    rows (task ids, per-task scores/confidence) and every human calibration
    field stay out of the block, so a role prompt cannot reconstruct per-task
    feedback. The block is read-only and is never consumed by soak / promotion /
    rollback / readiness.
    """
    aggregate = for_role(conn, role_slug)
    return {
        "policy_version": POLICY_VERSION,
        "n": aggregate["n"],
        "scored": aggregate["scored"],
        "mean": aggregate["mean"],
        "median": aggregate["median"],
        "distribution": aggregate["distribution"],
        "insufficient": aggregate["insufficient"],
        "low_confidence": aggregate["low_confidence"],
        "excluded_unpinned": aggregate["excluded_unpinned"],
        "insufficient_sample": aggregate["insufficient_sample"],
        "by_policy_kind": aggregate["by_policy_kind"],
        "human_override": aggregate["human_override"],
        "trend": aggregate["trend"],
    }


def delete_for_task(conn: sqlite3.Connection, task_id: str) -> None:
    """Physically delete a task's shadow evaluations (task-deletion cascade).

    Evaluations and annotations are append-only while the task exists; hard
    task deletion is the only cleanup path. This is the owning-module seam so
    callers never issue their own DELETE against these tables. The caller owns
    the transaction; this never commits.
    """
    tid = str(task_id)
    conn.execute(
        "DELETE FROM role_evaluation_annotations WHERE evaluation_id IN "
        "(SELECT id FROM role_evaluations WHERE task_id=?)", (tid,))
    conn.execute("DELETE FROM role_evaluations WHERE task_id=?", (tid,))


__all__ = [
    "ANNOTATION_ACCEPTED",
    "ANNOTATION_ADJUSTED",
    "ANNOTATION_COMMENT_MAX",
    "ANNOTATION_KINDS",
    "ANNOTATION_SKIPPED",
    "AnnotationError",
    "EXECUTOR_WEIGHTS",
    "LOW_CONFIDENCE_THRESHOLD",
    "POLICY_VERSION",
    "READ_MODEL_CONSUMERS",
    "SCORED",
    "annotate",
    "delete_for_task",
    "enabled",
    "evaluate_task",
    "for_role",
    "for_task",
    "rsi_evidence_block",
    "rsi_evidence_enabled",
    "ui_enabled",
]
