"""服务端角色状态推导：与前端 roleStatus.taskRoleState 的状态优先级对齐。"""
from __future__ import annotations

from anvil.services.role_state import derive_task_role_state


def _state(**overrides):
    base = dict(
        task_status="in_progress",
        claim_status=None,
        workflow_status="running",
        steps=[],
        role="dev",
        slice_key=None,
        run_status=None,
        return_pending=False,
        runtime={"alive": False, "status": "dead", "queue": []},
        related_task_ids={"T1"},
        has_context=False,
    )
    base.update(overrides)
    return derive_task_role_state(**base)["state"]


def test_working_here_wins():
    assert _state(
        runtime={"alive": True, "status": "busy", "current_task_id": "T1", "queue": []},
    ) == "working"


def test_task_closed_and_done():
    assert _state(task_status="closed") == "closed"
    assert _state(task_status="done") == "done"


def test_failed_and_rework():
    assert _state(run_status="failed") == "failed"
    assert _state(steps=[{"role_slug": "dev", "step_id": "S1", "status": "rejected"}]) == "rework"


def test_rework_exhausted_waits_for_human_not_failed():
    """重做耗尽是人工决策点，不是 agent 执行失败。"""
    assert _state(steps=[{
        "role_slug": "dev", "step_id": "S7", "status": "failed",
        "failure_reason": "rework_exhausted",
    }]) == "waiting_human"


def test_queued_before_retry_and_waiting_human():
    runtime = {"alive": True, "status": "idle", "queue": [{"task_id": "T1"}]}
    assert _state(runtime=runtime) == "queued"
    assert _state(steps=[{"role_slug": "dev", "step_id": "S1", "status": "pending",
                          "recovery_count": 1}]) == "retry"
    assert _state(task_status="in_review") == "waiting_human"
    assert _state(run_status="submitted") == "waiting_human"


def test_all_done_via_claim_or_steps():
    assert _state(claim_status="approved") == "done"
    assert _state(steps=[{"role_slug": "dev", "step_id": "S1", "status": "approved"}]) == "done"


def test_busy_elsewhere_released_return_pending_idle_todo():
    elsewhere = {"alive": True, "status": "busy", "current_task_id": "T2", "queue": []}
    assert _state(runtime=elsewhere) == "not_involved"
    assert _state(claim_status="released") == "released"
    assert _state(return_pending=True) == "return_pending"
    assert _state(has_context=True) == "idle"
    assert _state(claim_status="pending") == "todo"


def test_slice_filter_only_counts_selected_slice():
    steps = [
        {"role_slug": "dev", "step_id": "S1.a.execute", "status": "running",
         "cycle_key": "a"},
        {"role_slug": "dev", "step_id": "S1.b.execute", "status": "pending",
         "cycle_key": "b"},
    ]
    # slice a 有 running 步骤但无 runtime 忙碌证据 → 不误判 working；
    # slice b 的 pending 只在选中 b 时影响状态。
    assert _state(steps=steps, slice_key="a") == "not_involved"
    assert _state(steps=steps, slice_key="b") == "todo"


class _Mgr:
    enabled = True

    def __init__(self, status):
        self._status = status

    def status(self, role):
        return self._status


def test_task_role_states_loader_uses_runtime_and_claim(tmp_path):
    from anvil.db import connect
    from anvil.services import role_state as role_state_service
    from anvil.services import tasks as tasks_service

    conn = connect(str(tmp_path / "s.db"))
    try:
        from anvil.services import roles as roles_service
        roles_service.create(conn, slug="dev", display_name="dev", definition={})
        task = tasks_service.create(
            conn, title="T", assignee="dev", assignees=["dev"])
        conn.execute(
            "UPDATE task_role_claims SET status='working' WHERE task_id=?",
            (task["id"],))
        conn.commit()
        mgr = _Mgr({
            "alive": True, "status": "busy", "current_task_id": task["id"],
            "current_run_id": None, "current_step_id": None,
            "context_task_id": task["id"], "context_slice_key": None,
            "context_key": task["id"], "queue": [],
        })
        rows = role_state_service.task_role_states(conn, task["id"], mgr)
        row = next(r for r in rows if r["role_slug"] == "dev")
        assert row["state"] == "working"
        assert row["working_here"] is True
    finally:
        conn.close()


