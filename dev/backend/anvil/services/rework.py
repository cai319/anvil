"""Structured ReworkPacket and same-Slice new-Attempt rework (#481).

Final review rejection is not free-text routing: the engine persists a
structured :class:`ReworkPacket` (brief version/digest, acceptance and unmet
acceptance items, deliverable/digest/completeness gaps, gating findings,
evidence gaps, human feedback, rework round, target Slices and required
evidence), re-opens only the affected physical Slices, and creates a new work
Attempt (``fresh_with_handoff``) on each target without changing the Workflow
definition/structure, re-clarifying, or creating a new main task.

Task readiness keeps the task out of final review until every target Slice is
done again and new passing engine Acceptance Evidence is bound to the latest
immutable candidate. Multiple rejections keep the existing structured
escalation in :mod:`anvil.services.rework_closure`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

from .. import run_status
from ..db.v18x_rework import ensure_rework_expand
from ..util import ConflictError, jdumps, jloads, now_iso, parse_utc

SELECTION_EXPLICIT = "explicit"
SELECTION_MATCHED = "matched"
SELECTION_LAST = "last_analysis"
SELECTION_NONE = "none"

MODE_REWORK_ATTEMPT = "rework_attempt"
MODE_ASSIGNEE_FALLBACK = "assignee_fallback"

FRESH_WITH_HANDOFF = "fresh_with_handoff"
TARGET_DONE = ("approved", "skipped")
_PASS_RESULTS = (
    "passed", "pass", "ok", "green", "success", "succeeded",
    "verified", "met", "accepted",
)

_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-/]*")


# ---------------------------------------------------------------------------
# Basic row helpers
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return [text]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _latest_workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _workflow(conn: sqlite3.Connection, workflow_id: str | None) -> dict | None:
    if not workflow_id:
        return None
    row = conn.execute("SELECT * FROM workflows WHERE id=?",
                       (workflow_id,)).fetchone()
    return dict(row) if row is not None else None


def _physical_rows(conn: sqlite3.Connection, wid: str) -> list[dict]:
    """Physical Slices in definition order (canonical first, legacy fallback)."""
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT slice_id, step_id, title, role_slug, slice_kind, kind, "
            "cycle_id, cycle_key, loop_item_id, logical_step_id, slice_index, "
            "depends_on_json, acceptance_json, instructions, scope_paths_json, "
            "slice_spec_json, deliverables_json, verifier_role, status, run_id "
            "FROM workflow_slices WHERE workflow_id=? "
            "AND COALESCE(slice_kind,'')<>'loop_header' ORDER BY rowid",
            (wid,)).fetchall()]
    except sqlite3.OperationalError:
        rows = []
    if rows:
        for row in rows:
            row["slice_id"] = str(row.get("slice_id") or "")
            row["step_id"] = row["slice_id"]
            row["cycle_key"] = row.get("cycle_key") or row.get("cycle_id")
            row["kind"] = row.get("kind") or "task"
            row["slice_kind"] = row.get("slice_kind") or "flat"
        return rows
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT slice_id, step_id, title, role_slug, kind, slice_kind, "
            "cycle_key, cycle_id, loop_id AS loop_item_id, "
            "body_step_id AS logical_step_id, slice_index, depends_on_json, "
            "acceptance_json, instructions, scope_paths_json, "
            "slice_spec_json, deliverables_json, reviewer AS verifier_role, "
            "status, run_id FROM workflow_steps WHERE workflow_id=? "
            "AND COALESCE(slice_kind,'')<>'loop_header' ORDER BY rowid",
            (wid,)).fetchall()]
    except sqlite3.OperationalError:
        return []
    for row in rows:
        sid = str(row.get("slice_id") or row.get("step_id") or "")
        row["slice_id"] = sid
        row["step_id"] = sid
        row["cycle_key"] = row.get("cycle_key") or row.get("cycle_id") or sid
        row["logical_step_id"] = row.get("logical_step_id")
        row["kind"] = row.get("kind") or "task"
        row["slice_kind"] = row.get("slice_kind") or "plain"
    return rows


def _is_executable(row: dict) -> bool:
    if str(row.get("slice_kind") or "") == "loop_header":
        return False
    kind = str(row.get("kind") or "").strip()
    if kind in ("decision", "plan_slices"):
        return False
    return bool(str(row.get("role_slug") or "").strip())


def _row_coords(row: dict, *, selection: str,
                matched_by: list[str] | None = None) -> dict:
    sid = str(row.get("slice_id") or row.get("step_id") or "")
    return {
        "slice_id": sid,
        "step_id": sid,
        "title": str(row.get("title") or sid),
        "role_slug": str(row.get("role_slug") or "").strip() or None,
        "cycle_id": row.get("cycle_id"),
        "cycle_key": row.get("cycle_key") or row.get("cycle_id"),
        "loop_item_id": row.get("loop_item_id"),
        "logical_step_id": row.get("logical_step_id"),
        "slice_kind": row.get("slice_kind"),
        "depends_on": [str(x) for x in _as_list(row.get("depends_on_json"))],
        "selection": selection,
        "matched_by": list(matched_by or []),
    }


def _row_text(row: dict) -> str:
    parts: list[str] = []
    for key in ("slice_id", "title", "role_slug", "cycle_key", "cycle_id",
                "logical_step_id", "instructions", "deliverables_json"):
        value = row.get(key)
        if value not in (None, ""):
            parts.append(str(value))
    parts.extend(str(x) for x in _as_list(row.get("acceptance_json")))
    parts.extend(str(x) for x in _as_list(row.get("scope_paths_json")))
    spec = row.get("slice_spec_json")
    if spec:
        parts.append(str(spec))
    return "\n".join(parts).lower()


def _row_paths(row: dict) -> set[str]:
    paths: set[str] = set()
    for item in _as_list(row.get("scope_paths_json")):
        if isinstance(item, str) and item.strip():
            paths.add(item.strip().lower())
    for item in _as_list(row.get("deliverables_json")):
        if isinstance(item, dict):
            ref = str(item.get("ref") or "").strip()
            if ref:
                paths.add(ref.lower())
        elif isinstance(item, str) and item.strip():
            paths.add(item.strip().lower())
    spec = row.get("slice_spec_json")
    if spec:
        try:
            parsed = json.loads(spec) if isinstance(spec, str) else spec
        except (TypeError, ValueError):
            parsed = {}
        if isinstance(parsed, dict):
            for key in ("paths", "files", "scope_paths", "targets", "seam"):
                value = parsed.get(key)
                if isinstance(value, str):
                    paths.add(value.lower())
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            paths.add(item.lower())
                        elif isinstance(item, dict):
                            for sub in ("path", "ref", "file"):
                                if item.get(sub):
                                    paths.add(str(item[sub]).lower())
    return {p for p in paths if p}


def _normalize_criterion(value: Any) -> str:
    if isinstance(value, dict):
        text = (value.get("criterion") or value.get("text")
                or value.get("label") or "")
    else:
        text = value
    return str(text or "").strip()[:500]


def _normalize_criteria(values: Any) -> list[str]:
    out: list[str] = []
    if values is None:
        return out
    if isinstance(values, str):
        values = [values]
    elif isinstance(values, dict):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        return out
    for item in values:
        text = _normalize_criterion(item)
        if text and text not in out:
            out.append(text)
    return out


# ---------------------------------------------------------------------------
# Target mapping
# ---------------------------------------------------------------------------


def plan_targets(
    conn: sqlite3.Connection,
    task: dict,
    *,
    workflow: dict | None = None,
    target_slice_id: str | None = None,
    target_step_id: str | None = None,
    rework_targets: list[str] | None = None,
    feedback: str | None = None,
    acceptance_criteria: list[str] | None = None,
    gating_findings: list[dict] | None = None,
    deliverables_report: dict | None = None,
    acceptance_items: list[str] | None = None,
) -> dict:
    """Resolve the physical Slice targets for one rejection (read-only).

    Priority: explicit physical target(s) -> matched affected Slice(s) by
    gating findings, deliverable/path gaps, acceptance items and feedback ->
    last executable physical Slice fallback. Logical loop targets are accepted
    only when they map to a single physical cycle Slice; ambiguity fails closed.
    """
    tid = str(task.get("id") or "")
    wf = workflow if workflow is not None else _latest_workflow(conn, tid)
    a = str(target_slice_id or "").strip() or None
    b = str(target_step_id or "").strip() or None
    if a and b and a != b:
        raise ConflictError(
            f"conflicting feedback targets: target_slice_id={a} and "
            f"target_step_id={b}")
    single_explicit = a or b
    if wf is None:
        if single_explicit:
            raise ConflictError(
                f"feedback target {single_explicit} is invalid: task {tid} "
                "has no workflow")
        return {
            "mode": MODE_ASSIGNEE_FALLBACK,
            "selection": SELECTION_NONE,
            "fallback": True,
            "reason": "no_workflow",
            "workflow_id": None,
            "targets": [],
        }
    wid = str(wf["id"])
    rows = _physical_rows(conn, wid)
    by_id = {str(r.get("slice_id") or ""): r for r in rows}
    executable = [r for r in rows if _is_executable(r)]

    def resolve_single(raw: str) -> dict:
        row = by_id.get(raw)
        if row is None:
            matches = [
                r for r in executable
                if str(r.get("logical_step_id") or "") == raw
            ]
            if len(matches) == 1:
                row = matches[0]
            elif len(matches) > 1:
                raise ConflictError(
                    f"feedback target {raw} is ambiguous in workflow {wid}; "
                    "specify a physical cycle slice (one of: "
                    + ", ".join(str(r.get("slice_id")) for r in matches) + ")")
        if row is None:
            raise ConflictError(
                f"feedback target {raw} does not belong to latest workflow {wid}")
        if not _is_executable(row):
            raise ConflictError(
                f"feedback target {raw} is not an executable physical slice of "
                f"workflow {wid}; specify a loop cycle slice "
                "(for example <loop>.<cycle>.<step>)")
        return row

    explicit_rows: list[dict] = []
    if single_explicit:
        explicit_rows.append(resolve_single(single_explicit))
    for raw in rework_targets or []:
        candidate = str(raw or "").strip()
        if candidate and (candidate in by_id or any(
                str(r.get("logical_step_id") or "") == candidate
                for r in executable)):
            row = resolve_single(candidate)
            if all(str(x.get("slice_id")) != str(row.get("slice_id"))
                   for x in explicit_rows):
                explicit_rows.append(row)
    if explicit_rows:
        targets = [
            _row_coords(row, selection=SELECTION_EXPLICIT, matched_by=["explicit"])
            for row in explicit_rows
        ]
        return _route(MODE_REWORK_ATTEMPT, SELECTION_EXPLICIT, False, None,
                      wid, targets)

    matched: dict[str, list[str]] = {}
    order = {str(r.get("slice_id")): idx for idx, r in enumerate(rows)}

    def add(row: dict | None, reason: str) -> None:
        if row is None or not _is_executable(row):
            return
        sid = str(row.get("slice_id"))
        reasons = matched.setdefault(sid, [])
        if reason not in reasons:
            reasons.append(reason)

    # 1) Gating findings: canonical slice coordinates, else path match.
    findings = list(gating_findings or [])
    for finding in findings:
        sid = str(finding.get("slice_id") or finding.get("step_id") or "").strip()
        if sid and sid in by_id:
            add(by_id[sid], f"gating_finding:{finding.get('id') or finding.get('finding_id')}")
            continue
        fpath = str(finding.get("file_path") or "").strip().lower()
        if fpath:
            for row in executable:
                if any(fpath == p or fpath.endswith("/" + p) or p.endswith("/" + fpath)
                       for p in _row_paths(row)):
                    add(row, f"finding_path:{finding.get('id') or finding.get('finding_id')}")

    # 2) Deliverable/completeness gaps.
    report = deliverables_report or {}
    decls: list[dict] = []
    try:
        from . import deliverables as deliverables_service
        decls = deliverables_service.declarations_for_workflow(conn, wid)
    except Exception:  # noqa: BLE001 —— read fallback only
        decls = []
    missing_categories = set(report.get("missing") or [])
    stale_refs = {
        str(entry.get("ref") or "").strip()
        for entry in (report.get("stale") or [])
        if isinstance(entry, dict) and str(entry.get("ref") or "").strip()
    }
    for decl in decls:
        category = str(decl.get("category") or "")
        ref = str(decl.get("ref") or "").strip()
        step_id = str(decl.get("step_id") or "").strip()
        row = by_id.get(step_id)
        if row is None:
            continue
        if category in missing_categories:
            add(row, f"deliverable_missing:{category}")
        if ref and ref in stale_refs:
            add(row, f"deliverable_stale:{ref}")
    for entry in report.get("stale") or []:
        ref = str(entry.get("ref") or "").strip() if isinstance(entry, dict) else ""
        if not ref:
            continue
        for row in executable:
            if ref.lower() in _row_paths(row) or ref.lower() in _row_text(row):
                add(row, f"deliverable_path:{ref}")

    # 3) Acceptance item matching (slice acceptance text/title/instructions).
    criteria = _normalize_criteria(acceptance_criteria)
    acceptance_pool = list(dict.fromkeys(
        [*criteria, *_normalize_criteria(acceptance_items)]))
    for item in acceptance_pool:
        low = item.lower()
        if not low:
            continue
        for row in executable:
            row_acceptance = [
                str(x).strip().lower()
                for x in _as_list(row.get("acceptance_json")) if str(x).strip()
            ]
            title = str(row.get("title") or "").lower()
            if any(a and (a in low or low in a) for a in row_acceptance):
                add(row, f"acceptance:{item}")
            elif title and len(title) >= 2 and title in low:
                add(row, f"acceptance_title:{item}")

    # 4) Paths mentioned in feedback / findings / stale refs.
    feedback_text = str(feedback or "").lower()
    path_tokens = set()
    for token in _PATH_RE.findall(feedback_text):
        if "/" in token or "." in token or "_" in token:
            path_tokens.add(token)
    for item in findings:
        fp = str(item.get("file_path") or "").strip().lower()
        if fp:
            path_tokens.add(fp)
    for ref in stale_refs:
        path_tokens.add(ref.lower())
    for row in executable:
        paths = _row_paths(row)
        corpus = _row_text(row)
        for token in path_tokens:
            if any(token in p or p in token for p in paths):
                add(row, f"path:{token}")
            elif len(token) >= 4 and token in corpus:
                add(row, f"path_text:{token}")

    # 5) Feedback identifiers/titles/cycle coordinates.
    for row in executable:
        sid = str(row.get("slice_id") or "").lower()
        if sid and len(sid) >= 2 and re.search(
                rf"(?<![a-z0-9_]){re.escape(sid)}(?![a-z0-9_])", feedback_text):
            add(row, f"feedback_slice:{row.get('slice_id')}")
        title = str(row.get("title") or "").strip().lower()
        if title and len(title) >= 2 and title in feedback_text:
            add(row, f"feedback_title:{row.get('title')}")
        logical = str(row.get("logical_step_id") or "").strip().lower()
        cyc = str(row.get("cycle_key") or "").strip().lower()
        if logical and len(logical) >= 3 and logical in feedback_text:
            # A logical step alone is ambiguous across cycles unless the
            # feedback also names its cycle; only match when cycle is present
            # or there is a single cycle row for this logical step.
            siblings = [r for r in executable
                        if str(r.get("logical_step_id") or "").lower() == logical]
            if len(siblings) == 1 or (cyc and cyc in feedback_text):
                add(row, f"feedback_logical:{row.get('logical_step_id')}")

    if matched:
        ordered = sorted(matched, key=lambda sid: order.get(sid, 10**9))
        targets = []
        for sid in ordered:
            row = by_id[sid]
            targets.append(_row_coords(
                row, selection=SELECTION_MATCHED, matched_by=matched[sid]))
        return _route(MODE_REWORK_ATTEMPT, SELECTION_MATCHED, False, None,
                      wid, targets)

    if not executable:
        return {
            "mode": MODE_ASSIGNEE_FALLBACK,
            "selection": SELECTION_NONE,
            "fallback": True,
            "reason": "workflow_has_no_physical_slice",
            "workflow_id": wid,
            "targets": [],
        }
    last = executable[-1]
    return _route(
        MODE_REWORK_ATTEMPT, SELECTION_LAST, True, None, wid,
        [_row_coords(last, selection=SELECTION_LAST, matched_by=["fallback_last"])])


def _route(mode: str, selection: str, fallback: bool, reason: str | None,
           workflow_id: str | None, targets: list[dict]) -> dict:
    first = targets[0] if targets else {}
    return {
        "mode": mode,
        "selection": selection,
        "fallback": bool(fallback),
        "reason": reason,
        "workflow_id": workflow_id,
        "targets": targets,
        # Compatibility audit aliases for the first target.
        "target_slice_id": first.get("slice_id"),
        "target_step_id": first.get("slice_id"),
        "target_cycle_id": first.get("cycle_id"),
        "target_loop_item_id": first.get("loop_item_id"),
        "target_role": first.get("role_slug"),
        "target_title": first.get("title"),
    }


# ---------------------------------------------------------------------------
# Packet assembly
# ---------------------------------------------------------------------------


def _brief_snapshot(conn: sqlite3.Connection, task: dict) -> dict:
    tid = str(task.get("id") or "")
    status = str(task.get("clarification_status") or "")
    brief: dict | None = None
    try:
        from . import clarification
        brief = clarification.confirmed_brief(conn, tid)
    except Exception:  # noqa: BLE001
        brief = None
    if brief is None and status == "confirmed":
        raw = task.get("intent_brief_json")
        parsed = jloads(raw, None) if isinstance(raw, str) else raw
        brief = parsed if isinstance(parsed, dict) else None
    brief = brief or {}
    version = int(task.get("intent_brief_version") or 0) or None
    canonical = json.dumps(brief, ensure_ascii=False, sort_keys=True,
                           default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    acceptance = _normalize_criteria(brief.get("acceptance"))
    if not acceptance:
        acceptance = _normalize_criteria(task.get("acceptance"))
    return {
        "brief": brief,
        "version": version,
        "digest": digest,
        "acceptance": acceptance,
        "confirmed": bool(brief) and status in ("confirmed", ""),
    }


def _gating_findings(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    from . import findings as findings_service
    out: list[dict] = []
    core_linked: set[str] = set()
    try:
        core_linked = {
            str(row["finding_id"]) for row in conn.execute(
                "SELECT DISTINCT finding_id FROM task_deliverables "
                "WHERE task_id=? AND finding_id IS NOT NULL", (task_id,))
            if row["finding_id"]
        }
    except sqlite3.OperationalError:
        pass
    try:
        rows = conn.execute(
            "SELECT * FROM task_findings WHERE task_id=? "
            "AND status NOT IN ('withdrawn') ORDER BY updated_at DESC, id DESC",
            (task_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        item = dict(row)
        item["core_linked"] = str(item.get("id")) in core_linked
        if not findings_service.gates_task(item):
            continue
        out.append({
            "id": str(item.get("id") or ""),
            "finding_id": str(item.get("id") or ""),
            "title": str(item.get("title") or ""),
            "severity": str(item.get("severity") or ""),
            "risk_type": str(item.get("risk_type") or ""),
            "status": str(item.get("status") or ""),
            "slice_id": item.get("slice_id") or item.get("step_id"),
            "step_id": item.get("step_id"),
            "file_path": str(item.get("file_path") or ""),
            "module": str(item.get("module") or ""),
            "pending": str(item.get("status") or "") in (
                "draft", "submitted", "changes_requested"),
            "gating": True,
        })
    return out


def _deliverable_report(conn: sqlite3.Connection, task_id: str,
                        workflow_id: str | None) -> dict:
    from . import deliverables as deliverables_service
    try:
        report = deliverables_service.completeness(
            conn, task_id, workflow_id=workflow_id)
    except Exception:  # noqa: BLE001 —— report is best-effort structured gap data
        report = {
            "task_id": task_id, "workflow_id": workflow_id,
            "required": [], "covered": {}, "missing": [], "stale": [],
            "declared": [], "complete": False,
        }
    gaps: list[dict] = []
    digest_gaps: list[dict] = []
    for category in report.get("missing") or []:
        gaps.append({"kind": "deliverable_missing", "category": category})
    for entry in report.get("stale") or []:
        if not isinstance(entry, dict):
            continue
        gap = {
            "kind": "deliverable_stale",
            "ref": entry.get("ref"),
            "reason": entry.get("reason") or "stale",
        }
        gaps.append(gap)
        digest_gaps.append(dict(gap))
    out = dict(report)
    out["gaps"] = gaps
    out["digest_gaps"] = digest_gaps
    return out


def _passing_result(value: Any) -> bool:
    result = str(value or "").strip().lower()
    return any(result == p or result.startswith(p) for p in _PASS_RESULTS)


def _declared_rules(conn: sqlite3.Connection, workflow_id: str | None,
                    task_id: str) -> list[str]:
    if not workflow_id:
        return []
    try:
        from . import evidence_release
    except Exception:  # noqa: BLE001
        return []
    try:
        wf = conn.execute(
            "SELECT approved_revision_id FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
        if wf is None or not wf["approved_revision_id"]:
            return []
        rev = conn.execute(
            "SELECT * FROM workflow_revisions WHERE revision_id=? AND workflow_id=?",
            (str(wf["approved_revision_id"]), workflow_id)).fetchone()
        if rev is None:
            return []
        return sorted(evidence_release._declared_rule_ids(
            conn, workflow_id, rev, None))
    except Exception:  # noqa: BLE001
        return []


def _evidence_gaps(conn: sqlite3.Connection, task_id: str,
                   workflow_id: str | None) -> dict:
    gaps: list[dict] = []
    declared = _declared_rules(conn, workflow_id, task_id)
    passing_rules: set[str] = set()
    failed: list[dict] = []
    candidate_id = None
    if workflow_id:
        try:
            cand = conn.execute(
                "SELECT candidate_version_id FROM candidate_versions "
                "WHERE workflow_id=? ORDER BY created_at DESC, "
                "candidate_version_id DESC LIMIT 1", (workflow_id,)).fetchone()
            candidate_id = cand["candidate_version_id"] if cand else None
        except sqlite3.OperationalError:
            candidate_id = None
        try:
            rows = conn.execute(
                "SELECT evidence_id, rule_id, result, verified_at, "
                "candidate_version_id, slice_id FROM acceptance_evidence "
                "WHERE workflow_id=? AND invalidated_at IS NULL "
                "ORDER BY verified_at, evidence_id", (workflow_id,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            item = dict(row)
            if _passing_result(item.get("result")):
                passing_rules.add(str(item.get("rule_id") or ""))
            else:
                failed.append({
                    "evidence_id": item.get("evidence_id"),
                    "rule_id": item.get("rule_id"),
                    "result": item.get("result"),
                })
    missing_rules = [rule for rule in declared if rule not in passing_rules]
    if not declared and not passing_rules:
        gaps.append({
            "kind": "acceptance_evidence",
            "reason": "no_passing_engine_acceptance_evidence",
        })
    for rule in missing_rules:
        gaps.append({
            "kind": "acceptance_evidence",
            "rule_id": rule,
            "reason": "missing_passing_evidence",
        })
    for item in failed:
        gaps.append({
            "kind": "acceptance_evidence_failed",
            **item,
        })
    if workflow_id and not candidate_id:
        gaps.append({
            "kind": "candidate_version",
            "reason": "immutable_candidate_version_missing",
        })
    gaps.append({
        "kind": "reverification",
        "reason": "new_engine_acceptance_evidence_required_after_rework",
    })
    return {
        "declared_rules": declared,
        "passing_rules": sorted(r for r in passing_rules if r),
        "missing_rules": missing_rules,
        "failed_evidence": failed,
        "candidate_version_id": candidate_id,
        "gaps": gaps,
    }


def _required_evidence(
    *,
    acceptance: list[str],
    unmet: list[str],
    deliverables_report: dict,
    gating_findings: list[dict],
    targets: list[dict],
    verifier_role: str | None,
    evidence_gaps: dict,
) -> list[dict]:
    required: list[dict] = []
    seen: set[tuple] = set()

    def add(item: dict) -> None:
        key = (item.get("kind"), item.get("rule_id"), item.get("ref"),
               item.get("finding_id"), item.get("criterion"))
        if key in seen:
            return
        seen.add(key)
        required.append(item)

    for criterion in unmet or acceptance:
        add({
            "kind": "acceptance",
            "criterion": criterion,
            "description": f"满足验收并附可核验证据：{criterion}",
        })
    for gap in deliverables_report.get("gaps") or []:
        add({
            "kind": "deliverable",
            "category": gap.get("category"),
            "ref": gap.get("ref"),
            "reason": gap.get("reason") or gap.get("kind"),
            "description": "补齐或更新声明交付件并重新计算 digest",
        })
    for finding in gating_findings:
        add({
            "kind": "finding",
            "finding_id": finding.get("id"),
            "severity": finding.get("severity"),
            "description": "修复 gating finding 并附修复证据/回归结果",
        })
    for rule in evidence_gaps.get("missing_rules") or []:
        add({
            "kind": "acceptance_rule",
            "rule_id": rule,
            "description": f"为验收规则 {rule} 产出新的通过证据",
        })
    add({
        "kind": "verification",
        "verifier_role": verifier_role,
        "description": (
            "返工完成后由独立 verifier 复验，并由引擎记录绑定不可变候选版本与"
            "获批修订/验收规则的新 Acceptance Evidence"),
        "fresh": True,
    })
    return required


def build_packet(
    conn: sqlite3.Connection,
    task: dict,
    *,
    workflow: dict | None = None,
    target_slice_id: str | None = None,
    target_step_id: str | None = None,
    rework_targets: list[str] | None = None,
    feedback: str | None = None,
    reviewer: str | None = None,
    acceptance_criteria: list[str] | None = None,
    acceptance_items: list[str] | None = None,
    round: int = 1,
    escalated: bool = False,
    now: str | None = None,
) -> dict:
    """Build the complete ReworkPacket payload (read-only)."""
    ensure_rework_expand(conn)
    tid = str(task.get("id") or "")
    wf = workflow if workflow is not None else _latest_workflow(conn, tid)
    wid = str(wf["id"]) if wf else None
    brief = _brief_snapshot(conn, task)
    acceptance = list(brief["acceptance"])
    criteria = _normalize_criteria(acceptance_criteria)
    unmet_pool = _normalize_criteria(acceptance_items)
    if criteria:
        unmet = list(dict.fromkeys([*criteria, *unmet_pool]))
    elif unmet_pool:
        unmet = list(dict.fromkeys(unmet_pool))
    else:
        unmet = list(acceptance)
    # If the brief has no acceptance, fall back to the explicit criteria.
    if not acceptance:
        acceptance = list(dict.fromkeys([*criteria, *unmet_pool]))
    gating = _gating_findings(conn, tid)
    deliverables_report = _deliverable_report(conn, tid, wid)
    evidence_gaps = _evidence_gaps(conn, tid, wid)
    route = plan_targets(
        conn, task, workflow=wf,
        target_slice_id=target_slice_id, target_step_id=target_step_id,
        rework_targets=rework_targets, feedback=feedback,
        acceptance_criteria=unmet, gating_findings=gating,
        deliverables_report=deliverables_report,
        acceptance_items=acceptance if not criteria else [])
    targets = route.get("targets") or []
    verifier_role = None
    for target in targets:
        row = _slice_row(conn, wid, target["slice_id"]) if wid else None
        if row and row.get("verifier_role"):
            verifier_role = str(row["verifier_role"])
            break
    required = _required_evidence(
        acceptance=acceptance, unmet=unmet,
        deliverables_report=deliverables_report,
        gating_findings=gating, targets=targets,
        verifier_role=verifier_role, evidence_gaps=evidence_gaps)
    for target in targets:
        target["required_evidence"] = list(required)
        if wid:
            row = _slice_row(conn, wid, target["slice_id"])
            if row and row.get("verifier_role"):
                target["verifier_role"] = row["verifier_role"]
    stamp = now or now_iso()
    seed = "|".join((tid, wid or "", str(round), str(feedback or ""), stamp))
    packet_id = "rw_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]
    return {
        "packet_id": packet_id,
        "task_id": tid,
        "workflow_id": wid,
        "round": int(round or 1),
        "brief_version": brief["version"],
        "brief_digest": brief["digest"],
        "acceptance": acceptance,
        "unmet_acceptance": unmet,
        "deliverables": deliverables_report,
        "gating_findings": gating,
        "evidence_gaps": evidence_gaps.get("gaps") or [],
        "evidence_summary": evidence_gaps,
        "human_feedback": str(feedback or "").strip()[:4000],
        "target_slices": targets,
        "required_evidence": required,
        "routing": {
            "mode": route["mode"],
            "selection": route["selection"],
            "fallback": route["fallback"],
            "reason": route["reason"],
            "workflow_id": wid,
            "targets": targets,
        },
        "selection": route["selection"],
        "fallback": bool(route["fallback"]),
        "escalated": bool(escalated),
        "status": "open",
        "created_by": str(reviewer or "human"),
        "created_at": stamp,
    }


def _slice_row(conn: sqlite3.Connection, workflow_id: str | None,
               slice_id: str) -> dict | None:
    if not workflow_id:
        return None
    for table, key in (("workflow_slices", "slice_id"),
                       ("workflow_steps", "step_id")):
        try:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE workflow_id=? AND {key}=? LIMIT 1",
                (workflow_id, slice_id)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            return dict(row)
    return None


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _fetch_targets(conn: sqlite3.Connection, packet_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM rework_packet_targets WHERE packet_id=? ORDER BY rowid",
        (packet_id,)).fetchall()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["depends_on"] = _as_list(item.pop("depends_on_json", "[]"))
        item["matched_by"] = _as_list(item.pop("matched_by_json", "[]"))
        item["required_evidence"] = _as_list(
            item.pop("required_evidence_json", "[]"))
        out.append(item)
    return out


def _packet_from_row(conn: sqlite3.Connection, row: sqlite3.Row | dict) -> dict:
    data = dict(row)
    data["acceptance"] = _as_list(data.pop("acceptance_json", "[]"))
    data["unmet_acceptance"] = _as_list(
        data.pop("unmet_acceptance_json", "[]"))
    data["deliverables"] = jloads(
        data.pop("deliverables_json", "{}"), {}) or {}
    data["gating_findings"] = _as_list(
        data.pop("gating_findings_json", "[]"))
    data["evidence_gaps"] = _as_list(data.pop("evidence_gaps_json", "[]"))
    data["target_slices"] = _as_list(data.pop("target_slices_json", "[]"))
    data["required_evidence"] = _as_list(
        data.pop("required_evidence_json", "[]"))
    data["routing"] = jloads(data.pop("routing_json", "{}"), {}) or {}
    data["fallback"] = bool(data.get("fallback"))
    data["escalated"] = bool(data.get("escalated"))
    targets = _fetch_targets(conn, str(data.get("packet_id") or ""))
    if targets:
        # Refresh target coordinates from the target rows when present.
        data["target_slices"] = [
            {**item, "depends_on": item.get("depends_on") or []}
            for item in targets
        ]
    data["target_slice_ids"] = [
        str(item.get("slice_id")) for item in data["target_slices"]
        if item.get("slice_id")
    ]
    return data


def persist_packet(
    conn: sqlite3.Connection,
    packet: dict,
    *,
    now: str | None = None,
    commit: bool = False,
) -> dict:
    """Persist one ReworkPacket and its target rows (caller owns transactions).

    Any prior open/verified packet for the same task/workflow is superseded so
    repeated rejections stay ordered by round while preserving history.
    """
    ensure_rework_expand(conn)
    stamp = packet.get("created_at") or now or now_iso()
    packet_id = str(packet["packet_id"])
    tid = str(packet["task_id"])
    wid = packet.get("workflow_id")
    # ``IS`` matches both NULL and a concrete workflow id in one statement.
    conn.execute(
        "UPDATE rework_packets SET status='superseded', superseded_by=?, "
        "resolved_at=COALESCE(resolved_at, ?) "
        "WHERE task_id=? AND workflow_id IS ? AND packet_id<>? "
        "AND status IN ('open','verified')",
        (packet_id, stamp, tid, wid, packet_id))
    targets = list(packet.get("target_slices") or [])
    conn.execute(
        "INSERT INTO rework_packets "
        "(packet_id, task_id, workflow_id, round, brief_version, brief_digest, "
        "acceptance_json, unmet_acceptance_json, deliverables_json, "
        "gating_findings_json, evidence_gaps_json, human_feedback, "
        "target_slices_json, required_evidence_json, routing_json, selection, "
        "fallback, escalated, status, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            packet_id, tid, wid, int(packet.get("round") or 1),
            packet.get("brief_version"), packet.get("brief_digest"),
            jdumps(packet.get("acceptance") or []),
            jdumps(packet.get("unmet_acceptance") or []),
            jdumps(packet.get("deliverables") or {}),
            jdumps(packet.get("gating_findings") or []),
            jdumps(packet.get("evidence_gaps") or []),
            str(packet.get("human_feedback") or ""),
            jdumps(targets),
            jdumps(packet.get("required_evidence") or []),
            jdumps(packet.get("routing") or {}),
            packet.get("selection"), 1 if packet.get("fallback") else 0,
            1 if packet.get("escalated") else 0,
            str(packet.get("status") or "open"),
            packet.get("created_by"), stamp,
        ))
    for index, target in enumerate(targets):
        sid = str(target.get("slice_id") or target.get("step_id") or "")
        if not sid:
            continue
        target_id = hashlib.sha1(
            f"{packet_id}|{sid}|{index}".encode("utf-8")).hexdigest()[:24]
        conn.execute(
            "INSERT INTO rework_packet_targets "
            "(id, packet_id, task_id, workflow_id, slice_id, step_id, title, "
            "role_slug, cycle_id, cycle_key, loop_item_id, logical_step_id, "
            "depends_on_json, selection, matched_by_json, "
            "required_evidence_json, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                target_id, packet_id, tid, wid, sid, sid,
                target.get("title"), target.get("role_slug"),
                target.get("cycle_id"), target.get("cycle_key"),
                target.get("loop_item_id"), target.get("logical_step_id"),
                jdumps(target.get("depends_on") or []),
                target.get("selection"), jdumps(target.get("matched_by") or []),
                jdumps(target.get("required_evidence")
                       or packet.get("required_evidence") or []),
                "pending", stamp, stamp,
            ))
    if commit:
        conn.commit()
    return get_packet(conn, packet_id) or packet


def get_packet(conn: sqlite3.Connection, packet_id: str) -> dict | None:
    ensure_rework_expand(conn)
    row = conn.execute("SELECT * FROM rework_packets WHERE packet_id=?",
                       (packet_id,)).fetchone()
    return _packet_from_row(conn, row) if row is not None else None


def list_packets(conn: sqlite3.Connection, *, task_id: str | None = None,
                 workflow_id: str | None = None) -> list[dict]:
    ensure_rework_expand(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if task_id:
        clauses.append("task_id=?")
        params.append(task_id)
    if workflow_id:
        clauses.append("workflow_id=?")
        params.append(workflow_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        "SELECT * FROM rework_packets" + where
        + " ORDER BY created_at DESC, round DESC, rowid DESC", params).fetchall()
    return [_packet_from_row(conn, row) for row in rows]


def latest_packet(conn: sqlite3.Connection, *, task_id: str,
                  workflow_id: str | None = None,
                  ignore_superseded: bool = False) -> dict | None:
    ensure_rework_expand(conn)
    clauses = ["task_id=?"]
    params: list[Any] = [task_id]
    if workflow_id:
        clauses.append("workflow_id=?")
        params.append(workflow_id)
    if ignore_superseded:
        clauses.append("status<>'superseded'")
    row = conn.execute(
        "SELECT * FROM rework_packets WHERE " + " AND ".join(clauses)
        + " ORDER BY created_at DESC, round DESC, rowid DESC LIMIT 1",
        params).fetchone()
    return _packet_from_row(conn, row) if row is not None else None


# ---------------------------------------------------------------------------
# Verification / readiness gate
# ---------------------------------------------------------------------------


def _ts_ge(left: Any, right: Any) -> bool:
    a, b = parse_utc(left), parse_utc(right)
    if a is None or b is None:
        return False
    return a >= b


def _ts_gt(left: Any, right: Any) -> bool:
    a, b = parse_utc(left), parse_utc(right)
    if a is None or b is None:
        return False
    return a > b


def _fallback_converged(conn: sqlite3.Connection, task_id: str,
                        created_at: Any) -> bool:
    """Legacy convergence for a packet without workflow coordinates."""
    task = conn.execute(
        "SELECT updated_at, issue_board_enabled FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if task is not None:
        if _ts_gt(task["updated_at"], created_at):
            return True
        if bool(task["issue_board_enabled"]):
            board = conn.execute(
                "SELECT status, completed_at FROM task_finding_boards "
                "WHERE task_id=?", (task_id,)).fetchone()
            if (board is not None and board["status"] == "completed"
                    and _ts_gt(board["completed_at"], created_at)):
                return True
    latest = conn.execute(
        "SELECT status, COALESCE(finished_at, updated_at) AS completed_at "
        "FROM workflows WHERE task_id=? ORDER BY created_at DESC, rowid DESC "
        "LIMIT 1", (task_id,)).fetchone()
    return bool(
        latest is not None and latest["status"] == "done"
        and _ts_gt(latest["completed_at"], created_at))


def verification_state(conn: sqlite3.Connection, packet: dict) -> dict:
    """Whether the packet's rework is complete + newly verified (read-only)."""
    ensure_rework_expand(conn)
    wid = packet.get("workflow_id")
    targets = packet.get("target_slices") or []
    reasons: list[dict] = []
    target_statuses: dict[str, str | None] = {}
    created_at = packet.get("created_at")
    new_evidence: list[dict] = []
    latest_candidate: dict | None = None
    declared: list[str] = []
    release_ok = False

    for target in targets:
        sid = str(target.get("slice_id") or "")
        if not sid:
            continue
        row = _slice_row(conn, wid, sid) if wid else None
        status = str(row.get("status") or "") if row else None
        target_statuses[sid] = status
        if status not in TARGET_DONE:
            reasons.append({
                "code": "rework_target_incomplete",
                "slice_id": sid, "status": status,
            })

    if not wid:
        # Task-level assignee fallback has no workflow/candidate surface; it
        # preserves the legacy convergence signals (task resubmission, board
        # completion, or latest workflow completion after the rejection).
        if not _fallback_converged(conn, str(packet.get("task_id") or ""),
                                   created_at):
            reasons.append({"code": "no_workflow"})
    else:
        try:
            wf = conn.execute(
                "SELECT approved_revision_id FROM workflows WHERE id=?",
                (wid,)).fetchone()
        except sqlite3.OperationalError:
            wf = None
        approved_revision = str(wf["approved_revision_id"] or "") if wf else ""
        if approved_revision:
            declared = _declared_rules(conn, wid, str(packet.get("task_id") or ""))
        try:
            rows = conn.execute(
                "SELECT * FROM acceptance_evidence WHERE workflow_id=? "
                "AND invalidated_at IS NULL ORDER BY verified_at, evidence_id",
                (wid,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            item = dict(row)
            if not _passing_result(item.get("result")):
                continue
            if not _ts_ge(item.get("verified_at"), created_at):
                continue
            if not str(item.get("candidate_version_id") or "").strip():
                continue
            new_evidence.append(item)
        if not new_evidence:
            reasons.append({
                "code": "new_acceptance_evidence_missing",
                "created_at": created_at,
            })
        try:
            cand = conn.execute(
                "SELECT * FROM candidate_versions WHERE workflow_id=? "
                "ORDER BY created_at DESC, candidate_version_id DESC LIMIT 1",
                (wid,)).fetchone()
            latest_candidate = dict(cand) if cand is not None else None
        except sqlite3.OperationalError:
            latest_candidate = None
        if latest_candidate is None:
            reasons.append({"code": "candidate_version_missing"})
        else:
            cid = str(latest_candidate["candidate_version_id"])
            bound = [row for row in new_evidence
                     if str(row.get("candidate_version_id") or "") == cid]
            if not bound:
                reasons.append({
                    "code": "new_evidence_not_bound_to_latest_candidate",
                    "candidate_version_id": cid,
                    "new_evidence_ids": [
                        str(row.get("evidence_id")) for row in new_evidence],
                })
            covered = {str(row.get("rule_id") or "") for row in bound}
            missing_rules = [r for r in declared if r not in covered]
            if missing_rules:
                reasons.append({
                    "code": "new_evidence_rules_missing",
                    "rules": missing_rules,
                })
            if approved_revision:
                try:
                    from . import evidence_release
                    evidence_release._evaluate_release(
                        conn, wid, cid, latest_candidate.get("slice_id"))
                    release_ok = True
                except (ConflictError, LookupError) as exc:
                    reasons.append({
                        "code": "acceptance_release_failed",
                        "candidate_version_id": cid,
                        "detail": str(exc),
                    })
            else:
                release_ok = bool(bound)

    return {
        "verified": not reasons,
        "reasons": reasons,
        "target_statuses": target_statuses,
        "new_evidence_ids": [
            str(row.get("evidence_id")) for row in new_evidence],
        "candidate_version_id": (
            str(latest_candidate["candidate_version_id"])
            if latest_candidate else None),
        "declared_rules": declared,
        "release_ok": release_ok,
        "fallback": not targets,
    }


def readiness_blocker(conn: sqlite3.Connection, task_id: str,
                      workflow_id: str | None = None) -> dict | None:
    """Structured blocker until rework re-verification + new evidence."""
    packet = latest_packet(conn, task_id=task_id, workflow_id=workflow_id,
                           ignore_superseded=True)
    if packet is None:
        return None
    if packet.get("status") == "resolved":
        return None
    state = verification_state(conn, packet)
    if state["verified"]:
        return None
    return {
        "code": "rework_verification_required",
        "message": (
            f"rework round {packet.get('round')} ({packet.get('packet_id')}) "
            "requires completed target Slices and new passing engine "
            "Acceptance Evidence bound to the latest candidate version "
            "before returning to final review"),
        "evidence": {
            "packet_id": packet.get("packet_id"),
            "round": packet.get("round"),
            "workflow_id": packet.get("workflow_id"),
            "reasons": state["reasons"],
            "target_statuses": state["target_statuses"],
            "new_evidence_ids": state["new_evidence_ids"],
            "candidate_version_id": state["candidate_version_id"],
            "target_slice_ids": [
                t.get("slice_id") for t in packet.get("target_slices") or []],
        },
    }


def on_evidence_recorded(
    conn: sqlite3.Connection,
    workflow_id: str,
    evidence: dict,
    *,
    now: str | None = None,
) -> dict | None:
    """Mark the latest open ReworkPacket verified once evidence satisfies it."""
    if not _passing_result(evidence.get("result")):
        return None
    task_row = conn.execute(
        "SELECT task_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if task_row is None:
        return None
    task_id = str(task_row["task_id"])
    packet = latest_packet(conn, task_id=task_id, workflow_id=workflow_id,
                           ignore_superseded=True)
    if packet is None or packet.get("status") == "resolved":
        return None
    state = verification_state(conn, packet)
    if not state["verified"]:
        return None
    stamp = now or now_iso()
    conn.execute(
        "UPDATE rework_packets SET status='verified', verified_at=?, "
        "verified_candidate_version_id=?, verified_release_id=? "
        "WHERE packet_id=?",
        (stamp, state.get("candidate_version_id"), None,
         packet["packet_id"]))
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id,
        action="rework.packet_verified",
        payload={
            "packet_id": packet["packet_id"],
            "round": packet.get("round"),
            "workflow_id": workflow_id,
            "candidate_version_id": state.get("candidate_version_id"),
            "evidence_ids": state.get("new_evidence_ids") or [],
        }, now=stamp)
    conn.commit()
    return get_packet(conn, packet["packet_id"])


def resolve_packets(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    by: str | None = None,
    note: str | None = None,
    now: str | None = None,
    commit: bool = True,
) -> int:
    """Resolve open/verified packets after final approval."""
    ensure_rework_expand(conn)
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE rework_packets SET status='resolved', resolved_at=?, "
        "resolved_by=? WHERE task_id=? AND status IN ('open','verified')",
        (stamp, by or "human", task_id))
    if cur.rowcount:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=by, task_id=task_id,
            action="rework.packet_resolved",
            payload={"note": note or "final_review_approved"},
            now=stamp)
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def rework_completed_after_rejection(
    conn: sqlite3.Connection,
    task_id: str,
    rejected_at: str | None = None,
) -> bool | None:
    """Shared convergence predicate; ``None`` when no rework packet applies."""
    try:
        packet = latest_packet(conn, task_id=task_id, ignore_superseded=True)
    except sqlite3.OperationalError:
        return None
    if packet is None:
        return None
    if packet.get("status") == "resolved":
        return True
    return bool(verification_state(conn, packet)["verified"])


