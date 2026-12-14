"""DecisionPacket: one owner for decision-packet evidence rules.

Before this module, the rules lived inside ``reviews`` and were copied across
callers: evidence origin (current step vs upstream), the 24h freshness TTL,
attach/refresh semantics and the historical ``<step_id>:`` prefix fallback.

This module owns:

- entry construction: ``origin`` (``step`` / ``upstream``) plus
  ``source_step_id``, ``captured_at``, ``fresh`` and ``digest``;
- freshness: the TTL applies only to the deciding step's own evidence, while
  upstream (``depends_on``) evidence is exempt; ``evidence_missing`` resolution
  still accepts upstream evidence;
- attach/refresh: re-supplying the same ``(kind, ref)`` replaces the existing
  entry (including an upstream copy) and refreshes ``captured_at`` / ``fresh``
  / packet digest; new refs are appended;
- historical packets without explicit ``origin`` tags: fall back to the
  packet's ``upstream`` list (or raw ``upstream_json``) and the
  ``<step_id>:<evidence_id>`` id prefix baked in by ``ensure_packet``;
- packet normalization/trigger facts: parsed or raw ``gate_packets`` rows are
  normalized here for evidence/acceptance trigger rules.

Callers (``reviews``, ``workflow_review``, ``interrupt_policy``, the packet API
and tests) ask this module for evidence judgments and attach/refresh, so
external behaviour stays identical to v1.87.1.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Mapping

from ..util import jdumps, jloads

EVIDENCE_TTL_HOURS = 24


def _moment(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _parse_utc(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def captured_is_fresh(captured_at, *, marked_fresh: bool = True,
                      now: datetime | None = None) -> bool:
    """The single 24h TTL rule for an evidence timestamp.

    A missing or unparseable timestamp stays fresh; an explicit ``fresh=False``
    marker always wins. All evidence entry builders, refresh paths and stale
    checks derive from this rule.
    """
    if not bool(marked_fresh):
        return False
    dt = _parse_utc(captured_at)
    if dt is None:
        return True
    return _moment(now) - dt <= timedelta(hours=EVIDENCE_TTL_HOURS)


# ---- packet shapes / historical compatibility ---------------------------


def packet_evidence(packet: Mapping | None) -> list:
    """The packet's evidence list, accepting parsed or raw gate_packets rows."""
    packet = packet or {}
    evidence = packet.get("evidence")
    if evidence is None:
        evidence = jloads(packet.get("evidence_json") or "[]", [])
    return evidence if isinstance(evidence, list) else []


def packet_acceptance(packet: Mapping | None) -> list:
    """The packet's acceptance list, accepting parsed or raw gate_packets rows."""
    packet = packet or {}
    acceptance = packet.get("acceptance")
    if acceptance is None:
        acceptance = jloads(packet.get("acceptance_json") or "[]", [])
    return acceptance if isinstance(acceptance, list) else []


def packet_risks(packet: Mapping | None) -> list:
    """Risk signals carried on a parsed packet (raw rows keep ``risks_json``)."""
    risks = (packet or {}).get("risks")
    return risks if isinstance(risks, list) else []


def normalize_packet(packet: Mapping | None) -> dict:
    """Parsed packet view for trigger rules.

    Accepts the parsed shape returned by ``reviews.latest_packet`` as well as a
    raw ``gate_packets`` row. Only the fields trigger rules read are promoted
    from raw JSON columns; raw ``risks_json`` is intentionally not promoted,
    preserving v1.87.1 interrupt-policy trigger parity.
    """
    out = dict(packet or {})
    out["evidence"] = packet_evidence(out)
    out["acceptance"] = packet_acceptance(out)
    return out


def upstream_step_ids(packet: Mapping | None) -> set[str]:
    """Step ids whose evidence was merged into this packet as upstream.

    Historical packets predate the ``origin`` tag; they are recognised by the
    ``<step_id>:<evidence_id>`` prefix convention or the raw ``upstream_json``
    column (e.g. when callers build a packet straight from a DB row).
    """
    packet = packet or {}
    raw = packet.get("upstream")
    if raw is None:
        raw = jloads(packet.get("upstream_json") or "[]", [])
    out: set[str] = set()
    for item in raw or []:
        if isinstance(item, dict) and item.get("step_id"):
            out.add(str(item["step_id"]))
    return out


