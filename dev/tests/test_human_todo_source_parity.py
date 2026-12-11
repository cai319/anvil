"""S3 (#314): per-source derive/project parity against the pre-extraction code.

The fixture under ``fixtures/human_todo_s3_parity.json`` was frozen from the
implementation *before* the extraction, so a difference here means the fold or
a projection changed observable behaviour. Timestamps are normalized; the SLA
notice todo id is random by design.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services import inbox

_FIXTURE = Path(__file__).parent / "fixtures" / "human_todo_s3_parity.json"
_ISO_TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?\+00:00")
_SLA_ID = re.compile(r"^l4_notice:[0-9a-f-]{36}$")

_OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
_NOW = datetime.now(timezone.utc).isoformat()


def _norm(value):
    if isinstance(value, dict):
        return {key: ("<elapsed>" if key == "waiting_seconds" else _norm(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_norm(item) for item in value]
    if isinstance(value, str):
        text = _ISO_TS.sub("<ts>", value)
        if _SLA_ID.match(text):
            return "l4_notice:<sla-todo>"
        return text
    return value


def _expected() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _task(conn, tid, *, status="in_progress", clarification="none",
          archived=None):
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, archived_at, "
        "scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,'[]','[]',?,?)",
        (tid, f"task {tid}", status, clarification, archived, _OLD, _OLD))


def _workflow(conn, wid, tid, *, status="running", definition=None):
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, _OLD, _OLD))


def _step(conn, wid, sid, *, status="submitted", gate=0, kind="task"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, sid, f"step {sid}", "dev", status, gate, kind,
         _OLD if status == "submitted" else None, _OLD))


def _packet(conn, pid, wid, tid, sid, *, kind="decision",
            status="pending_human"):
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, revision, status, authority, question, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, tid, wid, 1, sid, kind, 1, status, "human", "approve?", _OLD))


def _decision_request(conn, did, tid, wid, sid):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, tid, wid, 1, sid, "[]", "pending", _OLD))


def _finding(conn, fid, tid, *, status="submitted",
             severity="high", risk_type="injection"):
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, severity, risk_type, _OLD, _OLD))


def _board(conn, tid, *, status="completed"):
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES (?,?,?,?,?)",
        (tid, status, "summary", _OLD, _OLD))


def _draft(conn, did, *, source_task=None, status="pending"):
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "source_task, created_at) VALUES (?,?,?,?,?,?,?)",
        (did, None, f"goal {did}", "{}", status, source_task, _OLD))


def _mention(conn, tid, role, message, *, reply_required):
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        (tid, role, "mention",
         json.dumps({"target": "human", "message": message,
                     "reply_required": reply_required}), _OLD))


def _seed_parity_fixture(conn):
    """Every swept source plus the producer-owned inbox sources."""
    from anvil import config
    from anvil.services import blocker_escalation, hitl_metrics

    config.ACCEPTANCE_STEP_ENABLED = True
    # slice_decision
    _task(conn, "T-SLICE")
    _workflow(conn, "W-SLICE", "T-SLICE")
    _decision_request(conn, "D-SLICE", "T-SLICE", "W-SLICE", "STEP-S")
    # decision + packet evidence
    _task(conn, "T-DEC")
    _workflow(conn, "W-DEC", "T-DEC")
    _step(conn, "W-DEC", "STEP-D", status="running", kind="decision")
    _packet(conn, "P-DEC", "W-DEC", "T-DEC", "STEP-D")
    conn.execute("UPDATE gate_packets SET evidence_json=? WHERE id='P-DEC'",
                 (json.dumps([{"kind": "log", "ref": "dec"}]),))
    # acceptance
    _task(conn, "T-ACC")
    _workflow(conn, "W-ACC", "T-ACC", definition={
        "steps": [{"id": "STEP-A", "accepts_task": True}]})
    _step(conn, "W-ACC", "STEP-A", status="running", kind="decision")
    _packet(conn, "P-ACC", "W-ACC", "T-ACC", "STEP-A")
    # gate + packet evidence
    _task(conn, "T-GATE")
    _workflow(conn, "W-GATE", "T-GATE")
    _step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    _packet(conn, "P-GATE", "W-GATE", "T-GATE", "STEP-G", kind="gate")
    conn.execute("UPDATE gate_packets SET evidence_json=? WHERE id='P-GATE'",
                 (json.dumps([{"kind": "diff", "ref": "gate"}]),))
    # per-finding confirm (no board) with finding evidence
    _task(conn, "T-FIND", status="in_progress")
    _finding(conn, "F-HIGH", "T-FIND", severity="high")
    conn.execute("UPDATE task_findings SET evidence_json=? WHERE id='F-HIGH'",
                 (json.dumps([{"kind": "scan", "ref": "finding"}]),))
    # completed finding board
    _task(conn, "T-BOARD", status="in_review")
    _board(conn, "T-BOARD")
    _finding(conn, "F-1", "T-BOARD")
    # pending board draft
    _task(conn, "T-DRAFT", status="in_progress")
    _draft(conn, "DRAFT-1", source_task="T-DRAFT")
    # human delegation review
    _task(conn, "T-PARENT", status="in_progress")
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, parent_step_id, "
        "assignee, created_at, updated_at) VALUES "
        "('D1','修复登录页','in_review','delegation','T-PARENT','S3','dev',?,?)",
        (_OLD, _OLD))
    # final task review
    _task(conn, "T-REVIEW", status="in_review")
    # clarification
    _task(conn, "T-CLAR", clarification="in_progress")
    # governance approvals
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)", (_OLD,))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','style','{}','r','pending',?)", (_OLD,))
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T-GATE','task.cancel','{}','r','pending',?)",
        (_OLD,))
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T-GATE','dev','{}','h','waiting_approval',?,?)",
        (_OLD, _OLD))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at, kind, tier) "
        "VALUES ('RS1','dev','x','{}','r','draft',?,'strategy','human_approval')",
        (_OLD,))
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (_OLD, _OLD))
    # mentions: reply, notice, brief-card heuristic, payload evidence
    _task(conn, "T-REPLY", status="in_progress")
    _mention(conn, "T-REPLY", "dev", "please decide", reply_required=True)
    _task(conn, "T-NOTICE", status="in_progress")
    _mention(conn, "T-NOTICE", "dev", "just informing", reply_required=False)
    _task(conn, "T-BRIEF", status="in_progress", clarification="in_progress")
    _mention(conn, "T-BRIEF", "dev", "请在简报卡确认或跳过", reply_required=True)
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T-REPLY','dev','mention',?,?)",
        (json.dumps({"target": "human", "message": "second evidence",
                     "reply_required": True,
                     "evidence": [{"kind": "run", "ref": "m1"}]}), _OLD))
    # producer-owned blocker (L2), rework escalations (both shapes), SLA notice
    _task(conn, "T-BLOCK", status="in_progress")
    blocker_escalation.escalate(
        conn, "T-BLOCK", sender="system", reason="并发受限",
        level="l2", require_evidence=False, now=_OLD,
        evidence_refs=[{"kind": "blockage_record", "ref": "b1"}])
    conn.execute("UPDATE tasks SET review_escalated_at=? WHERE id='T-REVIEW'",
                 (_OLD,))
    _workflow(conn, "W-ESC", "T-REVIEW")
    _step(conn, "W-ESC", "STEP-ESC", status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W-ESC' AND step_id='STEP-ESC'")
    ht.upsert(
        conn, "workflow_step", "W-ESC:STEP-ESC", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="返工升级：step",
        context={"recent_rejections": [
            {"at": _OLD, "actor": "dev", "feedback": "bad diff"},
            {"at": _NOW, "actor": "dev", "feedback": "still bad"}],
            "recommendation": {"recommended_default": "continue",
                               "action": "continue"},
            "role_slug": "dev", "detail": "返工 2 次"},
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:step", task_id="T-REVIEW", now=_OLD)
    ht.upsert(
        conn, "task", "T-REVIEW", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="返工升级：task",
        context={"recent_rejections": [
            {"at": _OLD, "actor": "pm", "feedback": "redo"}],
            "recommendation": {"action": "terminate"},
            "role_slug": "pm", "detail": "任务返工"},
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:task", task_id="T-REVIEW", now=_OLD)
    _task(conn, "T-SLA", status="in_progress")
    hitl_metrics._sla_notice(conn, ["x"], "T-SLA", _OLD[:10], _OLD)
    conn.commit()


def _stable_item(item: dict) -> dict:
    return {
        "id": item["id"],
        "kind": item["kind"],
        "title": item["title"],
        "detail": item["detail"],
        "task_id": item["task_id"],
        "actor": item["actor"],
        "actor_kind": item["actor_kind"],
        "role_slug": item["role_slug"],
        "evidence_refs": item["evidence_refs"],
        "recommended_default": item["recommended_default"],
        "history": item["history"],
        "object_type": item["object_type"],
        "object_id": item["object_id"],
        "action": item["action"],
        "todo_kind": item["todo_kind"],
        "blocking": item["blocking"],
        "expected_action": item["expected_action"],
        "meta_keys": sorted(item["meta"].keys()),
    }


def test_derive_all_matches_the_frozen_parity_snapshot():
    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        rows = []
        for definition, draft in sources.derive_all(conn):
            declared = sources.validate(definition, draft.shape)
            rows.append({
                "source": definition.id,
                "key": [declared.object_type, str(draft.object_id),
                        declared.action],
                "kind": declared.kind,
                "blocking": declared.blocking,
                "title": draft.title,
                "task_id": draft.task_id,
                "expected_action": draft.expected_action,
                "provenance": f"human_todo_sync:{definition.id}",
                "context": draft.context,
                "evidence_refs": list(draft.evidence_refs),
            })
    finally:
        conn.close()
    # ``_derive_todos`` sorts by source/object key; ``derive_all`` yields in
    # catalogue order. Compare the same sorted projection, and pin the
    # catalogue iteration order separately below.
    rows.sort(key=lambda row: (row["source"], *row["key"]))

    assert _norm(rows) == _norm(_expected()["derived"])


def test_derive_all_yields_sources_in_catalogue_order():
    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        seen: list[str] = []
        for definition, _draft in sources.derive_all(conn):
            if not seen or seen[-1] != definition.id:
                seen.append(definition.id)
    finally:
        conn.close()

    catalogue_order = [definition.id for definition in sources.sources()
                       if definition.derive is not None]
    assert seen == catalogue_order


def test_sync_and_inbox_match_the_frozen_parity_snapshot():
    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        ht.sync(conn, now=_NOW)
        items = [_stable_item(item) for item in inbox.collect(conn)["items"]]
    finally:
        conn.close()
    items.sort(key=lambda item: (item["kind"], item["id"]))

    assert _norm(items) == _norm(_expected()["inbox"])


def test_shadow_reports_zero_differences_for_the_parity_fixture(monkeypatch):
    from anvil import config

    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        ht.sync(conn, now=_NOW)
        monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
        report = ht.reconcile_shadow(conn)
    finally:
        conn.close()

    assert report["enabled"] is True
    assert report["differences"]["missing_in_todos"]["count"] == 0
    assert report["differences"]["missing_in_inbox"]["count"] == 0
    assert report["counts"]["unmapped"] == 0
    assert report["derived_count"] == report["inbox_count"] == report["match_count"]


def test_project_selects_the_registered_source_by_column():
    conn = connect(":memory:")
    try:
        delegation = ht.upsert(
            conn, "task", "D1", "review", "l1_gate", source="delegation",
            title="delegated")
        review = ht.upsert(
            conn, "task", "T1", "review", "l1_gate", source="task_review",
            title="final")
    finally:
        conn.close()

    delegated = sources.project(conn, delegation)
    final = sources.project(conn, review)
    assert (delegated.item_id, delegated.inbox_kind) == (
        "delegation:D1", "delegation")
    assert (final.item_id, final.inbox_kind) == ("review:T1", "review")


def test_project_falls_back_for_unknown_sources_without_crashing():
    conn = connect(":memory:")
    try:
        conn.execute(
            "INSERT INTO human_todos (id, object_type, object_id, action, kind, "
            "state, blocking, title, context, expected_action, "
            "evidence_refs_json, provenance, created_at, updated_at) "
            "VALUES ('legacy-1','task','T-LEGACY','review','l1_gate','open',1,"
            "'legacy','{}','do it','[]','',?,?)", (_OLD, _OLD))
        conn.commit()
        todo = ht.get(conn, "legacy-1")
        projection = sources.project(conn, todo)
    finally:
        conn.close()

    assert projection.item_id == "l1_gate:legacy-1"
    assert projection.inbox_kind == "l1_gate"
    assert projection.title == "legacy"


# ---------------------------------------------------------------------------
# Per-source frozen parity (#316)
# ---------------------------------------------------------------------------


def _per_source_expected() -> dict:
    return _expected()["per_source"]


def test_per_source_fixture_covers_every_registered_source():
    assert set(_per_source_expected()) == {
        definition.id for definition in sources.sources()}


def test_per_source_derive_keys_match_the_frozen_snapshot():
    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        actual: dict[str, list[list[str]]] = {
            definition.id: [] for definition in sources.sources()}
        for definition, draft in sources.derive_all(conn):
            actual[definition.id].append(
                [draft.shape.object_type, str(draft.object_id),
                 draft.shape.action])
    finally:
        conn.close()

    expected = _per_source_expected()
    for source_id, keys in actual.items():
        assert sorted(keys) == expected[source_id]["derive_keys"], source_id


def test_per_source_inbox_id_prefixes_match_the_frozen_snapshot():
    conn = connect(":memory:")
    try:
        _seed_parity_fixture(conn)
        ht.sync(conn, now=_NOW)
        actual: dict[str, set[str]] = {
            definition.id: set() for definition in sources.sources()}
        for todo in ht.list_open(conn):
            source_id = sources.resolve_source(todo)
            item_id = sources.project(conn, todo).item_id
            actual[source_id].add(item_id.split(":", 1)[0])
    finally:
        conn.close()

    expected = _per_source_expected()
    for source_id, prefixes in actual.items():
        assert sorted(prefixes) == expected[source_id]["item_id_prefixes"], (
            source_id)
