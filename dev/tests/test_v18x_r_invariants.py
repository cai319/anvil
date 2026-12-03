"""v1.8x #236: R1–R10 invariant regression suite.

These tests pin the identity, isolation, dispatch, role-state, subagent,
retry/lease and slot-lifecycle invariants from the spec acceptance matrix
(`docs/design/2026-12-03-v1.8x-spec.md` Appendix G). They assert external
behaviour and persisted facts only: API/read-model fields, run rows, slot rows,
visible messages and rejection-without-half-writes.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import agent_inbox
from anvil.services import context_packet
from anvil.services import dispatch as dispatch_service
from anvil.services.context_engine import build_context_blocks
from anvil.services import ledger
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import session_slots
from anvil.services import visibility
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso


class _Proc:
    """A fake live process so runtime status reports ``alive``."""

    pid = 4242

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "task_workspaces_root",
                        lambda: data / "task-workspaces")
    conn = connect(str(tmp_path / "r.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,updated_at) "
        "VALUES ('T1','r','in_progress','dev',?,?)", (now, now))
    roles_service.create(conn, slug="dev", display_name="dev", definition={})
    conn.commit()
    yield conn, tmp_path
    conn.close()


def _workflow(conn, steps):
    return wf_service.create_workflow(conn, "T1", {"steps": steps})


# ---- R1: public cycle identity is the Cycle, never the step id -------------


def test_r1_current_cycle_is_run_cycle_not_step_id(env):
    """(per-slice context ``A.execute`` in cycle A) -> cycle fields = A."""
    from anvil.services.daemon import DaemonManager

    conn, tmp_path = env
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, stage, started_at) "
        "VALUES ('R1','dev','T1','running','W1','A.execute','A','work',?)",
        (now,))
    conn.commit()

    mgr = DaemonManager(str(tmp_path / "r.db"), enabled=False)
    role = mgr._role("dev")
    role.proc = _Proc()
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "A.execute"
    role.context_key = "T1::slice::A.execute"
    role.current_slice_id = "A.execute"
    role.current_slice_key = "A"

    status = mgr.status("dev")
    run = conn.execute("SELECT * FROM runs WHERE id='R1'").fetchone()
    assert status["current_slice_key"] == run["cycle_key"] == "A"
    assert status["context_slice_key"] == "A"
    assert status["current_slice_id"] == "A.execute"
    assert status["context_slice_id"] == "A.execute"
    assert status["current_step_id"] == run["step_id"] == "A.execute"


def test_r1_flat_slice_has_no_cycle_coordinate(env):
    """A flat Slice has no Cycle: neither its step id nor a key is a Cycle."""
    from anvil.services.daemon import DaemonManager

    conn, tmp_path = env
    mgr = DaemonManager(str(tmp_path / "r.db"), enabled=False)
    role = mgr._role("dev")
    role.proc = _Proc()
    role.current_run_id = "R-FLAT"
    role.current_task_id = "T1"
    role.current_step_id = "S1"
    role.context_key = "T1::slice::S1"
    role.current_slice_id = "S1"
    role.current_slice_key = None

    status = mgr.status("dev")
    assert status["current_slice_key"] is None
    assert status["context_slice_key"] is None
    assert status["current_slice_id"] == "S1"


def test_r1_role_sessions_mirror_stores_cycle_not_step(env):
    """The DB mirror used by the API fallback stores the Cycle coordinate."""
    from anvil.services.daemon import DaemonManager

    conn, tmp_path = env
    mgr = DaemonManager(str(tmp_path / "r.db"), enabled=False)
    role = mgr._role("dev")
    role.proc = _Proc()
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "A.execute"
    role.context_key = "T1::slice::A.execute"
    role.current_slice_id = "A.execute"
    role.current_slice_key = "A"

    conn.execute(
        "INSERT OR REPLACE INTO role_sessions (role_slug, session_id, status, "
        "updated_at) VALUES ('dev','','dead',?)", (now_iso(),))
    conn.commit()
    mgr._slot_upsert_conn(conn, role, status="busy")
    conn.commit()

    row = conn.execute(
        "SELECT slice_id, cycle_key FROM role_task_sessions "
        "WHERE role_slug='dev' AND task_key='T1::slice::A.execute'").fetchone()
    assert row["slice_id"] == "A.execute"
    assert row["cycle_key"] == "A"
    mirror = conn.execute(
        "SELECT current_slice_key FROM role_sessions WHERE role_slug='dev'"
    ).fetchone()
    assert mirror["current_slice_key"] == "A"


# ---- R2: role state derives from the active Slice --------------------------


def test_r2_approved_slice_derives_done_with_per_slice_context(env):
    from anvil.services import role_state as role_state_service

    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev",
                           "acceptance": ["ok"]}])
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', run_id='R-STEP', "
        "updated_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, started_at) VALUES ('R-STEP','dev','T1','completed',?,?,?)",
        (wf["id"], "S1", now))
    # The per-slice context row carries legacy slice_key=step id, but explicit
    # cycle/slice coordinates are the source of truth.
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
        "slice_key, slice_id, cycle_key, stage, session_id, status, "
        "created_at, updated_at) VALUES "
        "('dev','T1::slice::S1','T1','S1','S1',NULL,'work','sess-1','idle',?,?)",
        (now, now))
    conn.commit()

    rows = role_state_service.task_role_states(conn, "T1", None)
    row = next(r for r in rows if r["role_slug"] == "dev")
    assert row["state"] == "done", row


def test_r2_legacy_cycle_context_still_derives_done(env):
    """Legacy rows have slice_id backfilled from the Cycle key; don't regress."""
    from anvil.services import role_state as role_state_service

    conn, _ = env
    wf = _workflow(conn, [{"id": "A.execute", "title": "s", "role": "dev"}])
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', cycle_key='A', "
        "run_id='R-STEP', updated_at=? WHERE workflow_id=? AND step_id='A.execute'",
        (now, wf["id"]))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, started_at) VALUES "
        "('R-STEP','dev','T1','completed',?, 'A.execute','A',?)", (wf["id"], now))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
        "slice_key, slice_id, cycle_key, stage, session_id, status, "
        "created_at, updated_at) VALUES "
        "('dev','T1::slice::A','T1','A','A','A','work','sess-1','idle',?,?)",
        (now, now))
    conn.commit()

    rows = role_state_service.task_role_states(conn, "T1", None)
    row = next(r for r in rows if r["role_slug"] == "dev")
    assert row["state"] == "done", row