def test_task_role_states_prefers_step_run_over_later_failed_mention(tmp_path):
    """步骤状态是权威：后来的 mention run 失败不能让已 approved 的角色显示失败。"""
    from anvil.db import connect
    from anvil.services import role_state as role_state_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as workflow_service

    conn = connect(str(tmp_path / "s2.db"))
    try:
        from anvil.services import roles as roles_service
        roles_service.create(conn, slug="dev", display_name="dev", definition={})
        task = tasks_service.create(
            conn, title="T", assignee="dev", assignees=["dev"])
        wf = workflow_service.create_workflow(
            conn, task["id"], {"steps": [{"id": "S1", "title": "x", "role": "dev"}]})
        conn.execute(
            "UPDATE workflow_steps SET status='approved', run_id='R-STEP' "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-STEP','dev',?,'completed','2026-01-01T00:00:00+00:00')",
            (task["id"],))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "failure_class) VALUES ('R-MENTION','dev',?,'failed',"
            "'2026-01-02T00:00:00+00:00','agent_exit_143')", (task["id"],))
        conn.commit()

        rows = role_state_service.task_role_states(conn, task["id"], None)
        row = next(r for r in rows if r["role_slug"] == "dev")
        assert row["state"] == "done"
    finally:
        conn.close()


def test_task_role_states_ignores_failed_reply_when_task_slot_comes_first(tmp_path):
    """Task-level reply context must not hide cycle-bound step runs."""
    from anvil.db import connect
    from anvil.services import role_state as role_state_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as workflow_service

    conn = connect(str(tmp_path / "s3.db"))
    try:
        from anvil.services import roles as roles_service
        roles_service.create(conn, slug="dev", display_name="dev", definition={})
        task = tasks_service.create(
            conn, title="T", assignee="dev", assignees=["dev"])
        wf = workflow_service.create_workflow(
            conn, task["id"], {"steps": [{"id": "S1", "title": "x", "role": "dev"}]})
        conn.execute(
            "UPDATE workflow_steps SET status='approved', run_id='R-STEP', "
            "cycle_key='S1' WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "workflow_id, step_id, cycle_key) VALUES "
            "('R-STEP','dev',?,'completed','2026-01-01T00:00:00+00:00',?,?,?)",
            (task["id"], wf["id"], "S1", "S1"))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "failure_class) VALUES ('R-REPLY','dev',?,'failed',"
            "'2026-01-02T00:00:00+00:00','context_input_missing')", (task["id"],))
        # Task-level reply slot is inserted first (as in the live daemon).
        for task_key, slice_key, slice_id, cycle_key, stage, session_id in (
            (task["id"], None, None, None, "reply", ""),
            (f"{task['id']}::slice::S1", "S1", "S1", "S1", "work", "sess-1"),
        ):
            conn.execute(
                "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
                "slice_key, slice_id, cycle_key, stage, session_id, status, "
                "created_at, updated_at) VALUES "
                "('dev',?,?,?,?,?,?,?,'idle','2026-01-01T00:00:00+00:00',"
                "'2026-01-01T00:00:00+00:00')",
                (task_key, task["id"], slice_key, slice_id, cycle_key,
                 stage, session_id))
        conn.commit()

        rows = role_state_service.task_role_states(conn, task["id"], None)
        row = next(r for r in rows if r["role_slug"] == "dev")
        assert row["state"] == "done", row
    finally:
        conn.close()


def _derive(**overrides):
    base = dict(
        task_status="in_progress",
        claim_status=None,
        workflow_status="running",
        steps=[],
        role="dev",
        slice_key=None,
        run_status=None,
        return_pending=False,
        runtime={"alive": False, "status": "dead", "queue": []},
        related_task_ids={"T1"},
        has_context=False,
    )
    base.update(overrides)
    return derive_task_role_state(**base)