# ---------------------------------------------------------------------------
# Handoff rendering
# ---------------------------------------------------------------------------


def render_packet_text(packet: dict) -> str:
    """Render the structured packet as the role-facing handoff text."""
    lines = [
        f"## 结构化返工包（ReworkPacket，第 {packet.get('round') or 1} 轮）",
        f"- packet_id：{packet.get('packet_id')}",
        f"- 任务：{packet.get('task_id')}  工作流：{packet.get('workflow_id') or '-'}",
        f"- 确认简报版本：v{packet.get('brief_version') or 0}"
        f"（digest={packet.get('brief_digest') or '-'}）",
    ]
    acceptance = packet.get("acceptance") or []
    if acceptance:
        lines.append("### 已确认简报验收原文")
        lines.extend(f"- {item}" for item in acceptance)
    unmet = packet.get("unmet_acceptance") or []
    if unmet:
        lines.append("### 未满足/相关验收项")
        lines.extend(f"- {item}" for item in unmet)
    feedback = str(packet.get("human_feedback") or "").strip()
    lines.append("### 人工最终评审反馈")
    lines.append(feedback or "（未提供文字反馈）")
    deliverables = packet.get("deliverables") or {}
    lines.append("### 交付件 / digest / 完整性缺口")
    missing = deliverables.get("missing") or []
    stale = deliverables.get("stale") or []
    if not missing and not stale:
        lines.append("- 当前未发现缺失/过期交付件（仍需重新产出验收证据）")
    for cat in missing:
        lines.append(f"- 缺失必需类别：{cat}")
    for entry in stale:
        if isinstance(entry, dict):
            lines.append(
                f"- 过期交付件：{entry.get('ref')}（{entry.get('reason') or 'stale'}；"
                "digest 不匹配或文件缺失）")
    findings = packet.get("gating_findings") or []
    if findings:
        lines.append("### Gating findings")
        for item in findings:
            lines.append(
                f"- {item.get('id')} [{item.get('severity')}/"
                f"{item.get('risk_type')}] {item.get('title')} "
                f"(status={item.get('status')}, slice={item.get('slice_id') or '-'})")
    gaps = packet.get("evidence_gaps") or []
    if gaps:
        lines.append("### 证据缺口")
        for gap in gaps:
            if isinstance(gap, dict):
                lines.append(
                    "- " + (gap.get("reason") or gap.get("kind") or str(gap))
                    + (f"（rule={gap.get('rule_id')}）" if gap.get("rule_id") else ""))
    targets = packet.get("target_slices") or []
    if targets:
        lines.append("### 目标 Slice / 依赖")
        for target in targets:
            deps = ", ".join(target.get("depends_on") or []) or "无"
            lines.append(
                f"- {target.get('slice_id')}（{target.get('title')}；"
                f"role={target.get('role_slug') or '-'}；依赖={deps}）")
    required = packet.get("required_evidence") or []
    if required:
        lines.append("### 要求证据")
        for item in required:
            if isinstance(item, dict):
                desc = item.get("description") or item.get("kind") or str(item)
                lines.append(f"- [{item.get('kind') or 'evidence'}] {desc}")
    lines.append(
        "请只在你被指定的 Slice 上以新的工作 Attempt 返工；不要修改 workflow "
        "定义/结构、不要重新澄清、不要新建主任务。完成后提交并重新产出通过独立 "
        "verifier 复验、绑定最新不可变候选版本的新 Acceptance Evidence，"
        "系统才会允许回到人工最终评审。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Requeue target Slices + create new Attempts
# ---------------------------------------------------------------------------


def _clear_slice_sessions(
    conn: sqlite3.Connection,
    *,
    workflow_id: str | None,
    task_id: str,
    slice_id: str,
    role_slug: str | None,
    now: str,
) -> None:
    """Make the next work Attempt fresh: discard the old Slice native session."""
    try:
        conn.execute(
            "UPDATE role_task_sessions SET session_id='', context_tokens=0, "
            "status='idle', updated_at=? WHERE task_id=? AND "
            "(slice_id=? OR (slice_id IS NULL AND slice_key=?))",
            (now, task_id, slice_id, slice_id))
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "UPDATE context_slots SET session_id='', context_tokens=0, "
            "status='idle', last_error='rework_fresh_with_handoff', "
            "updated_at=? WHERE workflow_id=? AND slice_id=? AND stage='work'",
            (now, workflow_id, slice_id))
    except sqlite3.OperationalError:
        pass
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=role_slug, task_id=task_id,
        action="rework.session_reset",
        payload={
            "workflow_id": workflow_id, "slice_id": slice_id,
            "requested_session_mode": FRESH_WITH_HANDOFF,
        }, now=now)


