"""运行时原生 subagent 的观测（不是 Anvil 任务）。"""
from __future__ import annotations

import pytest

from anvil.db import connect, open_conn
from anvil.services.daemon import DaemonManager
from anvil.util import ConflictError


def _manager(tmp_path):
    conn = connect(str(tmp_path / "sub.db"))
    mgr = DaemonManager(str(tmp_path / "sub.db"), enabled=False)
    return conn, mgr


def test_track_subagent_start_and_result(tmp_path):
    conn, mgr = _manager(tmp_path)
    role = mgr._role("dev")  # noqa: SLF001 —— 单测直接驱动事件解析
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    event = {
        "type": "assistant",
        "message": {"content": [{
            "type": "tool_use", "id": "tu-1", "name": "Task",
            "input": {"subagent_type": "Explore", "description": "搜索调用点",
                      "prompt": "查找所有调用点"},
        }]},
    }
    mgr._track_subagent(role, event)  # noqa: SLF001
    assert role.active_subagents["tu-1"]["subagent_type"] == "Explore"
    active = mgr.status("dev")["active_subagents"][0]
    assert active["description"] == "搜索调用点"
    # #181 contract：active_subagents 只暴露 cycle 字段，不再回吐 legacy slice_key。
    assert "slice_key" not in active
    assert "cycle_key" in active
    row = open_conn(str(tmp_path / "sub.db")).execute(
        "SELECT status, description FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "running"

    result = {
        "type": "user",
        "message": {"content": [{
            "type": "tool_result", "tool_use_id": "tu-1",
            "content": [{"type": "text", "text": "找到 3 处调用"}],
        }]},
    }
    mgr._track_subagent(role, result)  # noqa: SLF001
    assert "tu-1" not in role.active_subagents
    row = open_conn(str(tmp_path / "sub.db")).execute(
        "SELECT status, result_summary FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "completed"
    assert "找到 3 处" in row["result_summary"]
    conn.close()


def test_supports_subagents_reads_db_capability_by_runtime(tmp_path):
    from anvil.services import runtime as runtime_service, subagent_hint

    conn = connect(str(tmp_path / "sub.db"))
    runtime_service.register(
        conn, id="cap", display_name="cap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": True})
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    assert subagent_hint.supports_subagents_for_runtime(conn, "cap") is True
    assert subagent_hint.supports_subagents_for_runtime(conn, "nocap") is False
    assert subagent_hint.supports_subagents_for_runtime(conn, None) is False

    _insert_role_with_runtime(conn, "dev", "cap")
    assert subagent_hint.supports_subagents(
        conn, {"role_slug": "dev", "profile_snapshot": None}) is True
    _insert_role_with_runtime(conn, "dev", "nocap")
    assert subagent_hint.supports_subagents(
        conn, {"role_slug": "dev", "profile_snapshot": None}) is False
    conn.close()


def test_supports_subagents_falls_back_to_yaml_definition(tmp_path):
    from anvil import config
    from anvil.services import subagent_hint

    conn = connect(str(tmp_path / "yaml-cap.db"))
    _insert_role_with_runtime(conn, "dev", "codex-cli")
    assert subagent_hint.supports_subagents_for_runtime(conn, "codex-cli") is False
    assert subagent_hint.supports_subagents_for_role(conn, "dev") is False
    _insert_role_with_runtime(conn, "dev", "claude-code")
    assert subagent_hint.supports_subagents_for_runtime(conn, "claude-code") is True
    assert subagent_hint.supports_subagents_for_role(conn, "dev") is True
    # 未绑定角色回退默认 runtime 的 YAML 能力。
    assert subagent_hint.supports_subagents_for_role(conn, "ghost") is (
        subagent_hint.supports_subagents_for_runtime(conn, config.DEFAULT_RUNTIME))
    conn.close()


def test_step_hinted_reads_workflow_step_flag(tmp_path):
    from anvil.services import subagent_hint
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "hinted.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','审计','todo',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "复核", "role": "auditor",
                   "subagent_hint": True},
                  {"id": "S2", "title": "普通", "role": "auditor"}]})
    assert subagent_hint.step_hinted(
        conn, workflow_id=wf["id"], step_id="S1") is True
    assert subagent_hint.step_hinted(
        conn, workflow_id=wf["id"], step_id="S2") is False
    assert subagent_hint.step_hinted(
        conn, workflow_id=None, step_id="S1") is True
    assert subagent_hint.step_hinted(
        conn, workflow_id=wf["id"], step_id=None) is False
    assert subagent_hint.step_hinted(
        conn, workflow_id=wf["id"], step_id="missing") is False
    conn.close()


