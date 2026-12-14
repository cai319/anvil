"""切片上下文：context key、DB 迁移、静态切片 key 与 CIC 隔离。"""
from __future__ import annotations

import pytest

from anvil import config
from anvil import db as db_module
from anvil.db import connect
from anvil.services import daemon as daemon_service
from anvil.services import daemon_common
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import jdumps, jloads, now_iso

pytest.importorskip("anvil.graph")


def test_context_key_roundtrip():
    assert daemon_service.context_key(None) == "__global__"
    assert daemon_service.context_key("T1") == "T1"
    assert daemon_service.context_key("T1", "A") == "T1::slice::A"
    assert daemon_service.context_parts("T1::slice::A") == ("T1", "A")
    assert daemon_service.context_parts("T1") == ("T1", None)
    assert daemon_service.context_parts("__global__") == (None, None)
    assert daemon_service.task_id_of("T1::slice::A") == "T1"
    assert daemon_service.slice_key_of("T1::slice::A") == "A"
    assert daemon_service.slice_key_of("T1") is None


def test_context_key_stage_is_additive_and_roundtrips():
    """旧键解析完全不变；stage 是新可选维度，可与 task/slice 并存。"""
    # 旧键：逐项与 test_context_key_roundtrip 一致。
    assert daemon_service.context_key(None) == "__global__"
    assert daemon_service.context_key("T1") == "T1"
    assert daemon_service.context_key("T1", "A") == "T1::slice::A"
    assert daemon_service.context_key("T1", "A", stage=None) == "T1::slice::A"
    assert daemon_service.context_parts("T1") == ("T1", None)
    assert daemon_service.context_parts("T1::slice::A") == ("T1", "A")
    assert daemon_service.context_parts("__global__") == (None, None)
    assert daemon_service.context_parts_full("T1") == ("T1", None, None)
    assert daemon_service.context_parts_full("T1::slice::A") == ("T1", "A", None)
    assert daemon_service.context_parts_full("__global__") == (None, None, None)
    assert daemon_service.stage_of("T1::slice::A") is None

    # slice + stage：写入后可完整解析回来。
    key = daemon_service.context_key("T1", "A", stage="verify")
    assert key == "T1::slice::A::stage::verify"
    assert daemon_service.context_parts_full(key) == ("T1", "A", "verify")
    # 兼容的两元解析仍只返回 task/slice，stage 不污染 slice。
    assert daemon_service.context_parts(key) == ("T1", "A")
    assert daemon_service.task_id_of(key) == "T1"
    assert daemon_service.slice_key_of(key) == "A"
    assert daemon_service.stage_of(key) == "verify"

    # task + stage（无 slice）。
    task_stage = daemon_service.context_key("T1", stage="decide")
    assert task_stage == "T1::stage::decide"
    assert daemon_service.context_parts_full(task_stage) == ("T1", None, "decide")
    assert daemon_service.context_parts(task_stage) == ("T1", None)


def test_global_stage_resolves_to_an_independent_slot():
    """#364: a staged no-task slot is its own address; no stage stays legacy."""
    # No stage: byte-identical to the months-old shared global key.
    assert daemon_service.context_key(None) == "__global__"
    assert daemon_service.context_parts_full("__global__") == (None, None, None)

    # A stage on a no-task slot resolves to __global__::stage::<stage>.
    aux = daemon_service.context_key(None, stage="aux:run-1")
    assert aux == "__global__::stage::aux:run-1"
    other = daemon_service.context_key(None, stage="aux:run-2")
    assert aux != other != daemon_service.context_key(None)
    assert daemon_service.context_parts_full(aux) == (None, None, "aux:run-1")
    assert daemon_service.task_id_of(aux) is None
    assert daemon_service.slice_key_of(aux) is None
    assert daemon_service.stage_of(aux) == "aux:run-1"
    # A blank stage is still the legacy global slot.
    assert daemon_service.context_key(None, stage="  ") == "__global__"