def entry_is_upstream(entry: dict, upstream_ids: set[str]) -> bool:
    """Upstream evidence never ages out this step's decision packet.

    ``origin`` is the explicit tag on new packets; for historical packets fall
    back to the id prefix baked in by ``ensure_packet``.
    """
    origin = entry.get("origin")
    if origin is not None:
        return str(origin) == "upstream"
    entry_id = str(entry.get("id") or "")
    prefix = entry_id.split(":", 1)[0] if ":" in entry_id else ""
    return bool(prefix) and prefix in upstream_ids


# ---- entry construction --------------------------------------------------


def build_entry(
    *,
    entry_id: str,
    kind: str,
    ref: str,
    label: str | None = None,
    digest: str | None = None,
    captured_at=None,
    fresh: bool | None = None,
    marked_fresh: bool = True,
    origin: str | None = None,
    source_step_id: str | None = None,
    now: datetime | None = None,
    label_limit: int | None = None,
    extra: Mapping | None = None,
) -> dict:
    """Build one canonical decision-packet evidence entry.

    The single owner for entry shape: id, kind, ref, label, digest,
    captured_at, fresh, origin and source_step_id. Callers that carry
    builder-specific fields (``sha256``, ``source``, ``summary``) pass them via
    ``extra``. ``fresh`` is computed from ``captured_at`` via the shared 24h
    TTL rule unless the caller supplies an explicit frozen marker.
    """
    moment = _moment(now)
    text = str(label if label is not None else ref or "")
    if label_limit is not None:
        text = text[:label_limit]
    if fresh is None:
        fresh = captured_is_fresh(
            captured_at, marked_fresh=marked_fresh, now=moment)
    out = {
        "id": str(entry_id),
        "kind": str(kind),
        "ref": str(ref),
        "label": text,
        "digest": digest,
        "captured_at": captured_at,
        "fresh": bool(fresh),
        "origin": origin,
        "source_step_id": source_step_id,
    }
    if extra:
        out.update(extra)
    return out


def entries_for_step(step: dict, *, origin: str | None = None,
                     source_step_id: str | None = None,
                     now: datetime | None = None) -> list[dict]:
    """Build decision-packet evidence entries from a step dict.

    Marks each entry with explicit ``origin``/``source_step_id`` and computes
    ``fresh`` from ``captured_at`` against the 24h TTL at build time. A step
    summary (when present) is appended as a ``summary`` entry.
    """
    moment = _moment(now)
    provided = step.get("evidence")
    raw = provided if isinstance(provided, list) else jloads(
        step.get("evidence_json") or "[]", [])
    out: list[dict] = []
    for index, item in enumerate(raw if isinstance(raw, list) else []):
        if isinstance(item, str):
            item = {"kind": "note", "ref": item}
        if not isinstance(item, dict):
            continue
        out.append(build_entry(
            entry_id=str(item.get("id") or f"ev_{index + 1}"),
            kind=str(item.get("kind") or "note"),
            ref=str(item.get("ref") or item.get("path") or ""),
            label=str(item.get("label") or item.get("ref") or ""),
            digest=item.get("digest") or item.get("sha256"),
            captured_at=item.get("captured_at"),
            marked_fresh=item.get("fresh", True),
            origin=origin,
            source_step_id=source_step_id,
            now=moment,
        ))
    summary = str(step.get("summary") or "").strip()
    if summary:
        out.append(build_entry(
            entry_id="summary",
            kind="summary",
            ref="step.summary",
            label=summary,
            label_limit=240,
            digest=hashlib.sha256(summary.encode("utf-8")).hexdigest(),
            captured_at=step.get("ended_at") or step.get("updated_at"),
            fresh=True,
            origin=origin,
            source_step_id=source_step_id,
            now=moment,
        ))
    return out


def current_step_entries(step: dict, *,
                         now: datetime | None = None) -> list[dict]:
    """Evidence entries owned by the deciding step itself."""
    return entries_for_step(
        step, origin="step", source_step_id=step.get("step_id"), now=now)


def upstream_entries(step: dict, step_id: str, *,
                     now: datetime | None = None) -> list[dict]:
    """Evidence entries copied from an upstream step, prefixed by its step id."""
    items = entries_for_step(
        step, origin="upstream", source_step_id=step_id, now=now)
    return [{**item, "id": f"{step_id}:{item['id']}"} for item in items]