def _slice_completed_at(conn: sqlite3.Connection, wid: str,
                        sid: str) -> str | None:
    row = _slice_row(conn, wid, sid)
    if not row:
        return None
    return row.get("ended_at") or row.get("updated_at")


def requeue_targets(
    conn: sqlite3.Connection,
    packet: dict,
    *,
    now: str | None = None,
    commit: bool = False,
) -> dict:
    """Re-open affected Slices as pending and re-open the Workflow (same id)."""
    ensure_rework_expand(conn)
    stamp = now or now_iso()
    wid = packet.get("workflow_id")
    targets = list(packet.get("target_slices") or [])
    if not wid or not targets:
        return {"requeued": [], "workflow_reopened": False}
    from . import workflow_state
    wf = _workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    if str(wf.get("status") or "") == "terminated":
        raise ConflictError(
            f"workflow {wid} is terminated; cannot start rework attempts")
    reopened = False
    if str(wf.get("status") or "") == "done":
        reopened = workflow_state.reopen_workflow(conn, wid, now=stamp)
    handoff = render_packet_text(packet)
    requeued: list[dict] = []
    target_slice_ids = [
        str(target.get("slice_id") or target.get("step_id") or "")
        for target in targets
    ]
    from .rework_observability import (
        REWORK_TARGET_CAUSE, next_rework_round,
    )
    rework_round = next_rework_round(
        conn, wid, target_slice_ids,
        floor=max(0, int(packet.get("round") or 1) - 1))
    for target in targets:
        sid = str(target.get("slice_id") or target.get("step_id") or "")
        if not sid:
            continue
        row = _slice_row(conn, wid, sid)
        if row is None:
            continue
        if str(row.get("status") or "") == "running":
            raise ConflictError(
                f"rework target slice {sid} is running; wait for it to finish")
        prev_run = str(row.get("run_id") or "") or None
        prev_rework = int(row.get("rework_count") or 0)
        _clear_slice_sessions(
            conn, workflow_id=wid, task_id=str(packet.get("task_id") or ""),
            slice_id=sid, role_slug=target.get("role_slug"), now=stamp)
        fields = {
            "run_id": None,
            "lease_id": None,
            "fence_token": 0,
            "summary": None,
            "started_at": None,
            "ended_at": None,
            "submitted_at": None,
            "next_retry_at": None,
            "failure_reason": None,
            "failure_note": None,
            "recovery_count": 0,
            "feedback": handoff,
            "rework_count": prev_rework + 1,
            "last_cause": REWORK_TARGET_CAUSE,
            "rework_round": rework_round,
        }
        changed = workflow_state.transition_step(
            conn, wid, sid, "pending", status_exclude=("running",),
            allow_terminal_source=True, fields=fields, now=stamp)
        if not changed:
            raise ConflictError(
                f"rework target slice {sid} could not be reset to pending")
        try:
            conn.execute(
                "UPDATE rework_packet_targets SET previous_run_id=?, "
                "status='pending', updated_at=? WHERE packet_id=? AND slice_id=?",
                (prev_run, stamp, packet["packet_id"], sid))
        except sqlite3.OperationalError:
            pass
        requeued.append({"slice_id": sid, "previous_run_id": prev_run})
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=packet.get("created_by"), task_id=packet.get("task_id"),
        action="rework.targets_requeued",
        payload={
            "packet_id": packet.get("packet_id"),
            "workflow_id": wid,
            "round": packet.get("round"),
            "targets": requeued,
            "workflow_reopened": reopened,
            "selection": packet.get("selection"),
            "fallback": bool(packet.get("fallback")),
        }, now=stamp)
    if commit:
        conn.commit()
    return {
        "requeued": requeued,
        "workflow_reopened": reopened,
        "workflow_id": wid,
    }


