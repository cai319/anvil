"""Offline planning evaluation + production draft metrics (T25 / issue #82).

The evaluator replays *recorded* planner drafts for two variants:

- ``baseline``: a frozen snapshot of the planner prompt (``anvil eval planning
  snapshot``; auto-frozen from the current templates when absent).
- ``candidate``: the planner prompt rendered from the current packaged templates.

Each draft is validated with the same strict schema and dry-run expansion used
when a workflow draft is submitted (``workflow_definition.normalize_definition``
+ ``expand_step_loops`` + ``validate_definition``). Nothing is written to
``workflows``/``workflow_steps`` — this is evaluation, never execution.

CI fixtures carry pre-recorded drafts, so no real model is called. Local
desensitized briefs can be supplied as JSON fixtures with the same shape.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..util import ConflictError, now_iso
from . import workflow_definition

ROLE_SLUG = "planning"
VARIANTS = ("baseline", "candidate")
DEFAULT_LABEL = "baseline"
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class PlanningEvalError(RuntimeError):
    """Planning evaluation could not run (missing fixture/snapshot, bad label)."""


# ---- prompt snapshots ----------------------------------------------------


def root_dir() -> Path:
    """Evaluation state dir; follows ``ANVIL_PLANNING_EVAL_DIR`` or DATA_DIR.

    Resolved per call so tests that monkeypatch ``config.DATA_DIR`` stay
    isolated without touching the real data directory.
    """
    raw = os.environ.get("ANVIL_PLANNING_EVAL_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(config.DATA_DIR) / "planning-eval"


def snapshots_dir() -> Path:
    return root_dir() / "snapshots"


def estimate_tokens(text: str) -> int:
    """Deterministic token estimate: 1 per CJK char, ~4 ASCII chars per token.

    This is a structural proxy, deliberately not a model tokenizer: evaluation
    must be offline and reproducible.
    """
    cjk = 0
    other = 0
    for char in text or "":
        if ord(char) >= 0x2E80:
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 4) if other else cjk


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def candidate_prompt() -> str:
    """The planner prompt Cindy receives from the current packaged templates."""
    from ..graph import render

    return render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL


def _snapshot_path(label: str) -> Path:
    if not _LABEL_RE.match(str(label or "")):
        raise PlanningEvalError(
            f"invalid snapshot label {label!r}: use letters/digits/._- (max 64)")
    return snapshots_dir() / f"{label}.md"


def snapshot(label: str = DEFAULT_LABEL) -> dict:
    """Freeze the current planner prompt under ``label`` (default baseline)."""
    text = candidate_prompt()
    path = _snapshot_path(label)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    meta = {
        "label": label,
        "path": str(path),
        "sha256": _sha256(text),
        "chars": len(text),
        "tokens": estimate_tokens(text),
        "created_at": now_iso(),
    }
    path.with_suffix(".json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    return meta


def _read_snapshot(label: str) -> dict | None:
    path = snapshots_dir() / f"{label}.md"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    return {"label": label, "path": str(path), "prompt": text,
            "sha256": _sha256(text), "tokens": estimate_tokens(text)}


def _baseline_snapshot() -> dict:
    """Read the baseline snapshot; freeze the current prompt when missing.

    Auto-freezing keeps ``run`` usable on a fresh install, and the report marks
    ``auto_created`` so a zero token delta is not mistaken for a regression.
    """
    found = _read_snapshot(DEFAULT_LABEL)
    if found is not None:
        found["auto_created"] = False
        return found
    meta = snapshot(DEFAULT_LABEL)
    return {"label": DEFAULT_LABEL, "path": meta["path"],
            "prompt": candidate_prompt(), "sha256": meta["sha256"],
            "tokens": meta["tokens"], "auto_created": True}


def variants() -> dict[str, dict]:
    """Prompt text + token estimate for each variant."""
    baseline = _baseline_snapshot()
    candidate = candidate_prompt()
    return {
        "baseline": {
            "prompt": baseline["prompt"],
            "tokens": estimate_tokens(baseline["prompt"]),
            "sha256": _sha256(baseline["prompt"]),
            "auto_created": bool(baseline.get("auto_created")),
        },
        "candidate": {
            "prompt": candidate,
            "tokens": estimate_tokens(candidate),
            "sha256": _sha256(candidate),
            "auto_created": False,
        },
    }


def snapshot_status() -> dict:
    prompts = variants()
    return {
        "root": str(root_dir()),
        "baseline_tokens": prompts["baseline"]["tokens"],
        "candidate_tokens": prompts["candidate"]["tokens"],
        "baseline_sha256": prompts["baseline"]["sha256"],
        "candidate_sha256": prompts["candidate"]["sha256"],
        "baseline_auto_created": prompts["baseline"]["auto_created"],
    }


# ---- dry-run validation + structure -------------------------------------


def _walk_loops(steps: list, depth: int = 1, out: list | None = None):
    out = out if out is not None else []
    for step in steps:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        out.append((loop, depth))
        body = loop.get("body")
        if isinstance(body, list):
            _walk_loops([x for x in body if isinstance(x, dict)], depth + 1, out)
    return out


def _cycle_summary(loop: dict) -> tuple[int | None, bool]:
    raw = loop.get("cycles")
    if isinstance(raw, dict):
        return None, True
    if isinstance(raw, list):
        return len(raw), False
    return 0, False


def _delivers_complete(loop: dict) -> bool:
    raw = loop.get("cycles")
    if not isinstance(raw, list):
        return True  # artifact cycles are resolved at runtime; nothing static to judge
    for cycle in raw:
        if not isinstance(cycle, dict):
            return False
        raw_delivers = cycle.get("delivers")
        raw_acceptance = cycle.get("acceptance")
        if not isinstance(raw_delivers, list) or not isinstance(raw_acceptance, list):
            return False
        delivers = [x for x in raw_delivers if str(x).strip()]
        acceptance = [x for x in raw_acceptance if str(x).strip()]
        if not delivers or not acceptance:
            return False
    return True


def _structure(normalized: dict | None, expanded: dict | None) -> dict:
    if not isinstance(normalized, dict):
        return {
            "loops": 0, "max_depth": 0, "body_sizes": [],
            "cycles_declared": 0, "cycles_artifact": False,
            "expanded_slices": 0, "delivers_complete": True,
        }
    steps_key = ("steps" if isinstance(normalized.get("steps"), list)
                 else "children" if isinstance(normalized.get("children"), list)
                 else None)
    steps = normalized.get(steps_key) if steps_key else []
    loops = _walk_loops([x for x in (steps or []) if isinstance(x, dict)])
    cycles: int | None = 0
    artifact = False
    for loop, _depth in loops:
        count, is_artifact = _cycle_summary(loop)
        artifact = artifact or is_artifact
        if count is None:
            cycles = None
        elif cycles is not None:
            cycles += count
    expanded_slices = 0
    if isinstance(expanded, dict):
        expanded_steps = expanded.get("steps") or expanded.get("children") or []
        expanded_slices = sum(
            1 for s in expanded_steps
            if isinstance(s, dict) and s.get("slice_kind") == "loop_body")
    return {
        "loops": len(loops),
        "max_depth": max((depth for _loop, depth in loops), default=0),
        "body_sizes": [len(loop.get("body") or [])
                       for loop, _depth in loops],
        "cycles_declared": cycles,
        "cycles_artifact": artifact,
        "expanded_slices": expanded_slices,
        "delivers_complete": all(_delivers_complete(loop)
                                 for loop, _depth in loops),
    }


def _dry_run(conn: sqlite3.Connection, definition) -> tuple[bool, list[str], dict | None, dict | None]:
    """Strict validate + expand inside a rolled-back savepoint.

    Validation is read-only in the v2 path, but legacy loop validation can emit
    an audit event when it downgrades a subagent hint. The savepoint makes the
    whole dry run side-effect free; no workflow/draft row is ever created.
    """
    normalized = None
    expanded = None
    conn.execute("SAVEPOINT planning_eval_dry_run")
    try:
        normalized = workflow_definition.normalize_definition(conn, definition)
        expanded = workflow_definition.expand_step_loops(conn, normalized)
        workflow_definition.validate_definition(conn, definition)
        result = (True, [], normalized, expanded)
    except (ConflictError, ValueError, TypeError, KeyError) as exc:
        result = (False, [str(exc)], normalized, expanded)
    finally:
        conn.execute("ROLLBACK TO SAVEPOINT planning_eval_dry_run")
        conn.execute("RELEASE SAVEPOINT planning_eval_dry_run")
    return result


# ---- fixtures ------------------------------------------------------------


def _delivery(cycles: int) -> dict:
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": {"implement": "developer", "verify": "tester",
                          "fix": "developer", "decide": "pm"},
                "body": [
                    {"id": "implement", "role": "developer"},
                    {"id": "verify", "role": "tester",
                     "depends_on": ["implement"]},
                    {"id": "fix", "role": "developer", "depends_on": ["verify"]},
                    {"id": "decide", "role": "pm", "kind": "decision",
                     "depends_on": ["fix"], "on_reject": ["implement"]},
                ],
                "cycles": [
                    {"key": f"c{i + 1}", "title": f"切片 {i + 1}",
                     "delivers": [f"功能 {i + 1}"],
                     "acceptance": [f"验收 {i + 1}"]}
                    for i in range(cycles)
                ],
                "entry": ["数据可用"],
                "acceptance": ["整轮可演示"],
                "concurrency": "serial",
            },
        }],
    }


def _flat(steps: int) -> dict:
    out = []
    for index in range(steps):
        step = {"id": f"s{index + 1}", "title": f"步骤 {index + 1}",
                "role": "developer" if index % 2 == 0 else "tester",
                "acceptance": [f"完成 {index + 1}"]}
        if index:
            step["depends_on"] = [f"s{index}"]
        out.append(step)
    return {"schema_version": 2, "steps": out}


def default_fixtures() -> list[dict]:
    """Synthetic replay fixtures for CI (recorded drafts, no model calls)."""
    return [
        {
            "case_id": "synthetic-delivery",
            "brief": "合成简报：实现四个切片，验证后交付。",
            "drafts": {"baseline": _delivery(4), "candidate": _delivery(2)},
            "human_scores": {"baseline": 3, "candidate": 5},
        },
        {
            "case_id": "synthetic-flat",
            "brief": "合成简报：小型任务，按步骤交付。",
            "drafts": {"baseline": _flat(3), "candidate": _flat(2)},
            "human_scores": {"baseline": 3, "candidate": 4},
        },
    ]


def _cases_from_payload(payload) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("cases"), list):
            return [x for x in payload["cases"] if isinstance(x, dict)]
        if payload.get("case_id"):
            return [payload]
    raise PlanningEvalError(
        "fixture JSON must be a case object, a list of cases, or {cases: [...]}")


def load_fixtures(path: str | Path) -> list[dict]:
    """Load local (desensitized) JSON fixtures from a file or directory."""
    root = Path(path).expanduser()
    if root.is_dir():
        files = sorted(root.glob("*.json"))
    elif root.is_file():
        files = [root]
    else:
        raise PlanningEvalError(f"fixtures path not found: {root}")
    cases: list[dict] = []
    for file in files:
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PlanningEvalError(f"cannot read fixture {file}: {exc}") from exc
        cases.extend(_cases_from_payload(payload))
    if not cases:
        raise PlanningEvalError(f"no fixtures found in {root}")
    return cases


def fixtures_from_suite(suite_id: str) -> list[dict]:
    """Adapt a file-backed ``eval_suite`` into planning cases.

    Suite items carry the recorded drafts under ``item.planning``:
    ``{"drafts": {variant: definition}, "human_scores": {variant: score}}``.
    """
    from . import eval_suite

    suite = eval_suite.load_suite(suite_id)
    cases: list[dict] = []
    for item in suite["items"]:
        planning = item.get("planning") or {}
        prompt = item.get("prompt") or {}
        cases.append({
            "case_id": str(item.get("item_id")),
            "brief": str(prompt.get("task_description")
                         or prompt.get("task_title") or ""),
            "drafts": planning.get("drafts") or {},
            "human_scores": planning.get("human_scores") or {},
        })
    return cases


def _fixture_digest(fixtures: list[dict]) -> str:
    canonical = json.dumps(fixtures, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return _sha256(canonical)


# ---- evaluation ----------------------------------------------------------


def evaluate_case(conn: sqlite3.Connection, case: dict, variant: str, *,
                  planner_fn=None, prompt_tokens: int | None = None) -> dict:
    """Validate one recorded draft and return its planning metrics."""
    if variant not in VARIANTS:
        raise PlanningEvalError(f"unknown variant: {variant}")
    if planner_fn is not None:
        draft = planner_fn(case, variant)
    else:
        draft = (case.get("drafts") or {}).get(variant)
    if isinstance(draft, dict):
        valid, errors, normalized, expanded = _dry_run(conn, draft)
    else:
        valid, errors, normalized, expanded = (
            False, [f"draft for variant {variant!r} is missing"], None, None)
    structure = _structure(normalized, expanded)
    score = (case.get("human_scores") or {}).get(variant)
    if prompt_tokens is None:
        prompt_tokens = variants()[variant]["tokens"]
    return {
        "case_id": str(case.get("case_id") or ""),
        "variant": variant,
        "first_pass_valid": bool(valid),
        "errors": errors,
        "prompt_tokens": int(prompt_tokens),
        "structure": structure,
        "human_score": float(score) if isinstance(score, (int, float)) else None,
    }


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def _summary(cases: list[dict]) -> dict:
    valid = sum(1 for c in cases if c["first_pass_valid"])
    scores = [c["human_score"] for c in cases if c["human_score"] is not None]
    slices = [c["structure"]["expanded_slices"] for c in cases]
    loops = [c["structure"]["loops"] for c in cases]
    looped = [c for c in cases if c["structure"]["loops"]]
    delivers = [c["structure"]["delivers_complete"] for c in looped]
    return {
        "cases": len(cases),
        "first_pass_valid": valid,
        "first_pass_rate": round(valid / len(cases), 4) if cases else 0.0,
        "loop_count_total": sum(loops),
        "loop_count_max": max(loops, default=0),
        "max_depth": max((c["structure"]["max_depth"] for c in cases), default=0),
        "body_size_max": max((max(c["structure"]["body_sizes"], default=0)
                              for c in cases), default=0),
        "body_size_median": _median([n for c in cases
                                     for n in c["structure"]["body_sizes"]]),
        "cycles_total": sum(c["structure"]["cycles_declared"] or 0
                            for c in cases),
        "cycles_artifact_cases": sum(
            1 for c in cases if c["structure"]["cycles_artifact"]),
        "loops_le_2_rate": (round(sum(1 for n in loops if n <= 2) / len(loops), 4)
                            if loops else 0.0),
        "median_expanded_slices": _median(slices),
        "expanded_slices_total": sum(slices),
        "delivers_complete_rate": (round(sum(1 for x in delivers if x) / len(delivers), 4)
                                   if delivers else 1.0),
        "prompt_tokens": cases[0]["prompt_tokens"] if cases else 0,
        "human_score_avg": (round(sum(scores) / len(scores), 4)
                            if scores else None),
        "human_score_n": len(scores),
        "errors": [error for c in cases for error in c["errors"]],
    }


THRESHOLDS = {
    "first_pass_rate": 0.90,
    "loops_le_2_rate": 0.80,
    "token_reduction": 0.40,
}


def _compare(prompts: dict[str, dict], per_variant: dict[str, dict]) -> dict:
    base = per_variant["baseline"]["summary"]
    cand = per_variant["candidate"]["summary"]
    base_tokens = prompts["baseline"]["tokens"]
    cand_tokens = prompts["candidate"]["tokens"]
    reduction = ((base_tokens - cand_tokens) / base_tokens
                 if base_tokens else 0.0)
    delta_percent = (((cand_tokens - base_tokens) / base_tokens) * 100
                     if base_tokens else 0.0)
    slices_ok = cand["median_expanded_slices"] <= base["median_expanded_slices"]
    human_delta = None
    if (base["human_score_avg"] is not None
            and cand["human_score_avg"] is not None):
        human_delta = round(cand["human_score_avg"] - base["human_score_avg"], 4)
    checks = {
        "first_pass_rate": cand["first_pass_rate"] >= THRESHOLDS["first_pass_rate"],
        "slices_not_higher_than_baseline": slices_ok,
        "loops_le_2_rate": cand["loops_le_2_rate"] >= THRESHOLDS["loops_le_2_rate"],
        "token_reduction": reduction >= THRESHOLDS["token_reduction"],
        "human_not_worse": human_delta is None or human_delta >= 0,
    }
    return {
        "first_pass_rate_delta": round(
            cand["first_pass_rate"] - base["first_pass_rate"], 4),
        "median_expanded_slices_delta": (
            cand["median_expanded_slices"] - base["median_expanded_slices"]),
        "slices_not_higher_than_baseline": slices_ok,
        "loops_le_2_rate": cand["loops_le_2_rate"],
        "token_delta_percent": round(delta_percent, 2),
        "token_reduction": round(reduction, 4),
        "human_score_delta": human_delta,
        "thresholds": dict(THRESHOLDS),
        "checks": checks,
        "pass": all(checks.values()),
    }


def evaluate(conn: sqlite3.Connection, fixtures: list[dict], *,
             planner_fns: dict | None = None) -> dict:
    """Run every fixture for baseline vs candidate and return a report."""
    if not fixtures:
        raise PlanningEvalError("no fixtures to evaluate")
    prompts = variants()
    planner_fns = planner_fns or {}
    per_variant: dict[str, dict] = {}
    for variant in VARIANTS:
        cases = [
            evaluate_case(
                conn, case, variant,
                planner_fn=planner_fns.get(variant),
                prompt_tokens=prompts[variant]["tokens"])
            for case in fixtures
        ]
        per_variant[variant] = {"cases": cases, "summary": _summary(cases)}
    return {
        "fixture_count": len(fixtures),
        "fixture_digest": _fixture_digest(fixtures),
        "prompts": {name: {"tokens": info["tokens"],
                           "sha256": info["sha256"],
                           "auto_created": info["auto_created"]}
                    for name, info in prompts.items()},
        "variants": per_variant,
        "comparison": _compare(prompts, per_variant),
    }


def record_run(conn: sqlite3.Connection, report: dict) -> str:
    """Persist the planning report as one ``eval_runs`` row (role_eval owns it)."""
    from . import role_eval

    return role_eval.record_planning_run(
        conn,
        suite_id="planning:synthetic",
        suite_digest=str(report.get("fixture_digest") or ""),
        report=report,
    )


# ---- production metrics --------------------------------------------------


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _seconds(start, end) -> float | None:
    left, right = _parse(start), _parse(end)
    if left is None or right is None:
        return None
    return max(0.0, (right - left).total_seconds())


def production_metrics(conn: sqlite3.Connection) -> dict:
    """Draft rejection, rework and time-to-first-workflow from the live DB."""
    drafts = [dict(row) for row in conn.execute(
        "SELECT source_task, status, created_at, decided_at FROM board_drafts "
        "WHERE kind='workflow' AND source_task IS NOT NULL").fetchall()]
    by_task: dict[str, list[dict]] = {}
    statuses = {"pending": 0, "approved": 0, "rejected": 0}
    for row in drafts:
        by_task.setdefault(str(row["source_task"]), []).append(row)
        status = str(row["status"] or "pending")
        statuses[status] = statuses.get(status, 0) + 1

    decided = statuses["approved"] + statuses["rejected"]
    approved_tasks = {task for task, rows in by_task.items()
                      if any(r["status"] == "approved" for r in rows)}
    multiple = {task for task in approved_tasks
                if len(by_task.get(task) or []) > 1}
    revision_drafts = conn.execute(
        "SELECT COUNT(*) AS n FROM board_drafts "
        "WHERE kind='workflow_revision'").fetchone()["n"]

    task_created = {
        str(row["id"]): row["created_at"]
        for row in conn.execute("SELECT id, created_at FROM tasks").fetchall()}
    latencies: list[float] = []
    for row in conn.execute(
            "SELECT task_id, MIN(created_at) AS first_created FROM workflows "
            "GROUP BY task_id").fetchall():
        delta = _seconds(task_created.get(str(row["task_id"])),
                         row["first_created"])
        if delta is not None:
            latencies.append(delta)

    distinct_tasks = len(by_task)
    from . import metrics as metrics_service
    acceptance = metrics_service.acceptance_step_metrics(conn)
    return {
        "workflow_drafts": {
            "total": len(drafts),
            "pending": statuses["pending"],
            "approved": statuses["approved"],
            "rejected": statuses["rejected"],
            "drafts_per_task": (round(len(drafts) / distinct_tasks, 4)
                                if distinct_tasks else 0.0),
        },
        "draft_rejection_rate": (round(statuses["rejected"] / decided, 4)
                                 if decided else 0.0),
        "rework": {
            "tasks_with_multiple_drafts": len(multiple),
            "extra_drafts": len(drafts) - len(approved_tasks),
            "revision_drafts": int(revision_drafts or 0),
            "rework_rate": (round(len(multiple) / len(approved_tasks), 4)
                            if approved_tasks else 0.0),
        },
        "time_to_first_workflow_seconds": {
            "n": len(latencies),
            "avg": (round(sum(latencies) / len(latencies), 1)
                    if latencies else 0.0),
            "median": round(_median(latencies), 1),
        },
        **acceptance,
    }
