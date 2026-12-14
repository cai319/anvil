"""Evidence packets and immutable decision records for gates/decisions."""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import ledger, workflow_state

EVIDENCE_KINDS = {"file", "test", "command", "artifact", "url", "note"}
EVIDENCE_TTL_HOURS = 24
MAX_EVIDENCE_ITEMS = 50
MAX_EVIDENCE_REF = 1000
MAX_HASH_BYTES = 5 * 1024 * 1024


class EvidenceError(ValueError):
    """Invalid or unsafe evidence reference."""


def _iso(value) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _safe_file(ref: str) -> Path | None:
    """File evidence must stay inside configured repos/agents roots."""
    p = Path(ref)
    if p.is_absolute() or any(part == ".." for part in p.parts):
        raise EvidenceError(f"unsafe evidence path: {ref}")
    for root in (config.REPOS_DIR, config.AGENTS_DIR):
        try:
            candidate = (root / p).resolve()
        except OSError:
            continue
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    return None


def _file_digest(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def normalize_evidence(items) -> list[dict]:
    """Validate/normalize evidence submitted by a role.

    Relative file paths only (no absolute paths, no ``..``); files that exist
    under the configured repo/agent roots get a sha256 digest. Evidence older
    than the TTL is marked stale.
    """
    if items is None:
        return []
    if isinstance(items, (str, dict)):
        items = [items]
    if not isinstance(items, list):
        raise EvidenceError("evidence must be a list")
    if len(items) > MAX_EVIDENCE_ITEMS:
        raise EvidenceError(f"too many evidence items (max {MAX_EVIDENCE_ITEMS})")
    now = datetime.now(timezone.utc)
    out: list[dict] = []
    for index, raw in enumerate(items):
        if isinstance(raw, str):
            raw = {"kind": "note", "ref": raw}
        if not isinstance(raw, dict):
            raise EvidenceError("evidence item must be an object or string")
        kind = str(raw.get("kind") or "note").strip().lower()
        if kind not in EVIDENCE_KINDS:
            raise EvidenceError(f"invalid evidence kind: {kind}")
        ref = str(raw.get("ref") or raw.get("path") or raw.get("command")
                  or raw.get("label") or "").strip()
        if not ref:
            raise EvidenceError("evidence item requires ref/path")
        if len(ref) > MAX_EVIDENCE_REF:
            raise EvidenceError("evidence ref is too long")
        digest = raw.get("digest") or raw.get("sha256")
        if kind == "file":
            path = _safe_file(ref)
            if path is not None and not digest:
                digest = _file_digest(path)
        captured = _iso(raw.get("captured_at")) or now.isoformat()
        captured_dt = datetime.fromisoformat(captured)
        age = now - captured_dt
        fresh = bool(raw.get("fresh", True)) and age <= timedelta(hours=EVIDENCE_TTL_HOURS)
        out.append({
            "id": str(raw.get("id") or f"ev_{index + 1}"),
            "kind": kind,
            "ref": ref,
            "label": str(raw.get("label") or raw.get("title") or ref)[:240],
            "digest": str(digest)[:128] if digest else None,
            "captured_at": captured,
            "fresh": fresh,
        })
    return out


def _upstream_step_ids(packet: dict | None) -> set[str]:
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


def _entry_is_upstream(entry: dict, upstream_ids: set[str]) -> bool:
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


def packet_has_stale_evidence(packet: dict | None) -> bool:
    """按当前时间重新判断证据新鲜度，不能只依赖建包时冻结的 fresh 标记。

    TTL 只约束本步骤自己的证据；上游（depends_on）证据由上游自己的审批门
    负责，不能因为它已停留超过 24h 就把下游决策反复升级人工。
    """
    now = datetime.now(timezone.utc)
    upstream_ids = _upstream_step_ids(packet)
    for entry in (packet or {}).get("evidence") or []:
        if not isinstance(entry, dict):
            continue
        if _entry_is_upstream(entry, upstream_ids):
            continue
        if not entry.get("fresh", True):
            return True
        captured = entry.get("captured_at")
        if not captured:
            continue
        try:
            captured_dt = datetime.fromisoformat(str(captured))
            if captured_dt.tzinfo is None:
                captured_dt = captured_dt.replace(tzinfo=timezone.utc)
            if now - captured_dt > timedelta(hours=EVIDENCE_TTL_HOURS):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _evidence_resolves(conn: sqlite3.Connection | None,
                       step: dict, packet: dict | None, *,
                       task_id: str | None = None,
                       run_id: str | None = None) -> bool:
    """True when the step has at least one valid evidence source.

    Explicit packet evidence wins when it resolves. Otherwise the evidence seam
    autofills from the run worktree / sandbox artifacts / deliverables / existing
    packets. Callers without a connection keep the legacy "non-empty evidence"
    behaviour (used by pure unit tests and read-only projections).
    """
    entries = [e for e in ((packet or {}).get("evidence") or [])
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


def escalation_triggers(step: dict, packet: dict | None, *,
                        conn: sqlite3.Connection | None = None,
                        task_id: str | None = None,
                        run_id: str | None = None) -> list[str]:
    """Triggers that must stop an AI approval and hand the decision to a human."""
    from . import env_integrity

    triggers = set(str(x) for x in jloads(step.get("escalate_json") or "[]", []))
    if not step.get("reversible", True):
        triggers.add("irreversible_action")
    if str(step.get("risk_level") or "normal") == "critical":
        triggers.add("high_risk")
    evidence = (packet or {}).get("evidence") or []
    if step.get("evidence_required") and not _evidence_resolves(
            conn, step, packet, task_id=task_id, run_id=run_id):
        triggers.add("evidence_missing")
    # 上游证据只用于解析 evidence_missing；过期只算本步骤自己的证据。
    upstream_ids = _upstream_step_ids(packet)
    if any(not e.get("fresh", True) for e in evidence
           if isinstance(e, dict) and not _entry_is_upstream(e, upstream_ids)):
        triggers.add("evidence_stale")
    if any(a.get("status") == "unmet" for a in (packet or {}).get("acceptance") or []):
        triggers.add("acceptance_unmet")
    # 依赖完整性信号（测试闭包变化 / 反事实检查失效 / harness 错误）与运行上限
    # （diff 行数 / 任务时长）必须升级人工。
    from . import run_caps
    escalations = env_integrity.ESCALATION_SIGNALS | run_caps.ESCALATION_SIGNALS
    for risk in (packet or {}).get("risks") or []:
        if isinstance(risk, str) and risk in escalations:
            triggers.add(risk)
    return sorted(triggers)


def _dependency_integrity(conn: sqlite3.Connection, wf: dict,
                          step: dict) -> dict | None:
    try:
        from . import lock_set
        return lock_set.dependency_integrity_for_slice(
            conn, wf["id"], step.get("cycle_key"))
    except Exception:  # noqa: BLE001 —— 读取失败不阻塞评审包
        return None


def _dependency_evidence(report: dict) -> dict:
    from . import env_integrity

    label = env_integrity.describe(report)
    return {
        "id": "engine:dependency_integrity",
        "kind": "note",
        "ref": "slice_lock.dependency_integrity",
        "label": label[:240],
        "digest": hashlib.sha256(jdumps(report).encode("utf-8")).hexdigest(),
        "captured_at": report.get("checked_at") or now_iso(),
        "fresh": True,
    }


def authority_of(step: dict) -> str:
    value = str(step.get("decision_authority") or "").strip()
    if value in ("ai", "human", "joint"):
        return value
    return "human" if step.get("gate") else ("ai" if step.get("kind") == "decision" else "human")


def _question(step: dict) -> str:
    explicit = str(step.get("decision_question") or "").strip()
    if explicit:
        return explicit
    title = str(step.get("title") or step.get("step_id") or "")
    if step.get("gate"):
        return f"是否接受步骤「{title}」并继续？"
    return f"是否批准步骤「{title}」的结论？"


def _options(step: dict) -> list[dict]:
    raw = jloads(step.get("decision_options_json") or "[]", [])
    if isinstance(raw, list) and raw:
        return [x for x in raw if isinstance(x, dict)][:8]
    return [
        {"id": "approve", "label": "通过", "decision": "approve"},
        {"id": "reject", "label": "打回", "decision": "reject", "requires_note": True},
        {"id": "escalate", "label": "升级人工", "decision": "escalate", "requires_note": True},
    ]


def _acceptance(conn: sqlite3.Connection, wf: dict, step: dict,
                evidence: list[dict]) -> list[dict]:
    # 切片决策：按引擎绿跑证据与 decide 的 manual 判定逐项给 verdict。
    from . import slice_verdicts

    verdicts = slice_verdicts.build_verdicts(conn, wf, step)
    if verdicts is not None:
        return verdicts
    refs = [str(e.get("id")) for e in evidence if e.get("id")]
    out = []
    for item in jloads(step.get("acceptance_json") or "[]", []):
        if isinstance(item, dict):
            text = str(item.get("criterion") or item.get("text") or "").strip()
            status = str(item.get("status") or "unknown")
            item_refs = [str(x) for x in item.get("evidence_refs") or refs]
        else:
            text = str(item).strip()
            status, item_refs = "unknown", refs
        if text:
            out.append({"criterion": text, "status": status,
                        "evidence_refs": item_refs})
    return out


def _evidence(step: dict, *, origin: str | None = None,
              source_step_id: str | None = None) -> list[dict]:
    provided = step.get("evidence")
    raw = provided if isinstance(provided, list) else jloads(
        step.get("evidence_json") or "[]", [])
    out: list[dict] = []
    for index, item in enumerate(raw if isinstance(raw, list) else []):
        if isinstance(item, str):
            item = {"kind": "note", "ref": item}
        if not isinstance(item, dict):
            continue
        captured = item.get("captured_at")
        fresh = bool(item.get("fresh", True))
        if captured:
            try:
                dt = datetime.fromisoformat(str(captured))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                fresh = fresh and (datetime.now(timezone.utc) - dt
                                   <= timedelta(hours=EVIDENCE_TTL_HOURS))
            except (TypeError, ValueError):
                pass
        out.append({
            "id": str(item.get("id") or f"ev_{index + 1}"),
            "kind": str(item.get("kind") or "note"),
            "ref": str(item.get("ref") or item.get("path") or ""),
            "label": str(item.get("label") or item.get("ref") or ""),
            "digest": item.get("digest") or item.get("sha256"),
            "captured_at": captured,
            "fresh": fresh,
            "origin": origin,
            "source_step_id": source_step_id,
        })
    summary = str(step.get("summary") or "").strip()
    if summary:
        out.append({
            "id": "summary",
            "kind": "summary",
            "ref": "step.summary",
            "label": summary[:240],
            "digest": hashlib.sha256(summary.encode("utf-8")).hexdigest(),
            "captured_at": step.get("ended_at") or step.get("updated_at"),
            "fresh": True,
            "origin": origin,
            "source_step_id": source_step_id,
        })
    return out


def _digest(evidence: list[dict]) -> str:
    return hashlib.sha256(jdumps(evidence).encode("utf-8")).hexdigest()


def _deadline() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()


def supersede_pending_packets(conn: sqlite3.Connection, workflow_id: str, *,
                              reason: str) -> int:
    """Close a terminated workflow's orphaned pending packets (#290).

    A packet on a terminated execution can no longer be acted on: keeping it
    ``pending_human``/``pending_ai`` leaves a decision that looks actionable in
    the step detail and can be mistaken for inbox work. Mark it ``superseded``
    (the existing non-actionable packet state) and return how many rows moved.
    """
    rows = conn.execute(
        "SELECT id FROM gate_packets WHERE workflow_id=? "
        "AND status IN ('pending_human','pending_ai')", (workflow_id,)).fetchall()
    if not rows:
        return 0
    conn.execute(
        "UPDATE gate_packets SET status='superseded' WHERE workflow_id=? "
        "AND status IN ('pending_human','pending_ai')", (workflow_id,))
    # The packet row has no reason column; persist why these decisions were
    # closed so operators can tell a termination/repair supersede from a refresh.
    wf = conn.execute(
        "SELECT task_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    ledger.emit_audit(
        conn, role_slug=None,
        task_id=wf["task_id"] if wf is not None else None,
        action="packet.superseded",
        payload={"workflow_id": workflow_id, "reason": reason,
                 "packet_ids": [str(r["id"]) for r in rows]},
    )
    return len(rows)


def latest_packet(conn: sqlite3.Connection, workflow_id: str, step_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM gate_packets WHERE workflow_id=? AND step_id=? "
        "ORDER BY revision DESC LIMIT 1", (workflow_id, step_id)).fetchone()
    if row is None:
        return None
    d = dict(row)
    for key in ("options_json", "acceptance_json", "evidence_json", "upstream_json",
                "risks_json"):
        d[key[:-5]] = jloads(d.pop(key), [])
    for key in ("recommendation_json", "plan_review_json", "artifact_json"):
        d[key[:-5]] = jloads(d.pop(key), {})
    return d


def set_packet_artifact(conn: sqlite3.Connection, packet_id: str,
                        bundle: dict, *, evidence_entry: dict | None = None) -> None:
    """刷新评审包冻结的 artifact spec + 校验快照（审批复验时用）。

    复验会改变结论（失败→成功），因此同一 `id` 的 engine artifact evidence
    也要替换，不能让评审包继续展示旧的失败证据。
    """
    if evidence_entry is None:
        conn.execute(
            "UPDATE gate_packets SET artifact_json=? WHERE id=?",
            (jdumps(bundle), packet_id))
        return
    row = conn.execute(
        "SELECT evidence_json FROM gate_packets WHERE id=?", (packet_id,)
    ).fetchone()
    if row is None:
        return
    entries = jloads(row["evidence_json"] or "[]", [])
    marker = evidence_entry.get("id")
    entries = [e for e in entries if e.get("id") != marker]
    entries.append(evidence_entry)
    conn.execute(
        "UPDATE gate_packets SET artifact_json=?, evidence_json=?, "
        "evidence_digest=? WHERE id=?",
        (jdumps(bundle), jdumps(entries), _digest(entries), packet_id))


def _refreshed_entry(entry: dict) -> dict:
    """Explicitly re-supplied evidence is current-step evidence.

    Recompute freshness from ``captured_at`` (defaulting to now) so the packet
    reflects the refresh instead of the old copy, and drop any inherited
    upstream tag from the replaced entry.
    """
    refreshed = dict(entry)
    captured = refreshed.get("captured_at") or now_iso()
    refreshed["captured_at"] = captured
    try:
        captured_dt = datetime.fromisoformat(str(captured))
        if captured_dt.tzinfo is None:
            captured_dt = captured_dt.replace(tzinfo=timezone.utc)
        within_ttl = (datetime.now(timezone.utc) - captured_dt
                      <= timedelta(hours=EVIDENCE_TTL_HOURS))
    except (TypeError, ValueError):
        within_ttl = True
    refreshed["fresh"] = bool(refreshed.get("fresh", True)) and within_ttl
    refreshed["origin"] = "step"
    return refreshed


def attach_packet_evidence(conn: sqlite3.Connection, packet_id: str,
                           entries: list[dict]) -> None:
    """Merge resolved evidence into an existing packet.

    Used when a decider supplies evidence at answer time. A supplied entry that
    shares ``(kind, ref)`` with an existing entry REPLACES it in place (including
    an upstream copy) and refreshes ``captured_at``/``fresh``/digest, so
    ``decide/escalate --evidence-file`` is a real refresh rather than a no-op.
    New refs are appended.
    """
    row = conn.execute(
        "SELECT evidence_json FROM gate_packets WHERE id=?", (packet_id,)
    ).fetchone()
    if row is None:
        return
    current = jloads(row["evidence_json"] or "[]", [])
    supplied: dict[tuple[str, str], dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = (str(entry.get("kind")), str(entry.get("ref")))
        supplied[key] = _refreshed_entry(entry)
    if not supplied:
        return
    merged: list[dict] = []
    replaced: set[tuple[str, str]] = set()
    changed = False
    for existing in current:
        if not isinstance(existing, dict):
            merged.append(existing)
            continue
        key = (str(existing.get("kind")), str(existing.get("ref")))
        if key not in supplied:
            merged.append(existing)
            continue
        changed = True
        if key in replaced:
            continue  # drop duplicate copies (e.g. upstream + current-step)
        merged.append(supplied[key])
        replaced.add(key)
    for key, entry in supplied.items():
        if key not in replaced:
            merged.append(entry)
            changed = True
    if not changed:
        return
    conn.execute(
        "UPDATE gate_packets SET evidence_json=?, evidence_digest=? WHERE id=?",
        (jdumps(merged), _digest(merged), packet_id))


def decisions_for_step(conn: sqlite3.Connection, workflow_id: str, step_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM decisions WHERE workflow_id=? AND step_id=? "
        "ORDER BY created_at, rowid",
        (workflow_id, step_id)).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["reasons"] = jloads(d.pop("reasons_json"), [])
        d["rework_targets"] = jloads(d.pop("rework_targets_json"), [])
        d["acceptance_criteria"] = jloads(
            d.pop("acceptance_criteria_json", "[]"), [])
        d["verdicts"] = jloads(d.pop("verdicts_json", "[]"), [])
        out.append(d)
    return out


def ensure_packet(conn: sqlite3.Connection, wf: dict, step: dict,
                  created_by: str = "system", *, commit: bool = True,
                  force: bool = False, plan_review: dict | None = None) -> dict:
    current = latest_packet(conn, wf["id"], step["step_id"])
    if current and current["status"] in ("pending_human", "pending_ai") and not force:
        return current
    revision = max(1, int(step.get("rework_count") or 0) + 1)
    if current and current["revision"] >= revision:
        revision = current["revision"] + 1
    authority = authority_of(step)
    evidence = _evidence(step, origin="step",
                         source_step_id=step.get("step_id"))
    upstream = []
    by_id = {s["step_id"]: s for s in wf.get("steps") or []}
    for dep in step.get("depends_on") or []:
        up = by_id.get(dep)
        if up:
            upstream.append({
                "step_id": dep, "title": up.get("title"),
                "summary": up.get("summary"), "decision": up.get("status"),
            })
            # Decision packets must show the evidence they are deciding on.
            # Tag it upstream: its TTL belongs to the upstream step's own gate.
            for item in _evidence(up, origin="upstream", source_step_id=dep):
                tagged = {**item, "id": f"{dep}:{item['id']}"}
                if tagged not in evidence:
                    evidence.append(tagged)
    evidence = evidence[:MAX_EVIDENCE_ITEMS]
    risks = jloads(step.get("escalate_json") or "[]", [])
    if not isinstance(risks, list):
        risks = []
    # 依赖 delta 与反事实结论进入评审包，作为评审触发项。
    integrity = _dependency_integrity(conn, wf, step)
    if integrity and integrity.get("changed"):
        for risk in ("dependency_delta", *(integrity.get("signals") or [])):
            if risk not in risks:
                risks.append(risk)
        if integrity.get("pytest11") and "dependency_pytest11_plugin" not in risks:
            risks.append("dependency_pytest11_plugin")
        evidence.append(_dependency_evidence(integrity))
        evidence = evidence[:MAX_EVIDENCE_ITEMS]
    # 运行上限（diff 行数 / 任务时长）超限作为评审触发项与证据展示（v1.62 #13）。
    from . import run_caps
    cap_report = run_caps.evaluate(conn, wf, step)
    if cap_report.get("signals"):
        for signal in cap_report["signals"]:
            if signal not in risks:
                risks.append(signal)
        evidence.append(run_caps.evidence_entry(cap_report))
        evidence = evidence[:MAX_EVIDENCE_ITEMS]
    # 引擎绿跑证据与 manual 占比随评审包展示，供逐项 verdict 引用。
    from . import slice_verdicts
    for item in slice_verdicts.engine_evidence(conn, wf, step):
        if item not in evidence:
            evidence.append(item)
    evidence = evidence[:MAX_EVIDENCE_ITEMS]
    if plan_review is None:
        # 刷新 packet 时保留已算好的切片表 / 覆盖矩阵，避免只刷新证据就丢掉。
        plan_review = (current or {}).get("plan_review") or {}
    packet_id = new_id()
    now = now_iso()
    artifact_bundle = {
        "spec": step.get("artifact"),
        "verification": step.get("artifact_verification"),
    }
    previous_recommendation = {}
    if current and current["status"] in ("pending_human", "pending_ai"):
        previous_recommendation = current.get("recommendation") or {}
        conn.execute(
            "UPDATE gate_packets SET status='superseded', superseded_by=? WHERE id=?",
            (packet_id, current["id"]))
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, step_id, kind, "
        "revision, status, authority, question, options_json, acceptance_json, evidence_json, "
        "upstream_json, risks_json, recommendation_json, plan_review_json, artifact_json, "
        "evidence_digest, "
        "sla_seconds, deadline_at, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (packet_id, wf["task_id"], wf["id"], int(wf.get("execution_no") or 1),
         step["step_id"], "gate" if step.get("gate") else "decision", revision,
         "pending_human" if authority in ("human", "joint") else "pending_ai",
         authority, _question(step), jdumps(_options(step)),
         jdumps(_acceptance(conn, wf, step, evidence)), jdumps(evidence), jdumps(upstream),
         jdumps(risks), jdumps(previous_recommendation), jdumps(plan_review),
         jdumps(artifact_bundle),
         _digest(evidence), 24 * 3600, _deadline(), created_by, now),
    )
    # A forced refresh supersedes a packet that is still pending; the human has
    # been waiting since the original submission, not since the refresh click.
    submitted_at = now
    if current and current["status"] in ("pending_human", "pending_ai"):
        submitted_at = step.get("submitted_at") or current.get("created_at") or now
    workflow_state.record_step_packet(
        conn, wf["id"], step["step_id"], packet_id=packet_id,
        submitted_at=submitted_at)
    ledger.emit(
        conn, "gate.packet_created", task_id=wf["task_id"], workflow_id=wf["id"],
        execution_no=wf.get("execution_no"), step_id=step["step_id"],
        actor_type="system" if created_by in ("system", "api") else "role",
        actor=created_by,
        payload={"packet_id": packet_id, "revision": revision,
                 "authority": authority, "evidence_count": len(evidence),
                 "stale": any(not e.get("fresh", True) for e in evidence)},
    )
    if commit:
        conn.commit()
    return latest_packet(conn, wf["id"], step["step_id"]) or {}


def record_decision(conn: sqlite3.Connection, wf: dict, step: dict, *,
                    actor_type: str, actor: str, decision: str,
                    feedback: str | None = None,
                    reasons: list[str] | None = None,
                    rework_targets: list[str] | None = None,
                    acceptance_criteria: list[str] | None = None,
                    override_reason: str | None = None,
                    packet_id: str | None = None,
                    verdicts: list[dict] | None = None,
                    closes_packet: bool = True,
                    commit: bool = True) -> dict:
    packet = latest_packet(conn, wf["id"], step["step_id"])
    if packet_id and (packet is None or packet["id"] != packet_id):
        raise ConflictError("packet_superseded: refresh the review packet")
    if packet is None:
        packet = ensure_packet(conn, wf, step, created_by=actor, commit=commit)
    now = now_iso()
    latency = None
    try:
        start = datetime.fromisoformat(str(packet["created_at"]))
        end = datetime.fromisoformat(now)
        latency = max(0.0, (end - start).total_seconds())
    except (TypeError, ValueError):
        pass
    decision_id = new_id()
    verdicts_json = None
    if verdicts is not None:
        verdicts_json = jdumps(verdicts)
        # 逐项 verdict 与证据引用回写到 packet，评审包/UI 与档案同步可见。
        conn.execute(
            "UPDATE gate_packets SET acceptance_json=? WHERE id=?",
            (verdicts_json, packet["id"]))
    conn.execute(
        "INSERT INTO decisions (id, packet_id, task_id, workflow_id, execution_no, step_id, "
        "authority, decider_type, decider, decision, feedback, reasons_json, "
        "rework_targets_json, acceptance_criteria_json, evidence_digest, "
        "override_reason, latency_seconds, verdicts_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (decision_id, packet["id"], wf["task_id"], wf["id"],
         int(wf.get("execution_no") or 1), step["step_id"], packet["authority"],
         actor_type, actor, decision, feedback, jdumps(reasons or []),
         jdumps(rework_targets or []), jdumps(acceptance_criteria or []),
         packet.get("evidence_digest"),
         override_reason, latency,
         verdicts_json if verdicts_json is not None else "[]", now),
    )
    if verdicts is not None:
        # 逐项 verdict 进入结构化检查台账，供 N_total / 有效红等指标复算。
        try:
            from . import check_ledger
            check_ledger.record_verdicts(
                conn, wf=wf, step=step, decision_id=decision_id,
                verdicts=verdicts)
        except Exception:  # noqa: BLE001 —— 台账失败不得影响决策记录
            pass
    if closes_packet:
        conn.execute(
            "UPDATE gate_packets SET status='decided' WHERE id=?", (packet["id"],))
    workflow_state.record_step_packet(
        conn, wf["id"], step["step_id"], packet_id=packet["id"])
    ledger.emit(
        conn, "decision.recorded", task_id=wf["task_id"], workflow_id=wf["id"],
        execution_no=wf.get("execution_no"), step_id=step["step_id"],
        actor_type=actor_type, actor=actor,
        payload={"packet_id": packet["id"], "decision": decision,
                 "authority": packet.get("authority"),
                 "feedback": feedback,
                 "rework_targets": rework_targets or [],
                 "acceptance_criteria": acceptance_criteria or [],
                 "override_reason": override_reason,
                 "closed": closes_packet},
        mirror_activity=True, activity_kind="decision", activity_role=actor,
    )
    if commit:
        conn.commit()
    return {"id": decision_id, "packet_id": packet["id"], "decision": decision}