def test_aux_run_allocates_fresh_slot_and_audit(tmp_path, monkeypatch):
    """#364: a taskless aux run gets its own aux:<run_id> stage + audit."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "aux.db"))
    try:
        first = runs_service.create_run(
            conn, "qa", None, prompt="daily review",
            completion_policy="turn", aux_context=True)
        second = runs_service.create_run(
            conn, "qa", None, prompt="reminder",
            completion_policy="turn", aux_context=True)

        assert first["stage"] == f"aux:{first['id']}"
        assert second["stage"] == f"aux:{second['id']}"
        assert first["stage"] != second["stage"]
        # The stored stage resolves to the independent no-task slot.
        assert daemon_service.context_key(
            None, stage=first["stage"]) == (
                f"__global__::stage::aux:{first['id']}")
        # A one-shot aux run is turn-scoped, not a task run waiting for submit.
        assert runs_service.completes_on_turn_end(first) is True

        audits = conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='context.aux_slot_allocated' ORDER BY id").fetchall()
        assert len(audits) == 2
        payload = jloads(audits[0]["payload_json"], {})
        assert payload["run_id"] == first["id"]
        assert payload["stage"] == first["stage"]
        assert payload["scope"] == "aux"
    finally:
        conn.close()


def test_aux_fresh_context_flag_rolls_back_to_global(tmp_path, monkeypatch):
    """#364 rollback: with the flag off an aux caller keeps the legacy slot."""
    monkeypatch.setattr(config, "AUX_FRESH_CONTEXT", False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "aux-off.db"))
    try:
        run = runs_service.create_run(
            conn, "qa", None, prompt="daily review",
            completion_policy="turn", aux_context=True)
        assert run["stage"] is None
        assert daemon_service.context_key(
            None, stage=run["stage"]) == "__global__"
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM audit "
            "WHERE action='context.aux_slot_allocated'").fetchone()["n"] == 0
    finally:
        conn.close()