_CYCLE_STEPS = [
    {"role_slug": "dev", "step_id": "A.execute", "cycle_key": "A",
     "status": "running"},
    {"role_slug": "dev", "step_id": "B.execute", "cycle_key": "B",
     "status": "pending"},
]


def _busy_cycle_runtime(cycle="A", step="A.execute"):
    return {
        "alive": True, "status": "busy", "current_task_id": "T1",
        "current_run_id": "R-A", "current_step_id": step,
        "current_cycle_key": cycle, "context_task_id": "T1",
        "context_cycle_key": cycle, "context_key": "T1::slice::A.execute",
        "queue": [],
    }


def test_focus_cycle_a_is_working_cycle_b_is_busy_other_cycle():
    runtime = _busy_cycle_runtime()
    focused_a = _derive(
        steps=_CYCLE_STEPS, slice_key="A", focus_cycle_key="A",
        runtime=runtime)
    assert focused_a["state"] == "working"
    assert focused_a["working_here"] is True
    assert focused_a["busy_other_cycle"] is False
    assert focused_a["working_cycle_key"] == "A"
    assert focused_a["working_step_id"] == "A.execute"

    focused_b = _derive(
        steps=_CYCLE_STEPS, slice_key="B", focus_cycle_key="B",
        runtime=runtime)
    assert focused_b["state"] == "busy_other_cycle"
    assert focused_b["working_here"] is False
    assert focused_b["busy_other_cycle"] is True
    assert focused_b["working_cycle_key"] == "A"
    assert focused_b["working_step_id"] == "A.execute"


def test_default_task_level_state_remains_working_with_working_cycle():
    derived = _derive(steps=_CYCLE_STEPS, runtime=_busy_cycle_runtime())
    assert derived["state"] == "working"
    assert derived["busy_other_cycle"] is False
    assert derived["working_cycle_key"] == "A"
    assert derived["working_step_id"] == "A.execute"


def test_busy_runtime_raw_slice_key_field_maps_to_cycle():
    runtime = _busy_cycle_runtime(cycle=None)
    runtime.pop("current_cycle_key")
    runtime.pop("context_cycle_key")
    runtime["current_slice_key"] = "A"
    runtime["context_slice_key"] = "A"
    focused_b = _derive(
        steps=_CYCLE_STEPS, slice_key="B", focus_cycle_key="B",
        runtime=runtime)
    assert focused_b["state"] == "busy_other_cycle"
    assert focused_b["working_cycle_key"] == "A"


def test_focus_on_slice_matches_runtime_slice():
    runtime = _busy_cycle_runtime()
    focused = _derive(
        steps=_CYCLE_STEPS, slice_key="A", slice_id="A.execute",
        focus_cycle_key="A", focus_slice_id="A.execute", runtime=runtime)
    assert focused["state"] == "working"
    other = _derive(
        steps=_CYCLE_STEPS, slice_key="B", slice_id="B.execute",
        focus_cycle_key="B", focus_slice_id="B.execute", runtime=runtime)
    assert other["state"] == "busy_other_cycle"
    assert other["busy_other_cycle"] is True


def test_focus_with_other_task_busy_stays_busy_elsewhere():
    runtime = {
        "alive": True, "status": "busy", "current_task_id": "T2",
        "current_cycle_key": "A", "queue": [],
    }
    derived = _derive(
        steps=_CYCLE_STEPS, slice_key="B", focus_cycle_key="B",
        runtime=runtime)
    assert derived["state"] == "not_involved"
    assert derived["busy_elsewhere"] is True
    assert derived["busy_other_cycle"] is False