def test_r2_running_slice_with_live_runtime_derives_working(env):
    from anvil.services import role_state as role_state_service

    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev"}])
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R-STEP', "
        "updated_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
        "slice_key, slice_id, cycle_key, stage, session_id, status, "
        "created_at, updated_at) VALUES "
        "('dev','T1::slice::S1','T1','S1','S1',NULL,'work','sess-1','busy',?,?)",
        (now, now))
    conn.commit()

    class _Mgr:
        enabled = True

        def status(self, role):
            return {
                "alive": True, "status": "busy", "current_task_id": "T1",
                "current_run_id": "R-STEP", "current_step_id": "S1",
                "context_task_id": "T1", "context_key": "T1::slice::S1",
                "context_slice_key": None, "context_slice_id": "S1",
                "queue": [],
            }

    rows = role_state_service.task_role_states(conn, "T1", _Mgr())
    row = next(r for r in rows if r["role_slug"] == "dev")
    assert row["state"] == "working", row


# ---- R3: subagent attribution uses real Cycle/Slice coordinates ------------


def test_r3_subagent_records_true_cycle_and_slice(env):
    from anvil.services.daemon import DaemonManager

    conn, tmp_path = env
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, native_session_id, started_at) "
        "VALUES ('R1','dev','T1','running','W1','A.execute','A','sess-1',?)",
        (now,))
    conn.commit()

    mgr = DaemonManager(str(tmp_path / "r.db"), enabled=False)
    role = mgr._role("dev")
    role.current_run_id = "R1"
    role.current_task_id = "T1"
    role.current_step_id = "A.execute"
    role.context_key = "T1::slice::A.execute"
    role.current_slice_id = "A.execute"
    role.current_slice_key = "A"

    event = {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "id": "tu-1", "name": "Task",
        "input": {"subagent_type": "Explore", "description": "d",
                  "prompt": "p"},
    }]}}
    mgr._track_subagent(role, event)  # noqa: SLF001

    row = conn.execute(
        "SELECT cycle_key, step_id FROM run_subagents WHERE run_id='R1'"
    ).fetchone()
    assert row["cycle_key"] == "A"          # true Cycle, not 'A.execute'
    assert row["step_id"] == "A.execute"    # true Slice identity