def test_live_protocols_reference_subagent_hint_rules():
    from anvil.graph import render

    assert "并行实现" not in render.DELEGATION_PROTOCOL
    assert "subagent_hint" in render.PLANNING_PROTOCOL
    assert "verify/verify2/fix" in render.PLANNING_PROTOCOL
    assert "Roster" in render.REVISION_PROTOCOL
    assert "subagent_hint" in render.REVISION_PROTOCOL


def test_loop_phase_subagent_hint_propagates_to_generated_steps(tmp_path):
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "loop.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','切片','todo',?,?)", (now, now))
    conn.commit()
    loop = {
        "from": "S1",
        "execute": {"role": "dev"},
        "verify": {"role": "auditor", "subagent_hint": True},
        "fix": {"role": "dev"},
        "decide": {"role": "lead"},
    }
    generated = wf_service._dynamic_slice_steps(
        conn, "S1", loop, [{"id": "A", "title": "A", "execute_steps": [{}]}],
        existing_ids=set(), weight="standard")
    by_suffix = {g["id"].split(".")[-1]: g for g in generated}
    assert by_suffix["verify"]["subagent_hint"] == 1
    assert by_suffix["execute"]["subagent_hint"] == 0
    assert by_suffix["decide"]["subagent_hint"] == 0
    conn.close()


def _loop_definition(**hints):
    """最小 plan_slices + loop 定义；hints 以 phase=bool 覆盖 subagent_hint。"""
    loop = {
        "from": "P1",
        "execute": {"role": "developer"},
        "verify": {"role": "tester"},
        "fix": {"role": "developer"},
        "verify2": {"role": "tester"},
        "decide": {"role": "pm"},
    }
    for phase, value in hints.items():
        loop[phase]["subagent_hint"] = value
    return {
        "steps": [
            {"id": "P1", "title": "切片", "role": "pm", "kind": "plan_slices",
             "instructions": "盘点并切片", "acceptance": ["可独立闭环"]},
            {"id": "F1", "title": "报告", "role": "pm", "depends_on": ["P1"],
             "instructions": "汇总", "acceptance": ["报告完整"]},
        ],
        "loop": loop,
    }


def test_agent_loop_draft_requires_explicit_subagent_decision(tmp_path):
    """Cindy 漏写 subagent_hint 时草案必须被拒绝，而不是静默按 false 落库。"""
    from anvil.services import board as board_service
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "require-hint.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','审计','todo',?,?)", (now, now))
    conn.commit()

    with pytest.raises(ConflictError, match="subagent_hint"):
        board_service.create_draft(
            conn, goal="审计", tree=_loop_definition(), created_by="agent:cindy",
            source_task="T1", kind="workflow")

    # 显式写 false 也算完成决策，不会被拒绝。
    draft = board_service.create_draft(
        conn, goal="审计",
        tree=_loop_definition(execute=False, verify=False, fix=False,
                              verify2=False, decide=False),
        created_by="agent:cindy", source_task="T1", kind="workflow")
    assert draft["status"] == "pending"
    assert "subagent_hint" in draft["tree"]["loop"]["verify"]
    conn.close()


def test_runtime_slice_plan_cannot_set_subagent_hint(tmp_path):
    """运行期切片计划不能覆盖 Cindy 的提示编排。"""
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "slice-hint.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','切片','todo',?,?)", (now, now))
    conn.commit()
    loop = {
        "from": "S1",
        "execute": {"role": "dev", "subagent_hint": False},
        "verify": {"role": "auditor", "subagent_hint": True},
        "decide": {"role": "lead", "subagent_hint": False},
    }
    with pytest.raises(ConflictError, match="subagent_hint"):
        wf_service._dynamic_slice_steps(  # noqa: SLF001
            conn, "S1", loop,
            [{"id": "A", "title": "A", "subagent_hint": True}],
            existing_ids=set(), weight="standard")
    conn.close()