def test_rsi_reflection_never_uses_aux_slot(tmp_path, monkeypatch):
    """RSI reflection owns __rsi_reflect__ and is not an aux caller."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "rsi.db"))
    try:
        run = runs_service.create_run(
            conn, "qa", None, origin="rsi_reflect")
        assert run["stage"] is None
        assert daemon_service.context_key(
            str(run.get("task_id")), origin="rsi_reflect") == (
                daemon_common.RSI_REFLECT_TASK_KEY)
    finally:
        conn.close()


def test_stage_context_key_persists_and_roundtrips(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO role_sessions (role_slug,session_id,status,updated_at) "
            "VALUES ('dev','s1','busy',?)", (now,))
        conn.commit()
        mgr = daemon_service.DaemonManager(str(tmp_path / "t.db"), enabled=False)
        role = daemon_common._Role(
            role="dev", session_id="s1", current_task_id="T1",
            context_key="T1::slice::A::stage::verify")
        mgr._slot_upsert_conn(conn, role, status="busy")
        conn.commit()

        row = conn.execute(
            "SELECT task_key, task_id, slice_key, stage FROM role_task_sessions "
            "WHERE role_slug='dev'").fetchone()
        assert row["task_key"] == "T1::slice::A::stage::verify"
        assert (row["task_id"], row["slice_key"], row["stage"]) == (
            "T1", "A", "verify")
        # 持久化的 key 能重新解析出 stage。
        assert daemon_service.context_parts_full(row["task_key"]) == (
            "T1", "A", "verify")

        mirror = conn.execute(
            "SELECT current_context_key, current_stage FROM role_sessions "
            "WHERE role_slug='dev'").fetchone()
        assert mirror["current_context_key"] == "T1::slice::A::stage::verify"
        assert mirror["current_stage"] == "verify"
    finally:
        conn.close()


def test_migration_backfills_context_stage(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,session_id,status,created_at,updated_at) "
            "VALUES ('dev','T1::slice::A::stage::verify','s1','idle',?,?)",
            (now, now))
        # 回到升级前状态：显式列未回填。
        conn.execute(
            "UPDATE role_task_sessions SET task_id=NULL, slice_key=NULL, stage=NULL")
        conn.execute(
            "DELETE FROM settings WHERE key='schema.context_stage_v1'")
        conn.commit()

        db_module._migrate_context_stage_v1(conn)

        row = conn.execute(
            "SELECT task_id, slice_key, stage FROM role_task_sessions "
            "WHERE role_slug='dev'").fetchone()
        assert (row["task_id"], row["slice_key"], row["stage"]) == (
            "T1", "A", "verify")
        # 幂等：重复迁移不改变结果。
        db_module._migrate_context_stage_v1(conn)
        row2 = conn.execute(
            "SELECT task_id, slice_key, stage FROM role_task_sessions "
            "WHERE role_slug='dev'").fetchone()
        assert tuple(row2) == tuple(row)
    finally:
        conn.close()


def test_task_id_cannot_collide_with_context_separator(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        with pytest.raises(Exception):
            tasks_service.create(conn, id="T::slice::A", title="bad")
        with pytest.raises(Exception):
            tasks_service.create(conn, id="T::stage::verify", title="bad")
    finally:
        conn.close()


def test_static_slices_are_isolated_without_dynamic_source(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        definition = {
            "slices": [
                {
                    "id": "A",
                    "title": "模块 A",
                    "execute_role": "dev",
                    "verify_role": "qa",
                    "decision_role": "lead",
                },
                {
                    "id": "B",
                    "title": "模块 B",
                    "execute_role": "dev",
                    "verify_role": "qa",
                    "decision_role": "lead",
                },
            ]
        }
        expanded = workflow_service._expand_slices(definition)
        assert expanded["steps"]
        for step in expanded["steps"]:
            assert step["slice_key"] in ("A", "B")
            # source_step_id 只用于识别运行期动态切片，静态切片不能设置。
            assert not step.get("source_step_id")
        a_steps = {s["slice_key"] for s in expanded["steps"] if s["slice_key"] == "A"}
        assert a_steps == {"A"}
        assert {s["id"] for s in expanded["steps"] if s["slice_key"] == "A"} == {
            "A.scope", "A.execute", "A.verify", "A.fix", "A.verify2", "A.decide"}
    finally:
        conn.close()


def test_static_slice_rejects_invalid_id(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        with pytest.raises(Exception):
            workflow_service._expand_slices({"slices": [{
                "id": "A::slice::B",
                "execute_role": "dev", "verify_role": "qa",
                "decision_role": "lead",
            }]})
    finally:
        conn.close()


def test_migration_backfills_slice_context(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "t.db"))
    try:
        now = now_iso()
        task = tasks_service.create(conn, title="migration task")
        tid = task["id"]
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
            "VALUES ('W1',?,'{}','running',?,?)", (tid, now, now))
        conn.execute(
            "INSERT INTO workflow_steps "
            "(workflow_id,step_id,title,role_slug,status,updated_at) "
            "VALUES ('W1','A.scope','范围','dev','pending',?)", (now,))
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,started_at) "
            "VALUES ('R1','dev',?,'suspended','W1','A.scope',?)", (tid, now))
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,session_id,status,created_at,updated_at) "
            "VALUES ('dev',?,'s1','idle',?,?)", (tid, now, now))
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,session_id,status,created_at,updated_at) "
            "VALUES ('dev',?,'s2','idle',?,?)",
            (f"{tid}::slice::B", now, now))
        conn.commit()

        # 回到升级前状态，再跑一次迁移。
        conn.execute("DELETE FROM settings WHERE key='schema.slice_context_v1'")
        conn.execute("UPDATE workflow_steps SET slice_key=NULL, source_step_id=NULL")
        conn.execute("UPDATE runs SET slice_key=NULL")
        conn.execute("UPDATE role_task_sessions SET task_id=NULL, slice_key=NULL")
        conn.commit()
        db_module._migrate_slice_context_v1(conn)

        step = conn.execute(
            "SELECT slice_key FROM workflow_steps WHERE step_id='A.scope'").fetchone()
        assert step["slice_key"] == "A"
        run = conn.execute("SELECT slice_key FROM runs WHERE id='R1'").fetchone()
        assert run["slice_key"] == "A"
        rows = {
            r["task_key"]: (r["task_id"], r["slice_key"])
            for r in conn.execute(
                "SELECT task_key, task_id, slice_key FROM role_task_sessions").fetchall()
        }
        assert rows[tid] == (tid, None)
        assert rows[f"{tid}::slice::B"] == (tid, "B")

        # 幂等：重复迁移不改变结果。
        db_module._migrate_slice_context_v1(conn)
        rows2 = {
            r["task_key"]: (r["task_id"], r["slice_key"])
            for r in conn.execute(
                "SELECT task_key, task_id, slice_key FROM role_task_sessions").fetchall()
        }
        assert rows2 == rows
    finally:
        conn.close()


def test_restart_clears_only_slice_slots(tmp_path, monkeypatch):
    """新 execution 不复用旧 slice 会话，但保留 task 级上下文。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "t.db"))
    try:
        now = now_iso()
        tid = tasks_service.create(conn, title="restart task")["id"]
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,task_id,slice_key,session_id,status,created_at,updated_at) "
            "VALUES ('dev',? ,?,NULL,'s-task','idle',?,?)", (tid, tid, now, now))
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug,task_key,task_id,slice_key,session_id,status,created_at,updated_at) "
            "VALUES ('dev',?,?,'A','s-a','idle',?,?)",
            (f"{tid}::slice::A", tid, now, now))
        conn.execute(
            "INSERT INTO role_sessions "
            "(role_slug,session_id,status,current_task_id,current_context_key,"
            " current_slice_key,updated_at) VALUES ('dev','s-a','busy',?,?,?,?)",
            (tid, f"{tid}::slice::A", "A", now))
        conn.commit()

        workflow_service._clear_restarted_slice_contexts(conn, tid)

        rows = {
            r["task_key"]: r["session_id"]
            for r in conn.execute(
                "SELECT task_key, session_id FROM role_task_sessions "
                "WHERE role_slug='dev'").fetchall()
        }
        assert rows == {tid: "s-task"}
        mirror = conn.execute(
            "SELECT session_id, current_context_key, current_slice_key "
            "FROM role_sessions WHERE role_slug='dev'").fetchone()
        assert mirror["session_id"] == ""
        assert mirror["current_context_key"] is None
        assert mirror["current_slice_key"] is None
    finally:
        conn.close()