def test_r3_flat_subagent_has_no_cycle(env):
    from anvil.services.daemon import DaemonManager

    conn, tmp_path = env
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, native_session_id, started_at) "
        "VALUES ('R-FLAT','dev','T1','running','W1','S1','sess-1',?)", (now,))
    conn.commit()

    mgr = DaemonManager(str(tmp_path / "r.db"), enabled=False)
    role = mgr._role("dev")
    role.current_run_id = "R-FLAT"
    role.current_task_id = "T1"
    role.current_step_id = "S1"
    role.context_key = "T1::slice::S1"
    role.current_slice_id = "S1"
    role.current_slice_key = None

    mgr._track_subagent(role, {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "id": "tu-flat", "name": "Task",
        "input": {"subagent_type": "Explore"},
    }]}})  # noqa: SLF001

    row = conn.execute(
        "SELECT cycle_key, step_id FROM run_subagents WHERE run_id='R-FLAT'"
    ).fetchone()
    assert row["cycle_key"] in (None, "")
    assert row["step_id"] == "S1"


# ---- R4: dispatch return finds the per-slice suspended run -----------------


def test_r4_suspended_run_is_found_from_per_slice_context_key(env):
    conn, _ = env
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, started_at) VALUES "
        "('R-SIB','dev','T1','suspended','W1','A.verify','A','2026-01-01T00:00:00+00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, started_at) VALUES "
        "('R-TGT','dev','T1','suspended','W1','A.execute','A','2026-01-02T00:00:00+00:00')")
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
        "slice_key, slice_id, cycle_key, stage, session_id, status, "
        "created_at, updated_at) VALUES "
        "('dev','T1::slice::A.execute','T1','A.execute','A.execute','A','work',"
        "'sess','idle',?,?)", (now, now))
    conn.commit()

    found = dispatch_service._find_suspended_run(  # noqa: SLF001
        conn, "dev", "T1::slice::A.execute")
    # Exact Slice wins even though the sibling run is newer.
    assert found == "R-TGT"
    # The same context key must not resolve to the sibling's Cycle-only run.
    assert found != "R-SIB"


# ---- R5: reply run records source/target/handled and is not an Attempt -----


def test_r5_reply_records_separate_addresses_and_no_work_attempt(env):
    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev"}])
    source = {"task_id": "T1", "workflow_id": wf["id"], "slice_id": "SRC",
              "stage": "work"}
    target = {"task_id": "T1", "workflow_id": wf["id"], "slice_id": "S1",
              "stage": "work"}
    # A resumable target history exists, so the reply is handled in the
    # target address rather than as a temporary reply.
    session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wf["id"],
        slice_id="S1", stage="work", session_id="sess-work",
        runtime_id="rt", cwd="/tmp/ws", model_id="m")

    result = replies.create_reply_run(
        conn, task_id="T1", target_role="dev", reply_scope="slice",
        source_address=source, target_address=target,
        message="补充复现步骤", reply_to="M-1", allow_temporary=True)
    run = result["run"]

    assert result["temporary"] is False
    assert run["run_kind"] == "reply"
    assert json.loads(run["source_context_address"]) == source
    assert json.loads(run["target_context_address"]) == target
    assert json.loads(run["handled_in_context_address"]) == target
    assert run["step_id"] is None  # no work Attempt / step binding
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1' "
        "AND COALESCE(run_kind,'work')='work'").fetchone()["n"] == 0


# ---- R6: zero sibling raw leaks across every context surface ---------------