def test_non_boolean_subagent_hint_is_rejected(tmp_path):
    """`\"false\"` 这类 JSON 字符串不能按 truthy 当成 true。"""
    from anvil.services import board as board_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "bool-hint.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','审计','todo',?,?)", (now, now))
    conn.commit()
    tree = _loop_definition(execute=False, verify=False, fix=False,
                            verify2=False, decide=False)
    tree["loop"]["verify"]["subagent_hint"] = "false"
    with pytest.raises(ConflictError, match="boolean"):
        board_service.create_draft(
            conn, goal="审计", tree=tree, created_by="agent:cindy",
            source_task="T1", kind="workflow")
    conn.close()


def test_human_loop_draft_may_omit_subagent_decision(tmp_path):
    """人工草案保持兼容：不强制显式 hint（缺省按 false 处理）。"""
    from anvil.services import board as board_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "human-hint.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','审计','todo',?,?)", (now, now))
    conn.commit()
    draft = board_service.create_draft(
        conn, goal="审计", tree=_loop_definition(), created_by="human",
        source_task="T1", kind="workflow")
    assert draft["status"] == "pending"
    conn.close()


def test_supports_subagents_prefers_pinned_snapshot_over_live_runtime(tmp_path):
    from anvil.services import runtime as runtime_service, subagent_hint
    from anvil.util import jdumps, now_iso

    conn = connect(str(tmp_path / "cap.db"))
    runtime_service.register(
        conn, id="cap", display_name="cap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    _insert_role_with_runtime(conn, "dev", "cap")
    conn.execute(
        "INSERT INTO config_snapshots (digest,payload_json,created_at) "
        "VALUES ('snap-1',?,?)",
        (jdumps({"projection": {
            "runtime": {"id": "cap"},
            "runtime_capabilities": {"supports_subagents": True},
        }}), now_iso()))
    conn.commit()

    live = {"role_slug": "dev", "profile_snapshot": None}
    assert subagent_hint.supports_subagents(conn, live) is False
    pinned = {"role_slug": "dev", "profile_snapshot": "snap-1"}
    assert subagent_hint.supports_subagents(conn, pinned) is True
    conn.close()


def test_protocol_survives_task_description_in_projection(tmp_path):
    """协议走 ## 协议 段，不依赖会被 task.description 覆盖的 prompt 正文。"""
    from anvil.graph import render

    target = tmp_path / "CLAUDE.md"
    render.project_instruction(
        target,
        "",
        {"title": "审计", "description": "任务有描述，不能吞掉协议"},
        prompt="普通任务正文",
        protocol=render.DELEGATION_PROTOCOL,
    )
    text = target.read_text(encoding="utf-8")
    assert "## 协议" in text
    assert render.DELEGATION_PROTOCOL in text


def _seed_run(conn, *, run_id="R1", status="running", session="sess-1",
              cycle_key="A"):
    from anvil.util import now_iso
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    # 真实升级后 run 已有 backfill 的 cycle_key；legacy slice_key 仍保留可读。
    conn.execute(
        "INSERT OR REPLACE INTO runs (id,role_slug,task_id,status,native_session_id,"
        "cycle_key,slice_key,step_id,started_at) VALUES (?,?,?,?,?,?,'A','S1',?)",
        (run_id, "dev", "T1", status, session, cycle_key, now))
    conn.commit()


def _tool_use(tool_id="tu-1", name="Task"):
    return {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "id": tool_id, "name": name,
        "input": {"subagent_type": "Explore", "description": "搜索调用点",
                  "prompt": "查找所有调用点"},
    }]}}


def _tool_result(tool_id="tu-1", text="找到 3 处调用"):
    return {"type": "user", "message": {"content": [{
        "type": "tool_result", "tool_use_id": tool_id,
        "content": [{"type": "text", "text": text}],
    }]}}