def workflow_starter(conn: sqlite3.Connection, wid: str, request_id: str | None,
                     *, expected_packet: str | None = None):
    """Use the pending packet even when the scheduler resumes a deferred target."""
    from . import runs as runs_service

    def starter(role, task_id, prompt, step, commit=True):
        sid = str(step.get("slice_id") or step.get("step_id") or "")
        pending = conn.execute(
            "SELECT t.packet_id FROM rework_packet_targets t JOIN rework_packets p "
            "ON p.packet_id=t.packet_id AND p.task_id=t.task_id AND p.workflow_id=t.workflow_id "
            "WHERE t.workflow_id=? AND t.slice_id=? AND t.task_id=? "
            "AND t.status='pending' AND p.status='open' ORDER BY t.created_at DESC LIMIT 1",
            (wid, sid, task_id)).fetchone()
        packet_id = pending["packet_id"] if pending else None
        if expected_packet is not None and packet_id != expected_packet:
            raise ConflictError("rework target no longer belongs to the requested packet")
        run = runs_service.create_run(
            conn, role, task_id, prompt=prompt, step_id=sid, workflow_id=wid,
            slice_key=step.get("cycle_key"), stage=step.get("stage"),
            origin="rework" if packet_id else "step", request_id=request_id,
            commit=commit and not packet_id, rework_packet_id=packet_id,
            requested_session_mode=FRESH_WITH_HANDOFF if packet_id else None)
        if packet_id:
            conn.execute(
                "UPDATE rework_packet_targets SET attempt_run_id=?, status='dispatched', "
                "updated_at=? WHERE packet_id=? AND slice_id=? AND status='pending'",
                (run["id"], now_iso(), packet_id, sid))
            if commit:
                conn.commit()
        return run
    return starter