def entries_digest(entries: list[dict]) -> str:
    """Stable packet evidence digest."""
    return hashlib.sha256(jdumps(entries).encode("utf-8")).hexdigest()


# ---- freshness -----------------------------------------------------------


def entry_is_stale(entry: dict, *, now: datetime | None = None) -> bool:
    """Whether a current-step entry is stale according to the 24h TTL.

    Recomputes from ``captured_at`` (not only the frozen ``fresh`` flag).
    """
    if not isinstance(entry, dict):
        return False
    return not captured_is_fresh(
        entry.get("captured_at"),
        marked_fresh=entry.get("fresh", True), now=now)


def packet_has_stale_evidence(packet: Mapping | None, *,
                              now: datetime | None = None) -> bool:
    """Whether the deciding step's own evidence in this packet is stale.

    Recomputes freshness from ``captured_at``. TTL only constrains the current
    step's evidence; upstream (depends_on) evidence belongs to the upstream
    step's own review gate.
    """
    upstream_ids = upstream_step_ids(packet)
    for entry in packet_evidence(packet):
        if not isinstance(entry, dict):
            continue
        if entry_is_upstream(entry, upstream_ids):
            continue
        if entry_is_stale(entry, now=now):
            return True
    return False


def packet_has_marked_stale_evidence(packet: Mapping | None) -> bool:
    """Whether any current-step entry carries the frozen ``fresh=False`` flag.

    This is the escalation-trigger rule preserved from v1.87.1: triggers read
    the packet's stored marker, while the approval gate recomputes the TTL via
    ``packet_has_stale_evidence``.
    """
    upstream_ids = upstream_step_ids(packet)
    return any(
        not entry.get("fresh", True)
        for entry in packet_evidence(packet)
        if isinstance(entry, dict)
        and not entry_is_upstream(entry, upstream_ids)
    )


# ---- evidence_missing resolution ----------------------------------------


def evidence_resolves(conn: sqlite3.Connection | None,
                      step: dict, packet: Mapping | None, *,
                      task_id: str | None = None,
                      run_id: str | None = None) -> bool:
    """True when the step has at least one valid evidence source.

    Explicit packet evidence wins when it resolves (upstream evidence is
    allowed). Otherwise the evidence seam autofills from the run worktree /
    sandbox artifacts / deliverables / existing packets. Callers without a
    connection keep the legacy "non-empty evidence" behaviour (used by pure
    unit tests and read-only projections).
    """
    entries = [e for e in packet_evidence(packet)
               if isinstance(e, dict) and e.get("kind") != "summary"]
    if conn is None:
        return bool(entries)
    from . import evidence as evidence_service

    task_id = task_id or (packet or {}).get("task_id") or step.get("task_id")
    run_id = step.get("run_id") or run_id or (packet or {}).get("run_id")
    resolved = evidence_service.resolve_best_effort(
        conn, entries, task_id=task_id, run_id=run_id) if task_id else \
        evidence_service.ResolvedEvidence()
    if resolved.ok:
        return True
    if not task_id:
        return False
    candidates = evidence_service.autofill(
        conn, task_id=task_id, step_id=step.get("step_id"), run_id=run_id)
    if not candidates:
        return False
    return evidence_service.resolve_best_effort(
        conn, candidates, task_id=task_id, run_id=run_id).ok


def evidence_missing(step: dict, packet: Mapping | None, *,
                     conn: sqlite3.Connection | None = None,
                     task_id: str | None = None,
                     run_id: str | None = None) -> bool:
    """Whether an evidence-required step has no resolvable evidence."""
    if not step.get("evidence_required"):
        return False
    return not evidence_resolves(
        conn, step, packet, task_id=task_id, run_id=run_id)


def packet_has_unmet_acceptance(packet: Mapping | None) -> bool:
    """Whether any acceptance criterion in the packet is still unmet."""
    return any(
        isinstance(item, dict) and item.get("status") == "unmet"
        for item in packet_acceptance(packet))