def test_r6_zero_sibling_raw_leaks_across_surfaces(env):
    conn, tmp_path = env
    wf = _workflow(conn, [
        {"id": "S1", "title": "one", "role": "dev",
         "scope_paths": ["src/**"]},
        {"id": "S2", "title": "two", "role": "dev"},
    ])
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, stage, started_at) VALUES "
        "('R-S1','dev','T1','completed',?, 'S1', 'A','work',?)", (wf["id"], now))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, cycle_key, stage, started_at) VALUES "
        "('R-S2','dev','T1','completed',?, 'S2', 'A','work',?)", (wf["id"], now))
    conn.commit()

    def emit(text, *, step_id=None, cycle_key=None, visibility=None,
             extra=None):
        payload = {"body": text, **(extra or {})}
        ledger.emit_activity(
            conn, kind="comment", task_id="T1", role_slug="pm",
            payload=payload, step_id=step_id, slice_key=cycle_key,
            visibility=visibility)

    emit("S1-ONLY", step_id="S1")
    emit("S2-SECRET", step_id="S2")
    emit("TASK-WIDE")
    emit("CYCLE-RAW", cycle_key="A", visibility="cycle")
    emit("CYCLE-SHARED", cycle_key="A", visibility="cycle",
         extra={"authorized": True})
    conn.execute(
        "INSERT INTO run_subagents (id, run_id, role_slug, task_id, tool_use_id,"
        " status, started_at, result_summary, updated_at) "
        "VALUES ('A1','R-S2','dev','T1','tool-sib','completed',?,?,?)",
        (now, "SIBLING-SUBAGENT-RAW", now))
    conn.commit()

    # 1) CIC / timeline blocks: own Slice + task-wide + authorized cycle
    #    records only; never a sibling Slice's raw messages.
    blocks = build_context_blocks(conn, "dev", "T1", slice_key="A", slice_id="S1")
    cic_text = "\n".join(str(b.get("text") or "") for b in blocks)
    assert "S1-ONLY" in cic_text and "TASK-WIDE" in cic_text
    assert "CYCLE-SHARED" in cic_text
    assert "S2-SECRET" not in cic_text
    assert "CYCLE-RAW" not in cic_text
    assert "SIBLING-SUBAGENT-RAW" not in cic_text

    # 2) Inbox: independent slice cursor, no sibling raw.
    texts = [i["text"] for i in agent_inbox.items(
        conn, "dev", "T1", slice_id="S1", cycle_key="A")]
    assert "S1-ONLY" in texts and "TASK-WIDE" in texts
    assert "CYCLE-SHARED" in texts
    assert "S2-SECRET" not in texts and "CYCLE-RAW" not in texts

    # 3) Subagent: only this run's observations, and raw output is never
    #    reusable as context.
    from anvil.services import runs as runs_service
    assert runs_service.list_subagents(conn, run_id="R-S1", limit=100) == []
    assert visibility.subagent_output_reusable() is False

    # 4) Runtime file access: bounded by this Slice's scope.
    root = config.TASK_WORKSPACES_DIR / "T1"
    (root / "src").mkdir(parents=True)
    (root / "other").mkdir(parents=True)
    inside = root / "src" / "a.py"
    outside = root / "other" / "b.py"
    inside.write_text("ok", encoding="utf-8")
    outside.write_text("no", encoding="utf-8")
    viewer = visibility.ViewerScope(
        task_id="T1", role_slug="dev", workflow_id=wf["id"], cycle_key="A",
        slice_id="S1")
    assert visibility.authorize_file_read(conn, viewer, inside)["allowed"] is True
    denied = visibility.authorize_file_read(conn, viewer, outside)
    assert denied["allowed"] is False
    assert denied["reason"] == "outside_slice_scope"

    # 5) Public context packet over the same run contains no sibling raw data.
    packet = context_packet.build_context_packet(
        conn, run_id="R-S1", role_slug="dev")
    packet_text = packet.render()
    assert "S1-ONLY" in packet_text and "TASK-WIDE" in packet_text
    assert "S2-SECRET" not in packet_text
    assert "SIBLING-SUBAGENT-RAW" not in packet_text


# ---- R7: Cycle identity is path-scoped (workflow, loop_item, cycle_id) -----