def start_attempts(
    conn: sqlite3.Connection,
    packet: dict,
    *,
    starter=None,
    now: str | None = None,
) -> dict:
    """Create the new work Attempt on every affected Slice via the plan/commit kernel."""
    ensure_rework_expand(conn)
    wid = packet.get("workflow_id")
    targets = list(packet.get("target_slices") or [])
    if not wid or not targets:
        return {"started": [], "deferred": [], "attempts": {}}
    stamp = now or now_iso()
    wf = _workflow(conn, wid)
    if wf is None or str(wf.get("status") or "") != "running":
        return {"started": [], "deferred": [t.get("slice_id") for t in targets],
                "attempts": {}}
    # Keep Run creation, target binding and audit indivisible. A caller's
    # existing transaction must remain open even after a successful dispatch.
    from . import runs
    with runs.session_transaction(conn) if conn.in_transaction else conn:
        return _dispatch_targets(conn, wf, packet, targets, stamp, starter)


def _dispatch_targets(conn, wf, packet, targets, stamp, starter):
    from . import dispatch_plan
    wid = packet["workflow_id"]
    packet_id = str(packet["packet_id"])
    chosen_starter = starter or workflow_starter(
        conn, wid, wf.get("request_id"), expected_packet=packet_id)
    # Never spend target capacity on unrelated Slices. A lost marker or a
    # competing update invalidates the whole plan. Rebuild once under writer.
    target_ids = {str(t["slice_id"]) for t in targets}
    for attempt in range(2):
        if attempt and not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        plan = dispatch_plan.build_plan(conn, wid, now=stamp, target_ids=target_ids)
        committed = dispatch_plan.commit_plan(
            conn, plan, starter=chosen_starter, commit=False, now=stamp)
        if committed.get("note") not in ("stale_plan", "schedule_repaired", "stale_capacity"):
            break
    started = committed["started"]
    deferred = [t["slice_id"] for t in targets if str(t["slice_id"]) not in started]
    # A different starter may have won. Only accept this packet's own
    # persisted bindings, never an arbitrary Run currently on the Slice.
    bindings = dict(conn.execute(
        "SELECT t.slice_id, r.id FROM rework_packet_targets t JOIN runs r "
        "ON r.id=t.attempt_run_id AND r.rework_packet_id=t.packet_id "
        "AND r.workflow_id=t.workflow_id AND r.step_id=t.slice_id AND r.task_id=t.task_id "
        "WHERE t.packet_id=? AND t.workflow_id=? AND t.status='dispatched'",
        (packet_id, wid)))
    if starter:
        for sid in started:
            bindings[sid] = (_slice_row(conn, wid, sid) or {}).get("run_id")
    attempts = {sid: bindings.get(sid) for sid in sorted(target_ids)}
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=packet.get("created_by"), task_id=packet.get("task_id"),
        action="rework.attempts_started",
        payload={
            "packet_id": packet.get("packet_id"),
            "workflow_id": wid,
            "round": packet.get("round"),
            "started": started,
            "deferred": deferred,
            "attempts": attempts,
            "requested_session_mode": FRESH_WITH_HANDOFF,
        }, now=stamp)
    return {"started": started, "deferred": deferred, "attempts": attempts}


