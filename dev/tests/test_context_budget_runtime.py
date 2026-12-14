"""#396: runtime window and catalog projection read the same ContextBudget."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_budget as budget
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")

from anvil.graph import nodes  # noqa: E402
from anvil.services.context_engine import ContextEngineMixin  # noqa: E402
from anvil.services.daemon_common import _Role  # noqa: E402

MODEL = "deepseek-flash[1m]"


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "runtime-budget.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','running',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=? WHERE id='R1'",
        (wf["id"], "S1"))
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _engine(conn):
    engine = ContextEngineMixin()
    engine.db_path = str(
        conn.execute("PRAGMA database_list").fetchone()["file"])
    return engine


def test_runtime_window_matches_engine_budget_with_override(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    conn.commit()

    engine = _engine(conn)
    role = _Role(role="dev", model_id=MODEL, current_run_id="R1")
    engine_window = engine._resolved_budget(role).runtime_window
    assert engine_window == 240_000
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == 240_000
    # The runtime and the engine read the same per-step override.
    assert engine._context_window(role) == 240_000


def test_runtime_window_defaults_without_override(env):
    conn, _ = env
    engine = _engine(conn)
    role = _Role(role="dev", model_id=MODEL, current_run_id="R1")
    expected = engine._resolved_budget(role).runtime_window
    assert expected == 200_000
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == expected


def test_runtime_window_respects_the_auto_compact_floor(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=100_000)
    conn.commit()
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == 150_000


def test_catalog_projection_uses_the_run_override(env, tmp_path):
    conn, wid = env
    budget.set_step_override(
        conn, wid, "S1", window_tokens=240_000, skills=["only-one"], mcp=[])
    conn.commit()

    workspace = tmp_path / "ws"
    effective = {
        "projection": {"tools": {"skills": [], "mcp": [], "allowlist": []}},
        "runtime": {"id": "claude-code"},
    }
    # The adapter resolves workflow/step from the run id alone; the override's
    # skills are projected even though the role itself selected none.
    nodes._project_catalog(
        conn, effective, str(workspace), "dev", run={"id": "R1"})
    assert (workspace / ".claude" / "skills").is_dir()


def test_catalog_projection_without_override_projects_nothing(env, tmp_path):
    conn, _ = env
    workspace = tmp_path / "ws"
    effective = {
        "projection": {"tools": {"skills": [], "mcp": [], "allowlist": []}},
        "runtime": {"id": "claude-code"},
    }
    nodes._project_catalog(
        conn, effective, str(workspace), "dev", run={"id": "R1"})
    assert not (workspace / ".claude" / "skills").exists()


@pytest.mark.parametrize(
    "override_window, expected",
    [
        pytest.param(None, {
            "active": 200_000, "effective": 200_000, "cic": 160_000,
            "hint": 100_000, "hard": 148_000, "runtime": 200_000,
        }, id="no-override"),
        pytest.param(240_000, {
            "active": 200_000, "effective": 240_000, "cic": 192_000,
            "hint": 120_000, "hard": 184_000, "runtime": 240_000,
        }, id="with-override"),
    ],
)
def test_engine_status_and_runtime_agree_for_one_run(
        env, override_window, expected):
    conn, wid = env
    if override_window is not None:
        budget.set_step_override(
            conn, wid, "S1", window_tokens=override_window)
        conn.commit()

    engine = _engine(conn)
    role = _Role(role="dev", model_id=MODEL, current_run_id="R1")
    resolved = engine._resolved_budget(role)
    assert resolved.active_window == expected["active"]
    assert resolved.effective_window == expected["effective"]
    assert resolved.cic_threshold == expected["cic"]
    assert resolved.hint_threshold == expected["hint"]
    assert resolved.hard_threshold == expected["hard"]
    assert resolved.runtime_window == expected["runtime"]
    assert engine._context_window(role) == expected["effective"]
    assert engine._cic_threshold(role) == expected["cic"]
    assert engine._hint_threshold(role) == expected["hint"]
    assert engine._hard_threshold(role) == expected["hard"]
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == (
        expected["runtime"])

    engine._roles = {"dev": role}
    st = engine.status("dev")
    assert st["active_context_window"] == expected["active"]
    assert st["context_window"] == expected["effective"]
    assert st["cic_threshold_tokens"] == expected["cic"]
    assert st["hint_tokens"] == expected["hint"]
    assert st["hard_limit_tokens"] == expected["hard"]


def test_runtime_window_reads_the_process_budget_config(env, monkeypatch):
    conn, wid = env
    monkeypatch.setattr(config, "CLAUDE_AUTO_COMPACT_WINDOW", 250_000)
    monkeypatch.setenv("CONTEXT_FIT_GLOBAL_CAP", "300000")

    # Without an override the runtime uses the configured auto-compact window.
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == 250_000

    # With an override, the context-fit global cap bounds the runtime window.
    budget.set_step_override(conn, wid, "S1", window_tokens=500_000)
    conn.commit()
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == 300_000


def test_runtime_window_keeps_workflow_step_fallback_without_run_id(env):
    conn, wid = env
    budget.set_step_override(conn, wid, "S1", window_tokens=240_000)
    conn.commit()
    assert nodes._runtime_auto_compact_window(
        conn, {"workflow_id": wid, "step_id": "S1"}) == 240_000
    assert nodes._runtime_auto_compact_window(conn, None) == 200_000