def test_r7_same_cycle_key_in_two_loops_gets_distinct_paths(env):
    from anvil.services import cycle_split_plan as plan_service

    conn, _ = env
    wf = _workflow(conn, [
        {"id": "P1", "title": "split-1", "role": "dev", "kind": "plan_slices"},
        {"id": "P2", "title": "split-2", "role": "dev", "kind": "plan_slices"},
    ])
    plan = {"cycles": [{
        "cycle_key": "C1", "title": "C1",
        "materials": [{"kind": "note", "ref": "n"}],
        "slice_order": ["impl"],
        "logical_steps": [{"logical_step_id": "impl", "title": "impl"}],
        "role_overrides": {"impl": "dev"},
    }]}
    l1 = plan_service.submit_split_plan(conn, wf["id"], "L1", "P1", plan)
    l2 = plan_service.submit_split_plan(conn, wf["id"], "L2", "P2", plan)
    c1 = plan_service.publish_split_plan(conn, l1["plan_id"])["cycles"][0]
    c2 = plan_service.publish_split_plan(conn, l2["plan_id"])["cycles"][0]

    assert c1["cycle_id"] != c2["cycle_id"]
    rows = {
        (r["workflow_id"], r["loop_item_id"], r["cycle_id"]): r["slice_id"]
        for r in conn.execute(
            "SELECT workflow_id, loop_item_id, cycle_id, slice_id "
            "FROM workflow_slices WHERE workflow_id=? AND cycle_id IS NOT NULL",
            (wf["id"],)).fetchall()
    }
    assert rows[(wf["id"], "L1", c1["cycle_id"])]
    assert rows[(wf["id"], "L2", c2["cycle_id"])]
    assert len({v for v in rows.values()}) == 2
    # Same readable cycle_key, different path-level identity.
    keys = [r["cycle_key"] for r in conn.execute(
        "SELECT cycle_key FROM cycles WHERE workflow_id=? ORDER BY loop_item_id",
        (wf["id"],)).fetchall()]
    assert keys == ["C1", "C1"]


# ---- R8: retry preserves contract; stale Attempt rejected, no half write ---


def test_r8_stale_attempt_is_rejected_without_half_writes(env):
    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev",
                           "acceptance": ["ok"], "instructions": "do it"}])

    def starter(role, task_id, prompt, step):
        return {"id": "R-CURRENT"}

    wf_service.advance(conn, wf["id"], starter=starter)
    step = conn.execute(
        "SELECT status, run_id, summary, lease_id, fence_token "
        "FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step["status"] == "running" and step["run_id"] == "R-CURRENT"

    with pytest.raises(ConflictError, match="stale_run"):
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "late", run_id="R-OLD")

    after = conn.execute(
        "SELECT status, run_id, summary, acceptance_json, instructions, "
        "lease_id, fence_token, evidence_json FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
    assert after["status"] == "running"
    assert after["run_id"] == "R-CURRENT"
    assert after["summary"] is None
    assert after["lease_id"] == step["lease_id"]
    assert after["fence_token"] == step["fence_token"]
    assert json.loads(after["acceptance_json"]) == ["ok"]
    assert after["instructions"] == "do it"
    # No evidence / submission artefacts leak out of the rejected attempt.
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM agent_evidence").fetchone()["n"] == 0
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE event_type IN "
        "('step.submitted','step.approved','step.completed')"
    ).fetchone()["n"] == 0


def test_r8_stale_lease_submission_has_no_half_write(env):
    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev"}])
    wf_service.advance(
        conn, wf["id"], starter=lambda *a: {"id": "R-CURRENT"})
    step = conn.execute(
        "SELECT lease_id, fence_token, status FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
    # A new writer advanced the fence: this Attempt is stale.
    conn.execute("UPDATE leases SET fence=fence+1 WHERE id=?", (step["lease_id"],))
    conn.commit()

    with pytest.raises(ConflictError, match="lease_fenced"):
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "late", run_id="R-CURRENT")

    after = conn.execute(
        "SELECT status, summary, run_id, fence_token FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
    assert after["status"] == "running"
    assert after["summary"] is None
    assert after["run_id"] == "R-CURRENT"
    assert after["fence_token"] == step["fence_token"]
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE event_type IN "
        "('step.submitted','step.approved','step.completed')"
    ).fetchone()["n"] == 0