def create_and_start(
    conn: sqlite3.Connection,
    task: dict,
    *,
    feedback: str | None,
    reviewer: str | None,
    target_slice_id: str | None = None,
    target_step_id: str | None = None,
    rework_targets: list[str] | None = None,
    acceptance_criteria: list[str] | None = None,
    acceptance_items: list[str] | None = None,
    round: int = 1,
    escalated: bool = False,
    now: str | None = None,
    start: bool = True,
    commit: bool = False,
) -> dict:
    """Build + persist packet, requeue target Slices and start new Attempts."""
    packet = build_packet(
        conn, task, target_slice_id=target_slice_id,
        target_step_id=target_step_id, rework_targets=rework_targets,
        feedback=feedback, reviewer=reviewer,
        acceptance_criteria=acceptance_criteria,
        acceptance_items=acceptance_items, round=round,
        escalated=escalated, now=now)
    persisted = persist_packet(conn, packet, now=now, commit=False)
    requeued = requeue_targets(conn, persisted, now=now, commit=False)
    if commit:
        conn.commit()
    started = None
    if start and persisted.get("target_slices"):
        started = start_attempts(conn, persisted, now=now)
    return {
        "packet": get_packet(conn, persisted["packet_id"]) or persisted,
        "route": {
            **packet.get("routing", {}),
            "workflow_id": packet.get("workflow_id"),
            "target_slice_id": (
                persisted["target_slices"][0]["slice_id"]
                if persisted["target_slices"] else None),
            "target_step_id": (
                persisted["target_slices"][0]["slice_id"]
                if persisted["target_slices"] else None),
            "target_cycle_id": (
                persisted["target_slices"][0].get("cycle_id")
                if persisted["target_slices"] else None),
            "target_loop_item_id": (
                persisted["target_slices"][0].get("loop_item_id")
                if persisted["target_slices"] else None),
            "target_role": (
                persisted["target_slices"][0].get("role_slug")
                if persisted["target_slices"] else None),
            "target_title": (
                persisted["target_slices"][0].get("title")
                if persisted["target_slices"] else None),
        },
        "requeued": requeued,
        "started": started,
    }


