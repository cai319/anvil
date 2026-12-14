"""RSI episode evidence module (v1.85)."""
from __future__ import annotations

import json

from anvil import db
from anvil.services import roles, rsi_episodes
from anvil.util import now_iso


def _seed(conn) -> None:
    roles.create(conn, slug="rsi-episode-role", display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})
    conn.execute(
        "INSERT INTO tasks (id, title, type, status, tags_json, repo, "
        "description, review_rejected_at, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("T-EP", "修复登录", "feature", "done", '["auth","web"]', "repo-a",
         "登录偶发失败", now_iso(), now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?)",
        ("W-EP", "T-EP", "{}", "done", now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, summary, feedback, run_id, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("W-EP", "S1", "实现", "rsi-episode-role", "approved", 2,
         "完成登录修复", "第一次缺少回归测试", "R-EP", now_iso()))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
        "started_at, ended_at) VALUES (?,?,?,?,?,?,?)",
        ("R-EP", "rsi-episode-role", "T-EP", "completed", None,
         now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("rsi-episode-role", "T-EP", "R-EP", 100, 50, 20, 10, now_iso()))
    conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        ("human", "T-EP", "review",
         json.dumps({"decision": "approve", "feedback": "补一条回归测试"}, ensure_ascii=False),
         now_iso()))
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, title, risk_type, "
        "severity, module, status, decision_note, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("F-EP", "T-EP", "rsi-episode-role", "会话固定", "xss", "high",
         "auth", "accepted", "已确认", now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO task_deliverables (id, task_id, step_id, kind, title, ref, "
        "created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("D-EP", "T-EP", "S1", "report", "测试报告",
         "/tmp/report.md", "rsi-episode-role", now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO notes (id, role_slug, path, content, created_at, kind, scope, "
        "status, title, tldr, updated_at, origin) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("N-EP", "rsi-episode-role", "notes/memory/cards/login.md",
         "登录态要覆盖过期分支", now_iso(), "personal_lesson", "role",
         "active", "登录态回归", "覆盖过期分支", now_iso(), "rsi"))
    conn.execute(
        "INSERT INTO events (ts, event_type, actor_type, actor, task_id, payload_json) "
        "VALUES (?,?,?,?,?,?)",
        (now_iso(), "rsi.observation", "system", "rsi-episode-role", "T-EP",
         json.dumps({"role": "rsi-episode-role", "task_id": "T-EP",
                     "trigger": "review_reject",
                     "task_title": "修复登录", "feedback": "补测试"},
                    ensure_ascii=False)))
    conn.commit()


def test_episode_bundle_carries_process_signals(tmp_path):
    conn = db.connect(str(tmp_path / "episodes.db"))
    try:
        _seed(conn)
        evidence = rsi_episodes.build_evidence(conn, "rsi-episode-role", limit=5)
        assert evidence["role_slug"] == "rsi-episode-role"
        assert len(evidence["episodes"]) == 1
        episode = evidence["episodes"][0]
        assert episode["task_id"] == "T-EP"
        assert episode["triggers"] == ["review_reject"]
        assert episode["observations"][0]["feedback"] == "补测试"
        assert episode["observations"][0]["trigger"] == "review_reject"
        assert episode["repo"] == "repo-a"
        assert episode["tags"] == ["auth", "web"]
        assert episode["steps"][0]["step_id"] == "S1"
        assert episode["steps"][0]["rework_count"] == 2
        assert episode["steps"][0]["feedback"] == "第一次缺少回归测试"
        assert episode["steps"][0]["run"]["status"] == "completed"
        assert episode["reviews"][0]["feedback"] == "补一条回归测试"
        assert episode["findings"][0]["title"] == "会话固定"
        assert episode["deliverables"][0]["title"] == "测试报告"
        assert episode["cost"] == {"runs": 1, "tokens": 180}
        assert evidence["knowledge_index"][0]["title"] == "登录态回归"
        assert evidence["knowledge_index"][0]["tldr"] == "覆盖过期分支"
    finally:
        conn.close()


def test_episode_bundle_redacts_secrets(tmp_path):
    conn = db.connect(str(tmp_path / "redact.db"))
    try:
        _seed(conn)
        conn.execute(
            "UPDATE workflow_steps SET feedback=? WHERE workflow_id='W-EP'",
            ("token=SECRET-123 at /Users/alice/private",))
        conn.commit()
        evidence = rsi_episodes.build_evidence(conn, "rsi-episode-role", limit=5)
        text = json.dumps(evidence, ensure_ascii=False)
        assert "SECRET-123" not in text
        assert "/Users/alice" not in text
    finally:
        conn.close()
