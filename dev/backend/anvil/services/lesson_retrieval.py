"""Task-relevance retrieval for shared lessons (#269).

The seam is a deterministic, in-process scorer over the small approved-active
pool. Callers (projection + context packet) ask :func:`resolve` for the lessons
they should show. The scorer is deliberately replaceable: a later release can
swap SQLite FTS5 or vector search in behind the same ``resolve`` entry point
without touching callers.

Design constraints from the spec:

- hard filters: approved + active + ready, repo boundary, verbatim
  counterexample phrase exclusion;
- ranking uses task title/description/brief/slice/tags; tags are a boost, not a
  gate; the task's own repo beats ``shared`` at a similar score; approval time
  only breaks ties and ``hit_count`` never ranks;
- dedupe by normalized title + retrieval identity (normalized ``fields.lesson``
  + content); the storage ``fingerprint`` is a separate, wider identity;
- select 0-4 cards under the 1500-char block budget, skipping cards that do not
  fit and never truncating counterexamples;
- ``legacy`` / ``shadow`` / ``relevance`` rollout modes with retrieval events.
"""
from __future__ import annotations

import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .. import config, lesson_identity
from ..lesson_identity import normalize_text, text as _text, tokens
from ..util import jdumps, jloads, now_iso
from . import knowledge_guard

MODES = ("legacy", "shadow", "relevance")

# Field weights: title/TLDR/use_when/applicability highest, lesson next,
# observation and raw content lowest. Tags are handled separately as a boost.
FIELD_WEIGHTS: tuple[tuple[str, float], ...] = (
    ("title", 4.0),
    ("tldr", 3.0),
    ("use_when", 3.0),
    ("applicability", 3.0),
    ("lesson", 2.0),
    ("observation", 1.0),
    ("content", 0.5),
)
TAG_BOOST = 2.0
REPO_BOOST = 1.5
# A deterministic approximation of "semantically close to a counterexample":
# lexical overlap with the unquoted counterexample text subtracts a small
# amount from the score. Verbatim quoted phrases are hard-excluded instead.
COUNTEREXAMPLE_PENALTY = 0.25

_QUOTED = re.compile(
    r'"([^"]{2,})"|“([^”]{2,})”|‘([^’]{2,})’|\'([^\']{2,})\'|'
    r"「([^」]{2,})」|『([^』]{2,})』|`([^`]{2,})`")


def _mode(value: str | None = None) -> str:
    mode = str(value if value is not None else config.LESSON_RETRIEVAL_MODE)
    mode = mode.strip().lower()
    return mode if mode in MODES else "shadow"