def test_cic_excludes_other_slice_raw_messages(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "t.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress',?,?)", (now, now))
        for kind, body, cycle_key in (
            ("comment", "A-only-message", "A"),
            ("comment", "B-secret-message", "B"),
            ("comment", "TASK-WIDE-MESSAGE", None),
        ):
            conn.execute(
                "INSERT INTO activities "
                "(task_id,role_slug,kind,payload_json,cycle_key,created_at) "
                "VALUES ('T1','dev',?,?,?,?)",
                (kind, jdumps({"body": body}), cycle_key, now))
        conn.commit()

        mgr = daemon_service.DaemonManager(str(tmp_path / "t.db"), enabled=False)
        text = mgr._build_cic(conn, "dev", "T1", slice_key="A")
        assert "当前切片：A" in text
        assert "A-only-message" in text
        assert "TASK-WIDE-MESSAGE" in text
        assert "B-secret-message" not in text

        b_text = mgr._build_cic(conn, "dev", "T1", slice_key="B")
        assert "B-secret-message" in b_text
        assert "A-only-message" not in b_text
    finally:
        conn.close()


def test_migration_v2_adds_note_slice_and_inbox_scope(tmp_path, monkeypatch):
    """v1 已跑过的旧库也必须补 notes.slice_key / inbox slice 维度。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        # 模拟 v2 之前的旧表结构。
        conn.execute("DELETE FROM settings WHERE key='schema.slice_context_v2'")
        conn.execute("DROP TABLE IF EXISTS role_inbox_cursors")
        conn.execute(
            "CREATE TABLE role_inbox_cursors ("
            " role_slug TEXT NOT NULL, task_id TEXT NOT NULL,"
            " last_activity_id INTEGER NOT NULL DEFAULT 0,"
            " updated_at TEXT NOT NULL, PRIMARY KEY (role_slug, task_id))")
        conn.execute(
            "INSERT INTO role_inbox_cursors "
            "(role_slug,task_id,last_activity_id,updated_at) VALUES ('dev','T1',7,?)",
            (now_iso(),))
        conn.commit()
        db_module._migrate_slice_context_v2(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
        assert "slice_key" in cols
        cols = {r[1] for r in conn.execute("PRAGMA table_info(role_inbox_cursors)")}
        assert "slice_key" in cols
        run_cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
        assert {"recovery_count", "recovered_by", "recovery_of_run_id",
                "recovery_exhausted"} <= run_cols
        row = conn.execute(
            "SELECT last_activity_id FROM role_inbox_cursors "
            "WHERE role_slug='dev' AND task_id='T1' AND slice_key=''").fetchone()
        assert row["last_activity_id"] == 7
        # 幂等
        db_module._migrate_slice_context_v2(conn)
    finally:
        conn.close()


def test_delivery_priority_blocking_delegation_between_step_and_findings(
        tmp_path, monkeypatch):
    """阻塞父 step 的委派子任务交付必须高于 findings/mention，低于普通 step。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        from anvil.graph import nodes as graph_nodes

        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('P1','parent','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
            "assignee,created_at,updated_at) "
            "VALUES ('D1','delegated','todo','delegation','P1','S1','designer',?,?)",
            (now, now))
        conn.commit()
        row = {"id": "R-D", "task_id": "D1", "step_id": None, "origin": None,
               "prompt": None, "wake_note": None, "dispatch_id": None}
        priority = graph_nodes._delivery_priority(conn, row)
        assert priority == 30
        assert 20 < priority < 40  # step < delegation < findings
        assert priority < 50     # and above mention

        # 已结束/解除的委派不再阻塞父 step，不应占用高优先级。
        conn.execute("UPDATE tasks SET status='done' WHERE id='D1'")
        conn.commit()
        assert graph_nodes._delivery_priority(conn, row) == 100
    finally:
        conn.close()