def test_r8_retry_reuses_same_slice_and_handoff_policy(env):
    conn, _ = env
    wf = _workflow(conn, [{"id": "S1", "title": "s", "role": "dev",
                           "acceptance": ["ok"], "instructions": "do it"}])
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='failed', run_id='R-OLD', "
        "summary='old', recovery_count=2, updated_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.commit()

    wf_service.retry_step(conn, wf["id"], "S1")
    step = conn.execute(
        "SELECT step_id, status, run_id, summary, acceptance_json, instructions, "
        "recovery_count FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
    assert step["step_id"] == "S1"
    assert step["status"] == "pending"
    assert step["run_id"] is None
    assert step["summary"] is None
    assert step["recovery_count"] == 0
    assert json.loads(step["acceptance_json"]) == ["ok"]
    assert step["instructions"] == "do it"

    # The retry is a new Attempt of the same Slice, not a new Slice row.
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id='S1'", (wf["id"],)).fetchone()["n"] == 1

    # Reworked work must not silently resume: the declared policy is
    # fresh_with_handoff, and Attempt ids never enter the slot key.
    slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wf["id"],
        slice_id="S1", stage="work", session_id="sess-old",
        runtime_id="rt", cwd="/tmp/ws", model_id="m")
    decision = session_slots.decide(
        conn, role_slug="dev", task_id="T1", workflow_id=wf["id"],
        slice_id="S1", stage="work", runtime_id="rt", cwd="/tmp/ws",
        model_id="m", requested="fresh_with_handoff")
    assert decision["actual_mode"] == "fresh_with_handoff"
    again = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wf["id"],
        slice_id="S1", stage="work", session_id="sess-new",
        runtime_id="rt", cwd="/tmp/ws", model_id="m")
    assert again == slot  # same Slice slot across Attempts


# ---- R9: TTLs, active slots, and no 200-slot cap ---------------------------


def test_r9_ttl_active_slot_and_no_hard_cap(env):
    conn, _ = env
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp = base.isoformat()

    slice_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id="W1",
        slice_id="S1", stage="work", session_id="s1", now=stamp)
    task_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", stage="planning",
        session_id="s2", now=stamp)
    row = conn.execute(
        "SELECT expires_at FROM context_slots WHERE slot_id=?",
        (slice_slot,)).fetchone()
    assert row["expires_at"] == (base + timedelta(days=14)).isoformat()
    row = conn.execute(
        "SELECT expires_at FROM context_slots WHERE slot_id=?",
        (task_slot,)).fetchone()
    assert row["expires_at"] == (base + timedelta(days=30)).isoformat()

    # An active (busy) slot is not reclaimed even after TTL.
    busy = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id="W1",
        slice_id="S-BUSY", stage="work", session_id="s-busy",
        status="busy", now=stamp)
    reaped = session_slots.reap(
        conn, now=(base + timedelta(days=60)).isoformat())
    assert busy not in {row["slot_id"] for row in reaped}
    assert conn.execute(
        "SELECT status FROM context_slots WHERE slot_id=?",
        (busy,)).fetchone()["status"] == "busy"

    # 200 is a benchmark sample size, not a slot cap.
    for i in range(201):
        session_slots.bind(
            conn, role_slug="dev", task_id="T1", workflow_id="W1",
            slice_id=f"S{i}", stage="work", session_id=f"sess-{i}",
            now=stamp)
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM context_slots WHERE role_slug='dev' "
        "AND scope='slice'").fetchone()["n"] == 202


# ---- R10: explicit v5 coordinates; legacy slice_key is migration-only ------


def test_r10_v5_tables_expose_explicit_coordinates_not_slice_key(env):
    conn, _ = env

    def columns(table):
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

    # v5 execute/context tables never carry the ambiguous legacy name.
    assert "slice_id" in columns("workflow_slices")
    assert "cycle_id" in columns("workflow_slices")
    assert "loop_item_id" in columns("workflow_slices")
    assert "slice_key" not in columns("workflow_slices")
    assert "slice_key" not in columns("context_slots")
    assert {"slice_id", "cycle_id", "cycle_key", "loop_item_id"} <= columns(
        "context_slots")

    # The explicit slot unique key is (workflow_id, slice_id, stage).
    index = {r[2] for r in conn.execute(
        "PRAGMA index_info('uq_context_slots_slice')")}
    assert index == {"workflow_id", "slice_id", "stage"}

    # role_task_sessions keeps slice_key only as the legacy compatibility
    # column; explicit coordinates are what new code writes/reads.
    rts = columns("role_task_sessions")
    assert {"slice_id", "cycle_key", "loop_id"} <= rts
    assert "slice_key" in rts  # allowed until #240 removes the legacy column

    # Cycles are path-scoped, not keyed by the readable cycle_key alone.
    cycle_cols = columns("cycles")
    assert {"workflow_id", "loop_item_id", "cycle_id", "cycle_key"} <= cycle_cols
    create_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='cycles'"
    ).fetchone()["sql"]
    assert "UNIQUE(loop_item_id, cycle_key)" in create_sql