def test_subagent_records_full_runtime_attribution(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "S1"
    role.proc_generation = 3
    role.session_id = "sess-1"

    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    row = open_conn(str(tmp_path / "sub.db")).execute(
        "SELECT * FROM run_subagents WHERE run_id='R1'").fetchone()
    assert row["subagent_type"] == "Explore"
    assert row["proc_generation"] == 3
    assert row["native_session_id"] == "sess-1"
    assert row["slice_key"] in (None, "")
    assert row["cycle_key"] == "A"
    assert row["step_id"] == "S1"
    conn.close()


def test_subagent_records_prefer_run_cycle_key(tmp_path):
    """子代理记录优先父 run 的 cycle_key，只写 cycle 列。"""
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    conn.execute("UPDATE runs SET cycle_key='cycle-new' WHERE id='R1'")
    conn.commit()

    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "S1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    row = open_conn(str(tmp_path / "sub.db")).execute(
        "SELECT slice_key, cycle_key FROM run_subagents WHERE run_id='R1'").fetchone()
    assert row["cycle_key"] == "cycle-new"
    assert row["slice_key"] in (None, "")
    conn.close()


def test_subagent_app_ignores_legacy_run_slice_key(tmp_path):
    """应用层只读 runs.cycle_key；legacy slice_key 列仍可读但不参与归属。"""
    conn, mgr = _manager(tmp_path)
    _seed_run(conn, cycle_key=None)  # legacy 列 slice_key='A'，cycle_key 为空

    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "S1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    row = open_conn(str(tmp_path / "sub.db")).execute(
        "SELECT slice_key, cycle_key FROM run_subagents WHERE run_id='R1'").fetchone()
    assert row["cycle_key"] in (None, "")
    # legacy DB 列保留可读（回滚/兼容老数据）。
    legacy = conn.execute(
        "SELECT slice_key FROM runs WHERE id='R1'").fetchone()
    assert legacy["slice_key"] == "A"
    conn.close()