def test_delivery_priority_wires_return_step_findings_mention(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    conn = connect(str(tmp_path / "t.db"))
    try:
        from anvil.graph import nodes as graph_nodes

        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress',?,?)", (now, now))
        row = {"id": "R1", "step_id": "S1", "origin": None,
               "prompt": None, "wake_note": None, "dispatch_id": None}
        assert graph_nodes._delivery_priority(conn, row) == 20
        row = {"id": "R1", "step_id": None, "origin": "mention",
               "prompt": None, "wake_note": None, "dispatch_id": None}
        assert graph_nodes._delivery_priority(conn, row) == 50
        row = {"id": "R1", "step_id": None, "origin": "findings",
               "prompt": "[anvil:findings] x", "wake_note": None,
               "dispatch_id": None}
        assert graph_nodes._delivery_priority(conn, row) == 40

        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,started_at,wake_note) "
            "VALUES ('R1','dev','T1','suspended',?,'result')", (now,))
        conn.execute(
            "INSERT INTO task_dispatches "
            "(id,source_task_id,target_task_id,target_role,return_run_id,"
            " reason_code,reason_json,status,created_at,updated_at) "
            "VALUES ('D1','T1','T2','dev','R1','auto','{}','returning',?,?)",
            (now, now))
        conn.commit()
        row = {"id": "R1", "step_id": "S1", "origin": "step",
               "prompt": None, "wake_note": "result", "dispatch_id": None}
        assert graph_nodes._delivery_priority(conn, row) == 10
    finally:
        conn.close()
