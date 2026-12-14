"""Token 统计：input 含 cache、output 单列、按角色/日聚合。"""
from __future__ import annotations

from anvil.db import connect
from anvil.services import tokens
from anvil.util import now_iso


def test_token_summary(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    tokens.record(conn, "pm", "T1", "r1", {
        "input_tokens": 100, "output_tokens": 20,
        "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10})
    tokens.record(conn, "developer", "T1", "r2", {
        "input_tokens": 50, "output_tokens": 5})
    s = tokens.summary(conn)
    assert s["input_tokens"] == 190   # 100+30+10+50
    assert s["output_tokens"] == 25
    assert s["total_tokens"] == 215
    assert any(r["role"] == "pm" and r["total_tokens"] == 160 for r in s["by_role"])
    assert s["today_total_tokens"] == 215
    conn.close()


def _run(conn, run_id: str, *, role: str = "pm", task_id: str | None = "T1",
         status: str = "completed", origin: str | None = None,
         stage: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, origin, stage) "
        "VALUES (?,?,?,?,?,?)",
        (run_id, role, task_id, status, origin, stage))
    conn.commit()


def _seed_attribution(conn) -> None:
    _run(conn, "r1", role="pm", status="completed", origin="daily_review")
    _run(conn, "r2", role="developer", status="failed", origin="mention",
         stage="reply")
    tokens.record(conn, "pm", "T1", "r1", {
        "input_tokens": 100, "output_tokens": 20,
        "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10})
    tokens.record(conn, "developer", "T1", "r2", {
        "input_tokens": 50, "output_tokens": 5})
    # A usage row without a run can only be attributed to "unknown".
    tokens.record(conn, "pm", "T1", None, {"input_tokens": 7, "output_tokens": 1})


def test_breakdown_by_origin(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _seed_attribution(conn)
    b = tokens.breakdown(conn, "origin")
    groups = {g["origin"]: g for g in b["groups"]}
    assert b["group_by"] == "origin"
    assert groups["daily_review"]["total_tokens"] == 160
    assert groups["daily_review"]["cache_read_tokens"] == 30
    assert groups["daily_review"]["runs"] == 1
    assert groups["daily_review"]["cache_hit_rate"] == round(30 / 140, 4)
    assert groups["mention"]["total_tokens"] == 55
    assert groups["unknown"]["total_tokens"] == 8
    conn.close()


def test_breakdown_by_other_dimensions(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _seed_attribution(conn)
    for group_by, key in (("status", "failed"), ("role", "developer"),
                          ("stage", "reply")):
        b = tokens.breakdown(conn, group_by)
        assert b["group_by"] == group_by
        found = {g[group_by]: g for g in b["groups"]}[key]
        assert found["total_tokens"] == 55
        assert found["runs"] == 1
    by_day = tokens.breakdown(conn, "day")
    assert by_day["group_by"] == "day"
    assert sum(g["total_tokens"] for g in by_day["groups"]) == 223
    conn.close()


def test_breakdown_rejects_unknown_dimension(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    try:
        tokens.breakdown(conn, "task")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("unknown breakdown dimension must be rejected")
    finally:
        conn.close()


def test_top_runs_sorted_by_cache_read(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _run(conn, "small", origin="step")
    _run(conn, "big", status="failed", origin="daily_review", stage="reply")
    tokens.record(conn, "pm", "T1", "small", {
        "input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 5})
    tokens.record(conn, "pm", "T1", "big", {
        "input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 900})
    tokens.record(conn, "pm", "T1", "big", {
        "input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 100})
    rows = tokens.top_runs(conn, limit=2)
    assert [r["run_id"] for r in rows] == ["big", "small"]
    assert rows[0]["cache_read_tokens"] == 1000
    assert rows[0]["origin"] == "daily_review"
    assert rows[0]["status"] == "failed"
    assert rows[0]["stage"] == "reply"
    assert rows[0]["runs"] == 1  # per-run aggregates, not per-usage-row
    conn.close()


def test_top_runs_honours_limit_and_since(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _run(conn, "old", origin="step")
    _run(conn, "new", origin="step")
    tokens.record(conn, "pm", "T1", "old", {
        "input_tokens": 1, "cache_read_input_tokens": 500})
    tokens.record(conn, "pm", "T1", "new", {
        "input_tokens": 1, "cache_read_input_tokens": 10})
    assert [r["run_id"] for r in tokens.top_runs(conn, limit=1)] == ["old"]
    future = tokens.top_runs(conn, limit=5, since="2999-01-01T00:00:00+00:00")
    assert future == []
    conn.close()


def test_run_total(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _run(conn, "r1", role="pm", status="completed", origin="step", stage="step")
    tokens.record(conn, "pm", "T1", "r1", {
        "input_tokens": 100, "output_tokens": 20,
        "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10})
    tokens.record(conn, "pm", "T1", "r1", {
        "input_tokens": 50, "output_tokens": 5})
    total = tokens.run_total(conn, "r1")
    assert total["run_id"] == "r1"
    assert total["role"] == "pm"
    assert total["origin"] == "step"
    assert total["status"] == "completed"
    assert total["total_tokens"] == 215
    assert total["cache_read_tokens"] == 30
    assert total["cache_hit_rate"] == round(30 / 190, 4)
    assert tokens.run_total(conn, "missing") is None
    conn.close()


def test_observability_metrics(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    _run(conn, "r1", role="pm", origin="step")
    tokens.record(conn, "pm", "T1", "r1", {
        "input_tokens": 100, "output_tokens": 20,
        "cache_read_input_tokens": 300, "cache_creation_input_tokens": 100})
    conn.execute(
        "INSERT INTO context_manifests (run_id, role_slug, kind, budget_chars, "
        "total_chars, blocks_json, omitted_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("r1", "pm", "packet", 1000, 400, "[]", "[]", now_iso()))
    conn.execute(
        "INSERT INTO context_manifests (run_id, role_slug, kind, budget_chars, "
        "total_chars, blocks_json, omitted_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("r2", "pm", "packet", 1000, 600, "[]", "[]", now_iso()))
    conn.commit()
    m = tokens.observability(conn)
    assert m["cache_hit_rate"] == round(300 / 500, 4)
    assert m["cache_read_tokens"] == 300
    assert m["per_wake_context"]["wakes"] == 2
    assert m["per_wake_context"]["avg_chars"] == 500
    assert m["per_wake_context"]["max_chars"] == 600
    assert m["per_wake_context"]["avg_tokens"] is None
    assert m["duplicate_injection"]["ratio"] is None
    assert m["duplicate_injection"]["available"] is False
    conn.close()


def test_eval_cost_json_stays_separate(tmp_path):
    """Eval usage lives in eval_runs.cost_json and must not leak into tokens."""
    conn = connect(str(tmp_path / "t.db"))
    _run(conn, "r1", origin="step")
    tokens.record(conn, "pm", "T1", "r1", {"input_tokens": 10, "output_tokens": 1})
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, suite_id, suite_digest, "
        "cost_json, created_at) VALUES (?,?,?,?,?,?)",
        ("e1", "pm", "s1", "d1",
         '{"input_tokens": 999999, "output_tokens": 999999}', now_iso()))
    conn.commit()
    assert tokens.breakdown(conn, "origin")["groups"][0]["total_tokens"] == 11
    assert tokens.top_runs(conn)[0]["total_tokens"] == 11
    assert tokens.observability(conn)["cache_hit_rate"] == 0.0
    conn.close()


def test_legacy_token_usage_reset_once(tmp_path):
    """旧 assistant 事件记账（output=0、input 重复）一次性清空，之后不再清。"""
    db = str(tmp_path / "legacy.db")
    conn = connect(db)
    tokens.record(conn, "pm", None, None, {
        "input_tokens": 100, "output_tokens": 0})
    conn.execute("DELETE FROM settings WHERE key='schema.token_usage_reset_v1'")
    conn.commit()
    conn.close()

    conn = connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 0
        tokens.record(conn, "pm", None, None, {
            "input_tokens": 10, "output_tokens": 2})
    finally:
        conn.close()

    conn = connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 1
    finally:
        conn.close()
