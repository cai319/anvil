#!/usr/bin/env python3
"""v1.8x #241: performance and isolation gates for the execution model.

The harness builds one deterministic **200-Slice** fixture (50 cycles x 4
logical steps; no network, no real LLM, fixed inputs) and measures:

* ``cold_packet`` — ``context_packet.build_context_packet`` for every Slice;
* ``warm_packet`` — the incremental warm wake packet for every Slice (the
  recovery point is treated as verifiable: the Slot is bound first);
* ``spawn`` — first ``session_slots.decide`` + ``bind`` for a Slice with no
  Slot (fresh native session);
* ``resume`` — ``session_slots.decide`` when a valid, unexpired Slot exists;
* ``recovery`` — ``decide`` after the native session is lost, falling back to
  ``fresh_with_handoff`` (spec §4.9: unverifiable recovery point ⇒ fresh);
* ``rework`` — cold packet rebuild after a Slice is reset for rework;
* ``context_packet`` (#483) — profile of every cold packet (chars, estimated
  tokens, SQL statement count) compared against the fixed baseline/targets so
  priority-ordered trimming and batched source loading regressions fail hard.

Isolation is a **separate gate** from performance (spec Appendix I / §4.15):
``check_isolation`` verifies that every Slice's inbox and warm packet expose
exactly its own raw marker and never a sibling Slice's marker. A fast
performance result never excuses a leak.

Fixed methodology (acceptance criterion "fixture, machine, cache state and
repeat count are fixed"):

* fixture: deterministic, content-hashed ids derived from ``workflow_id`` and
  ``cycle_key`` (same seed data on every run);
* cache state: one warm-up round before the measured rounds; all builds run
  against a single in-process SQLite connection so page cache is warm;
* repeat count: ``REPEAT_ROUNDS`` rounds of all 200 Slices per metric;
* p95: linear-interpolated percentile over every measured build.

Usage::

    cd dev
    python -m scripts.benchmarks.v18x_perf --output /tmp/v18x-perf.json

Exit code is 0 only when every performance and isolation gate passes.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from anvil import config
from anvil.db import connect
from anvil.db.v18x_evidence import (
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import (
    agent_inbox,
    context_packet,
    cycle_split_plan as plan_service,
    roles as roles_service,
    session_slots,
    working_set,
    workflow as wf_service,
)
from anvil.util import now_iso

from .timing import summarize

# ---------------------------------------------------------------------------
# Fixed fixture shape
# ---------------------------------------------------------------------------

TASK_ID = "perf-task"
WORKFLOW_STEP_ID = "P1"
LOOP_ITEM_ID = "perf-loop"
CYCLES = 50
SLICES_PER_CYCLE = 4
SLICE_COUNT = CYCLES * SLICES_PER_CYCLE  # 200
REPEAT_ROUNDS = 5
WARMUP_ROUNDS = 1
ROLE = "developer"
VERIFY_EXECUTOR_ROLE = "tester"
VERIFIER_ROLE = "reviewer"
MARKER_ROLE = "pm"

# Runtime data paths that must point at an isolated, empty temp directory.
# The Context Packet reads role principles/memory from ``AGENTS_DIR``; a real
# workspace with untracked ``data/agents/<role>/MEMORY.md`` would otherwise
# change packet size/token metrics between machines.
_ISOLATED_RUNTIME_PATHS: tuple[tuple[str, str, str], ...] = (
    ("DATA_DIR", "ANVIL_DATA_DIR", ""),
    ("AGENTS_DIR", "ANVIL_AGENTS_DIR", "agents"),
    ("REPOS_DIR", "ANVIL_REPOS_DIR", "repos"),
    ("TASK_WORKSPACES_DIR", "ANVIL_TASK_WORKSPACES_DIR", "task-workspaces"),
    ("KNOWLEDGE_REPOS_DIR", "ANVIL_KNOWLEDGE_REPOS_DIR", "knowledge-repos"),
    ("CHANNELS_DIR", "ANVIL_CHANNELS_DIR", "channels"),
    ("ROLE_EVAL_DIR", "ANVIL_ROLE_EVAL_DIR", "eval"),
    ("RUNTIME_PROPOSALS_DIR", "ANVIL_RUNTIME_PROPOSALS_DIR",
     "runtime-proposals"),
    ("ROLE_IMPORTS_DIR", "ANVIL_ROLE_IMPORTS_DIR", "imports"),
    ("SQLITE_PATH", "ANVIL_SQLITE_PATH", "anvil.db"),
    ("GRAPH_DB_PATH", "ANVIL_GRAPH_DB_PATH", "anvil-graph.db"),
)


@contextmanager
def _isolated_runtime_data():
    """Redirect runtime data/agent paths to a fresh temp dir for the fixture."""
    saved_attrs = {
        attr: getattr(config, attr) for attr, _env, _rel in _ISOLATED_RUNTIME_PATHS
    }
    saved_env = {
        env_name: os.environ.get(env_name)
        for _attr, env_name, _rel in _ISOLATED_RUNTIME_PATHS
    }
    with tempfile.TemporaryDirectory(prefix="anvil-v18x-data-") as tmp:
        root = Path(tmp)
        for attr, env_name, rel in _ISOLATED_RUNTIME_PATHS:
            path = root / rel if rel else root
            if rel.endswith(".db"):
                path.parent.mkdir(parents=True, exist_ok=True)
            else:
                path.mkdir(parents=True, exist_ok=True)
            setattr(config, attr, path)
            os.environ[env_name] = str(path)
        try:
            yield root
        finally:
            for attr, path in saved_attrs.items():
                setattr(config, attr, path)
            for env_name, value in saved_env.items():
                if value is None:
                    os.environ.pop(env_name, None)
                else:
                    os.environ[env_name] = value

# ---------------------------------------------------------------------------
# Budgets (milliseconds, p95)
#
# Rationale: measured on the development machine (see the report's ``meta``),
# every path is a handful of milliseconds. Budgets are set ~10-25x above the
# measured p95 so a loaded CI runner stays green, while an order-of-magnitude
# regression (e.g. an accidental quadratic query or N+1 per Slice) still
# fails. Warm wake follows spec Appendix I (<=500ms end-to-end); the measured
# value here is packet construction only, so the budget is tighter.
# Re-baseline with ``python -m scripts.benchmarks.v18x_perf`` when the fixture
# or the read model intentionally changes.
# ---------------------------------------------------------------------------

BUDGETS_MS = {
    "cold_packet_p95_ms": 25.0,
    "warm_packet_p95_ms": 20.0,
    "spawn_p95_ms": 15.0,
    "resume_p95_ms": 10.0,
    "recovery_p95_ms": 10.0,
    "rework_p95_ms": 25.0,
}

BUDGET_RATIONALE = {
    "cold_packet_p95_ms": (
        "one full Context Packet over 200 Slices (cycle materials, working "
        "sets, evidence). Local p95 is <1ms; 25ms leaves headroom for a "
        "shared/noisy CI runner while a 50x+ N+1 or quadratic assembly "
        "regression still fails."),
    "warm_packet_p95_ms": (
        "incremental wake packet only (wake note + unread + state). Well "
        "under the 500ms spec target to leave room for delivery."),
    "spawn_p95_ms": (
        "fresh session decision + Slot bind for one Slice (includes commit)."),
    "resume_p95_ms": (
        "resume predicate decision when the bound Slot is valid (read only)."),
    "recovery_p95_ms": (
        "lost-session recovery decision (falls back to fresh_with_handoff)."),
    "rework_p95_ms": (
        "cold packet rebuild for a Slice after rework reset; same shape as "
        "the cold budget."),
}

# ---------------------------------------------------------------------------
# #483: Context Packet size / token / query / assembly-time targets
#
# ``CONTEXT_PACKET_BASELINE`` is the fixed 200-Slice baseline measured before
# priority-ordered optional trimming and batched source loading (the cold p95
# matches the committed #492 quality-gate baseline; chars/tokens/queries are
# deterministic for this fixture). Targets require: no growth in packet size or
# token cost, at least 35% fewer assembly queries, and cold assembly within the
# hard 25ms budget (or <=1.10x the v1.72.1/committed baseline per spec
# Appendix I). Deterministic targets are gated hard so N+1 / duplicate
# assembly regressions fail regardless of runner noise.
# ---------------------------------------------------------------------------

CONTEXT_PACKET_BASELINE = {
    # #500 review: required evidence_contract/verification_contract blocks
    # necessarily add content to every Slice packet of the legacy-loop fixture.
    # Rendering was compacted first (from the initial 943.7 chars / 366.45
    # tokens draft baseline down to the minimal contract text below); the
    # residual growth is the required contract block itself.
    "packet_chars_mean": 687.2,
    "packet_tokens_mean": 262.2,
    "assembly_queries_mean": 82.0,
    "cold_packet_p95_ms": 0.6353,
}

CONTEXT_PACKET_TARGETS = {
    "packet_chars_mean_max": 721.5,
    "packet_tokens_mean_max": 275.0,
    "assembly_queries_mean_max": 53.0,
    "cold_packet_p95_ms_max": BUDGETS_MS["cold_packet_p95_ms"],
    "cold_packet_p95_ms_baseline_max_ratio": 1.10,
}

CONTEXT_PACKET_TARGET_RATIONALE = {
    "packet_chars_mean_max": (
        "No packet-size growth vs the compacted #500 contract baseline: at "
        "most +5% (687.2 chars mean over the 200-Slice fixture; the required "
        "evidence/verification contract blocks add ~130 chars/Slice after "
        "compaction)."),
    "packet_tokens_mean_max": (
        "No token-cost growth vs the compacted #500 contract baseline: at "
        "most +5% (262.2 tokens mean, well under the 32000-token SLO "
        "ceiling)."),
    "assembly_queries_mean_max": (
        "At least 35% fewer SQL statements per packet than the 82.0-query "
        "baseline; dependency/material/evidence loading must stay batched "
        "and duplicate task-knowledge assembly must not return."),
    "cold_packet_p95_ms_max": (
        "Hard 25ms budget for cold 200-Slice packet assembly (spec Appendix "
        "I allows a hard budget or <=1.10x the v1.72.1 baseline)."),
    "cold_packet_p95_ms_baseline_max_ratio": (
        "Spec Appendix I relative ceiling: <=1.10x the committed baseline "
        "when the hard 25ms budget is not the binding gate."),
}


def plan_document(cycles: int = CYCLES) -> dict:
    """Deterministic Split Plan: 4 logical steps per cycle (entry first)."""
    steps = [
        ("impl", "实现", None, None),
        ("build", "构建", "impl", None),
        ("review", "评审", "impl", None),
        ("verify", "验证", "impl", VERIFIER_ROLE),
    ]
    plan_cycles = []
    for index in range(cycles):
        key = f"C{index:03d}"
        logical_steps = []
        for logical_id, title, dep, verifier in steps:
            step = {
                "logical_step_id": logical_id,
                "title": title,
                "acceptance": [f"{logical_id} ok"],
            }
            if dep:
                step["depends_on"] = [dep]
            if verifier:
                step["verifier_role"] = verifier
            logical_steps.append(step)
        plan_cycles.append({
            "cycle_key": key,
            "title": f"Cycle {index}",
            "delivers": [f"deliverable-{index}"],
            "acceptance": [f"cycle {index} accepted"],
            "entry": [f"brief-{index}.md"],
            "materials": [{
                "kind": "note", "ref": f"brief-{index}",
                "must_read": True,
            }],
            "slice_order": [step[0] for step in steps],
            "entry_logical_step_id": "impl",
            "role_overrides": {
                "impl": ROLE, "build": ROLE, "review": ROLE,
                "verify": VERIFY_EXECUTOR_ROLE,
            },
            "logical_steps": logical_steps,
        })
    return {"cycles": plan_cycles}


# ---------------------------------------------------------------------------
# Fixture construction (deterministic; not part of any measured path)
# ---------------------------------------------------------------------------

def build_fixture(db_path: str | Path, *,
                  cycles: int = CYCLES) -> dict:
    """Create the fixed 200-Slice fixture and return its handles.

    Returns ``{"conn", "task_id", "workflow_id", "cycles", "slices"}`` where
    ``slices`` is the ordered list of ``workflow_slices`` rows.
    """
    conn = connect(str(db_path))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,description,acceptance_json,"
        " created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
        (TASK_ID, "v1.8x perf fixture", "in_progress",
         "fixed 200-slice performance fixture", '["perf fixture"]', now, now),
    )
    for slug in ("developer", "tester", "reviewer"):
        roles_service.create(
            conn, slug=slug, display_name=slug, definition={})
    conn.commit()

    wf = wf_service.create_workflow(conn, TASK_ID, {
        "steps": [{
            "id": WORKFLOW_STEP_ID, "title": "split plan",
            "role": ROLE, "kind": "plan_slices",
        }],
    })
    workflow_id = wf["id"]

    submitted = plan_service.submit_split_plan(
        conn, workflow_id, LOOP_ITEM_ID, WORKFLOW_STEP_ID,
        plan_document(cycles))
    plan_service.publish_split_plan(conn, submitted["plan_id"])

    cycle_rows = [
        dict(row) for row in conn.execute(
            "SELECT * FROM cycles WHERE workflow_id=? ORDER BY cycle_key",
            (workflow_id,))
    ]
    for cycle in cycle_rows:
        slices = [
            dict(row) for row in conn.execute(
                "SELECT * FROM workflow_slices WHERE cycle_id=? "
                "ORDER BY slice_index", (cycle["cycle_id"],))
        ]
        entry = next(row for row in slices if row["is_entry_slice"])
        sequential = [
            row for row in slices
            if not row["is_entry_slice"] and row["slice_id"] != next(
                (r["slice_id"] for r in slices
                 if _is_verify_slice(r)), None)
        ]
        published = working_set.publish_working_set(
            conn, cycle["cycle_id"], {
                "scope": f"cycle {cycle['cycle_key']}",
                "constraints": ["no sibling raw conversation"],
                "open_questions": [],
                "artifacts": [f"artifact-{cycle['cycle_key']}"],
                "next_steps": ["build", "review", "verify"],
            },
            source_slice_id=entry["slice_id"])
        for row in sequential:
            working_set.bind_working_set(
                conn, row["slice_id"],
                working_set_id=published["working_set_id"])
        for row in slices:
            if not _is_verify_slice(row):
                continue
            shadow_candidate_version(
                conn, workflow_id=workflow_id, slice_id=row["slice_id"],
                kind="git", ref=f"git:{row['slice_id']}", created_at=now)
            shadow_agent_evidence(
                conn, task_id=TASK_ID, workflow_id=workflow_id,
                slice_id=row["slice_id"],
                payload=[{"check": "suite passed"}], submitted_at=now)

    # Dependencies read pending as unsatisfied; mark the prerequisite Slices
    # approved so every required block is delivered instead of blocked.
    conn.execute(
        "UPDATE workflow_slices SET status='approved' "
        "WHERE workflow_id=? AND is_entry_slice=1", (workflow_id,))
    conn.execute(
        "UPDATE workflow_slices SET status='approved' "
        "WHERE workflow_id=? AND logical_step_id IN ('build','review')",
        (workflow_id,))
    conn.commit()

    # The fixture proper is the 200 loop Slices; the flat split-plan producer
    # (P1) exists only to publish the plan and is not part of the measured set.
    slices = [
        dict(row) for row in conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? "
            "AND cycle_id IS NOT NULL ORDER BY cycle_id, slice_index",
            (workflow_id,))
    ]
    # One raw marker activity per Slice (emitted by another role so the Slice
    # owner's inbox sees it). Isolation asserts sibling markers never appear.
    from anvil.services import ledger
    for row in slices:
        ledger.emit_activity(
            conn, kind="comment", task_id=TASK_ID, role_slug=MARKER_ROLE,
            payload={"body": marker_for(row["slice_id"])},
            workflow_id=workflow_id, step_id=row["slice_id"],
            slice_key=row["cycle_id"])
    conn.commit()
    return {
        "conn": conn,
        "task_id": TASK_ID,
        "workflow_id": workflow_id,
        "cycles": cycle_rows,
        "slices": slices,
    }


def marker_for(slice_id: str) -> str:
    return f"SLICE-RAW:{slice_id}"


def _is_verify_slice(row: dict) -> bool:
    text = f"{row.get('logical_step_id') or ''} {row.get('title') or ''}".lower()
    return bool(row.get("verifier_role")) or any(
        word in text for word in ("verify", "验证"))


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------

def _timed(fn) -> float:
    started = time.perf_counter()
    fn()
    return (time.perf_counter() - started) * 1000.0


def _cold_packet(conn: sqlite3.Connection, row: dict):
    return context_packet.build_context_packet(
        conn, task_id=TASK_ID, workflow_id=row["workflow_id"],
        slice_id=row["slice_id"], role_slug=row["role_slug"] or ROLE)


def _warm_packet(conn: sqlite3.Connection, row: dict):
    return context_packet.build_context_packet(
        conn, task_id=TASK_ID, workflow_id=row["workflow_id"],
        slice_id=row["slice_id"], role_slug=row["role_slug"] or ROLE,
        warm=True, wake_note="resume from verified recovery point",
        recovery_point_verified=True, recovery_location="sess-perf")


def _slot_coordinates(row: dict) -> dict:
    return {
        "role_slug": row["role_slug"] or ROLE,
        "task_id": TASK_ID,
        "workflow_id": row["workflow_id"],
        "slice_id": row["slice_id"],
        "stage": "work",
    }


def measure_packets(conn: sqlite3.Connection, slices: list[dict], *,
                    repeats: int = REPEAT_ROUNDS,
                    warmup: int = WARMUP_ROUNDS) -> dict:
    """Measure cold and warm packet construction p95 over all Slices."""
    cold: list[float] = []
    warm: list[float] = []
    for round_index in range(warmup + repeats):
        for row in slices:
            _cold_packet(conn, row)
            _warm_packet(conn, row)
        if round_index < warmup:
            continue
        for row in slices:
            cold.append(_timed(lambda row=row: _cold_packet(conn, row)))
            warm.append(_timed(lambda row=row: _warm_packet(conn, row)))
    return {
        "cold_packet": summarize(cold),
        "warm_packet": summarize(warm),
    }


def measure_slot_paths(conn: sqlite3.Connection, slices: list[dict]) -> dict:
    """Measure spawn, resume and lost-session recovery decisions."""
    spawn: list[float] = []
    for row in slices:
        coords = _slot_coordinates(row)

        def _spawn(coords=coords, row=row) -> None:
            decision = session_slots.decide(conn, **coords)
            if decision["actual_mode"] != "fresh":
                raise RuntimeError(
                    f"spawn expected fresh, got {decision['actual_mode']}")
            session_slots.bind(
                conn, **coords, session_id=f"sess-{row['slice_id']}",
                runtime_id="claude-code", cwd="/tmp/perf",
                model_id="model-a")

        spawn.append(_timed(_spawn))

    resume: list[float] = []
    for row in slices:
        coords = _slot_coordinates(row)

        def _resume(coords=coords) -> None:
            decision = session_slots.decide(
                conn, **coords, runtime_id="claude-code", cwd="/tmp/perf",
                model_id="model-a")
            if decision["actual_mode"] != "resume":
                raise RuntimeError(
                    f"resume expected resume, got {decision['actual_mode']} "
                    f"({decision['reason']})")

        resume.append(_timed(_resume))

    # Simulate a lost native session on every Slot, then measure the recovery
    # decision: no verifiable recovery point, so the engine must degrade to
    # fresh_with_handoff instead of resuming blindly.
    conn.execute(
        "UPDATE context_slots SET session_id='', status='idle' "
        "WHERE scope='slice'")
    conn.commit()
    recovery: list[float] = []
    for row in slices:
        coords = _slot_coordinates(row)

        def _recover(coords=coords) -> None:
            decision = session_slots.decide(
                conn, **coords, requested="resume", handoff_available=True,
                runtime_id="claude-code", cwd="/tmp/perf",
                model_id="model-a")
            if decision["actual_mode"] != "fresh_with_handoff":
                raise RuntimeError(
                    "recovery expected fresh_with_handoff, got "
                    f"{decision['actual_mode']} ({decision['reason']})")
            if decision["recovery_point_verified"]:
                raise RuntimeError("lost session must not verify a recovery point")

        recovery.append(_timed(_recover))
    return {
        "spawn": summarize(spawn),
        "resume": summarize(resume),
        "recovery": summarize(recovery),
    }


def measure_rework(conn: sqlite3.Connection, slices: list[dict], *,
                   repeats: int = REPEAT_ROUNDS,
                   warmup: int = WARMUP_ROUNDS) -> dict:
    """Cold packet rebuild after a Slice is reset for rework."""
    timings: list[float] = []
    for _ in range(warmup):
        for row in slices:
            _cold_packet(conn, row)
    for _ in range(repeats):
        for row in slices:
            conn.execute(
                "UPDATE workflow_slices SET status='pending', updated_at=? "
                "WHERE workflow_id=? AND slice_id=?",
                (now_iso(), row["workflow_id"], row["slice_id"]))
        conn.commit()
        for row in slices:
            timings.append(_timed(lambda row=row: _cold_packet(conn, row)))
    return {"rework": summarize(timings)}


def measure_packet_profile(conn: sqlite3.Connection, slices: list[dict]) -> dict:
    """Measure per-Slice cold-packet chars, tokens and SQL statement count.

    Runs once after the timing warm-up rounds so lazy schema/index creation is
    not charged to one arbitrary Slice. The values are deterministic for the
    fixed fixture, which makes them a hard regression gate independent of
    machine timing noise.
    """
    from anvil.services.memory_tiers import estimate_tokens

    chars: list[float] = []
    tokens: list[float] = []
    queries: list[float] = []
    for row in slices:
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        try:
            packet = _cold_packet(conn, row)
        finally:
            conn.set_trace_callback(None)
        chars.append(float(len(packet.text)))
        tokens.append(float(estimate_tokens(packet.text)))
        queries.append(float(len(statements)))
    return {
        "packet_chars": summarize(chars),
        "packet_tokens": summarize(tokens),
        "assembly_queries": summarize(queries),
    }


def _profile_mean(summary: dict | None) -> float:
    """Read the mean from a timing.summarize() or test-shaped summary."""
    data = summary or {}
    value = data.get("mean")
    if value is None:
        value = data.get("mean_ms")
    return float(value or 0.0)


def evaluate_context_packet_gate(metrics: dict, profile: dict) -> dict:
    """Compare 200-Slice Context Packet profile against agreed targets."""
    baseline = CONTEXT_PACKET_BASELINE
    targets = CONTEXT_PACKET_TARGETS
    cold_p95 = float(
        (metrics.get("cold_packet") or {}).get("p95_ms") or 0.0)
    chars_mean = _profile_mean(profile.get("packet_chars"))
    tokens_mean = _profile_mean(profile.get("packet_tokens"))
    queries_mean = _profile_mean(profile.get("assembly_queries"))
    assembly_time_ok = (
        cold_p95 <= float(targets["cold_packet_p95_ms_max"])
        or cold_p95 <= (
            float(baseline["cold_packet_p95_ms"])
            * float(targets["cold_packet_p95_ms_baseline_max_ratio"]))
    )
    return {
        "packet_size": chars_mean <= float(targets["packet_chars_mean_max"]),
        "token_cost": tokens_mean <= float(targets["packet_tokens_mean_max"]),
        "assembly_queries": (
            queries_mean <= float(targets["assembly_queries_mean_max"])),
        "assembly_time": assembly_time_ok,
    }


def _context_packet_report(metrics: dict, profile: dict) -> dict:
    baseline = dict(CONTEXT_PACKET_BASELINE)
    targets = dict(CONTEXT_PACKET_TARGETS)
    chars_mean = _profile_mean(profile.get("packet_chars"))
    tokens_mean = _profile_mean(profile.get("packet_tokens"))
    queries_mean = _profile_mean(profile.get("assembly_queries"))
    cold_p95 = float(metrics["cold_packet"]["p95_ms"])

    def _ratio(value: float, base: float) -> float:
        return round(value / base, 4) if base else 0.0

    query_ratio = _ratio(
        queries_mean, float(baseline["assembly_queries_mean"]))
    return {
        "baseline": baseline,
        "targets": targets,
        "rationale": dict(CONTEXT_PACKET_TARGET_RATIONALE),
        "metrics": profile,
        "cold_packet_p95_ms": cold_p95,
        "comparison": {
            "packet_chars_ratio": _ratio(
                chars_mean, float(baseline["packet_chars_mean"])),
            "packet_tokens_ratio": _ratio(
                tokens_mean, float(baseline["packet_tokens_mean"])),
            "assembly_queries_ratio": query_ratio,
            "assembly_queries_reduction_pct": round(
                (1.0 - query_ratio) * 100.0, 2),
            "cold_packet_p95_ms_ratio": _ratio(
                cold_p95, float(baseline["cold_packet_p95_ms"])),
        },
        "gate": evaluate_context_packet_gate(metrics, profile),
    }


# ---------------------------------------------------------------------------
# Isolation gate (independent of performance)
# ---------------------------------------------------------------------------

def check_isolation(conn: sqlite3.Connection, slices: list[dict]) -> dict:
    """Assert no Slice sees a sibling Slice's raw conversation at 200 scale.

    Checks both the inbox projection and the warm packet text (the path where
    raw unread messages are actually injected). ``leaks`` must be 0; this is a
    correctness gate, never traded against a performance budget.
    """
    markers = {row["slice_id"]: marker_for(row["slice_id"]) for row in slices}
    leaks: list[dict] = []
    checked = 0
    for row in slices:
        slice_id = row["slice_id"]
        own = markers[slice_id]
        inbox_text = " ".join(
            item["text"] for item in agent_inbox.items(
                conn, row["role_slug"] or ROLE, TASK_ID,
                slice_id=slice_id, cycle_key=row["cycle_id"]))
        warm_text = _warm_packet(conn, row).render()
        for other_id, marker in markers.items():
            if other_id == slice_id:
                continue
            if marker in inbox_text or marker in warm_text:
                leaks.append({
                    "slice_id": slice_id,
                    "leaked_slice_id": other_id,
                    "marker": marker,
                })
        if own not in inbox_text:
            leaks.append({
                "slice_id": slice_id,
                "leaked_slice_id": None,
                "marker": own,
                "reason": "own marker missing from inbox",
            })
        checked += 1
    return {"slices_checked": checked, "leaks": len(leaks),
            "details": leaks[:20]}


# ---------------------------------------------------------------------------
# Report / gate
# ---------------------------------------------------------------------------

def evaluate_gate(report: dict) -> dict:
    metrics = report["metrics"]
    gate = {}
    for budget_name, budget in report["budgets_ms"].items():
        if not budget_name.endswith("_p95_ms"):
            continue
        metric = budget_name[: -len("_p95_ms")]
        if metric in metrics:
            gate[metric] = metrics[metric]["p95_ms"] < budget
    context = report.get("context_packet") or {}
    context_gate = context.get("gate")
    if not isinstance(context_gate, dict):
        profile = context.get("metrics") or report.get("context_packet_metrics")
        if isinstance(profile, dict) and profile:
            context_gate = evaluate_context_packet_gate(metrics, profile)
    for key, ok in (context_gate or {}).items():
        gate[key] = bool(ok)
    # Isolation is a separate gate keyed to zero leaks.
    gate["isolation"] = report["isolation"]["leaks"] == 0
    return gate


def run_benchmarks(db_path: str | Path | None = None, *,
                   cycles: int = CYCLES,
                   repeats: int = REPEAT_ROUNDS,
                   warmup: int = WARMUP_ROUNDS,
                   workdir: str | Path | None = None) -> dict:
    """Build the fixture, run every metric, and return the JSON report.

    Runtime role memory/agent paths are always redirected to an isolated temp
    directory so metrics do not depend on untracked workspace data.
    """
    with _isolated_runtime_data():
        return _run_benchmarks(
            db_path, cycles=cycles, repeats=repeats, warmup=warmup,
            workdir=workdir)


def _run_benchmarks(db_path: str | Path | None = None, *,
                    cycles: int = CYCLES,
                    repeats: int = REPEAT_ROUNDS,
                    warmup: int = WARMUP_ROUNDS,
                    workdir: str | Path | None = None) -> dict:
    owned = False
    if db_path is None or workdir is not None:
        if workdir is None:
            tmp = tempfile.TemporaryDirectory(prefix="anvil-v18x-perf-")
            workdir_path = Path(tmp.name)
            owned = True
        else:
            tmp = None
            workdir_path = Path(workdir)
            workdir_path.mkdir(parents=True, exist_ok=True)
        db_path = workdir_path / "v18x-perf.db"
    else:
        tmp = None
        owned = False
        db_path = Path(db_path)
    if owned or workdir is not None:
        # Re-running the harness must not append a second fixture to an
        # existing database.
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(f"{db_path}{suffix}").unlink()
            except FileNotFoundError:
                pass
    conn = None
    try:
        fixture = build_fixture(db_path, cycles=cycles)
        conn = fixture["conn"]
        slices = fixture["slices"]
        metrics: dict[str, dict] = {}
        metrics.update(measure_packets(
            conn, slices, repeats=repeats, warmup=warmup))
        # Profile before rework mutates Slice statuses so baseline comparison
        # sees the same logical fixture state as the timing rounds.
        profile = measure_packet_profile(conn, slices)
        context_packet = _context_packet_report(metrics, profile)
        metrics.update(measure_slot_paths(conn, slices))
        metrics.update(measure_rework(
            conn, slices, repeats=repeats, warmup=warmup))
        isolation = check_isolation(conn, slices)
        cycle_ids = {row["cycle_id"] for row in slices}
        # Every slot decision above is asserted while it is timed; reaching
        # this point means all spawns/resumes/recoveries behaved correctly.
        counts = {
            "slices": len(slices),
            "cycles": len(cycle_ids),
            "spawns": len(slices),
            "spawns_per_slice": 1.0,
            "spawns_per_cycle": round(
                len(slices) / max(1, len(cycle_ids)), 3),
            "resumes": len(slices),
            "recovery_attempts": len(slices),
            "recovery_successes": len(slices),
            "recovery_success_rate": 1.0,
            "rework_rebuilds": len(slices) * repeats,
        }
        report = {
            "meta": {
                "generated_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "fixture": {
                    "cycles": len(fixture["cycles"]),
                    "slices": len(slices),
                    "slices_per_cycle": SLICES_PER_CYCLE,
                    "seed": (
                        "deterministic cycle keys "
                        f"C000..C{len(fixture['cycles']) - 1:03d}"),
                },
                "repeat_rounds": repeats,
                "warmup_rounds": warmup,
                "cache_state": "single warm connection; one warm-up round",
                "runtime_data_isolated": True,
                "samples_per_metric": {
                    name: data["count"] for name, data in metrics.items()},
            },
            "metrics": metrics,
            "context_packet": context_packet,
            "counts": counts,
            "budgets_ms": dict(BUDGETS_MS),
            "budget_rationale": dict(BUDGET_RATIONALE),
            "isolation": isolation,
        }
        report["gate"] = evaluate_gate(report)
        return report
    finally:
        if conn is not None:
            conn.close()
        if owned:
            tmp.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the v1.8x performance and isolation gates.")
    parser.add_argument("--cycles", type=int, default=CYCLES,
                        help=f"cycles in the fixture (default {CYCLES}; "
                             f"4 slices each)")
    parser.add_argument("--repeats", type=int, default=REPEAT_ROUNDS,
                        help=f"measured rounds (default {REPEAT_ROUNDS})")
    parser.add_argument("--warmup", type=int, default=WARMUP_ROUNDS,
                        help=f"warm-up rounds (default {WARMUP_ROUNDS})")
    parser.add_argument("--output", type=Path,
                        help="write the JSON report here (default: stdout)")
    parser.add_argument("--workdir", type=Path,
                        help="keep the fixture database under this directory")
    args = parser.parse_args(argv)

    report = run_benchmarks(
        cycles=args.cycles, repeats=args.repeats, warmup=args.warmup,
        workdir=args.workdir)
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
        print(f"wrote v1.8x perf report: {args.output}")
    else:
        print(encoded)
    failed = [name for name, ok in report["gate"].items() if not ok]
    if failed:
        print(f"gate failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