def test_turn_end_marks_running_subagent_interrupted(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    mgr._finish_subagents(conn, role, "R1")  # noqa: SLF001

    row = conn.execute(
        "SELECT status, interrupt_reason FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "interrupted"
    assert row["interrupt_reason"] == "turn_ended"
    assert role.active_subagents == {}
    conn.close()


def test_late_tool_result_keeps_interrupted_but_records_result(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001
    mgr._finish_subagents(conn, role, "R1")  # noqa: SLF001

    mgr._track_subagent(role, _tool_result())  # noqa: SLF001 —— 内存已清，走晚到路径

    row = conn.execute(
        "SELECT status, interrupt_reason, result_summary FROM run_subagents "
        "WHERE run_id='R1'").fetchone()
    assert row["status"] == "interrupted"
    assert row["interrupt_reason"] == "turn_ended"
    assert "找到 3 处" in row["result_summary"]
    conn.close()


def test_late_tool_result_completes_still_running_row(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001
    role.active_subagents.clear()  # 模拟内存丢失但 turn 未结束

    mgr._track_subagent(role, _tool_result())  # noqa: SLF001

    row = conn.execute(
        "SELECT status, result_summary FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "completed"
    assert "找到 3 处" in row["result_summary"]
    conn.close()


def test_repeated_tool_use_does_not_reset_terminal_state(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001
    mgr._track_subagent(role, _tool_result())  # noqa: SLF001
    ended = conn.execute(
        "SELECT ended_at FROM run_subagents WHERE run_id='R1'").fetchone()["ended_at"]

    mgr._track_subagent(role, _tool_use())  # noqa: SLF001 —— 重复事件

    row = conn.execute(
        "SELECT status, ended_at, result_summary FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "completed"
    assert row["ended_at"] == ended
    assert "找到 3 处" in row["result_summary"]
    conn.close()


def test_daemon_restart_heals_running_subagents(tmp_path):
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    mgr._heal_subagents()  # noqa: SLF001 —— 进程重启后不存在存活子代理

    row = conn.execute(
        "SELECT status, interrupt_reason FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["status"] == "interrupted"
    assert row["interrupt_reason"] == "daemon_restart"
    conn.close()


def test_subagent_state_is_not_read_by_scheduling_decisions():
    """运行时 subagent 只可观测：调度/工作流/租约/上下文清单不得读取其状态。"""
    import inspect
    from pathlib import Path
    from anvil import scheduler as scheduler_mod
    from anvil.services import context_manifest, leases, workflow

    decision_sources = [
        inspect.getsource(scheduler_mod.Scheduler._awaiting_external_work),
        inspect.getsource(scheduler_mod.Scheduler._nudge_stalled),
        inspect.getsource(scheduler_mod.Scheduler._advance_workflows),
        Path(inspect.getsourcefile(workflow)).read_text(encoding="utf-8"),
        Path(inspect.getsourcefile(leases)).read_text(encoding="utf-8"),
        Path(inspect.getsourcefile(context_manifest)).read_text(encoding="utf-8"),
    ]
    for source in decision_sources:
        assert "run_subagents" not in source
        assert "active_subagents" not in source


def _insert_role_with_runtime(conn, slug: str, runtime_id: str) -> None:
    from anvil.util import now_iso
    now = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        (slug, slug, f"/tmp/{slug}",
         __import__("json").dumps({"runtime": {"id": runtime_id}}), now, now))
    conn.commit()


def test_unsupported_runtime_downgrades_flat_step_hint_with_audit(tmp_path):
    from anvil.services import runtime as runtime_service
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "downgrade-flat.db"))
    now = now_iso()
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    _insert_role_with_runtime(conn, "dev", "nocap")
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','todo',?,?)", (now, now))
    conn.commit()

    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "x", "role": "dev", "subagent_hint": True}]},
        enforce_role_coverage=False)
    step = conn.execute(
        "SELECT subagent_hint FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step["subagent_hint"] == 0
    event = conn.execute(
        "SELECT task_id, payload_json FROM events "
        "WHERE event_type='subagent_hint.downgraded' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert event is not None and "nocap" in event["payload_json"]
    assert event["task_id"] == "T1"  # 降级审计保留 task 上下文
    conn.close()


def test_unsupported_runtime_downgrades_loop_phases(tmp_path):
    from anvil.services import runtime as runtime_service
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "downgrade-loop.db"))
    now = now_iso()
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    for slug in ("dev", "auditor", "lead"):
        _insert_role_with_runtime(conn, slug, "nocap")
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','切片','todo',?,?)", (now, now))
    conn.commit()

    definition = {
        "steps": [{"id": "P1", "title": "切片", "role": "lead",
                   "kind": "plan_slices", "instructions": "切",
                   "acceptance": ["可闭环"]}],
        "loop": {
            "from": "P1",
            "execute": {"role": "dev", "subagent_hint": True},
            "verify": {"role": "auditor", "subagent_hint": True},
            "decide": {"role": "lead", "subagent_hint": True},
        },
    }
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_role_coverage=False)
    stored_loop = wf["definition"]["loop"]
    for phase in ("execute", "verify", "decide"):
        assert stored_loop[phase]["subagent_hint"] is False, phase

    generated = wf_service._dynamic_slice_steps(
        conn, "P1", stored_loop, [{"id": "A", "title": "A"}],
        existing_ids=set(), weight="standard")
    assert all(g["subagent_hint"] == 0 for g in generated)

    count = conn.execute(
        "SELECT COUNT(*) AS n FROM events "
        "WHERE event_type='subagent_hint.downgraded'").fetchone()["n"]
    assert count >= 3
    conn.close()


def test_supported_runtime_keeps_hint(tmp_path):
    from anvil.services import runtime as runtime_service
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "keep-hint.db"))
    now = now_iso()
    runtime_service.register(
        conn, id="cap", display_name="cap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": True})
    _insert_role_with_runtime(conn, "dev", "cap")
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','todo',?,?)", (now, now))
    conn.commit()

    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "x", "role": "dev", "subagent_hint": True}]},
        enforce_role_coverage=False)
    step = conn.execute(
        "SELECT subagent_hint FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step["subagent_hint"] == 1
    assert conn.execute(
        "SELECT 1 FROM events WHERE event_type='subagent_hint.downgraded'"
    ).fetchone() is None
    conn.close()


def test_planner_roster_exposes_subagent_capability(tmp_path):
    from anvil.services import planning
    from anvil.services import runtime as runtime_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "roster.db"))
    now = now_iso()
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    _insert_role_with_runtime(conn, "dev", "nocap")
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','todo',?,?)", (now, now))
    conn.execute("INSERT INTO task_assignees (task_id, role_slug, joined_at) "
                 "VALUES ('T1','dev',?)", (now,))
    conn.commit()

    roster = planning.build_roster(conn, "T1", ["dev"])
    assert roster[0]["runtime"]["supports_subagents"] is False
    text = planning.render_roster(conn, "T1", roster)
    assert "不支持 subagent" in text
    conn.close()