def packet_trigger_facts(step: dict, packet: Mapping | None, *,
                         conn: sqlite3.Connection | None = None,
                         task_id: str | None = None,
                         run_id: str | None = None) -> set[str]:
    """Escalation trigger facts owned by the decision packet.

    Covers ``evidence_missing``, ``evidence_stale`` and ``acceptance_unmet``
    for parsed packets and raw ``gate_packets`` rows alike. Evidence judgments
    stay inside this module: upstream evidence resolves missing evidence, while
    only the deciding step's own evidence can be stale.
    """
    packet = normalize_packet(packet)
    facts: set[str] = set()
    if evidence_missing(step, packet, conn=conn, task_id=task_id,
                        run_id=run_id):
        facts.add("evidence_missing")
    if packet_has_marked_stale_evidence(packet):
        facts.add("evidence_stale")
    if packet_has_unmet_acceptance(packet):
        facts.add("acceptance_unmet")
    return facts


# ---- attach / refresh ----------------------------------------------------


def refresh_entry(entry: dict, *, now: datetime | None = None,
                  source_step_id: str | None = None) -> dict:
    """Explicitly re-supplied evidence is current-step evidence.

    A supplied copy is a fresh capture now: ignore any stale ``captured_at``
    it carried, recompute ``fresh`` through the shared TTL rule (still
    honouring an explicit ``fresh=False`` marker), tag it as current-step
    evidence and record the deciding step as ``source_step_id``. The replaced
    entry's upstream ``source_step_id`` is never retained.
    """
    moment = _moment(now)
    refreshed = dict(entry)
    captured = moment.isoformat()
    refreshed["captured_at"] = captured
    refreshed["fresh"] = captured_is_fresh(
        captured, marked_fresh=refreshed.get("fresh", True), now=moment)
    refreshed["origin"] = "step"
    if source_step_id is not None:
        refreshed["source_step_id"] = source_step_id
    else:
        refreshed.pop("source_step_id", None)
    return refreshed


def _supplied_map(entries: list, now: datetime | None = None,
                  source_step_id: str | None = None
                  ) -> dict[tuple[str, str], dict]:
    supplied: dict[tuple[str, str], dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = (str(entry.get("kind")), str(entry.get("ref")))
        supplied[key] = refresh_entry(
            entry, now=now, source_step_id=source_step_id)
    return supplied


def _merge(current: list, supplied: dict[tuple[str, str], dict]) -> list:
    merged: list = []
    replaced: set[tuple[str, str]] = set()
    for existing in current:
        if not isinstance(existing, dict):
            merged.append(existing)
            continue
        key = (str(existing.get("kind")), str(existing.get("ref")))
        if key not in supplied:
            merged.append(existing)
            continue
        if key in replaced:
            continue  # drop duplicate copies (e.g. upstream + current-step)
        merged.append(supplied[key])
        replaced.add(key)
    for key, entry in supplied.items():
        if key not in replaced:
            merged.append(entry)
    return merged


def merge_entries(current: list, entries: list, *,
                  now: datetime | None = None,
                  source_step_id: str | None = None) -> list:
    """Replace matching ``(kind, ref)`` entries in place; append new refs."""
    supplied = _supplied_map(
        entries, now=now, source_step_id=source_step_id)
    if not supplied:
        return list(current)
    return _merge(current, supplied)


def attach_evidence(conn: sqlite3.Connection, packet_id: str,
                    entries: list[dict], *, now: datetime | None = None,
                    source_step_id: str | None = None) -> None:
    """Merge resolved evidence into an existing packet row.

    A supplied entry sharing ``(kind, ref)`` with an existing entry replaces
    it in place (including an upstream copy) and refreshes
    ``captured_at``/``fresh``/digest, so ``decide/escalate --evidence-file`` is
    a real refresh rather than a no-op. New refs are appended.
    """
    row = conn.execute(
        "SELECT evidence_json FROM gate_packets WHERE id=?", (packet_id,)
    ).fetchone()
    if row is None:
        return
    current = jloads(row["evidence_json"] or "[]", [])
    supplied = _supplied_map(
        entries, now=now, source_step_id=source_step_id)
    if not supplied:
        return
    merged = _merge(current, supplied)
    conn.execute(
        "UPDATE gate_packets SET evidence_json=?, evidence_digest=? WHERE id=?",
        (jdumps(merged), entries_digest(merged), packet_id))
