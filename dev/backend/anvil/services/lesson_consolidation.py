"""Lesson consolidation core (#322, L2): similarity seam + decisions.

This layer is deliberately read-only with respect to ``lessons``. It answers
"what should happen to this candidate?" by comparing it with the pending +
active pool and returning a frozen :class:`ConsolidationDecision`. In ``shadow``
mode every decision is also appended to the audit ledger so the rollout can be
reviewed before any writer is wired in.

The decision vocabulary is:

``duplicate``     exact identity already exists in the same repo (no new row)
``update``        merge the candidate into an existing canonical card
``supersede``     the candidate is the stronger/newer card; replace the old one
``needs_review``  ambiguous similarity or a cross-repo link suggestion
``new``           no similar lesson above the ambiguous threshold

``supersede`` is only planned inside one repo; cross-repo matches are reported
as link suggestions and never auto-supersede. Applying decisions (memory
writers, exception cards, ``superseded_by``) belongs to later tickets.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .. import config, lesson_identity
from ..util import now_iso
from . import knowledge_card, ledger
from .lesson_retrieval import lesson_similarity, normalize_text

ACTIONS = ("duplicate", "update", "supersede", "new", "needs_review")
MODES = ("shadow", "enforce")
CONSOLIDATION_AUDIT_ACTION = "lesson.consolidation"


@dataclass(frozen=True)
class ConsolidationDecision:
    """Pure, explainable plan for one lesson candidate.

    ``merged_fields`` is deterministic proposal data (title/tldr/content/tags/
    fields plus per-key provenance); it is never written by this module.
    """

    action: str
    candidate_ids: tuple[str, ...] = ()
    score: float = 0.0
    reason: str = ""
    merged_fields: dict = field(default_factory=dict)
    supersede_ids: tuple[str, ...] = ()
    mode: str = "shadow"


def _mode(value: str | None = None) -> str:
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
    # An unpersisted draft has no timestamp yet; it sorts as the newest card.
    return str(value) if value else "\uffff"


def _live(lesson) -> bool:
    return (str((lesson or {}).get("status") or "") == "approved"
            and str((lesson or {}).get("lifecycle") or "active") == "active")


def _has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(_text(item) for item in value if _text(item))
    if isinstance(value, dict):
        return " ".join(
            f"{key} {_text(val)}" for key, val in value.items() if _text(val))
    return str(value).strip()


def _canonical_fields(lesson) -> dict:
    return lesson_identity.canonical_fields((lesson or {}).get("fields") or {})


def _fingerprint(lesson) -> str:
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
        seen.setdefault(normalize_text(text), text)
    return sorted(seen.values(), key=lambda item: (normalize_text(item), item))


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
                key = normalize_text(part)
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
    if len(normalize_text(extra_text)) > len(normalize_text(base_text)):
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


def _decide(candidate: dict, pool: list[dict], mode: str) -> ConsolidationDecision:
    repo = _repo(candidate)
    cand_id = _lesson_id(candidate)
    auto = float(config.LESSON_CONSOLIDATION_AUTO_MERGE_SCORE)
    ambiguous = float(config.LESSON_CONSOLIDATION_AMBIGUOUS_SCORE)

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
                return ConsolidationDecision(
                    action="supersede",
                    candidate_ids=(_lesson_id(best),) if _lesson_id(best) else (),
                    score=best_score,
                    reason=(f"candidate is the stronger/newer similar lesson "
                            f"(score {best_score:.3f} >= {auto:.2f}); "
                            f"supersede {loser}"),
                    merged_fields=_merged_fields(candidate, best),
                    supersede_ids=(_lesson_id(best),) if _lesson_id(best) else (),
                    mode=mode,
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
    )


def _load_pool(conn: sqlite3.Connection, *, scope: str | None = None,
               limit: int | None = None) -> list[dict]:
    """Pending + active lessons as public lesson views (bounded)."""
    from . import memory as memory_service  # lazy: keeps import graph flat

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
    return [memory_service.lesson_view(row, conn) for row in rows]


def _payload(decision: ConsolidationDecision | None, candidate: dict, *,
             outcome: str | None = None,
             warning: str | None = None) -> dict:
    return {
        "decision": decision.action if decision else None,
        "planned_action": decision.action if decision else None,
        "score": decision.score if decision else 0.0,
        "candidate_ids": list(decision.candidate_ids) if decision else [],
        "supersede_ids": list(decision.supersede_ids) if decision else [],
        "merged_fields": decision.merged_fields if decision else {},
        "lesson_id": _lesson_id(candidate),
        "repo": _repo(candidate),
        "reason": decision.reason if decision else "",
        "mode": decision.mode if decision else _mode(),
        "outcome": outcome,
        "warning": warning,
    }


def _emit(conn: sqlite3.Connection, decision: ConsolidationDecision | None,
          candidate: dict, *, outcome: str | None = None,
          warning: str | None = None) -> None:
    ledger.emit_audit(
        conn, role_slug=None, task_id=None,
        action=CONSOLIDATION_AUDIT_ACTION,
        payload=_payload(decision, candidate, outcome=outcome, warning=warning),
        now=now_iso())


def _record(conn: sqlite3.Connection, decision: ConsolidationDecision,
            candidate: dict, *, commit: bool) -> None:
    """Append one audit row in shadow mode; never touches ``lessons``."""
    if decision.mode != "shadow":
        return
    _emit(conn, decision, candidate)
    if commit:
        conn.commit()


def record_decision(conn: sqlite3.Connection, decision: ConsolidationDecision,
                    candidate: dict, *, outcome: str | None = None,
                    warning: str | None = None, commit: bool = False) -> None:
    """Append the applied decision/outcome to the audit ledger (any mode).

    The caller owns the transaction unless ``commit`` is set. This is the L3
    intake hook: ``plan_one`` stays read-only in enforce mode, so the writer
    records the decision it actually applied here.
    """
    _emit(conn, decision, candidate, outcome=outcome, warning=warning)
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
    return _mode()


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
    reasons = tuple(dict.fromkeys([*errors, *blocking]))
    return (not reasons, reasons)


def reevaluate_pending(conn: sqlite3.Connection, lesson: dict, *,
                       mode: str | None = None) -> ConsolidationDecision | None:
    """Re-run intake after a pending card was completed by the fill writer.

    Enforce mode only. A card that is now complete and still decides ``new`` is
    auto-approved (when ``LESSON_CONSOLIDATION_AUTO_APPROVE`` is on); every
    other outcome is audited and left pending for #324/#325.
    """
    resolved = _mode(mode)
    if resolved != "enforce":
        return None
    lid = _lesson_id(lesson)
    if not lid or str((lesson or {}).get("status") or "") != "pending":
        return None
    pool = _load_pool(conn, scope=None)
    decision = _decide(lesson, pool, resolved)
    ready, _reasons = quality_gate(lesson)
    if decision.action == "new" and ready and config.LESSON_CONSOLIDATION_AUTO_APPROVE:
        from . import memory as memory_service  # lazy: import graph stays flat
        try:
            memory_service._approve_lesson_tx(
                conn, lid, by="system", note="lesson_auto_approved")
        except Exception as exc:  # fail-open: keep the pending card
            conn.rollback()
            record_decision(conn, decision, lesson,
                            outcome="pending_auto_approve_failed",
                            warning=str(exc), commit=True)
            return decision
        conn.commit()
        memory_service._invalidate_repo_catalog()
        memory_service._rebuild_lesson_file_safe(
            conn, str(lesson.get("repo") or "shared"))
        record_decision(conn, decision, lesson, outcome="auto_approved",
                        commit=True)
        return decision
    outcome = "needs_completion" if not ready else "pending"
    record_decision(conn, decision, lesson, outcome=outcome, commit=True)
    return decision


def plan_one(conn: sqlite3.Connection, candidate: dict, *,
             mode: str | None = None) -> ConsolidationDecision:
    """Plan the consolidation of one candidate against the whole pool.

    Reads only. Shadow mode appends one audit row per decision.
    """
    resolved = _mode(mode)
    pool = _load_pool(conn, scope=None)
    decision = _decide(candidate, pool, resolved)
    _record(conn, decision, candidate, commit=True)
    return decision


REVIEW_ACTION = "review"
REVIEW_SOURCE = "lesson_consolidation"
REVIEW_OBJECT_TYPE = "lesson_consolidation"


def record_review_todo(conn: sqlite3.Connection, *, cluster_id: str,
                       reason: str, score: float,
                       candidate_ids=(), supersede_ids=(),
                       merged_fields: dict | None = None,
                       title: str | None = None,
                       now: str | None = None):
    """Upsert the one exception card for a consolidation cluster.

    Idempotent by the ``(lesson_consolidation, cluster_id, review)`` key: a
    repeated call refreshes the open card instead of stacking a second one.
    This is the producer seam #325/#326 call after ``plan_one`` /
    ``plan_pool`` returns ``needs_review``. The caller owns the transaction.
    """
    from . import human_todos  # lazy: keeps the import graph flat

    cluster = str(cluster_id)
    candidates = tuple(str(item) for item in (candidate_ids or ()))
    supersedes = tuple(str(item) for item in (supersede_ids or ()))
    context = {
        "cluster_id": cluster,
        "reason": str(reason or ""),
        "score": float(score) if score is not None else 0.0,
        "candidate_ids": list(candidates),
        "supersede_ids": list(supersedes),
        "merged_fields": dict(merged_fields or {}),
    }
    return human_todos.upsert(
        conn, REVIEW_OBJECT_TYPE, cluster, REVIEW_ACTION, "l1_gate",
        source=REVIEW_SOURCE, blocking=True,
        title=str(title or "") or f"经验整合例外 — {cluster}",
        context=context,
        expected_action="确认合并/替换或驳回该例外",
        provenance=f"{REVIEW_SOURCE}:{cluster}",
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


def plan_pool(conn: sqlite3.Connection, scope: str | None = None, *,
              mode: str | None = None,
              limit: int | None = None) -> list[ConsolidationDecision]:
    """Plan one decision per pending + active lesson in ``scope``.

    ``scope`` is an optional repo name. Reads only; shadow mode audits each
    decision. This is the hourly pool seam; it deliberately stops at plans.
    """
    resolved = _mode(mode)
    pool = _load_pool(conn, scope=scope, limit=limit)
    if not pool:
        return []
    decisions: list[ConsolidationDecision] = []
    for lesson in pool:
        decision = _decide(lesson, pool, resolved)
        _record(conn, decision, lesson, commit=False)
        decisions.append(decision)
    if decisions and resolved == "shadow":
        conn.commit()
    return decisions


__all__ = [
    "ACTIONS",
    "CONSOLIDATION_AUDIT_ACTION",
    "ConsolidationDecision",
    "MODES",
    "REVIEW_ACTION",
    "REVIEW_OBJECT_TYPE",
    "REVIEW_SOURCE",
    "mode",
    "plan_one",
    "plan_pool",
    "quality_gate",
    "record_decision",
    "record_failure",
    "record_review_todo",
    "reevaluate_pending",
    "resolve_review_todo",
]