def audit_payload(route: dict, packet: dict | None = None,
                  result: dict | None = None) -> dict:
    """Stable audit metadata for a final-review rejection's rework packet."""
    data = dict(route or {})
    if packet:
        data["packet_id"] = packet.get("packet_id")
        data["round"] = packet.get("round")
        data["target_slice_ids"] = packet.get("target_slice_ids") or []
        data["target_slices"] = packet.get("target_slices") or []
        data["selection"] = packet.get("selection")
        data["fallback"] = bool(packet.get("fallback"))
        data["workflow_id"] = packet.get("workflow_id")
        data["human_feedback"] = packet.get("human_feedback")
        targets = packet.get("target_slices") or []
        if targets:
            first = targets[0]
            data.setdefault("target_slice_id", first.get("slice_id"))
            data.setdefault("target_step_id", first.get("slice_id"))
            data.setdefault("target_cycle_id", first.get("cycle_id"))
            data.setdefault("target_loop_item_id", first.get("loop_item_id"))
            data.setdefault("target_role", first.get("role_slug"))
            data.setdefault("target_title", first.get("title"))
        data["mode"] = (
            MODE_REWORK_ATTEMPT if targets else MODE_ASSIGNEE_FALLBACK)
    if result:
        for key in ("packet_id", "requeued", "started"):
            if key in result:
                data[key] = result[key]
    return data


