"""Lesson consolidation (#322/#324/#325/#326/#327): plan, apply and roll back.

The deep module answers "what should happen to this candidate?" by comparing it
with the pending + active pool and returning a frozen
:class:`ConsolidationDecision`. ``plan_one`` / ``plan_pool`` stay read-only with
respect to ``lessons``; ``apply_decision`` is the thin writer over the existing
``memory`` providers. The pool job (``consolidate_pool``) plans and applies a
bounded, repo-rotating slice; ``dry_run_report`` reviews the same plan with zero
writes; ``undo_supersede`` reverses a consolidation replacement inside its
configured revert window.

The decision vocabulary is:

``duplicate``     exact identity already exists in the same repo (no new row;
                  pool passes retire the legacy duplicate into the canonical)
``update``        merge the candidate into an existing canonical card
``supersede``     the candidate is the stronger/newer card; replace the old one
``needs_review``  ambiguous similarity or a cross-repo link suggestion
``new``           no similar lesson above the ambiguous threshold

``supersede`` is only applied inside one repo; cross-repo matches are reported
as link suggestions and never auto-supersede.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field

from .. import config, lesson_identity
from ..lesson_identity import has_value as _has_value, text as _text
from ..util import (ConflictError, jdumps, jloads, now_iso, parse_utc,
                    seconds_since)
from . import knowledge_card, knowledge_guard, ledger
from .lesson_retrieval import lesson_similarity

ACTIONS = ("duplicate", "update", "supersede", "new", "needs_review")
MODES = ("shadow", "enforce")
CONSOLIDATION_AUDIT_ACTION = "lesson.consolidation"
# An unpersisted draft has no timestamp yet; it sorts as the newest card.
_UNPERSISTED_STAMP = "￿"


@dataclass(frozen=True)
class ConsolidationDecision:
    """Pure, explainable plan for one lesson candidate.

    Planning never mutates ``lessons``. ``merged_fields`` is deterministic
    proposal data (title/tldr/content/tags/fields plus per-key provenance) that
    :func:`apply_decision` writes onto the canonical card when the action is
    applied in enforce mode.
    """

    action: str
    candidate_ids: tuple[str, ...] = ()
    score: float = 0.0
    reason: str = ""
    merged_fields: dict = field(default_factory=dict)
    supersede_ids: tuple[str, ...] = ()
    mode: str = "shadow"
    # Snapshot of the comparison-pool candidates (content/status identity)
    # used for shadow dedupe; internal, not emitted in decision payloads.
    comparison_pool: tuple[dict, ...] = ()


def _resolve_mode(value: str | None = None) -> str:
    mode = str(
        value if value is not None else config.LESSON_CONSOLIDATION_MODE
    ).strip().lower()
    return mode if mode in MODES else "shadow"


def _repo(lesson) -> str:
    return lesson_identity.normalize_repo((lesson or {}).get("repo"))


def _lesson_id(lesson) -> str | None:
    value = (lesson or {}).get("id")
    return str(value) if value not in (None, "") else None


def _label(lesson) -> str:
    """Deterministic provenance label: the id, or ``new`` for a draft."""
    return _lesson_id(lesson) or "new"


def _stamp(lesson) -> str:
    value = ((lesson or {}).get("approved_at")
             or (lesson or {}).get("created_at"))
    return str(value) if value else _UNPERSISTED_STAMP


def _live(lesson) -> bool:
    return (str((lesson or {}).get("status") or "") == "approved"
            and str((lesson or {}).get("lifecycle") or "active") == "active")


def _canonical_fields(lesson) -> dict:
    return lesson_identity.canonical_fields((lesson or {}).get("fields") or {})


def _fingerprint(lesson) -> str:
    """Stored identity when a candidate view carries it, else compute once."""
    stored = (lesson or {}).get("_fingerprint")
    if stored:
        return str(stored)
    return lesson_identity.fingerprint(
        (lesson or {}).get("content"), (lesson or {}).get("fields") or {})


def _sorted_ids(items) -> tuple[str, ...]:
    out: list[str] = []
    for item in items:
        lid = _lesson_id(item[1] if isinstance(item, tuple) else item)
        if lid and lid not in out:
            out.append(lid)
    return tuple(out)


def _rank(lesson) -> tuple[int, str, str]:
    return (1 if _live(lesson) else 0, _stamp(lesson), _label(lesson))


def _stronger(left: dict, right: dict) -> dict:
    """Pick the canonical card: live approved wins, then newest, then id."""
    return left if _rank(left) >= _rank(right) else right


def _tag_union(left, right) -> list[str]:
    seen: dict[str, str] = {}
    for tag in list(left or []) + list(right or []):
        text = str(tag).strip()
        if not text:
            continue
        seen.setdefault(lesson_identity.normalize_text(text), text)
    return sorted(
        seen.values(),
        key=lambda item: (lesson_identity.normalize_text(item), item))


def _union_texts(values) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        chunks = value if isinstance(value, (list, tuple)) else [value]
        for chunk in chunks:
            text = _text(chunk)
            if not text:
                continue
            for part in text.replace("；", ";").split(";"):
                part = part.strip()
                key = lesson_identity.normalize_text(part)
                if part and key not in seen:
                    seen.add(key)
                    out.append(part)
    return out


def _merge_field_value(key: str, base, extra) -> tuple[object, str]:
    """Return ``(value, provenance)`` for one merged field.

    Counterexamples are unioned (per the consolidation contract); other list
    values are unioned deterministically; scalar text prefers the longer value.
    """
    base_label = "base"
    extra_label = "extra"
    if key == "counterexamples":
        parts = _union_texts((base, extra))
        return ("；".join(parts), f"{base_label}+{extra_label}")
    if isinstance(base, (list, tuple)) or isinstance(extra, (list, tuple)):
        return (_union_texts((base, extra)), extra_label)
    if isinstance(base, dict) or isinstance(extra, dict):
        merged: dict = {}
        if isinstance(base, dict):
            merged.update(base)
        if isinstance(extra, dict):
            merged.update(extra)
        return (merged, extra_label)
    base_text = _text(base)
    extra_text = _text(extra)
    if (len(lesson_identity.normalize_text(extra_text))
            > len(lesson_identity.normalize_text(base_text))):
        return (extra if _has_value(extra) else base, extra_label)
    return (base, base_label)


def _merged_fields(base: dict, extra: dict) -> dict:
    """Deterministic structural merge proposal (base = canonical card)."""
    base_fields = _canonical_fields(base)
    extra_fields = _canonical_fields(extra)
    fields: dict = {}
    sources: dict[str, str] = {}
    base_name = _label(base)
    extra_name = _label(extra)
    for key in sorted(set(base_fields) | set(extra_fields)):
        if key in base_fields and key in extra_fields:
            value, provenance = _merge_field_value(
                key, base_fields[key], extra_fields[key])
            provenance = provenance.replace("base", base_name).replace(
                "extra", extra_name)
        elif key in base_fields:
            value, provenance = base_fields[key], base_name
        else:
            value, provenance = extra_fields[key], extra_name
        if not _has_value(value):
            continue
        fields[key] = value
        sources[f"field.{key}"] = provenance

    newest = extra if _stamp(extra) > _stamp(base) else base
    older = base if newest is extra else extra
    title, title_source = _pick_text(newest, older, "title")
    tldr, tldr_source = _pick_text(newest, older, "tldr")
    content, content_source = _pick_text(newest, older, "content")
    tags = _tag_union(base.get("tags"), extra.get("tags"))
    tag_labels: list[str] = []
    for lesson in (base, extra):
        if (lesson or {}).get("tags") and _label(lesson) not in tag_labels:
            tag_labels.append(_label(lesson))
    sources.update({
        "title": title_source,
        "tldr": tldr_source,
        "content": content_source,
        "tags": "+".join(tag_labels) if tag_labels else _label(newest),
    })
    return {
        "title": title,
        "tldr": tldr,
        "content": content,
        "tags": tags,
        "fields": fields,
        "sources": sources,
    }


def _pick_text(newest: dict, older: dict, key: str) -> tuple[str, str]:
    value = _text((newest or {}).get(key))
    if value:
        return value, _label(newest)
    value = _text((older or {}).get(key))
    return value, _label(older)


def _sort_matches(scored: list[tuple[float, dict]]) -> list[tuple[float, dict]]:
    scored.sort(key=lambda item: _label(item[1]))
    scored.sort(key=lambda item: _stamp(item[1]), reverse=True)
    scored.sort(key=lambda item: -item[0])
    return scored


def _comparison_pool_snapshot(pool) -> tuple[dict, ...]:
    """Deterministic content/status snapshot of the comparison pool.

    The planned decision alone does not identify which pool versions were
    compared: a matched neighbor can change content or status while the
    action/ids stay the same. Including this snapshot in the shadow decision
    fingerprint forces a re-audit whenever the pool input changes.
    """
    entries: list[dict] = []
    for lesson in pool or ():
        entries.append({
            "lesson_id": _lesson_id(lesson),
            "repo": _repo(lesson),
            "fingerprint": _fingerprint(lesson),
            "content": str((lesson or {}).get("content") or ""),
            "title": str((lesson or {}).get("title") or ""),
            "tldr": str((lesson or {}).get("tldr") or ""),
            "tags": list((lesson or {}).get("tags") or []),
            "fields": _canonical_fields(lesson),
            "status": str((lesson or {}).get("status") or ""),
            "lifecycle": str((lesson or {}).get("lifecycle") or "active"),
            "approved_at": str((lesson or {}).get("approved_at") or ""),
            "created_at": str((lesson or {}).get("created_at") or ""),
        })
    entries.sort(key=lambda item: (
        str(item.get("lesson_id") or ""), str(item.get("repo") or ""),
        str(item.get("fingerprint") or "")))
    return tuple(entries)


def _decide(candidate: dict, pool: list[dict], mode: str) -> ConsolidationDecision:
    repo = _repo(candidate)
    cand_id = _lesson_id(candidate)
    auto = float(config.LESSON_CONSOLIDATION_AUTO_MERGE_SCORE)
    ambiguous = float(config.LESSON_CONSOLIDATION_AMBIGUOUS_SCORE)
    pool_snapshot = _comparison_pool_snapshot(pool)

    scored: list[tuple[float, dict]] = []
    for lesson in pool:
        if cand_id and _lesson_id(lesson) == cand_id:
            continue
        score = lesson_similarity(candidate, lesson)
        if score > 0:
            scored.append((score, lesson))
    _sort_matches(scored)

    same = [item for item in scored if _repo(item[1]) == repo]
    cross = [item for item in scored if _repo(item[1]) != repo]

    candidate_fp = _fingerprint(candidate)
    exact = [item for item in same if _fingerprint(item[1]) == candidate_fp]
    if exact:
        ids = _sorted_ids(exact)
        return ConsolidationDecision(
            action="duplicate",
            candidate_ids=ids,
            score=1.0,
            reason=(f"exact identity match with {', '.join(ids)} in repo "
                    f"{repo}; no new row is needed"),
            merged_fields={},
            supersede_ids=(),
            mode=mode,
            comparison_pool=pool_snapshot,
        )

    if same and same[0][0] >= ambiguous:
        strong = [item for item in same if item[0] >= auto]
        if strong:
            # Prefer a live approved card as the merge target; fall back to the
            # best-scoring match when every strong match is still pending.
            candidates = [item for item in strong if _live(item[1])] or strong
            candidates.sort(key=lambda item: (_rank(item[1]), item[0]))
            best_score, best = candidates[-1]
        else:
            best_score, best = same[0]
        if best_score >= auto:
            canonical = _stronger(candidate, best)
            if canonical is candidate and _live(candidate) and _live(best):
                loser = _label(best)
                # The canonical is the candidate itself (it is the stronger card).
                # Persisted pool candidates carry an id; an unpersisted draft falls
                # back to the matched card so the plan still names the affected row.
                canonical_id = _lesson_id(candidate) or _lesson_id(best)
                return ConsolidationDecision(
                    action="supersede",
                    candidate_ids=(canonical_id,) if canonical_id else (),
                    score=best_score,
                    reason=(f"candidate is the stronger/newer similar lesson "
                            f"(score {best_score:.3f} >= {auto:.2f}); "
                            f"supersede {loser}"),
                    merged_fields=_merged_fields(candidate, best),
                    supersede_ids=(_lesson_id(best),) if _lesson_id(best) else (),
                    mode=mode,
                    comparison_pool=pool_snapshot,
                )
            best_id = _lesson_id(best)
            return ConsolidationDecision(
                action="update",
                candidate_ids=(best_id,) if best_id else (),
                score=best_score,
                reason=(f"similar lesson {_label(best)} "
                        f"(score {best_score:.3f} >= {auto:.2f}); "
                        "merge into the existing canonical"),
                merged_fields=_merged_fields(best, candidate),
                supersede_ids=(),
                mode=mode,
                comparison_pool=pool_snapshot,
            )
        ids = _sorted_ids(
            [item for item in same if item[0] >= ambiguous])
        return ConsolidationDecision(
            action="needs_review",
            candidate_ids=ids,
            score=best_score,
            reason=(f"ambiguous similarity with {len(ids)} lesson(s) in repo "
                    f"{repo} (score {best_score:.3f} in "
                    f"[{ambiguous:.2f}, {auto:.2f}))"),
            merged_fields={},
            supersede_ids=(),
            mode=mode,
            comparison_pool=pool_snapshot,
        )

    if cross and cross[0][0] >= ambiguous:
        best_score = cross[0][0]
        ids = _sorted_ids(
            [item for item in cross if item[0] >= ambiguous])
        return ConsolidationDecision(
            action="needs_review",
            candidate_ids=ids,
            score=best_score,
            reason=("similar lesson(s) exist in another repo; link suggestion "
                    "only (no automatic supersede)"),
            merged_fields={},
            supersede_ids=(),
            mode=mode,
            comparison_pool=pool_snapshot,
        )

    best_score = scored[0][0] if scored else 0.0
    return ConsolidationDecision(
        action="new",
        candidate_ids=(),
        score=best_score,
        reason=(f"no similar lesson at or above the ambiguous threshold "
                f"{ambiguous:.2f}"),
        merged_fields={},
        supersede_ids=(),
        mode=mode,
        comparison_pool=pool_snapshot,
    )


def _candidate_view(row) -> dict:
    """Lesson view plus the stored exact identity for comparison.

    ``lesson_view`` deliberately hides storage identity from API callers. The
    consolidator still needs it, so it attaches the stored fingerprint under a
    private key instead of recomputing it per comparison. The connection-less
    projection skips source-repo/completion lookups, which consolidation never
    reads; that keeps the sparse candidate loads O(candidates), not O(queries).
    """
    from . import memory as memory_service  # lazy: keeps import graph flat

    lesson = memory_service.lesson_view(row)
    stored = str(row["fingerprint"] or "") if row is not None else ""
    lesson["_fingerprint"] = stored or _fingerprint(lesson)
    return lesson


def _candidate_ids(conn: sqlite3.Connection, candidate: dict, *,
                   excluded=None) -> list[str]:
    """Sparse candidate ids for one lesson: exact key + token overlap.

    ``LESSON_CONSOLIDATION_CANDIDATE_LIMIT`` bounds same-repo candidates and
    ``LESSON_CONSOLIDATION_CROSS_REPO_LIMIT`` bounds cross-repo link
    suggestions. An exact fingerprint match is always included. Rows whose
    tokens are missing from the index (legacy/partial backfill) are also
    included, so a stale index degrades to a bounded scan instead of silently
    missing a duplicate.
    """
    repo = _repo(candidate)
    cand_id = _lesson_id(candidate)
    excluded = {str(item) for item in (excluded or ())}
    same_limit = max(0, int(config.LESSON_CONSOLIDATION_CANDIDATE_LIMIT))
    cross_limit = max(0, int(config.LESSON_CONSOLIDATION_CROSS_REPO_LIMIT))
    token_set = sorted(lesson_identity.lesson_token_set(candidate))
    ids: list[str] = []
    seen: set[str] = set()

    def add(value) -> None:
        lid = str(value or "")
        if not lid or lid == cand_id or lid in excluded or lid in seen:
            return
        seen.add(lid)
        ids.append(lid)

    fingerprint = _fingerprint(candidate)
    for row in conn.execute(
            "SELECT id FROM lessons WHERE repo=? AND fingerprint=? "
            "AND status IN ('pending','approved') AND lifecycle='active'",
            (repo, fingerprint)).fetchall():
        add(row["id"])

    if token_set and (same_limit or cross_limit):
        payload = jdumps(token_set)
        base = ("SELECT lt.lesson_id AS id, COUNT(*) AS hits "
                "FROM lesson_tokens lt JOIN lessons l ON l.id=lt.lesson_id "
                "WHERE lt.token IN (SELECT value FROM json_each(?)) "
                "AND l.status IN ('pending','approved') "
                "AND l.lifecycle='active' ")
        same_sql = base + ("AND l.repo=? GROUP BY lt.lesson_id "
                           "ORDER BY hits DESC, lt.lesson_id ASC LIMIT ?")
        cross_sql = base + ("AND l.repo<>? GROUP BY lt.lesson_id "
                            "ORDER BY hits DESC, lt.lesson_id ASC LIMIT ?")
        if same_limit:
            for row in conn.execute(same_sql, (payload, repo, same_limit)):
                add(row["id"])
        if cross_limit:
            for row in conn.execute(cross_sql, (payload, repo, cross_limit)):
                add(row["id"])

    missing = ("SELECT l.id FROM lessons l WHERE l.repo%s "
               "AND l.status IN ('pending','approved') "
               "AND l.lifecycle='active' "
               "AND NOT EXISTS (SELECT 1 FROM lesson_tokens lt "
               "WHERE lt.lesson_id=l.id) "
               "ORDER BY COALESCE(l.approved_at, l.created_at) DESC, l.id ASC "
               "LIMIT ?")
    if same_limit:
        for row in conn.execute(missing % "=?", (repo, same_limit)):
            add(row["id"])
    if cross_limit:
        for row in conn.execute(missing % "<>?", (repo, cross_limit)):
            add(row["id"])
    return ids


def _find_candidates(conn: sqlite3.Connection, candidate: dict, *,
                     excluded=None, overrides: dict | None = None) -> list[dict]:
    """Load the sparse comparison set for one candidate.

    ``overrides`` lets the dry-run simulation present a card it would have
    auto-approved as approved to later candidates without writing the row.
    """
    ids = _candidate_ids(conn, candidate, excluded=excluded)
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = {
        str(row["id"]): row
        for row in conn.execute(
            f"SELECT * FROM lessons WHERE id IN ({placeholders})", ids)
    }
    out: list[dict] = []
    for lid in ids:
        row = rows.get(lid)
        if row is None:
            continue
        view = _candidate_view(row)
        if overrides and lid in overrides:
            view.update(overrides[lid])
        out.append(view)
    return out


def _load_pool(conn: sqlite3.Connection, *, scope: str | None = None,
               limit: int | None = None) -> list[dict]:
    """Pending + active lessons as candidate views (bounded scan)."""
    cap = int(config.LESSON_CONSOLIDATION_POOL_LIMIT
              if limit is None else limit)
    sql = ("SELECT * FROM lessons WHERE status IN ('pending','approved') "
           "AND lifecycle='active'")
    params: list = []
    if scope:
        sql += " AND repo=?"
        params.append(str(scope))
    sql += " ORDER BY COALESCE(approved_at, created_at) DESC, id ASC LIMIT ?"
    params.append(max(0, cap))
    rows = conn.execute(sql, params).fetchall()
    return [_candidate_view(row) for row in rows]


def _payload(decision: ConsolidationDecision | None, candidate: dict, *,
             outcome: str | None = None,
             warning: str | None = None,
             merged_from=None) -> dict:
    return {
        "decision": decision.action if decision else None,
        "planned_action": decision.action if decision else None,
        "score": decision.score if decision else 0.0,
        "candidate_ids": list(decision.candidate_ids) if decision else [],
        "supersede_ids": list(decision.supersede_ids) if decision else [],
        "merged_fields": decision.merged_fields if decision else {},
        "merged_from": [str(item) for item in (merged_from or ())],
        "lesson_id": _lesson_id(candidate),
        "repo": _repo(candidate),
        "reason": decision.reason if decision else "",
        "mode": decision.mode if decision else _resolve_mode(),
        "outcome": outcome,
        "warning": warning,
    }


def _emit(conn: sqlite3.Connection, decision: ConsolidationDecision | None,
          candidate: dict, *, outcome: str | None = None,
          warning: str | None = None, merged_from=None) -> None:
    ledger.emit_audit(
        conn, role_slug=None, task_id=None,
        action=CONSOLIDATION_AUDIT_ACTION,
        payload=_payload(decision, candidate, outcome=outcome, warning=warning,
                         merged_from=merged_from),
        now=now_iso())


def _decision_fingerprint(decision: ConsolidationDecision,
                          candidate: dict) -> str:
    """Deterministic hash of the candidate view plus its planned decision.

    Any change to the candidate's content/title/tldr/tags/fields/status or to
    the planned decision (action, score, matched ids, merge proposal) changes
    the hash, so an unchanged repeated shadow pass can safely skip its audit.
    """
    payload = {
        "lesson_id": _lesson_id(candidate),
        "repo": _repo(candidate),
        "comparison_pool": [dict(entry) for entry in decision.comparison_pool],
        "candidate": {
            "fingerprint": _fingerprint(candidate),
            "content": str((candidate or {}).get("content") or ""),
            "title": str((candidate or {}).get("title") or ""),
            "tldr": str((candidate or {}).get("tldr") or ""),
            "tags": list((candidate or {}).get("tags") or []),
            "fields": _canonical_fields(candidate),
            "status": str((candidate or {}).get("status") or ""),
            "lifecycle": str((candidate or {}).get("lifecycle") or "active"),
            "approved_at": str((candidate or {}).get("approved_at") or ""),
            "created_at": str((candidate or {}).get("created_at") or ""),
        },
        "decision": {
            "action": decision.action,
            "score": round(float(decision.score), 6),
            "reason": decision.reason,
            "candidate_ids": list(decision.candidate_ids),
            "supersede_ids": list(decision.supersede_ids),
            "merged_fields": decision.merged_fields,
        },
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_shadow_fingerprint(conn: sqlite3.Connection,
                             lesson_id: str) -> str | None:
    row = conn.execute(
        "SELECT fingerprint FROM lesson_consolidation_shadow "
        "WHERE lesson_id=?", (lesson_id,)).fetchone()
    return str(row["fingerprint"]) if row is not None else None


def _save_shadow_fingerprint(conn: sqlite3.Connection, lesson_id: str,
                             fingerprint: str) -> None:
    conn.execute(
        "INSERT INTO lesson_consolidation_shadow "
        "(lesson_id, fingerprint, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(lesson_id) DO UPDATE SET "
        "fingerprint=excluded.fingerprint, updated_at=excluded.updated_at",
        (lesson_id, fingerprint, now_iso()))


def _record_shadow(conn: sqlite3.Connection, decision: ConsolidationDecision,
            candidate: dict, *, commit: bool) -> bool:
    """Append one audit row in shadow mode; never touches ``lessons``.

    Repeated passes skip an unchanged candidate whose decision fingerprint
    matches the previous audited shadow decision. Returns ``True`` when an
    audit row was emitted, ``False`` when it was deduped or not shadow mode.
    """
    if decision.mode != "shadow":
        return False
    lesson_id = _lesson_id(candidate)
    fingerprint = _decision_fingerprint(decision, candidate)
    if lesson_id and _load_shadow_fingerprint(conn, lesson_id) == fingerprint:
        return False
    _emit(conn, decision, candidate)
    if lesson_id:
        _save_shadow_fingerprint(conn, lesson_id, fingerprint)
    if commit:
        conn.commit()
    return True


def record_decision(conn: sqlite3.Connection, decision: ConsolidationDecision,
                    candidate: dict, *, outcome: str | None = None,
                    warning: str | None = None, merged_from=None,
                    commit: bool = False) -> None:
    """Append the applied decision/outcome to the audit ledger (any mode).

    The caller owns the transaction unless ``commit`` is set. This is the L3
    intake hook: ``plan_one`` stays read-only in enforce mode, so the writer
    records the decision it actually applied here. ``merged_from`` lists the
    cards whose content/identity was folded into the canonical (the audit trail
    ``undo_supersede`` reads back).
    """
    _emit(conn, decision, candidate, outcome=outcome, warning=warning,
          merged_from=merged_from)
    if commit:
        conn.commit()


def record_failure(conn: sqlite3.Connection, candidate: dict, error,
                   *, commit: bool = False) -> None:
    """Fail-open audit: consolidation raised but the submission was preserved."""
    _emit(conn, None, candidate, outcome="failed_open", warning=str(error))
    if commit:
        conn.commit()


def mode() -> str:
    """Resolved consolidation mode (``shadow`` | ``enforce``)."""
    return _resolve_mode()


def consolidation_stats(conn: sqlite3.Connection) -> dict:
    """Read-only counters for the tooling feature-flag tile."""
    auto_approved = conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action=? "
        "AND json_extract(payload_json,'$.outcome')='auto_approved'",
        (CONSOLIDATION_AUDIT_ACTION,)).fetchone()[0]
    pending_reviews = conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE status='pending' "
        "AND lifecycle='active' AND consolidation_state='needs_review'"
    ).fetchone()[0]
    return {
        "mode": mode(),
        "auto_approved": int(auto_approved),
        "pending_reviews": int(pending_reviews),
    }


def quality_gate(lesson) -> tuple[bool, tuple[str, ...]]:
    """Reuse ``knowledge_card`` for the auto-approve quality gate.

    A card passes when it has no submission errors (complete insight card:
    title/tldr/body plus the required fields) and no quality blocking items
    (which additionally covers field length limits). Evidence is part of the
    required quality fields, so an empty evidence value blocks auto-approval.
    """
    title = str((lesson or {}).get("title") or "")
    tldr = str((lesson or {}).get("tldr") or "")
    content = str((lesson or {}).get("content") or "")
    fields = (lesson or {}).get("fields") or {}
    errors = knowledge_card.submission_errors(
        "insight", title, tldr, content, fields)
    blocking = knowledge_card.evaluate_quality(
        "", title, tldr, content, fields).get("blocking") or []
    reasons = list(dict.fromkeys([*errors, *blocking]))
    # Retrieved knowledge is untrusted data: an injection/Charter override is
    # a quality-gate failure, not something to auto-approve or auto-merge.
    if not knowledge_guard.safe_content(title, tldr, content, *fields.values()):
        reasons.append("unsafe_content")
    reasons = tuple(dict.fromkeys(reasons))
    return (not reasons, reasons)


def reevaluate_pending(conn: sqlite3.Connection, lesson: dict, *,
                       mode: str | None = None) -> ConsolidationDecision | None:
    """Re-run intake after a pending card was completed by the fill writer.

    Enforce mode only. A card that is now complete and still decides ``new`` is
    auto-approved (when ``LESSON_CONSOLIDATION_AUTO_APPROVE`` is on);
    ``duplicate``/``update``/``supersede``/``needs_review`` are applied through
    :func:`apply_decision`; any other outcome is audited and left pending.
    """
    resolved = _resolve_mode(mode)
    if resolved != "enforce":
        return None
    lid = _lesson_id(lesson)
    if not lid or str((lesson or {}).get("status") or "") != "pending":
        return None
    from . import memory as memory_service  # lazy: import graph stays flat
    pool = _find_candidates(conn, lesson)
    decision = _decide(lesson, pool, resolved)
    ready, _reasons = quality_gate(lesson)
    if decision.action == "new" and ready and config.LESSON_CONSOLIDATION_AUTO_APPROVE:
        try:
            memory_service.approve_lesson_tx(
                conn, lid, by="system", note="lesson_auto_approved")
        except Exception as exc:  # fail-open: keep the pending card
            conn.rollback()
            record_decision(conn, decision, lesson,
                            outcome="pending_auto_approve_failed",
                            warning=str(exc), commit=True)
            return decision
        conn.commit()
        memory_service.invalidate_repo_catalog()
        memory_service.rebuild_lesson_file_safe(
            conn, str(lesson.get("repo") or "shared"))
        record_decision(conn, decision, lesson, outcome="auto_approved",
                        commit=True)
        return decision
    if decision.action in _APPLY_HANDLERS:
        try:
            applied = apply_decision(conn, decision, candidate=lesson,
                                     by="system")
        except Exception as exc:  # fail-open: keep the pending card
            conn.rollback()
            record_decision(conn, decision, lesson, outcome="apply_failed",
                            warning=str(exc), commit=True)
            return decision
        conn.commit()
        memory_service.invalidate_repo_catalog()
        for affected in sorted(
                {str(item or "shared")
                 for item in (applied.get("repos") or ())}):
            memory_service.rebuild_lesson_file_safe(conn, affected)
        return decision
    outcome = "needs_completion" if not ready else "pending"
    record_decision(conn, decision, lesson, outcome=outcome, commit=True)
    return decision


def plan_one(conn: sqlite3.Connection, candidate: dict, *,
             mode: str | None = None) -> ConsolidationDecision:
    """Plan the consolidation of one candidate against the whole pool.

    Reads only. Shadow mode appends one audit row per decision.
    """
    resolved = _resolve_mode(mode)
    pool = _find_candidates(conn, candidate)
    decision = _decide(candidate, pool, resolved)
    _record_shadow(conn, decision, candidate, commit=True)
    return decision


REVIEW_ACTION = "review"
REVIEW_SOURCE = "lesson_consolidation"
REVIEW_OBJECT_TYPE = "lesson_consolidation"


def record_review_todo(conn: sqlite3.Connection, *, cluster_id: str,
                       reason: str, score: float,
                       candidate_ids=(), supersede_ids=(),
                       merged_fields: dict | None = None,
                       submission_id: str | None = None,
                       submission_title: str | None = None,
                       repo: str | None = None,
                       title: str | None = None,
                       reopen: bool = False,
                       now: str | None = None):
    """Upsert the one exception card for a consolidation cluster.

    Idempotent by the ``(lesson_consolidation, cluster_id, review)`` key: a
    repeated call refreshes the open card instead of stacking a second one.
    This is the producer seam #325/#326 call after ``plan_one`` /
    ``plan_pool`` returns ``needs_review``. ``submission_id`` identifies the
    card that triggered the exception so the human resolver can merge or
    release it. The caller owns the transaction.
    """
    from . import human_todos  # lazy: keeps the import graph flat

    cluster = str(cluster_id)
    candidates = tuple(str(item) for item in (candidate_ids or ()))
    supersedes = tuple(str(item) for item in (supersede_ids or ()))
    context = {
        "cluster_id": cluster,
        "submission_id": str(submission_id or ""),
        "submission_title": str(submission_title or ""),
        "repo": str(repo or ""),
        "reason": str(reason or ""),
        "score": float(score) if score is not None else 0.0,
        "candidate_ids": list(candidates),
        "supersede_ids": list(supersedes),
        "merged_fields": dict(merged_fields or {}),
    }
    subject = str(submission_title or "").strip()
    default_title = (f"经验整合例外：{subject}" if subject
                     else f"经验整合例外 — {cluster}")
    return human_todos.upsert(
        conn, REVIEW_OBJECT_TYPE, cluster, REVIEW_ACTION, "l1_gate",
        source=REVIEW_SOURCE, blocking=True,
        title=str(title or "").strip() or default_title,
        context=context,
        expected_action="确认合并/替换或驳回该例外",
        provenance=f"{REVIEW_SOURCE}:{cluster}",
        reopen=reopen,
        now=now)


def resolve_review_todo(conn: sqlite3.Connection, cluster_id: str, *,
                        by: str = "human", note: str | None = None,
                        now: str | None = None) -> bool:
    """Close the cluster's exception card through the catalogue close seam.

    Returns ``True`` when an open card was resolved and ``False`` when it was
    already closed (or never existed). The caller owns the transaction.
    """
    from . import human_todo_sources

    return human_todo_sources.close(
        conn, REVIEW_SOURCE, object_id=str(cluster_id),
        action=REVIEW_ACTION, by=by, note=note, now=now)


REVIEW_VERDICTS = ("merge", "keep_separate")


def _normalize_review_verdict(value: str) -> str:
    verdict = str(value or "").strip().lower().replace("-", "_")
    if verdict in ("keep_separate", "sep", "keep", "separate", "dismiss"):
        return "keep_separate"
    if verdict in ("merge", "accept_merge", "combine"):
        return "merge"
    raise ValueError(f"unknown review verdict: {value!r}")


def _legacy_submission_id(conn: sqlite3.Connection, context: dict) -> str | None:
    """Best-effort submission id for cards written before it was in the context.

    Only the unambiguous case (exactly one pending ``needs_review`` row, scoped
    to the card's repo when known) is inferred; ambiguity leaves it None.
    """
    repo = str(context.get("repo") or "")
    sql = ("SELECT id FROM lessons WHERE status='pending' "
           "AND lifecycle='active' AND consolidation_state='needs_review'")
    params: list = []
    if repo:
        sql += " AND repo=?"
        params.append(repo)
    rows = conn.execute(sql, params).fetchall()
    return str(rows[0]["id"]) if len(rows) == 1 else None


def _review_entries(conn: sqlite3.Connection, submission_id: str | None,
                    candidate_ids) -> list[dict]:
    """Active pending/approved cards participating in one exception cluster."""
    ids: list[str] = []
    for value in [submission_id, *(candidate_ids or ())]:
        lid = str(value or "")
        if lid and lid not in ids:
            ids.append(lid)
    entries: list[dict] = []
    for lid in ids:
        row = _lesson_row(conn, lid)
        if row is None:
            continue
        if str(row["lifecycle"] or "active") != "active":
            continue
        if str(row["status"] or "") not in ("pending", "approved"):
            continue
        entries.append(_candidate_view(row))
    return entries


def _emit_review_audit(conn: sqlite3.Connection, *, cluster_id: str,
                       verdict: str, context: dict,
                       submission_id: str | None, canonical_id: str | None,
                       merged: dict, retired, by: str,
                       note: str | None) -> None:
    ledger.emit_audit(
        conn, role_slug=None, task_id=None,
        action=CONSOLIDATION_AUDIT_ACTION,
        payload={
            "decision": "review",
            "planned_action": "review",
            "verdict": verdict,
            "score": float(context.get("score") or 0.0),
            "candidate_ids": [
                str(item) for item in (context.get("candidate_ids") or [])],
            "supersede_ids": [
                str(item) for item in (context.get("supersede_ids") or [])],
            "merged_fields": dict(merged or {}),
            "merged_from": [str(item) for item in (retired or ())],
            "lesson_id": str(submission_id or ""),
            "canonical_id": canonical_id,
            "cluster_id": str(cluster_id),
            "repo": str(context.get("repo") or ""),
            "reason": str(note or f"human review: {verdict}"),
            "mode": "enforce",
            "outcome": f"review_{verdict}",
            "warning": None,
            "by": str(by),
        },
        now=now_iso())


def resolve_cluster(conn: sqlite3.Connection, cluster_id: str, verdict: str, *,
                    by: str = "human", note: str | None = None,
                    commit: bool = True) -> dict:
    """Resolve one human consolidation exception.

    ``merge`` folds the submission plus its similar cards into the strongest
    canonical (N:1), retires the others through the lifecycle writer, approves
    the canonical when it is complete, and clears the ``needs_review`` marker.
    ``keep_separate`` only clears the marker so the submission returns to the
    normal approval flow. Both close the exception todo and write a labeled
    audit row. Resolving an already-closed cluster is a no-op.
    """
    from . import human_todos
    from . import memory as memory_service  # lazy: import graph stays flat

    resolved_verdict = _normalize_review_verdict(verdict)
    cluster = str(cluster_id)
    todo = human_todos.get(conn, (REVIEW_OBJECT_TYPE, cluster, REVIEW_ACTION))
    if todo is None:
        raise LookupError(cluster)
    state = str(getattr(todo.state, "value", todo.state))
    if state != "open":
        return {
            "cluster_id": cluster, "resolved": False,
            "verdict": resolved_verdict, "state": state,
            "submission_id": None, "canonical_id": None,
            "merged_from": [], "repos": [],
        }

    context = todo.context if isinstance(todo.context, dict) else {}
    submission_id = str(context.get("submission_id") or "") or None
    if submission_id is None:
        submission_id = _legacy_submission_id(conn, context)
    candidate_ids = [
        str(item) for item in (context.get("candidate_ids") or [])]
    repos: set[str] = set()
    merged: dict = {}
    retired: list[str] = []
    canonical_id: str | None = None

    if resolved_verdict == "keep_separate":
        if submission_id:
            memory_service.set_lesson_consolidation_state(
                conn, submission_id, None)
            row = _lesson_row(conn, submission_id)
            if row is not None:
                repos.add(_row_repo(row))
        resolved = resolve_review_todo(
            conn, cluster, by=by, note=note or "kept separate")
        _emit_review_audit(
            conn, cluster_id=cluster, verdict=resolved_verdict,
            context=context, submission_id=submission_id,
            canonical_id=None, merged={}, retired=[], by=by, note=note)
        if commit:
            conn.commit()
            if repos:
                _rebuild_repos(conn, repos)
        return {
            "cluster_id": cluster, "resolved": resolved,
            "verdict": resolved_verdict, "state": "resolved",
            "submission_id": submission_id, "canonical_id": None,
            "merged_from": [], "repos": sorted(repos),
        }

    entries = _review_entries(conn, submission_id, candidate_ids)
    if not entries:
        raise ConflictError("no active lesson to merge for this cluster")
    canonical = entries[0]
    for item in entries[1:]:
        canonical = _stronger(canonical, item)
    canonical_id = _lesson_id(canonical)
    merged: dict = {}
    base = canonical
    for item in entries:
        if _lesson_id(item) == canonical_id:
            continue
        merged = _merged_fields(base, item)
        base = {**base, **merged}
    if not canonical_id:
        raise ConflictError("merge cluster has no persisted canonical lesson")
    canonical_row = _lesson_row(conn, canonical_id)
    if canonical_row is None:
        raise ConflictError("canonical lesson not found")
    repos.add(_row_repo(canonical_row))
    if len(entries) > 1:
        # Release every folded card's exact key before the merged body (which
        # may equal one of them) is written onto the canonical.
        for item in entries:
            old_id = _lesson_id(item)
            if old_id and old_id != canonical_id:
                memory_service.clear_lesson_dedup_key(conn, old_id)
        _write_merged_fields(conn, canonical_id, merged)
    for item in entries:
        old_id = _lesson_id(item)
        if not old_id or old_id == canonical_id:
            continue
        if _retire_merged_candidate(conn, old_id, canonical_id):
            retired.append(old_id)
            old_row = _lesson_row(conn, old_id)
            if old_row is not None:
                repos.add(_row_repo(old_row))
    if submission_id:
        memory_service.set_lesson_consolidation_state(
            conn, submission_id, None)
    refreshed = _lesson_row(conn, canonical_id)
    if refreshed is not None and str(refreshed["status"] or "") == "pending":
        ready, _reasons = quality_gate(_candidate_view(refreshed))
        if ready:
            memory_service.approve_lesson_tx(
                conn, canonical_id, by=by,
                note="lesson_consolidation_review_merge")
    resolved = resolve_review_todo(
        conn, cluster, by=by, note=note or "merged")
    _emit_review_audit(
        conn, cluster_id=cluster, verdict=resolved_verdict,
        context=context, submission_id=submission_id,
        canonical_id=canonical_id, merged=merged, retired=retired,
        by=by, note=note)
    if commit:
        conn.commit()
        _rebuild_repos(conn, repos)
    return {
        "cluster_id": cluster, "resolved": resolved,
        "verdict": resolved_verdict, "state": "resolved",
        "submission_id": submission_id, "canonical_id": canonical_id,
        "merged_from": retired, "repos": sorted(repos),
    }


# ---------------------------------------------------------------------------
# Apply (L4 #325): the thin writer over the existing ``memory`` writers.
#
# ``plan_one`` / ``plan_pool`` stay read-only. ``apply_decision`` is the only
# member of this module that mutates ``lessons``; every status/lifecycle change
# still goes through ``memory.transition_lesson`` (the single lifecycle
# writer). Content/field updates are storage writes, not lifecycle writes.
# ---------------------------------------------------------------------------

MERGED_CANDIDATE_REASON = "merged"


def _lesson_row(conn: sqlite3.Connection, lid) -> sqlite3.Row | None:
    if lid in (None, ""):
        return None
    return conn.execute(
        "SELECT * FROM lessons WHERE id=?", (str(lid),)).fetchone()


def _view(conn: sqlite3.Connection, row) -> dict:
    from . import memory as memory_service  # lazy: keeps import graph flat
    return memory_service.lesson_view(row, conn)


def _row_repo(row) -> str:
    return lesson_identity.normalize_repo(row["repo"] if row is not None else None)


def _cluster_key(decision: ConsolidationDecision, candidate: dict) -> str:
    """Stable key for the one-exception-per-cluster todo.

    The cluster is the repo plus the sorted similar-card ids, so a retry of the
    same decision refreshes the same card instead of stacking a second one. A
    candidate with no matches falls back to its exact-identity fingerprint.
    """
    repo = _repo(candidate)
    ids = sorted(str(item) for item in (decision.candidate_ids or ()) if item)
    if ids:
        return f"{repo}:" + ",".join(ids)
    fingerprint = str((candidate or {}).get("_fingerprint")
                      or (candidate or {}).get("fingerprint")
                      or _fingerprint(candidate))
    return f"{repo}:{fingerprint}"


def _write_merged_fields(conn: sqlite3.Connection, lid: str,
                         merged: dict) -> sqlite3.Row | None:
    """Write the deterministic merge proposal onto the canonical row.

    Only content/identity columns are touched; status/lifecycle stay owned by
    ``memory.transition_lesson``. The fingerprint is recomputed so the exact
    identity follows the merged body.
    """
    row = _lesson_row(conn, lid)
    if row is None:
        return None
    repo = _row_repo(row)
    content = merged.get("content")
    content = str(content) if content is not None else str(row["content"] or "")
    title = merged.get("title")
    title = str(title) if title is not None else str(row["title"] or "")
    tldr = merged.get("tldr")
    tldr = str(tldr) if tldr is not None else str(row["tldr"] or "")
    tags = merged.get("tags")
    if tags is None:
        tags = jloads(row["tags_json"], [])
    fields = lesson_identity.canonical_fields(merged.get("fields") or {})
    conn.execute(
        "UPDATE lessons SET content=?, title=?, tldr=?, fields_json=?, "
        "tags_json=? WHERE id=?",
        (content, title, tldr, jdumps(fields), jdumps(list(tags)), lid))
    from . import memory as memory_service  # lazy: import graph stays flat
    # Identity columns have one declared writer (memory); consolidation routes
    # through it rather than UPDATE-ing fingerprint/dedup_key itself.
    memory_service.set_lesson_identity(
        conn, lid, repo=repo, content=content, fields=fields)
    return _lesson_row(conn, lid)


def _retire_merged_candidate(conn: sqlite3.Connection, candidate_id,
                             canonical_id: str, *,
                             reason: str = MERGED_CANDIDATE_REASON) -> bool:
    """Point a folded-in submission at the canonical and release its dedup key.

    Rows are never deleted: the submitted card becomes ``superseded`` /
    ``superseded_by=canonical``. ``dedup_key`` must be NULLed first because the
    unique index is not lifecycle-scoped and the merged canonical now carries
    the same exact identity.
    """
    if not candidate_id or str(candidate_id) == canonical_id:
        return False
    row = _lesson_row(conn, candidate_id)
    if row is None:
        return False
    status = str(row["status"] or "")
    lifecycle = str(row["lifecycle"] or "active")
    if lifecycle != "active" or status not in ("pending", "approved"):
        return False
    from . import memory as memory_service  # lazy: import graph stays flat
    memory_service.clear_lesson_dedup_key(conn, str(candidate_id))
    changed = memory_service.transition_lesson(
        conn, str(candidate_id), where_status=status, where_lifecycle="active",
        lifecycle="superseded", lifecycle_reason=reason,
        superseded_by=canonical_id, archived_at=None)
    if not changed:
        raise ConflictError("lesson lifecycle changed; retry consolidation")
    return True


def _duplicate_targets(conn: sqlite3.Connection,
                       decision: ConsolidationDecision,
                       candidate: dict) -> tuple[str | None, list[str]]:
    """Pick the canonical and the rows to retire for an exact duplicate.

    Pure read: the candidate plus every still-active exact match are ranked with
    the same ``_stronger`` rule used elsewhere; every other id is retired into
    the canonical. Shared by the apply writer and the dry-run report.
    """
    candidate_id = _lesson_id(candidate)
    entries: list[dict] = []
    seen: set[str] = set()
    if candidate_id:
        row = _lesson_row(conn, candidate_id)
        if row is not None:
            entries.append(_view(conn, row))
            seen.add(candidate_id)
    for lid in decision.candidate_ids or ():
        lid = str(lid)
        if not lid or lid in seen:
            continue
        row = _lesson_row(conn, lid)
        if row is None:
            continue
        if str(row["lifecycle"] or "active") != "active":
            continue
        if str(row["status"] or "") not in ("pending", "approved"):
            continue
        entries.append(_view(conn, row))
        seen.add(lid)
    if not entries:
        return None, []
    canonical = entries[0]
    for item in entries[1:]:
        canonical = _stronger(canonical, item)
    canonical_id = _lesson_id(canonical)
    retired = [
        _lesson_id(item) for item in entries
        if _lesson_id(item) and _lesson_id(item) != canonical_id]
    return canonical_id, retired


def _apply_duplicate(conn: sqlite3.Connection,
                     decision: ConsolidationDecision,
                     candidate: dict, *, by: str) -> dict:
    """Retire legacy exact duplicates into one canonical card.

    Legacy rows carry a NULL ``dedup_key``, so the unique index never fired and
    the pool can still see several identical active cards. The strongest card
    becomes canonical; the others become ``superseded`` with
    ``superseded_by=canonical`` (never deleted, identity key released).
    """
    canonical_id, retire = _duplicate_targets(conn, decision, candidate)
    if canonical_id is None:
        return {"applied": False, "outcome": "noop",
                "warning": "duplicate decision without a persisted card",
                "repos": []}
    retired: list[str] = []
    for lid in retire:
        if _retire_merged_candidate(conn, lid, canonical_id, reason="superseded"):
            retired.append(lid)
    row = _lesson_row(conn, canonical_id)
    return {
        "applied": bool(retired),
        "outcome": "deduped" if retired else "noop",
        "canonical_id": canonical_id,
        "merged_from": retired,
        "repos": [_row_repo(row)] if row is not None else [],
    }


def _apply_update(conn: sqlite3.Connection, decision: ConsolidationDecision,
                  candidate: dict, *, by: str) -> dict:
    """Merge the proposal into the canonical card (content-only update)."""
    canonical_id = (_lesson_id_from_ids(decision.candidate_ids)
                    or _lesson_id(candidate))
    if not canonical_id:
        return {"applied": False, "outcome": "noop",
                "warning": "update decision without a canonical card"}
    row = _lesson_row(conn, canonical_id)
    if row is None:
        return {"applied": False, "outcome": "canonical_missing",
                "canonical_id": canonical_id,
                "warning": f"canonical {canonical_id} not found"}
    candidate_id = _lesson_id(candidate)
    from . import memory as memory_service  # lazy: import graph stays flat
    # Free the submitted card's exact-identity key before the merged body (which
    # may equal the submission) is written onto the canonical.
    if candidate_id and str(candidate_id) != canonical_id:
        memory_service.clear_lesson_dedup_key(conn, str(candidate_id))
    _write_merged_fields(conn, canonical_id, decision.merged_fields or {})
    row = _lesson_row(conn, canonical_id)
    approved = False
    if row is not None and str(row["status"] or "") == "pending":
        ready, _reasons = quality_gate(_view(conn, row))
        if ready and config.LESSON_CONSOLIDATION_AUTO_APPROVE:
            memory_service.approve_lesson_tx(
                conn, canonical_id, by=by,
                note="lesson_consolidation_merge")
            approved = True
    merged_from: list[str] = []
    if candidate_id and str(candidate_id) != canonical_id:
        if _retire_merged_candidate(conn, candidate_id, canonical_id):
            merged_from.append(str(candidate_id))
    return {
        "applied": True,
        "outcome": "updated",
        "canonical_id": canonical_id,
        "merged_from": merged_from,
        "approved_canonical": approved,
        "repos": [_row_repo(row)],
    }


def _apply_supersede(conn: sqlite3.Connection, decision: ConsolidationDecision,
                     candidate: dict, *, by: str) -> dict:
    """Approve the canonical and supersede 1..N same-repo cards.

    ``decision.candidate_ids[0]`` is the canonical (the rule documented on
    ``ConsolidationDecision``). Cross-repo cards are filtered out here even if a
    caller hand-builds the decision: consolidation never auto-supersedes across
    repos.
    """
    canonical_id = (_lesson_id_from_ids(decision.candidate_ids)
                    or _lesson_id(candidate))
    if not canonical_id:
        return {"applied": False, "outcome": "noop",
                "warning": "supersede decision without a canonical card"}
    row = _lesson_row(conn, canonical_id)
    if row is None:
        return {"applied": False, "outcome": "canonical_missing",
                "canonical_id": canonical_id,
                "warning": f"canonical {canonical_id} not found"}
    if str(row["status"] or "") == "pending":
        ready, _reasons = quality_gate(_view(conn, row))
        if ready and config.LESSON_CONSOLIDATION_AUTO_APPROVE:
            from . import memory as memory_service
            memory_service.approve_lesson_tx(
                conn, canonical_id, by=by,
                note="lesson_consolidation_supersede")
            row = _lesson_row(conn, canonical_id)
    if (row is None or str(row["status"] or "") != "approved"
            or str(row["lifecycle"] or "active") != "active"):
        return {"applied": False, "outcome": "canonical_not_active",
                "canonical_id": canonical_id,
                "warning": "canonical must be approved + active to supersede"}
    canonical_repo = _row_repo(row)
    superseded: list[str] = []
    from . import memory as memory_service  # lazy: import graph stays flat
    for old_id in decision.supersede_ids:
        old_id = str(old_id)
        if old_id == canonical_id:
            continue
        old_row = _lesson_row(conn, old_id)
        if old_row is None:
            continue
        if _row_repo(old_row) != canonical_repo:
            continue  # cross-repo: link/suggest only, never auto-supersede
        if (str(old_row["status"] or "") != "approved"
                or str(old_row["lifecycle"] or "active") != "active"):
            continue
        # The partial unique index is not lifecycle-scoped; release the old key
        # so re-submitting the superseded content does not collide with (or
        # silently resolve to) the retired row.
        memory_service.clear_lesson_dedup_key(conn, old_id)
        changed = memory_service.transition_lesson(
            conn, old_id, where_status="approved", where_lifecycle="active",
            lifecycle="superseded", lifecycle_reason="superseded",
            superseded_by=canonical_id, archived_at=None)
        if not changed:
            raise ConflictError(
                "replacement target changed; retry consolidation")
        superseded.append(old_id)
    return {
        "applied": bool(superseded),
        "outcome": "superseded" if superseded else "noop",
        "canonical_id": canonical_id,
        "superseded_ids": superseded,
        "merged_from": list(superseded),
        "repos": [canonical_repo],
    }


def _apply_needs_review(conn: sqlite3.Connection,
                        decision: ConsolidationDecision,
                        candidate: dict, *, by: str) -> dict:
    """Write exactly one exception card for the cluster (reopen if resolved).

    A persisted submission is also marked ``needs_review`` so the swept generic
    ``lesson`` source excludes it: the human sees only this exception card, not
    a second generic approval card for the same submission.
    """
    cluster = _cluster_key(decision, candidate)
    submission_id = _lesson_id(candidate)
    if (submission_id
            and str(candidate.get("status") or "") == "pending"):
        from . import memory as memory_service  # lazy: import graph stays flat
        memory_service.set_lesson_consolidation_state(
            conn, submission_id, "needs_review")
    common = dict(
        cluster_id=cluster, reason=decision.reason, score=decision.score,
        candidate_ids=decision.candidate_ids,
        supersede_ids=decision.supersede_ids,
        merged_fields=decision.merged_fields,
        submission_id=submission_id,
        submission_title=str(candidate.get("title") or ""),
        repo=_repo(candidate),
    )
    try:
        todo = record_review_todo(conn, **common, reopen=True)
    except ValueError:
        # A terminal (expired/superseded) todo cannot reopen; refresh the open
        # card if any and otherwise leave the terminal row untouched.
        todo = record_review_todo(conn, **common, reopen=False)
    return {
        "applied": True,
        "outcome": "needs_review",
        "cluster_id": cluster,
        "todo_id": todo.id,
        "repos": [],
    }


def _lesson_id_from_ids(ids) -> str | None:
    for item in ids or ():
        value = str(item) if item not in (None, "") else ""
        if value:
            return value
    return None


def _rebuild_repos(conn: sqlite3.Connection, repos) -> None:
    """Rebuild projections after a commit; failures never roll back the DB."""
    from . import memory as memory_service  # lazy: import graph stays flat
    memory_service.invalidate_repo_catalog()
    for repo in sorted({str(item or "shared") for item in (repos or ())}):
        memory_service.rebuild_lesson_file_safe(conn, repo)


# action -> apply handler. ``new`` has no writer here (intake/pool auto-approve
# it directly), so it deliberately falls through to the no-op result.
_APPLY_HANDLERS = {
    "duplicate": _apply_duplicate,
    "update": _apply_update,
    "supersede": _apply_supersede,
    "needs_review": _apply_needs_review,
}


def apply_decision(conn: sqlite3.Connection, decision: ConsolidationDecision,
                   *, candidate: dict | None = None, by: str = "system",
                   commit: bool = False, outcome: str | None = None) -> dict:
    """Apply one decision through the existing memory writers.

    ``duplicate`` retires legacy exact duplicates into the canonical;
    ``update`` merges the deterministic proposal into the canonical card and
    retires the submitted duplicate; ``supersede`` approves the canonical and
    supersedes 1..N same-repo cards; ``needs_review`` writes/reopens the one
    exception card per cluster; ``new`` has no apply writer.

    The caller owns the transaction unless ``commit`` is set. When it is, the
    projection rebuild runs after commit and its failure is non-fatal. In
    ``shadow`` mode the ``lessons`` table is never touched (audit only).
    """
    candidate = dict(candidate or {})
    if decision is None:
        return {"applied": False, "outcome": outcome or "noop", "repos": []}
    if decision.mode != "enforce":
        record_decision(conn, decision, candidate, outcome="shadow")
        if commit:
            conn.commit()
        return {"applied": False, "outcome": "shadow", "repos": []}

    # Quality gate: incomplete or unsafe submissions are never auto-merged,
    # auto-superseded or promoted into an exception cluster. They stay pending
    # for the completion flow instead.
    if decision.action in ("update", "supersede", "needs_review"):
        ready, reasons = quality_gate(candidate)
        if not ready:
            result = {"applied": False, "outcome": "needs_completion",
                      "warning": "; ".join(reasons), "repos": []}
            record_decision(
                conn, decision, candidate, outcome="needs_completion",
                warning=result["warning"])
            if commit:
                conn.commit()
            return result

    handler = _APPLY_HANDLERS.get(decision.action)
    if handler is not None:
        result = handler(conn, decision, candidate, by=by)
    else:
        # ``new`` is handled by the intake seam before apply is called.
        result = {"applied": False, "outcome": outcome or "noop", "repos": []}

    record_decision(
        conn, decision, candidate,
        outcome=result.get("outcome") or outcome or "noop",
        warning=result.get("warning"),
        merged_from=result.get("merged_from"))
    if commit:
        conn.commit()
        _rebuild_repos(conn, result.get("repos"))
    return result


def _latest_supersede_audit(conn: sqlite3.Connection,
                            canonical_id: str) -> tuple[list[str], str] | None:
    """Read the newest consolidation supersede audit for ``canonical_id``.

    Returns ``(merged_from, created_at)`` or ``None`` when no consolidation
    supersede was ever audited for this canonical (so a human replacement is
    never mistaken for a consolidation merge).
    """
    rows = conn.execute(
        "SELECT payload_json, created_at FROM audit WHERE action=? "
        "ORDER BY rowid DESC LIMIT 200",
        (CONSOLIDATION_AUDIT_ACTION,)).fetchall()
    for row in rows:
        payload = jloads(row["payload_json"], {})
        if str(payload.get("decision") or "") != "supersede":
            continue
        candidates = payload.get("candidate_ids") or []
        if candidates and str(candidates[0]) != canonical_id:
            continue
        merged_from = payload.get("merged_from") or payload.get("supersede_ids")
        return ([str(item) for item in (merged_from or [])],
                str(row["created_at"] or ""))
    return None


def undo_supersede(conn: sqlite3.Connection, canonical_id: str, *,
                   by: str = "human", now: str | None = None) -> dict:
    """Reverse one consolidation supersede in a single transaction.

    The old cards are restored to ``active`` (``superseded_by`` cleared, bodies
    untouched) and the canonical is retired with
    ``lifecycle_reason='consolidation_rolled_back'``. The ``merged_from`` list and
    timestamp are read from the append-only consolidation audit; a card with no
    consolidation supersede audit raises a conflict, so a human replacement is
    never undone by mistake, and a supersede older than
    ``LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS`` is rejected. Repeated calls
    are safe: already-active cards are skipped.
    """
    canonical_id = str(canonical_id)
    row = _lesson_row(conn, canonical_id)
    if row is None:
        raise LookupError(canonical_id)
    from . import memory as memory_service  # lazy: import graph stays flat

    found = _latest_supersede_audit(conn, canonical_id)
    if found is None:
        raise ConflictError(
            "no consolidation supersede to roll back for this lesson")
    merged, superseded_at = found
    window = int(config.LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS)
    age = seconds_since(superseded_at, now=parse_utc(now))
    if age is None:
        raise ConflictError(
            "cannot verify the consolidation supersede timestamp")
    if window > 0 and age > window:
        raise ConflictError(
            "consolidation supersede is outside the revert window")
    restored: list[str] = []
    repos = {_row_repo(row)}
    for old_id in merged:
        old_row = _lesson_row(conn, old_id)
        if old_row is None:
            continue
        if (str(old_row["status"] or "") != "approved"
                or str(old_row["lifecycle"] or "active") != "superseded"):
            continue
        changed = memory_service.transition_lesson(
            conn, old_id, where_status="approved", where_lifecycle="superseded",
            lifecycle="active", lifecycle_reason=None, superseded_by=None,
            archived_at=None)
        if changed:
            restored.append(old_id)
            repos.add(_row_repo(old_row))
            # The supersede released the old identity key; restore it so the
            # unique index protects the active card again. An exact clash with
            # the canonical (near-duplicate hand-built decision) leaves it NULL.
            try:
                memory_service.set_lesson_identity(
                    conn, old_id, repo=_row_repo(old_row),
                    content=str(old_row["content"] or ""),
                    fields=jloads(old_row["fields_json"], {}))
            except sqlite3.IntegrityError:
                memory_service.clear_lesson_dedup_key(conn, old_id)
    canonical_rolled = False
    if (str(row["status"] or "") == "approved"
            and str(row["lifecycle"] or "active") == "active"):
        canonical_rolled = memory_service.transition_lesson(
            conn, canonical_id, where_status="approved",
            where_lifecycle="active", lifecycle="superseded",
            lifecycle_reason="consolidation_rolled_back", superseded_by=None,
            archived_at=None)
    ledger.emit_audit(
        conn, role_slug=None, task_id=None,
        action=CONSOLIDATION_AUDIT_ACTION,
        payload={
            "decision": "rollback",
            "planned_action": "rollback",
            "score": 0.0,
            "candidate_ids": [],
            "supersede_ids": list(merged),
            "merged_fields": {},
            "merged_from": list(merged),
            "canonical_id": canonical_id,
            "restored_ids": restored,
            "canonical_rolled_back": canonical_rolled,
            "lesson_id": canonical_id,
            "repo": _row_repo(row),
            "reason": "undo consolidation supersede",
            "mode": "enforce",
            "outcome": "rolled_back",
            "warning": None,
        },
        now=now or now_iso())
    conn.commit()
    _rebuild_repos(conn, repos)
    return {
        "canonical_id": canonical_id,
        "restored_ids": restored,
        "canonical_rolled_back": canonical_rolled,
        "repos": sorted(repos),
    }


def plan_pool(conn: sqlite3.Connection, scope: str | None = None, *,
              mode: str | None = None,
              limit: int | None = None) -> list[ConsolidationDecision]:
    """Plan one decision per pending + active lesson in ``scope``.

    ``scope`` is an optional repo name. Reads only; shadow mode audits each
    decision. This is the hourly pool seam; it deliberately stops at plans.
    """
    resolved = _resolve_mode(mode)
    lessons = _load_pool(conn, scope=scope, limit=limit)
    if not lessons:
        return []
    decisions: list[ConsolidationDecision] = []
    shadow_wrote = False
    for lesson in lessons:
        decision = _decide(lesson, _find_candidates(conn, lesson), resolved)
        shadow_wrote = _record_shadow(
            conn, decision, lesson, commit=False) or shadow_wrote
        decisions.append(decision)
    if decisions and resolved == "shadow" and shadow_wrote:
        conn.commit()
    return decisions


# ---------------------------------------------------------------------------
# Pool job (L6 #326): bounded, repo-rotating hourly pass + dry-run report.
#
# ``consolidate_pool`` is the scheduler seam. It scans at most
# ``LESSON_CONSOLIDATION_POOL_LIMIT`` eligible lessons per run, rotating through
# repos via a tiny settings cursor, and then:
#   * shadow  -> append one audit row per decision, never touch ``lessons``;
#   * enforce -> apply update/supersede/needs_review through ``apply_decision``
#                (the same writer intake uses) and auto-approve complete
#                unambiguous ``new`` pending cards.
# ``dry_run_report`` is the read-only review seam: same planning order, zero
# writes (no lessons, no audit, no cursor).
# ---------------------------------------------------------------------------

POOL_CURSOR_KEY = "lesson_consolidation.pool_cursor"
_ELIGIBLE_WHERE = "status IN ('pending','approved') AND lifecycle='active'"


def _pool_limit(limit: int | None) -> int:
    return max(0, int(config.LESSON_CONSOLIDATION_POOL_LIMIT
                      if limit is None else limit))


def _load_cursor(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", (POOL_CURSOR_KEY,)).fetchone()
    if row is None:
        return {}
    try:
        value = jloads(row["value"], {})
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        "repo": str(value.get("repo") or ""),
        "after_id": str(value.get("after_id") or ""),
    }


def _save_cursor(conn: sqlite3.Connection, cursor: dict) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (POOL_CURSOR_KEY, jdumps(cursor), now_iso()))


def _candidate_lessons(conn: sqlite3.Connection, *, limit: int,
                       scope: str | None = None) -> tuple[list[dict], dict]:
    """Return the next bounded slice of eligible lessons, plus the cursor.

    Eligible rows are ordered by ``(repo, id)`` and the scan starts strictly
    after the persisted cursor, wrapping to the beginning when it reaches the
    tail. Reading only -- the caller decides whether to persist the cursor.
    """
    cap = max(0, int(limit))
    cursor = _load_cursor(conn)
    if cap <= 0:
        return [], cursor

    base = f"SELECT * FROM lessons WHERE {_ELIGIBLE_WHERE}"
    params: list = []
    if scope:
        base += " AND repo=?"
        params.append(str(scope))

    rows: list = []
    after_repo = cursor.get("repo") or ""
    after_id = cursor.get("after_id") or ""
    if after_repo and after_id:
        rows = list(conn.execute(
            base + " AND (repo > ? OR (repo = ? AND id > ?)) "
                   "ORDER BY repo ASC, id ASC LIMIT ?",
            [*params, after_repo, after_repo, after_id, cap]).fetchall())
        if len(rows) < cap:
            seen = {str(row["id"]) for row in rows}
            for row in conn.execute(
                    base + " ORDER BY repo ASC, id ASC LIMIT ?",
                    [*params, cap - len(rows)]).fetchall():
                if str(row["id"]) not in seen:
                    rows.append(row)
                    seen.add(str(row["id"]))
    else:
        rows = list(conn.execute(
            base + " ORDER BY repo ASC, id ASC LIMIT ?",
            [*params, cap]).fetchall())

    from . import memory as memory_service  # lazy: import graph stays flat

    lessons = [memory_service.lesson_view(row, conn) for row in rows]
    next_cursor = cursor
    if rows:
        last = rows[-1]
        next_cursor = {
            "repo": str(last["repo"] or ""),
            "after_id": str(last["id"] or ""),
        }
    return lessons, next_cursor


def _pool_candidates_order(lesson: dict) -> tuple:
    """Process pending submissions before existing approved cards."""
    return (
        0 if str(lesson.get("status") or "") == "pending" else 1,
        str(lesson.get("repo") or ""),
        str(lesson.get("id") or ""),
    )


def consolidate_pool(conn: sqlite3.Connection, *, mode: str | None = None,
                     limit: int | None = None,
                     scope: str | None = None) -> dict:
    """Run one bounded, repo-rotating consolidation pass.

    Shadow mode only audits. Enforce mode applies ``duplicate`` / ``update`` /
    ``supersede`` / ``needs_review`` through :func:`apply_decision` (a legacy
    exact duplicate is retired into its canonical) and auto-approves a complete
    unambiguous ``new`` pending card (mirroring intake). Every candidate is
    fail-open: one bad card never aborts the pass. The caller owns the outer
    transaction; the cursor and audit rows are committed here so a later phase
    failure cannot rescan the same slice.
    """
    resolved = _resolve_mode(mode)
    cap = _pool_limit(limit)
    candidates, next_cursor = _candidate_lessons(conn, limit=cap, scope=scope)
    candidates.sort(key=_pool_candidates_order)
    summary = {
        "mode": resolved,
        "scanned": 0,
        "applied": 0,
        "audited": 0,
        "skipped": 0,
        "errors": 0,
        "actions": {},
        "repos": [],
        "cursor": next_cursor,
    }
    affected: set[str] = set()

    for candidate in candidates:
        lid = _lesson_id(candidate)
        row = _lesson_row(conn, lid) if lid else None
        if row is None:
            continue
        status = str(row["status"] or "")
        lifecycle = str(row["lifecycle"] or "active")
        if lifecycle != "active" or status not in ("pending", "approved"):
            continue  # retired by an earlier decision in this pass
        candidate = _view(conn, row)
        try:
            decision = _decide(
                candidate, _find_candidates(conn, candidate), resolved)
        except Exception as exc:  # noqa: BLE001 -- fail-open per candidate
            record_failure(conn, candidate, exc, commit=False)
            summary["errors"] += 1
            continue

        summary["scanned"] += 1
        summary["actions"][decision.action] = (
            summary["actions"].get(decision.action, 0) + 1)

        if resolved == "shadow":
            if _record_shadow(conn, decision, candidate, commit=False):
                summary["audited"] += 1
            else:
                summary["skipped"] += 1
            continue

        if decision.action in _APPLY_HANDLERS:
            try:
                applied = apply_decision(conn, decision, candidate=candidate,
                                         by="system")
            except Exception as exc:  # noqa: BLE001 -- fail-open
                conn.rollback()
                record_decision(conn, decision, candidate,
                                outcome="apply_failed", warning=str(exc),
                                commit=True)
                summary["errors"] += 1
                continue
            conn.commit()
            summary["applied"] += 1 if applied.get("applied") else 0
            affected.update(
                str(item or "shared") for item in (applied.get("repos") or ()))
        elif decision.action == "new":
            if status == "approved":
                # Already-approved card with no similar card above the
                # ambiguous threshold: nothing changed. Re-auditing the same
                # noop every hourly pass wrote dozens of rows/commits and
                # contended on SQLite's write lock (P9 follow-up).
                continue
            approved = False
            if (status == "pending"
                    and config.LESSON_CONSOLIDATION_AUTO_APPROVE):
                ready, _reasons = quality_gate(candidate)
                if ready:
                    from . import memory as memory_service  # lazy
                    try:
                        memory_service.approve_lesson_tx(
                            conn, lid, by="system",
                            note="lesson_pool_auto_approved")
                    except Exception as exc:  # noqa: BLE001 -- fail-open
                        conn.rollback()
                        record_decision(conn, decision, candidate,
                                        outcome="pending_auto_approve_failed",
                                        warning=str(exc), commit=True)
                        summary["errors"] += 1
                        continue
                    conn.commit()
                    approved = True
                    affected.add(_repo(candidate))
                    refreshed = _lesson_row(conn, lid)
                    if refreshed is not None:
                        candidate = _view(conn, refreshed)
            record_decision(
                conn, decision, candidate,
                outcome=("auto_approved" if approved
                         else "pending" if status == "pending" else "noop"),
                commit=True)
            summary["audited"] += 1
        else:
            # Only ``new`` reaches here and it is handled above; keep a safe
            # audit row if a future action has no apply writer.
            record_decision(conn, decision, candidate, outcome="noop",
                            commit=True)
            summary["audited"] += 1

    if resolved == "shadow":
        # Shadow passes batch every candidate audit + fingerprint row and the
        # rotation cursor into one commit (no per-candidate write lock).
        if scope is None:
            _save_cursor(conn, next_cursor)
        if summary["scanned"] or summary["errors"] or scope is None:
            conn.commit()
    else:
        if summary["scanned"] or summary["errors"]:
            conn.commit()  # a trailing fail-open row
        if scope is None:
            _save_cursor(conn, next_cursor)
            conn.commit()
    if affected:
        _rebuild_repos(conn, affected)
    summary["repos"] = sorted(affected)
    return summary


def dry_run_report(conn: sqlite3.Connection, *, limit: int | None = None,
                   scope: str | None = None) -> dict:
    """Plan the current pool without writing anything.

    Decisions are planned in ``enforce`` mode (the mode being reviewed) and
    grouped per repo into clusters. Each cluster carries the planned
    ``merged_fields`` proposal, ``supersede_ids`` and the ``retire_ids`` the
    pass would supersede (including legacy exact duplicates), plus scores and
    the auto-approve flag. It does not write lessons, audit rows or the
    rotation cursor.
    """
    cap = _pool_limit(limit)
    candidates, _cursor = _candidate_lessons(conn, limit=cap, scope=scope)
    candidates.sort(key=_pool_candidates_order)
    auto_flag = bool(config.LESSON_CONSOLIDATION_AUTO_APPROVE)
    repos: dict[str, list] = {}
    totals: dict[str, int] = {}
    scanned = 0
    excluded: set[str] = set()
    overrides: dict[str, dict] = {}

    for candidate in candidates:
        candidate_id = _lesson_id(candidate)
        if candidate_id and candidate_id in excluded:
            continue  # enforce would skip a card retired earlier in the pass
        decision = _decide(
            candidate,
            _find_candidates(conn, candidate, excluded=excluded,
                             overrides=overrides),
            "enforce")
        scanned += 1
        ready, _reasons = quality_gate(candidate)
        auto_approve = bool(
            decision.action == "new"
            and str(candidate.get("status") or "") == "pending"
            and ready and auto_flag)
        retire_ids: list[str] = []
        if decision.action == "duplicate":
            _canonical, retire_ids = _duplicate_targets(
                conn, decision, candidate)
        elif decision.action == "update":
            canonical_id = (_lesson_id_from_ids(decision.candidate_ids)
                            or candidate_id)
            if candidate_id and candidate_id != canonical_id:
                retire_ids = [candidate_id]
        elif decision.action == "supersede":
            retire_ids = [str(item) for item in decision.supersede_ids]
        repo = _repo(candidate) or "shared"
        repos.setdefault(repo, []).append({
            "cluster_id": _cluster_key(decision, candidate),
            "candidate_id": candidate_id,
            "action": decision.action,
            "score": round(float(decision.score), 6),
            "candidate_ids": list(decision.candidate_ids),
            "supersede_ids": list(decision.supersede_ids),
            "retire_ids": retire_ids,
            "merged_fields": dict(decision.merged_fields or {}),
            "auto_approve": auto_approve,
            "reason": decision.reason,
        })
        totals[decision.action] = totals.get(decision.action, 0) + 1
        if auto_approve:
            totals["auto_approve"] = totals.get("auto_approve", 0) + 1
            if candidate_id:
                overrides[candidate_id] = {"status": "approved"}
        excluded.update(
            str(item) for item in retire_ids if item)

    return {
        "dry_run": True,
        "mode": _resolve_mode(),
        "planned_mode": "enforce",
        "limit": cap,
        "scanned": scanned,
        "writes": 0,
        "repos": [{"repo": repo, "clusters": repos[repo]}
                  for repo in sorted(repos)],
        "totals": totals,
    }


__all__ = [
    "ACTIONS",
    "CONSOLIDATION_AUDIT_ACTION",
    "ConsolidationDecision",
    "MODES",
    "POOL_CURSOR_KEY",
    "consolidate_pool",
    "consolidation_stats",
    "dry_run_report",
    "MERGED_CANDIDATE_REASON",
    "REVIEW_ACTION",
    "REVIEW_OBJECT_TYPE",
    "REVIEW_SOURCE",
    "REVIEW_VERDICTS",
    "apply_decision",
    "mode",
    "plan_one",
    "plan_pool",
    "quality_gate",
    "record_decision",
    "record_failure",
    "record_review_todo",
    "reevaluate_pending",
    "resolve_cluster",
    "resolve_review_todo",
    "undo_supersede",
]