def record_recommendation(conn: sqlite3.Connection, wf: dict, step: dict, *,
                          actor: str, decision: str, feedback: str | None = None,
                          confidence: float | None = None,
                          commit: bool = True) -> dict:
    """Joint authority: AI records a recommendation, human still decides."""
    packet = latest_packet(conn, wf["id"], step["step_id"])
    if packet is None:
        packet = ensure_packet(conn, wf, step, created_by=actor, commit=commit)
    recommendation = {
        "decision": decision,
        "actor": actor,
        "feedback": feedback,
        "confidence": confidence,
        "at": now_iso(),
    }
    conn.execute(
        "UPDATE gate_packets SET recommendation_json=?, status='pending_human' WHERE id=?",
        (jdumps(recommendation), packet["id"]))
    result = record_decision(
        conn, wf, step, actor_type="role", actor=actor,
        decision=f"recommend_{decision}", feedback=feedback,
        reasons=["joint_authority"], packet_id=packet["id"],
        closes_packet=False, commit=False,
    )
    if commit:
        conn.commit()
    return {**result, "recommendation": recommendation}


def record_escalation(conn: sqlite3.Connection, wf: dict, step: dict, *,
                      actor: str, reason: str, triggers: list[str] | None = None,
                      proposed_decision: str | None = None,
                      proposed_feedback: str | None = None,
                      commit: bool = True) -> dict:
    packet = latest_packet(conn, wf["id"], step["step_id"])
    if packet is None:
        packet = ensure_packet(conn, wf, step, created_by=actor, commit=commit)
    recommendation = {
        "decision": proposed_decision or "escalate",
        "actor": actor,
        "feedback": proposed_feedback or reason,
        "triggers": triggers or [],
        "escalated": True,
        "at": now_iso(),
    }
    conn.execute(
        "UPDATE gate_packets SET recommendation_json=?, status='pending_human' WHERE id=?",
        (jdumps(recommendation), packet["id"]))
    result = record_decision(
        conn, wf, step, actor_type="human" if actor == "human" else "role",
        actor=actor, decision="escalate", feedback=reason,
        reasons=triggers or ["escalated"], packet_id=packet["id"],
        closes_packet=False, commit=False,
    )
    if commit:
        conn.commit()
    return {**result, "recommendation": recommendation}


def human_decision_items(conn: sqlite3.Connection) -> list[dict]:
    """Decision steps waiting for a human (not gates; gates have their own tab).

    Detection is centralised in ``services.human_wait`` (#286).
    """
    from . import human_wait
    return human_wait.pending_decision_packets(conn)
