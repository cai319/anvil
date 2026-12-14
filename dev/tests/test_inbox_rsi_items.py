"""Inbox aggregates RSI candidates and runtime proposals."""
from __future__ import annotations

from tests.inbox_support import collect_inbox

from anvil import config, db
from anvil.services import inbox, proposals, roles, runtime_proposals
from anvil.util import now_iso


def test_inbox_includes_rsi_candidate_and_runtime_proposal(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNTIME_PROPOSALS_DIR", tmp_path / "rip")
    conn = db.connect(str(tmp_path / "inbox.db"))
    try:
        roles.create(conn, slug="qa-role", display_name="QA",
                     definition={"runtime": {"id": "claude-code"}})
        cand = proposals.create_candidate(
            conn, "qa-role", cycle_id="C-1",
            edits=[{
                "operator": "append_knowledge_card", "tier": "autonomous",
                "target": "memory_card", "path": "notes/memory/cards/x.md",
                "content_md": "x", "portrait_refs": ["responsibilities[0]"],
                "diagnosis_ref": "quality",
                "predicted_effect": {"dimension": "quality"},
            }])
        proposals.transition_candidate(conn, cand["id"], "pending")
        conn.execute(
            "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
            "suite_digest, verdict, status, held_in_json, held_out_json, "
            "created_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("E-INBOX", "qa-role", cand["id"], "s", "d", "promote", "done",
             '{"delta": 0.12}', '{"delta": 0.08}', now_iso(), now_iso()))
        conn.commit()
        proposals.attach_eval(conn, cand["id"], "E-INBOX")
        runtime = runtime_proposals.create_or_update(
            conn, component_type="skill", component_key="skill:x",
            title="x", summary="y", proposed_change_md="z",
            origin="agent", evidence={"message": "boom"})["proposal"]
        runtime_proposals.add_evidence(conn, runtime["id"], {
            "audit_row": {
                "task_id": "T-DEL",
                "payload": {"title": "被删除的任务"},
            },
        })
        body = collect_inbox(conn)
        kinds = {item["kind"] for item in body["items"]}
        assert "rsi_candidate" in kinds
        assert "runtime_proposal" in kinds
        assert all(item.get("task_title") is None for item in body["items"])
        runtime_item = next(i for i in body["items"] if i["kind"] == "runtime_proposal")
        assert runtime_item["meta"]["summary"] == "y"
        assert runtime_item["meta"]["component_key"] == "skill:x"
        assert runtime_item["meta"]["related_task_id"] == "T-DEL"
        assert runtime_item["meta"]["related_task_title"] == "被删除的任务"
        assert runtime_item["meta"]["related_task_deleted"] is True
    finally:
        conn.close()