def test_focus_without_runtime_occupancy_is_todo_or_not_involved():
    runtime = {"alive": False, "status": "dead", "queue": []}
    focused_b = _derive(
        steps=_CYCLE_STEPS, slice_key="B", focus_cycle_key="B",
        runtime=runtime)
    assert focused_b["state"] == "todo"
    assert focused_b["working_here"] is False
    assert focused_b["busy_other_cycle"] is False

    focused_a = _derive(
        steps=_CYCLE_STEPS, slice_key="A", focus_cycle_key="A",
        runtime=runtime)
    assert focused_a["state"] == "not_involved"
    assert focused_a["working_here"] is False

    focused_missing = _derive(
        steps=_CYCLE_STEPS, slice_key="C", focus_cycle_key="C",
        runtime=runtime)
    assert focused_missing["state"] == "not_involved"


def _two_cycle_workflow(conn, tid, role):
    from anvil.services import workflow as workflow_service
    return workflow_service.create_workflow(conn, tid, {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": {"implement": role, "verify": role},
                "cycles": [
                    {"key": "A", "title": "A 迭代",
                     "delivers": ["A"], "acceptance": ["A"]},
                    {"key": "B", "title": "B 迭代",
                     "delivers": ["B"], "acceptance": ["B"]},
                ],
                "body": [
                    {"id": "implement", "role": role},
                    {"id": "verify", "role": role},
                ],
                "concurrency": "parallel",
            },
        }],
    })


def test_task_role_states_loader_focuses_cycle(tmp_path):
    from anvil.db import connect
    from anvil.services import role_state as role_state_service
    from anvil.services import roles as roles_service
    from anvil.services import tasks as tasks_service

    conn = connect(str(tmp_path / "s-focus.db"))
    try:
        roles_service.create(conn, slug="dev", display_name="dev", definition={})
        task = tasks_service.create(
            conn, title="T", assignee="dev", assignees=["dev"])
        wf = _two_cycle_workflow(conn, task["id"], "dev")
        steps = [dict(r) for r in conn.execute(
            "SELECT step_id, cycle_key FROM workflow_steps WHERE workflow_id=?",
            (wf["id"],)).fetchall()]
        step_a = next(s["step_id"] for s in steps if s["cycle_key"] == "A")
        step_b = next(s["step_id"] for s in steps if s["cycle_key"] == "B")
        conn.execute(
            "UPDATE workflow_steps SET status='running' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_a))
        conn.execute(
            "UPDATE workflow_steps SET status='pending' WHERE workflow_id=? "
            "AND step_id=?", (wf["id"], step_b))
        conn.commit()
        mgr = _Mgr({
            "alive": True, "status": "busy", "current_task_id": task["id"],
            "current_run_id": None, "current_step_id": step_a,
            "current_cycle_key": "A", "context_task_id": task["id"],
            "context_slice_key": "A", "context_key": task["id"],
            "queue": [],
        })

        default_row = next(
            r for r in role_state_service.task_role_states(
                conn, task["id"], mgr) if r["role_slug"] == "dev")
        assert default_row["state"] == "working"
        assert default_row["busy_other_cycle"] is False
        assert default_row["working_cycle_key"] == "A"
        assert default_row["working_step_id"] == step_a

        focused_a = next(
            r for r in role_state_service.task_role_states(
                conn, task["id"], mgr, cycle_key="A")
            if r["role_slug"] == "dev")
        assert focused_a["state"] == "working"

        focused_b = next(
            r for r in role_state_service.task_role_states(
                conn, task["id"], mgr, cycle_key="B")
            if r["role_slug"] == "dev")
        assert focused_b["state"] == "busy_other_cycle"
        assert focused_b["busy_other_cycle"] is True
        assert focused_b["working_cycle_key"] == "A"
        assert focused_b["working_step_id"] == step_a
        assert focused_b["current_cycle_key"] == "A"
        assert focused_b["working_here"] is False

        focused_slice = next(
            r for r in role_state_service.task_role_states(
                conn, task["id"], mgr, slice_id=step_b)
            if r["role_slug"] == "dev")
        assert focused_slice["state"] == "busy_other_cycle"
    finally:
        conn.close()