def test_planner_roster_uses_yaml_capability_when_runtime_not_registered(tmp_path):
    """DB 未登记 runtime 时规划期能力判断回退到打包 YAML 定义。"""
    from anvil.services import planning

    conn = connect(str(tmp_path / "roster-yaml.db"))
    _insert_role_with_runtime(conn, "dev", "codex-cli")
    roster = planning.build_roster(conn, "T1", ["dev"])
    assert roster[0]["runtime"]["supports_subagents"] is False
    _insert_role_with_runtime(conn, "dev", "claude-code")
    roster = planning.build_roster(conn, "T1", ["dev"])
    assert roster[0]["runtime"]["supports_subagents"] is True
    conn.close()


def test_workflow_definition_uses_yaml_capability_when_runtime_not_registered(tmp_path):
    """定义层能力门：DB 无记录时按打包 YAML 的 supports_subagents 降级/保留。"""
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "yaml-hint.db"))
    now = now_iso()
    _insert_role_with_runtime(conn, "dev", "codex-cli")
    for task_id in ("T1", "T2"):
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,'t','todo',?,?)", (task_id, now, now))
    conn.commit()

    codex_wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "x", "role": "dev", "subagent_hint": True}]},
        enforce_role_coverage=False)
    row = conn.execute(
        "SELECT subagent_hint FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (codex_wf["id"],)).fetchone()
    assert row["subagent_hint"] == 0

    _insert_role_with_runtime(conn, "dev", "claude-code")
    claude_wf = wf_service.create_workflow(conn, "T2", {"steps": [{
        "id": "S1", "title": "x", "role": "dev", "subagent_hint": True}]},
        enforce_role_coverage=False)
    row = conn.execute(
        "SELECT subagent_hint FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (claude_wf["id"],)).fetchone()
    assert row["subagent_hint"] == 1
    conn.close()


def test_revision_steps_downgrade_unsupported_hint(tmp_path):
    from anvil.services import runtime as runtime_service
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "revision-hint.db"))
    now = now_iso()
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    _insert_role_with_runtime(conn, "dev", "nocap")
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','todo',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "x", "role": "dev"}]},
        enforce_role_coverage=False)

    wf_service._insert_revision_steps(conn, wf["id"], [{
        "id": "R1", "title": "新增", "role": "dev", "subagent_hint": True,
        "depends_on": [], "acceptance": [], "kind": "task",
    }], now)
    conn.commit()

    row = conn.execute(
        "SELECT subagent_hint FROM workflow_steps WHERE workflow_id=? AND step_id='R1'",
        (wf["id"],)).fetchone()
    assert row["subagent_hint"] == 0
    assert conn.execute(
        "SELECT 1 FROM events WHERE event_type='subagent_hint.downgraded' "
        "AND workflow_id=?", (wf["id"],)).fetchone() is not None
    conn.close()


def test_replayed_tool_use_does_not_reenter_active_after_terminal(tmp_path):
    """DB 已是终态时，重复/重放 tool_use 不能再塞回内存 active。"""
    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001
    mgr._track_subagent(role, _tool_result())  # noqa: SLF001
    role.active_subagents.clear()  # 模拟内存丢失/重放

    mgr._track_subagent(role, _tool_use())  # noqa: SLF001

    assert "tu-1" not in role.active_subagents
    row = conn.execute(
        "SELECT status FROM run_subagents WHERE run_id='R1'").fetchone()
    assert row["status"] == "completed"
    conn.close()


def test_subagent_summary_contract_passes_short_output():
    """≤2K token 的摘要 + 指针原样保留。"""
    from anvil.services import subagent_tracker

    text = ('{"question":"q","conclusion":"短结论",'
            '"evidence":[{"file":"a.py","line":3}]}')
    assert subagent_tracker.enforce_subagent_summary(text) == text
    assert subagent_tracker.SUBAGENT_SUMMARY_MAX_TOKENS == 2000