def prepare_review_rework(
    conn: sqlite3.Connection,
    task: dict,
    *,
    approve: bool,
    is_delegation: bool,
    feedback: str | None,
    reviewer: str | None,
    acceptance_criteria: list[str] | None = None,
    rework_targets: list[str] | None = None,
    target_slice_id: str | None = None,
    target_step_id: str | None = None,
    now: str | None = None,
) -> dict:
    """Prepare the H9 contract + #481 ReworkPacket before review mutation."""
    from . import review_feedback, rework_closure

    tid = str(task.get("id") or "")
    default_targets = list(dict.fromkeys(
        [r for r in (task.get("assignees") or []) if r]
        + ([task["assignee"]] if task.get("assignee") else [])))
    provided_targets = rework_closure.normalize_targets(rework_targets)
    targets = provided_targets or default_targets
    criteria = (rework_closure.normalize_criteria(acceptance_criteria)
                or rework_closure.normalize_criteria(
                    jloads(task.get("acceptance_json") or "[]", [])))
    count = int(task.get("review_rework_count") or 0)
    next_count = 0 if approve else count + 1
    escalate = (not approve) and rework_closure.should_escalate(next_count)
    stamp = now or now_iso()
    packet_data = None
    route_plan = None
    if not approve:
        if not is_delegation:
            # Build before mutating task state: an invalid explicit target
            # fails closed with no side effects.
            packet_data = build_packet(
                conn, task, target_slice_id=target_slice_id,
                target_step_id=target_step_id, rework_targets=provided_targets,
                feedback=feedback, reviewer=reviewer,
                acceptance_criteria=criteria, round=next_count,
                escalated=escalate, now=stamp)
            route_plan = packet_data["routing"]
        else:
            route_plan = review_feedback.plan_feedback_route(
                conn, task, target_slice_id=target_slice_id,
                target_step_id=target_step_id, rework_targets=provided_targets)
    return {
        "task_id": tid,
        "targets": targets,
        "provided_targets": provided_targets,
        "criteria": criteria,
        "next_count": next_count,
        "escalate": escalate,
        "packet_data": packet_data,
        "route_plan": route_plan,
    }


def packet_audit_payload(packet: dict, requeued: dict | None = None) -> dict:
    """Audit payload for one persisted rejection ReworkPacket."""
    return {
        "packet_id": packet["packet_id"],
        "round": packet.get("round"),
        "workflow_id": packet.get("workflow_id"),
        "selection": packet.get("selection"),
        "fallback": bool(packet.get("fallback")),
        "target_slice_ids": packet.get("target_slice_ids") or [],
        "targets": packet.get("target_slices") or [],
        "brief_version": packet.get("brief_version"),
        "brief_digest": packet.get("brief_digest"),
        "unmet_acceptance": packet.get("unmet_acceptance") or [],
        "required_evidence": packet.get("required_evidence") or [],
        "human_feedback": packet.get("human_feedback"),
        "requeued": requeued,
    }


def review_audit_payload(
    *,
    approve: bool,
    feedback: str | None,
    targets: list[str],
    criteria: list[str],
    next_count: int,
    escalate: bool,
    route_plan: dict | None,
    persisted_packet: dict | None,
) -> dict:
    """Stable review audit body for approved/rejected final reviews."""
    data: dict[str, Any] = {"approve": approve}
    if feedback:
        data["feedback"] = feedback[:2000]
    if approve:
        return data
    if persisted_packet is not None:
        route = audit_payload(route_plan or {}, persisted_packet)
    else:
        from . import review_feedback
        route = review_feedback.audit_payload(route_plan or {})
    data.update({
        "rework_targets": targets,
        "acceptance_criteria": criteria,
        "review_rework_count": next_count,
        "rework_escalated": escalate,
        "feedback_route": route,
    })
    if persisted_packet is not None:
        data["rework_packet_id"] = persisted_packet["packet_id"]
        data["rework_round"] = persisted_packet.get("round")
    return data


def observe_rejection(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    reviewer: str | None,
    feedback: str | None,
) -> None:
    """Best-effort post-rejection experience/RSI observation."""
    try:
        from . import experience_capture
        experience_capture.capture_review_rejection(
            conn, task_id, reviewer=reviewer, actor=reviewer)
    except Exception:  # noqa: BLE001 —— 捕获失败不影响评审
        pass
    try:
        from . import rsi_completion_path
        rsi_completion_path.observe_rejection(
            conn, task_id, reviewer=reviewer, feedback=feedback)
    except Exception:  # noqa: BLE001 —— RSI 观测失败不影响评审
        pass


def deliver_rejection_after_commit(
    conn: sqlite3.Connection,
    task: dict,
    *,
    reviewer: str | None,
    feedback: str | None,
    persisted_packet: dict | None,
    route_plan: dict | None,
    now: str,
    audit,
) -> None:
    """Start rework Attempts or run the legacy fallback after commit."""
    if persisted_packet is not None and persisted_packet.get("target_slices"):
        started_info = start_attempts(conn, persisted_packet, now=now)
        audit(audit_payload(route_plan or {}, persisted_packet, started_info))
        conn.commit()
        return
    from . import review_feedback
    from .tasks.delegation_review import _notify_task_rework

    delivered = None
    if route_plan and route_plan.get("mode") == review_feedback.MODE_SLICE:
        delivered = review_feedback.deliver_slice_feedback(
            conn, task, route_plan, reviewer=reviewer, feedback=feedback)
        if delivered.get("fallback"):
            _notify_task_rework(conn, task, reviewer, feedback)
    else:
        _notify_task_rework(conn, task, reviewer, feedback)
    payload = review_feedback.audit_payload(
        route_plan or {}, delivered, rejected_at=now, feedback=feedback)
    if persisted_packet is not None:
        payload["packet_id"] = persisted_packet["packet_id"]
        payload.setdefault("workflow_id", persisted_packet.get("workflow_id"))
        payload.setdefault("selection", persisted_packet.get("selection"))
        payload.setdefault("fallback", bool(persisted_packet.get("fallback")))
        payload["mode"] = MODE_ASSIGNEE_FALLBACK
    audit(payload)
    conn.commit()


__all__ = [
    "FRESH_WITH_HANDOFF", "MODE_ASSIGNEE_FALLBACK", "MODE_REWORK_ATTEMPT",
    "SELECTION_EXPLICIT", "SELECTION_LAST", "SELECTION_MATCHED",
    "SELECTION_NONE", "audit_payload", "build_packet", "create_and_start",
    "ensure_rework_expand", "get_packet", "latest_packet", "list_packets",
    "on_evidence_recorded", "packet_audit_payload", "persist_packet",
    "plan_targets", "prepare_review_rework",
    "readiness_blocker", "render_packet_text", "requeue_targets",
    "review_audit_payload",
    "resolve_packets", "rework_completed_after_rejection", "start_attempts",
    "deliver_rejection_after_commit", "observe_rejection",
    "verification_state",
]
