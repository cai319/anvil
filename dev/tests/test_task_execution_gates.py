"""v1.87.7 任务执行门控（claim / submit / start_planner_run）。

公开接缝：``services.tasks.claim`` / ``submit`` 与 ``services.planning.start_planner_run``。
覆盖：活跃澄清阻断、plan_first todo 阻断、确认/跳过后放行、planning_conflict
（活跃 planner run / pending draft / running workflow）、团队与人工强制收口路径。
"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import planning
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError, new_id, now_iso


def _role(conn, slug: str) -> None:
    roles_service.create(conn, slug=slug, display_name=slug.upper(), definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 4},
        "workspace": {"repos": []},
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("DATA_DIR", "AGENTS_DIR", "TASK_WORKSPACES_DIR", "SANDBOX_DIR"):
        if hasattr(config, name):
            monkeypatch.setattr(config, name, data / name.lower())
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", False)
    conn = connect(str(tmp_path / "execution_gates.db"))
    _role(conn, "worker")
    _role(conn, "qa")
    roles_service.ensure_onboarding(conn)
    try:
        yield conn
    finally:
        conn.close()


def _task(conn, tid: str, **kw):
    kw.setdefault("created_by", "human")
    return tasks_service.create(conn, id=tid, title=tid, **kw)


def _set_task(conn, tid: str, **fields) -> None:
    assignments = ", ".join(f"{key}=?" for key in fields)
    conn.execute(
        f"UPDATE tasks SET {assignments} WHERE id=?",
        (*fields.values(), tid),
    )
    conn.commit()


def _working_claim_count(conn, tid: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM task_role_claims "
        "WHERE task_id=? AND status='working'", (tid,)).fetchone()["n"]


def _insert_workflow(conn, tid: str, status: str = "running") -> str:
    wid = new_id()
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)", (wid, tid, "{}", status, now, now))
    conn.commit()
    return wid


# ---- active clarification gates -------------------------------------------


@pytest.mark.parametrize("status", ["in_progress", "stale"])
def test_active_clarification_blocks_claim_without_state_change(env, status):
    conn = env
    _task(conn, "T-CLAR-CLAIM", assignees=["worker"])
    _set_task(conn, "T-CLAR-CLAIM", clarification_status=status)

    with pytest.raises(ConflictError) as raised:
        tasks_service.claim(conn, "T-CLAR-CLAIM", "worker")

    message = str(raised.value)
    assert "T-CLAR-CLAIM" in message
    assert status in message
    assert "confirm or skip the intent brief first" in message
    task = tasks_service.get(conn, "T-CLAR-CLAIM")
    assert task["status"] == "todo"
    assert _working_claim_count(conn, "T-CLAR-CLAIM") == 0


@pytest.mark.parametrize("status", ["in_progress", "stale"])
def test_active_clarification_blocks_submit_without_state_change(env, status):
    conn = env
    _task(conn, "T-CLAR-SUBMIT", assignees=["worker"])
    _set_task(conn, "T-CLAR-SUBMIT", status="in_progress",
              clarification_status=status)

    with pytest.raises(ConflictError) as raised:
        tasks_service.submit(conn, "T-CLAR-SUBMIT", summary="done", role="worker")

    message = str(raised.value)
    assert "T-CLAR-SUBMIT" in message
    assert status in message
    assert "confirm or skip the intent brief first" in message
    task = tasks_service.get(conn, "T-CLAR-SUBMIT")
    assert task["status"] == "in_progress"
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE task_id=? AND action='submit'",
        ("T-CLAR-SUBMIT",)).fetchone()["n"] == 0


@pytest.mark.parametrize("status", ["in_progress", "stale"])
def test_active_clarification_blocks_single_task_claim_and_submit(env, status):
    conn = env
    # 无 assignees → 单负责人任务路径。
    _task(conn, "T-CLAR-SINGLE")
    _set_task(conn, "T-CLAR-SINGLE", clarification_status=status)
    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        tasks_service.claim(conn, "T-CLAR-SINGLE", "worker")
    assert tasks_service.get(conn, "T-CLAR-SINGLE")["status"] == "todo"

    _set_task(conn, "T-CLAR-SINGLE", status="in_progress")
    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        tasks_service.submit(
            conn, "T-CLAR-SINGLE", summary="done", role="worker")
    assert tasks_service.get(conn, "T-CLAR-SINGLE")["status"] == "in_progress"

    _set_task(conn, "T-CLAR-SINGLE", clarification_status="confirmed")
    submitted = tasks_service.submit(
        conn, "T-CLAR-SINGLE", summary="done", role="worker")
    assert submitted["status"] == "in_review"


@pytest.mark.parametrize("status", ["in_progress", "stale"])
def test_active_clarification_blocks_planner_unconditionally(env, tmp_path, status):
    conn = env
    _task(conn, "T-CLAR-PLAN", assignees=["worker"], plan_first=True,
          planner="worker")
    # planner=worker 不是 onboarding：can_clarify 为 false，门控仍必须生效。
    _set_task(conn, "T-CLAR-PLAN", clarification_status=status)

    with pytest.raises(ConflictError) as raised:
        planning.start_planner_run(
            conn, str(tmp_path / "plan.db"), None, "T-CLAR-PLAN", "worker",
            assignees=["worker"])

    message = str(raised.value)
    assert "T-CLAR-PLAN" in message
    assert status in message
    assert "confirm or skip the intent brief first" in message
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id=?",
        ("T-CLAR-PLAN",)).fetchone()["n"] == 0


def test_stale_clarification_blocks_planner_even_when_task_not_todo(
        env, tmp_path):
    conn = env
    _task(conn, "T-CLAR-STALE", assignees=["worker"], plan_first=True,
          planner="cindy")
    _set_task(conn, "T-CLAR-STALE", status="in_progress",
              clarification_status="stale")

    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        planning.start_planner_run(
            conn, str(tmp_path / "plan.db"), None, "T-CLAR-STALE", "cindy",
            assignees=["worker"])


# ---- plan_first todo claim gate -------------------------------------------


def test_plan_first_todo_without_brief_confirmation_blocks_claim(env):
    conn = env
    _task(conn, "T-PF-TODO", assignees=["worker"], plan_first=True)

    with pytest.raises(ConflictError) as raised:
        tasks_service.claim(conn, "T-PF-TODO", "worker")

    message = str(raised.value)
    assert "T-PF-TODO" in message
    assert "plan_first" in message
    assert "/plan" in message
    assert "/dispatch" in message
    assert "confirm or skip" in message
    task = tasks_service.get(conn, "T-PF-TODO")
    assert task["status"] == "todo"
    assert _working_claim_count(conn, "T-PF-TODO") == 0


@pytest.mark.parametrize("status", ["confirmed", "skipped"])
def test_plan_first_todo_allowed_after_brief_confirmed_or_skipped(env, status):
    conn = env
    _task(conn, "T-PF-OK", assignees=["worker"], plan_first=True)
    _set_task(conn, "T-PF-OK", clarification_status=status)

    claimed = tasks_service.claim(conn, "T-PF-OK", "worker")

    assert claimed["status"] == "in_progress"
    assert claimed["assignee"] == "worker"


def test_legacy_late_enabled_board_todo_claim_is_exempt(env):
    """Spec §2.2: pre-upgrade late-enabled board rows are not mis-blocked.

    Old ``findings.enable_board`` persisted ``finding_board.enable`` audit
    (and started a planner run carrying the late-board marker). A task that
    only got ``plan_first=1`` through that removed path stays claimable.
    """
    conn = env
    _task(conn, "T-PF-LATE-AUDIT", assignees=["worker"],
          plan_first=True, issue_board_enabled=True)
    _task(conn, "T-PF-LATE-RUN", assignees=["worker"],
          plan_first=True, issue_board_enabled=True)
    _set_task(conn, "T-PF-LATE-AUDIT", clarification_status="none",
              status="todo")
    _set_task(conn, "T-PF-LATE-RUN", clarification_status="none",
              status="todo")
    conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES ('human', ?, 'finding_board.enable', ?, ?)",
        ("T-PF-LATE-AUDIT", '{"roles": [], "reviewer_source": "planner"}',
         now_iso()))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, stage, prompt, "
        "started_at) VALUES (?, 'cindy', ?, 'completed', 'planning', ?, ?)",
        (new_id(), "T-PF-LATE-RUN",
         "[anvil:late-board]\nselect reviewer", now_iso()))
    conn.commit()

    claimed_audit = tasks_service.claim(conn, "T-PF-LATE-AUDIT", "worker")
    claimed_run = tasks_service.claim(conn, "T-PF-LATE-RUN", "worker")
    assert claimed_audit["status"] == "in_progress"
    assert claimed_run["status"] == "in_progress"


def test_normally_planned_board_todo_is_still_blocked(env):
    """A creation-time board task has no late-enable marker and stays gated."""
    conn = env
    _task(conn, "T-PF-BOARD-OK", assignees=["worker"],
          plan_first=True, issue_board_enabled=True)
    with pytest.raises(ConflictError, match="plan_first"):
        tasks_service.claim(conn, "T-PF-BOARD-OK", "worker")
    assert tasks_service.get(conn, "T-PF-BOARD-OK")["status"] == "todo"


def test_plan_first_gate_does_not_retroactively_block_in_progress_legacy(env):
    conn = env
    _task(conn, "T-PF-LEGACY", assignees=["worker"], plan_first=True)
    _set_task(conn, "T-PF-LEGACY", status="in_progress")

    claimed = tasks_service.claim(conn, "T-PF-LEGACY", "worker")

    assert claimed["status"] == "in_progress"
    assert _working_claim_count(conn, "T-PF-LEGACY") == 1


def test_ordinary_direct_task_without_clarification_still_claims(env):
    conn = env
    _task(conn, "T-DIRECT", assignees=["worker"])

    claimed = tasks_service.claim(conn, "T-DIRECT", "worker")

    assert claimed["status"] == "in_progress"


def test_ordinary_single_task_without_clarification_still_claims(env):
    conn = env
    _task(conn, "T-DIRECT-SINGLE")

    claimed = tasks_service.claim(conn, "T-DIRECT-SINGLE", "worker")

    assert claimed["status"] == "in_progress"
    assert claimed["assignee"] == "worker"


# ---- after confirm/skip claim + submit work -------------------------------


@pytest.mark.parametrize("status", ["confirmed", "skipped"])
def test_claim_and_submit_work_after_clarification_resolved(env, status):
    conn = env
    _task(conn, "T-RESOLVED", assignees=["worker"], plan_first=True)
    _set_task(conn, "T-RESOLVED", clarification_status=status)

    claimed = tasks_service.claim(conn, "T-RESOLVED", "worker")
    assert claimed["status"] == "in_progress"
    submitted = tasks_service.submit(
        conn, "T-RESOLVED", summary="done", role="worker")
    assert submitted["status"] == "in_review"


def test_submit_works_after_active_clarification_resolved(env):
    conn = env
    _task(conn, "T-SUB-RESOLVED", assignees=["worker"])
    tasks_service.claim(conn, "T-SUB-RESOLVED", "worker")
    _set_task(conn, "T-SUB-RESOLVED", clarification_status="in_progress")

    with pytest.raises(ConflictError, match="T-SUB-RESOLVED"):
        tasks_service.submit(conn, "T-SUB-RESOLVED", summary="v1", role="worker")

    _set_task(conn, "T-SUB-RESOLVED", clarification_status="skipped")
    submitted = tasks_service.submit(
        conn, "T-SUB-RESOLVED", summary="v1", role="worker")
    assert submitted["status"] == "in_review"


# ---- planning conflict gate on claim --------------------------------------


def test_claim_blocked_while_planner_run_active(env):
    conn = env
    _task(conn, "T-PLAN-ACTIVE", assignees=["worker"], plan_first=True,
          planner="cindy")
    _set_task(conn, "T-PLAN-ACTIVE", clarification_status="confirmed")
    runs_service.create_run(conn, "cindy", "T-PLAN-ACTIVE", stage="planning")

    with pytest.raises(ConflictError, match="planner"):
        tasks_service.claim(conn, "T-PLAN-ACTIVE", "worker")

    assert tasks_service.get(conn, "T-PLAN-ACTIVE")["status"] == "todo"
    assert _working_claim_count(conn, "T-PLAN-ACTIVE") == 0


def test_claim_blocked_while_planning_draft_pending(env):
    conn = env
    _task(conn, "T-DRAFT", assignees=["worker"])
    now = now_iso()
    conn.execute(
        "INSERT INTO board_drafts (id,goal,tree_json,status,created_at,source_task,kind) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_id(), "g", "{}", "pending", now, "T-DRAFT", "workflow"))
    conn.commit()

    with pytest.raises(ConflictError, match="pending planning draft"):
        tasks_service.claim(conn, "T-DRAFT", "worker")

    assert tasks_service.get(conn, "T-DRAFT")["status"] == "todo"


def test_claim_blocked_while_workflow_running(env):
    conn = env
    _task(conn, "T-WF-CLAIM", assignees=["worker"])
    _insert_workflow(conn, "T-WF-CLAIM", "running")

    with pytest.raises(ConflictError, match="running workflow"):
        tasks_service.claim(conn, "T-WF-CLAIM", "worker")

    assert tasks_service.get(conn, "T-WF-CLAIM")["status"] == "todo"
    assert _working_claim_count(conn, "T-WF-CLAIM") == 0


# ---- team / human force-finalize paths ------------------------------------


def test_team_force_finalize_submit_blocked_during_active_clarification(env):
    conn = env
    _task(conn, "T-TEAM-GATE", assignees=["worker", "qa"])
    tasks_service.claim(conn, "T-TEAM-GATE", "worker")
    _set_task(conn, "T-TEAM-GATE", clarification_status="in_progress")

    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        tasks_service.submit(conn, "T-TEAM-GATE", summary="partial", role="worker")
    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        tasks_service.submit(conn, "T-TEAM-GATE", summary="force", role="human")

    task = tasks_service.get(conn, "T-TEAM-GATE")
    assert task["status"] == "in_progress"
    claims = {row["role_slug"]: row["status"] for row in conn.execute(
        "SELECT role_slug, status FROM task_role_claims WHERE task_id=?",
        ("T-TEAM-GATE",))}
    assert claims == {"worker": "working", "qa": "pending"}

    _set_task(conn, "T-TEAM-GATE", clarification_status="skipped")
    finalized = tasks_service.submit(
        conn, "T-TEAM-GATE", summary="force", role="human")
    assert finalized["status"] == "in_review"
    claims = {row["role_slug"]: row["status"] for row in conn.execute(
        "SELECT role_slug, status FROM task_role_claims WHERE task_id=?",
        ("T-TEAM-GATE",))}
    assert claims == {"worker": "submitted", "qa": "submitted"}


def test_human_force_terminate_workflow_blocked_during_active_clarification(env):
    conn = env
    _task(conn, "T-WF-FORCE", assignees=["worker"])
    _set_task(conn, "T-WF-FORCE", status="in_progress",
              clarification_status="in_progress")
    wid = _insert_workflow(conn, "T-WF-FORCE", "running")

    with pytest.raises(ConflictError, match="confirm or skip the intent brief first"):
        tasks_service.submit(
            conn, "T-WF-FORCE", summary="force", role="human",
            force_terminate_workflow=True)

    assert tasks_service.get(conn, "T-WF-FORCE")["status"] == "in_progress"
    assert conn.execute(
        "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()["status"] == "running"


# ---- planner starts normally after confirm/skip ---------------------------


@pytest.mark.parametrize("status", ["confirmed", "skipped"])
def test_start_planner_run_allowed_after_brief_resolved(env, tmp_path, status):
    conn = env
    _task(conn, "T-PLAN-OK", assignees=["worker"], plan_first=True,
          planner="cindy")
    _set_task(conn, "T-PLAN-OK", clarification_status=status)

    run = planning.start_planner_run(
        conn, str(tmp_path / "plan.db"), None, "T-PLAN-OK", "cindy",
        assignees=["worker"])

    assert run["role_slug"] == "cindy"
    assert run["stage"] == "planning"