def test_subagent_summary_contract_truncates_and_hints_file():
    """超限输出被截断到 2K token，并提示写文件后回传指针。"""
    from anvil.services import subagent_tracker

    text = "结论" * 3000  # 中文约 1 token/字，明显超过 2K token。
    out = subagent_tracker.enforce_subagent_summary(text)

    hint = subagent_tracker.SUBAGENT_SUMMARY_TRUNCATION_HINT
    assert hint in out
    assert "2K token" in hint and "文件" in hint
    body = out.split(hint, 1)[0]
    assert body
    assert (
        subagent_tracker.estimate_text_tokens(body)
        <= subagent_tracker.SUBAGENT_SUMMARY_MAX_TOKENS
    )
    assert len(out) < len(text)


def test_tracker_stores_bounded_contract_summary(tmp_path):
    """既有 subagent 结果落库路径也执行契约裁剪，而不是只截 1200 字符。"""
    from anvil.services import subagent_tracker

    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    mgr._track_subagent(role, _tool_use())  # noqa: SLF001
    mgr._track_subagent(  # noqa: SLF001
        role, _tool_result(text="证据" * 5000))

    stored = conn.execute(
        "SELECT result_summary FROM run_subagents WHERE run_id='R1'"
    ).fetchone()["result_summary"]
    assert subagent_tracker.SUBAGENT_SUMMARY_TRUNCATION_HINT in stored
    body = stored.split(subagent_tracker.SUBAGENT_SUMMARY_TRUNCATION_HINT, 1)[0]
    assert (
        subagent_tracker.estimate_text_tokens(body)
        <= subagent_tracker.SUBAGENT_SUMMARY_MAX_TOKENS
    )
    conn.close()


def test_late_result_requires_matching_generation_and_session(tmp_path):
    """旧会话/旧进程的迟到 tool_result 不能污染新记录。"""
    from anvil.util import now_iso

    conn, mgr = _manager(tmp_path)
    _seed_run(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO run_subagents (id,run_id,role_slug,task_id,tool_use_id,"
        "status,started_at,updated_at,proc_generation,native_session_id) "
        "VALUES ('S-LATE','R1','dev','T1','tu-late','running',?,?,1,'sess-old')",
        (now, now))
    conn.commit()

    mgr._late_subagent_result(  # noqa: SLF001
        "R1", "tu-late", "旧会话结果", generation=2, session_id="sess-new")
    row = conn.execute(
        "SELECT status, result_summary FROM run_subagents WHERE id='S-LATE'"
    ).fetchone()
    assert row["status"] == "running"
    assert row["result_summary"] is None

    mgr._late_subagent_result(  # noqa: SLF001
        "R1", "tu-late", "匹配结果", generation=1, session_id="sess-old")
    row = conn.execute(
        "SELECT status, result_summary FROM run_subagents WHERE id='S-LATE'"
    ).fetchone()
    assert row["status"] == "completed"
    assert "匹配结果" in row["result_summary"]
    conn.close()


# ---- #372: the hint must reach the role on the default wake path ----------


def _hint_env(tmp_path):
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "hint-wake.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','调查','调查 answers.py','in_progress',?,?)",
        (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "hinted", "role": "dev",
         "acceptance": ["给出结论"], "subagent_hint": True},
        {"id": "S2", "title": "plain", "role": "dev",
         "acceptance": ["给出结论"]},
    ]})
    for run_id, step_id in (("R1", "S1"), ("R2", "S2")):
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,"
            " stage,started_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, "dev", "T1", "running", wf["id"], step_id, "work",
             now))
    conn.commit()
    return conn, wf["id"]


def _wake_packet(conn, run_id, step_id):
    from anvil.services import context_assembler

    return context_assembler.build_wake_packet(
        conn, run_id=run_id, role="dev", task_id="T1", stage="step",
        warm=False, slice_key=step_id, slice_id=step_id)