def build_query_text(conn: sqlite3.Connection, task_id: str | None, *,
                     slice_key: str | None = None,
                     step_id: str | None = None) -> str:
    """Query string from title, description, brief goal/true intent, tags and
    the current slice/step title + instructions."""
    if not task_id:
        return ""
    row = conn.execute(
        "SELECT title, description, tags_json, intent_brief_json "
        "FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return ""
    parts = [row["title"] or "", row["description"] or ""]
    brief = jloads(row["intent_brief_json"], None)
    if isinstance(brief, dict):
        parts.extend([_text(brief.get("goal")), _text(brief.get("true_intent"))])
    parts.extend(_text(t) for t in jloads(row["tags_json"], []))
    step_sql = (
        "SELECT ws.title, ws.instructions FROM workflow_steps ws "
        "JOIN workflows w ON w.id=ws.workflow_id WHERE w.task_id=?")
    params: list = [task_id]
    if step_id:
        step_sql += " AND ws.step_id=?"
        params.append(step_id)
    elif slice_key:
        step_sql += " AND (ws.cycle_key=? OR ws.slice_key=?)"
        params.extend([slice_key, slice_key])
    else:
        step_sql += " AND ws.status IN ('running','pending')"
    try:
        for step in conn.execute(step_sql, params).fetchall():
            parts.extend([step["title"] or "", step["instructions"] or ""])
    except sqlite3.Error:
        pass
    return " ".join(part for part in parts if part).strip()


def extract_quoted_phrases(value) -> list[str]:
    text = _text(value)
    phrases: list[str] = []
    for match in _QUOTED.finditer(text):
        phrase = next((group for group in match.groups() if group), "")
        phrase = normalize_text(phrase)
        if len(phrase) >= 2:
            phrases.append(phrase)
    return phrases


def _quote_stripped_counterexample(value) -> str:
    text = _text(value)
    for match in _QUOTED.finditer(text):
        text = text.replace(match.group(0), " ")
    return normalize_text(text)


def _lesson_fingerprint(lesson: dict) -> str:
    # Storage identity (#321): content + canonical fields. Used here only to
    # detect exact identity in ``lesson_similarity``; retrieval dedupe keeps its
    # own, narrower key (below) so #322's similarity seam does not change what
    # the retrieval layer considers a duplicate.
    return lesson_identity.fingerprint(
        lesson.get("content"), lesson.get("fields") or {})


def _retrieval_dedupe_key(lesson: dict) -> str:
    """Retrieval's historical dedupe identity: normalized lesson + content.

    Deliberately narrower than the storage fingerprint (#322 only asked to reuse
    tokenization/field weights). Broader fields must not silently merge two
    retrieval cards that previously displayed separately. The implementation
    now lives in :mod:`anvil.lesson_identity`; the value is byte-identical.
    """
    return lesson_identity.retrieval_dedupe_key(lesson)


def _normalized_title(lesson: dict) -> str:
    return normalize_text(lesson.get("title"))


def _approved_ts(lesson: dict) -> str:
    return str(lesson.get("approved_at") or lesson.get("created_at") or "")


def _score(lesson: dict, query_tokens: set[str], task_repo: str | None,
           task_tags: set[str]) -> tuple[float, list[str]]:
    """Return (score, matched_fields) for one lesson."""
    if not query_tokens:
        return 0.0, []
    fields = lesson.get("fields") or {}
    doc_tokens: dict[str, set[str]] = {
        "title": tokens(lesson.get("title")),
        "tldr": tokens(lesson.get("tldr")),
        "use_when": tokens(fields.get("use_when") or fields.get("applicability")),
        "applicability": tokens(fields.get("applicability")),
        "lesson": tokens(fields.get("lesson")),
        "observation": tokens(fields.get("observation")),
        "content": tokens(lesson.get("content")),
    }
    raw = 0.0
    matched: set[str] = set()
    for token in query_tokens:
        best = 0.0
        best_field = ""
        for key, weight in FIELD_WEIGHTS:
            if token in doc_tokens.get(key, ()) and weight > best:
                best = weight
                best_field = key
        if best:
            raw += best
            matched.add(best_field)
    if raw <= 0:
        return 0.0, []
    lesson_tags = {normalize_text(t) for t in (lesson.get("tags") or [])}
    tag_hits = lesson_tags & task_tags
    if tag_hits:
        raw += TAG_BOOST * len(tag_hits)
        matched.add("tags")
    if task_repo and lesson.get("repo") == task_repo and task_repo != "shared":
        raw += REPO_BOOST
        matched.add("repo")
    counter_text = _quote_stripped_counterexample(
        fields.get("counterexamples"))
    if counter_text:
        overlap = tokens(counter_text) & query_tokens
        if overlap:
            raw = max(0.0, raw - COUNTEREXAMPLE_PENALTY * len(overlap))
    score = raw / math.sqrt(max(1, len(query_tokens)))
    return score, sorted(matched)


def query_text_for_lesson(lesson: dict) -> str:
    """Query text for "find cards similar to this one" using the same signals
    the runtime scorer ranks on."""
    fields = lesson.get("fields") or {}
    parts = [
        lesson.get("title"), lesson.get("tldr"),
        _text(fields.get("use_when") or fields.get("applicability")),
        _text(fields.get("lesson")),
        _text(fields.get("observation")),
        lesson.get("content"),
    ]
    parts.extend(_text(tag) for tag in (lesson.get("tags") or []))
    return " ".join(str(part) for part in parts if part).strip()


def lesson_document_tokens(lesson: dict) -> dict[str, set[str]]:
    """Per-field token sets for lesson↔lesson similarity (#322).

    The token vocabulary lives in :mod:`anvil.lesson_identity` so the token
    index and the scorer cannot drift.
    """
    return lesson_identity.document_tokens(lesson)


def _jaccard(left: set[str], right: set[str]) -> float:
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def lesson_similarity(left: dict, right: dict) -> float:
    """Normalized 0..1 hybrid similarity between two lessons (#322).

    The score is the mean of an overall token Jaccard and a field-weighted
    Jaccard that reuses :data:`FIELD_WEIGHTS`, so a shared "lesson" or
    "use_when" counts more than shared body text. Exact identity (same
    normalized content + canonical fields, regardless of title/tags) is 1.0.
    The seam is deliberately replaceable by FTS/embedding later.
    """
    left_fp = _lesson_fingerprint(left)
    right_fp = _lesson_fingerprint(right)
    if left_fp and left_fp == right_fp:
        return 1.0
    left_doc = lesson_document_tokens(left)
    right_doc = lesson_document_tokens(right)
    left_tokens: set[str] = set().union(*left_doc.values())
    right_tokens: set[str] = set().union(*right_doc.values())
    union = left_tokens | right_tokens
    if not union:
        return 0.0
    overall = len(left_tokens & right_tokens) / len(union)
    weighted = 0.0
    total_weight = 0.0
    for key, weight in FIELD_WEIGHTS:
        field_left = left_doc.get(key, set())
        field_right = right_doc.get(key, set())
        if not (field_left or field_right):
            continue
        weighted += weight * _jaccard(field_left, field_right)
        total_weight += weight
    field_score = weighted / total_weight if total_weight else 0.0
    hybrid = (overall + field_score) / 2.0
    return round(max(0.0, min(1.0, hybrid)), 6)


def pinned_lesson_allowed(pinned_index, lesson: dict) -> bool:
    """Whether a lesson is in a pinned snapshot's index with a matching hash.

    ``pinned_index`` is :func:`role_space.pinned_knowledge_index`; ``None`` (an
    unpinned run) allows everything. The current canonical identity is compared
    to the published one, so an edited card is excluded rather than injected.
    """
    if pinned_index is None:
        return True
    from . import role_space as role_space_service

    current = role_space_service.lesson_content_digest(
        None, lesson.get("content"), lesson.get("fields") or {})
    return role_space_service.pinned_card_allowed(
        pinned_index, role_space_service.KNOWLEDGE_SOURCE_LESSON,
        lesson.get("id"), current)


def _rank_candidates(conn: sqlite3.Connection, *, query_tokens: set[str],
                     task_repo: str | None, task_tags: set[str],
                     allowed_repos: set[str] | None,
                     exclude_id: str | None = None,
                     task_text: str | None = None,
                     min_score: float | None = None,
                     run_id: str | None = None) -> list[dict]:
    """Shared candidate collection + ranking for runtime and similar reads.

    Hard filters: approved + active + ready, optional repo boundary, optional
    exclusion of the card being compared, and -- for runtime retrieval --
    verbatim counterexample-phrase exclusion against the task text.

    ``run_id`` binds a pinned run to its published snapshot (#345): only lessons
    present in that snapshot's retrieval index with a matching content hash may
    be ranked. A lesson inserted or edited after publish is excluded.
    """
    from . import memory as memory_service  # lazy: avoids import cycle
    from . import role_space as role_space_service

    pinned_index = (role_space_service.pinned_knowledge_index(conn, run_id)
                    if run_id else None)
    rows = conn.execute(
        "SELECT * FROM lessons WHERE status='approved' AND lifecycle='active'"
    ).fetchall()
    cards: list[dict] = []
    for row in rows:
        lesson = memory_service.lesson_view(row)
        if exclude_id and lesson.get("id") == exclude_id:
            continue
        if not lesson.get("ready"):
            continue
        lesson_fields = lesson.get("fields") or {}
        if not knowledge_guard.safe_content(
                lesson.get("title"), lesson.get("tldr"),
                lesson.get("content"), *lesson_fields.values()):
            continue
        if not pinned_lesson_allowed(pinned_index, lesson):
            continue
        item_repo = lesson.get("repo") or "shared"
        if allowed_repos is not None and not knowledge_guard.repo_allowed(
                item_repo, allowed_repos):
            continue
        if task_text is not None:
            fields = lesson.get("fields") or {}
            phrases = extract_quoted_phrases(fields.get("counterexamples"))
            if any(phrase in task_text for phrase in phrases):
                continue
        score, matched = _score(lesson, query_tokens, task_repo, task_tags)
        if score <= 0:
            continue
        cards.append({
            "lesson": lesson, "score": score, "matched_fields": matched})
    threshold = (config.LESSON_RETRIEVAL_MIN_SCORE
                 if min_score is None else float(min_score))
    cards = [card for card in cards if card["score"] >= threshold]
    cards.sort(key=lambda card: (
        -card["score"], -_lex(_approved_ts(card["lesson"])),
        card["lesson"].get("id") or ""))
    return _dedupe(cards)


def similar_lessons(conn: sqlite3.Connection, lesson: dict, *,
                    limit: int = 3,
                    min_score: float | None = None) -> list[dict]:
    """Approved + active + ready cards similar to ``lesson``.

    This is a lesson↔lesson read, so it uses the same symmetric
    :func:`lesson_similarity` scorer as consolidation rather than the
    query↔document relevance scorer. The candidate pool is the lesson's own
    repo plus ``shared``; the own repo wins only as a tie-break at an equal
    score. This is a suggestion read for the approval UI; it never merges or
    mutates anything.
    """
    from . import memory as memory_service  # lazy: avoids import cycle

    lesson_id = lesson.get("id")
    repo = str(lesson.get("repo") or "shared")
    allowed = {"shared"} if repo == "shared" else {repo, "shared"}
    threshold = (config.LESSON_CONSOLIDATION_AMBIGUOUS_SCORE
                 if min_score is None else float(min_score))
    rows = conn.execute(
        "SELECT * FROM lessons WHERE status='approved' AND lifecycle='active'"
    ).fetchall()
    cards: list[dict] = []
    for row in rows:
        item = memory_service.lesson_view(row)
        if lesson_id and item.get("id") == lesson_id:
            continue
        if not item.get("ready"):
            continue
        item_repo = item.get("repo") or "shared"
        if item_repo not in allowed:
            continue
        score = lesson_similarity(lesson, item)
        if score < threshold:
            continue
        cards.append({
            "lesson": item, "score": score, "matched_fields": []})
    cards = _dedupe(cards)

    def _key(card):
        item_repo = card["lesson"].get("repo") or "shared"
        return (-card["score"],
                0 if item_repo == repo else 1,
                -_lex(_approved_ts(card["lesson"])),
                card["lesson"].get("id") or "")

    cards.sort(key=_key)
    return cards[:max(0, int(limit))]


def _allowed_repos(repo: str | None,
                   repos: Iterable[str] | None) -> set[str]:
    return knowledge_guard.allowed_repos(repo, repos)


def retrieve(conn: sqlite3.Connection, *, task_id: str | None,
             repo: str | None = None,
             repos: Iterable[str] | None = None,
             tags: Iterable[str] | None = None,
             slice_key: str | None = None,
             step_id: str | None = None,
             query: str | None = None,
             min_score: float | None = None,
             run_id: str | None = None) -> list[dict]:
    """Rank approved-active-ready lessons for the task context.

    Returns cards ``{"lesson", "score", "matched_fields"}`` above the relevance
    threshold, deduped and ordered by relevance. Budget/limit fitting happens in
    :func:`fit_cards` so recall can be recorded independently of injection.
    ``run_id`` restricts a pinned run to its published snapshot's index (#345).
    """
    query = (build_query_text(conn, task_id, slice_key=slice_key,
                              step_id=step_id)
             if query is None else query)
    query_tokens = tokens(query)
    if not query_tokens:
        return []
    task_tags = {normalize_text(t) for t in (tags or [])}
    task_text = normalize_text(query)
    allowed = _allowed_repos(repo, repos)
    return _rank_candidates(
        conn, query_tokens=query_tokens, task_repo=repo, task_tags=task_tags,
        allowed_repos=allowed, task_text=task_text, min_score=min_score,
        run_id=run_id)


def _lex(value: str) -> int:
    """Sortable proxy for an ISO timestamp; unparseable values sort oldest."""
    if not value:
        return 0
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except (TypeError, ValueError):
        return 0


def _dedupe(cards: list[dict]) -> list[dict]:
    best: dict[tuple[str, str], dict] = {}
    for card in cards:
        lesson = card["lesson"]
        key = (_normalized_title(lesson), _retrieval_dedupe_key(lesson))
        current = best.get(key)
        if current is None or (
                card["score"], _approved_ts(lesson)) > (
                current["score"], _approved_ts(current["lesson"])):
            best[key] = card
    return sorted(best.values(), key=lambda card: (
        -card["score"], -_lex(_approved_ts(card["lesson"])),
        card["lesson"].get("id") or ""))


def _field_first(fields: dict, *keys) -> str:
    for key in keys:
        value = _text(fields.get(key))
        if value:
            return value
    return ""


def render_card(card: dict) -> str:
    """Render one lesson as a compact card.

    Order is "when to use -> what to do -> when not to use". Counterexamples
    are always emitted in full; callers skip a card instead of truncating them.
    """
    lesson = card.get("lesson") or card
    fields = lesson.get("fields") or {}
    # #334: retrieved knowledge is untrusted. A card that tries to act as an
    # instruction (override the Charter, grant a tool/permission, forge a system
    # turn) is rejected rather than rendered; safe cards have role markers
    # neutralized before they enter the prompt.
    if not knowledge_guard.safe_content(
            lesson.get("title"), lesson.get("tldr"), lesson.get("content"),
            *fields.values()):
        return ""
    title = _text(lesson.get("title")) or _text(lesson.get("tldr"))
    lines = [f"- {title}"] if title else []
    use_when = _field_first(fields, "use_when", "applicability")
    if use_when:
        lines.append(f"  适用：{use_when}")
    lesson_text = _field_first(fields, "lesson")
    if lesson_text:
        lines.append(f"  做法：{lesson_text}")
    counter = _field_first(fields, "counterexamples")
    if counter:
        lines.append(f"  反例：{counter}")
    return knowledge_guard.neutralize("\n".join(lines))


def render_lines(cards: Iterable[dict]) -> list[str]:
    return [render_card(card) for card in cards]


def fit_cards(cards: Iterable[dict], *, limit: int,
              budget: int) -> tuple[list[dict], str | None]:
    """Choose cards in rank order under ``limit`` and ``budget``.

    A card that does not fit is skipped and the next candidate is tried. The
    returned block includes the header and is therefore guaranteed <= budget.
    """
    header = "## 共享经验（已批准）"
    injected: list[dict] = []
    used = len(header)
    for card in cards:
        if len(injected) >= limit:
            break
        text = render_card(card)
        if not text:
            continue
        cost = len(text) + 1
        if used + cost > budget:
            continue
        injected.append(card)
        used += cost
    if not injected:
        return [], None
    body = "\n".join(render_card(card) for card in injected)
    return injected, header + "\n" + body


def _record_events(conn: sqlite3.Connection, *, mode: str,
                   task_id: str | None, run_id: str | None, query: str,
                   candidates: list[dict], injected_ids: set[str],
                   commit: bool = True) -> None:
    """Record relevance candidate events and recall counters.

    Only relevance candidates are recorded/incremented. Legacy-only injection
    is not a relevance recall; ``hit_count`` (recorded elsewhere) stays the
    authority for actual injection.
    """
    if not candidates:
        return
    from . import memory as memory_service  # lazy: avoids import cycle

    now = now_iso()
    rows = []
    for card in candidates:
        lesson_id = (card.get("lesson") or {}).get("id")
        if not lesson_id:
            continue
        rows.append((
            lesson_id, task_id, run_id, str(query or "")[:2000],
            float(card.get("score") or 0.0),
            jdumps(card.get("matched_fields") or []),
            1 if lesson_id in injected_ids else 0, mode, now,
        ))
    if rows:
        conn.executemany(
            "INSERT INTO lesson_retrieval_events "
            "(lesson_id, task_id, run_id, query, score, matched_fields_json, "
            "injected, mode, created_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        ids = list(dict.fromkeys(row[0] for row in rows))
        memory_service.record_lesson_recall(conn, ids, commit=False)
    days = int(config.LESSON_RETRIEVAL_EVENT_RETENTION_DAYS)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    conn.execute(
        "DELETE FROM lesson_retrieval_events WHERE created_at < ?", (cutoff,))
    if commit:
        conn.commit()


def resolve(conn: sqlite3.Connection, *, task_id: str | None,
            repo: str | None = None,
            repos: Iterable[str] | None = None,
            tags: Iterable[str] | None = None,
            slice_key: str | None = None,
            step_id: str | None = None,
            run_id: str | None = None,
            memo=None,
            mode: str | None = None,
            limit: int | None = None,
            budget: int | None = None) -> dict:
    """Return the injected lesson cards for a wake under the configured mode.

    ``legacy``: old selection; ``shadow``: inject legacy, compute/record new
    candidates; ``relevance``: inject the new selection. Results are memoized
    per (mode, task, query, repo scope) so the projection and packet share one
    computation and record one set of events per wake.
    """
    from . import wake_context
    from . import memory as memory_service  # lazy: avoids import cycle

    mode = _mode(mode)
    limit = int(config.LESSON_RETRIEVAL_LIMIT if limit is None else limit)
    budget = int(config.LESSON_RETRIEVAL_BUDGET_CHARS
                 if budget is None else budget)
    query = build_query_text(conn, task_id, slice_key=slice_key,
                             step_id=step_id)
    key = wake_context.lessons_key(
        mode, task_id, query, repo, repos, limit, run_id=run_id)

    def load() -> dict:
        # #345: a pinned run may only inject lessons from its published
        # snapshot. ``None`` keeps live behavior for an unpinned/legacy run.
        from . import role_space as role_space_service
        pinned_index = (role_space_service.pinned_knowledge_index(conn, run_id)
                        if run_id else None)
        legacy = []
        if mode in ("legacy", "shadow"):
            legacy = memory_service.shared_lessons(
                conn, tags, limit=8, repo=repo, repos=repos)
            # #334: legacy/shadow rendering does not go through render_card, but
            # it still enters the prompt. Apply the same untrusted-data gate.
            legacy = [
                lesson for lesson in legacy
                if knowledge_guard.safe_content(
                    lesson.get("title"), lesson.get("tldr"),
                    lesson.get("content"),
                    *(lesson.get("fields") or {}).values())
                and pinned_lesson_allowed(pinned_index, lesson)
            ]
        legacy_cards = [
            {"lesson": lesson, "score": 0.0, "matched_fields": []}
            for lesson in legacy]
        if mode == "legacy":
            # Legacy injection is not a relevance recall: record nothing.
            return {
                "mode": mode, "injected": legacy_cards, "recalled": [],
                "block": None, "legacy": True, "query": query,
            }
        candidates = retrieve(
            conn, task_id=task_id, repo=repo, repos=repos, tags=tags,
            slice_key=slice_key, step_id=step_id, query=query, run_id=run_id)
        if mode == "shadow":
            # Shadow injects the legacy result but records only the relevance
            # candidates it computed; legacy-only cards are not recalls.
            _record_events(
                conn, mode="shadow", task_id=task_id, run_id=run_id,
                query=query, candidates=candidates,
                injected_ids={card["lesson"]["id"] for card in legacy_cards})
            return {
                "mode": mode, "injected": legacy_cards,
                "recalled": candidates, "block": None, "legacy": True,
                "query": query,
            }
        injected, block = fit_cards(candidates, limit=limit, budget=budget)
        _record_events(
            conn, mode=mode, task_id=task_id, run_id=run_id, query=query,
            candidates=candidates,
            injected_ids={card["lesson"]["id"] for card in injected})
        return {
            "mode": mode, "injected": injected, "recalled": candidates,
            "block": block, "legacy": False, "query": query,
        }

    if memo is not None:
        return memo.cached(key, load)
    return load()


__all__ = [
    "MODES",
    "build_query_text",
    "extract_quoted_phrases",
    "fit_cards",
    "lesson_document_tokens",
    "lesson_similarity",
    "normalize_text",
    "render_card",
    "render_lines",
    "query_text_for_lesson",
    "resolve",
    "retrieve",
    "similar_lessons",
    "tokens",
]