def test_attachment_probe_tolerates_non_dict_stream_messages():
    from anvil.services.daemon_common import _attachment_chars

    assert _attachment_chars({"message": "plain text"}) == 0
    assert _attachment_chars({"message": {"content": "text"}}) == 0


def test_tracker_tolerates_non_dict_stream_messages(tmp_path):
    """A user/text event must not crash the reader thread."""
    conn, mgr = _manager(tmp_path)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    mgr._track_subagent(role, {"type": "user", "message": "plain text"})
    mgr._track_subagent(role, {"type": "user", "message": {"content": "text"}})
    assert role.active_subagents == {}
    conn.close()


def test_default_wake_packet_carries_the_subagent_hint(tmp_path):
    conn, _ = _hint_env(tmp_path)
    text = _wake_packet(conn, "R1", "S1").render()
    assert "子代理调查提示（只读）" in text
    assert "只读调查" in text
    # The hint is advisory and never carries raw subagent output.
    assert "不复用原始输出" in text
    conn.close()


def test_default_wake_packet_omits_the_hint_for_plain_steps(tmp_path):
    conn, _ = _hint_env(tmp_path)
    assert "子代理调查提示" not in _wake_packet(conn, "R2", "S2").render()
    conn.close()


def test_hint_is_omitted_when_the_runtime_lacks_subagents(tmp_path):
    from anvil.services import runtime as runtime_service
    from anvil.util import now_iso

    conn, _ = _hint_env(tmp_path)
    now = now_iso()
    runtime_service.register(
        conn, id="nocap", display_name="nocap", executable_path="/bin/true",
        status="ready", capabilities={"supports_subagents": False})
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("dev", "dev", str(tmp_path / "dev"),
         '{"runtime": {"id": "nocap"}}', now, now))
    conn.commit()
    assert "子代理调查提示" not in _wake_packet(conn, "R1", "S1").render()
    conn.close()


def test_hint_is_omitted_for_the_codex_runtime(tmp_path):
    """Codex exec has no native subagents today: the capability gate must hold.

    The packaged codex-cli definition declares ``supports_subagents: false``.
    If Codex gains native delegation, flip that capability and teach
    ``runtime_process``/``subagent_tracker`` its event shape; the hint then
    follows automatically.
    """
    from anvil.util import now_iso

    conn, _ = _hint_env(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("dev", "dev", str(tmp_path / "dev"),
         '{"runtime": {"id": "codex-cli"}}', now, now))
    conn.commit()
    assert "子代理调查提示" not in _wake_packet(conn, "R1", "S1").render()
    conn.close()


@pytest.mark.parametrize("run_id,step_id,runtime_id,expect_hint", [
    ("R1", "S1", "cap", True),
    ("R2", "S2", "cap", False),
    ("R1", "S1", "nocap", False),
    ("R2", "S2", "nocap", False),
])
def test_default_wake_packet_hint_matrix(
        tmp_path, run_id, step_id, runtime_id, expect_hint):
    """默认冷包：hinted/unhinted × capable/incapable 的只读提示矩阵。"""
    from anvil.services import runtime as runtime_service

    conn, _ = _hint_env(tmp_path)
    runtime_service.register(
        conn, id=runtime_id, display_name=runtime_id,
        executable_path="/bin/true", status="ready",
        capabilities={"supports_subagents": runtime_id == "cap"})
    _insert_role_with_runtime(conn, "dev", runtime_id)
    text = _wake_packet(conn, run_id, step_id).render()
    assert ("子代理调查提示（只读）" in text) is expect_hint
    conn.close()


def test_failed_launch_is_not_a_completed_subagent(tmp_path):
    conn, mgr = _manager(tmp_path)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    start = _tool_use()
    start["message"]["content"][0]["input"]["run_in_background"] = True
    error = _tool_result(text="launch failed")
    error["message"]["content"][0]["is_error"] = True
    for event in (start, error):
        role.background_wait.observe("R1", 0, event)
        mgr._track_subagent(role, event)
    row = conn.execute("SELECT status, result_summary FROM run_subagents "
                       "WHERE run_id='R1' AND tool_use_id='tu-1'").fetchone()
    assert tuple(row) == ("interrupted", "launch failed")
    assert not role.background_wait.owner(0)
    conn.close()
