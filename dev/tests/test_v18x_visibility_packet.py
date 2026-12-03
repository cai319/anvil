"""v1.8x #222: visibility + subagent hint inside the public Context Packet."""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_packet, ledger
from anvil.services import cycle_split_plan as plan_service
from anvil.services import loop_slices
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")

PLAN = {
    "cycles": [{
        "cycle_key": "C1", "title": "C1",
        "delivers": ["impl-done"], "acceptance": ["impl accepted"],
        "entry": ["read cycle brief"],
        "materials": [
            {"kind": "note", "ref": "cycle-brief", "must_read": True},
        ],
        "slice_order": ["impl", "build"],
        "entry_logical_step_id": "impl",
        "role_overrides": {"impl": "developer", "build": "developer"},
        "logical_steps": [
            {"logical_step_id": "impl", "title": "实现", "acceptance": ["ok"]},
            {"logical_step_id": "build", "title": "构建",
             "depends_on": ["impl"], "acceptance": ["ok"]},
        ],
    }]
}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    c = connect(str(tmp_path / "vis-packet.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,description,acceptance_json,"
        " created_at,updated_at) VALUES ('T1','ctx','todo','desc','[]',?,?)",
        (now, now))
    roles_service.create(c, slug="developer", display_name="developer",
                         definition={})
    c.commit()
    yield c
    c.close()


def _run(conn, workflow_id, slice_id, run_id="R1"):
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, "developer", "T1", "running", workflow_id, slice_id, "work",
         now_iso()))
    conn.commit()


def _comment(conn, text, *, step_id=None, cycle_key=None, visibility=None,
             authorized=None):
    payload = {"body": text}
    if authorized is not None:
        payload["authorized"] = authorized
    return ledger.emit_activity(
        conn, kind="comment", task_id="T1", role_slug="pm", payload=payload,
        step_id=step_id, slice_key=cycle_key, visibility=visibility)


def _flat(conn):
    return wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "first", "role": "developer",
             "acceptance": ["ok"], "subagent_hint": True},
            {"id": "S2", "title": "second", "role": "developer",
             "acceptance": ["ok"]},
        ],
    })


def test_sibling_slice_raw_messages_are_not_injected(conn):
    wf = _flat(conn)
    _run(conn, wf["id"], "S1")
    _comment(conn, "S1-VISIBLE", step_id="S1")
    _comment(conn, "S2-SECRET", step_id="S2")
    _comment(conn, "TASK-WIDE", step_id=None)
    # cycle-scoped raw message without explicit authorization must not cross.
    _comment(conn, "CYCLE-RAW", cycle_key="C1", visibility="cycle",
             authorized=False)
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer")
    text = packet.render()
    assert "S1-VISIBLE" in text
    assert "TASK-WIDE" in text
    assert "S2-SECRET" not in text
    assert "CYCLE-RAW" not in text


def test_subagent_hint_is_read_only_and_raw_output_is_not_reused(conn):
    wf = _flat(conn)
    _run(conn, wf["id"], "S1")
    # A sibling run's raw subagent output must never enter this packet.
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at) VALUES ('R-SIB','developer','T1','completed',"
        "'W-SIB','SIB','work',?)", (now_iso(),))
    conn.execute(
        "INSERT INTO run_subagents (id, run_id, role_slug, task_id, tool_use_id,"
        " status, started_at, result_summary, updated_at) "
        "VALUES ('A1','R-SIB','developer','T1','tool1','completed',?,?,?)",
        (now_iso(), "RAWSUBAGENTSECRET", now_iso()))
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer")
    blocks = {b["name"]: b for b in packet.blocks}
    assert "subagent_hint" in blocks
    assert blocks["subagent_hint"]["read_only"] is True
    text = packet.render()
    assert "子代理调查提示" in text
    assert "RAWSUBAGENTSECRET" not in text


def test_hint_block_absent_when_step_not_hinted(conn):
    wf = _flat(conn)
    _run(conn, wf["id"], "S2")
    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer")
    names = {b["name"] for b in packet.blocks}
    assert "subagent_hint" not in names


def test_loop_first_slice_gets_only_explicit_cycle_materials(conn):
    wid = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })["id"]
    plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
    published = plan_service.publish_split_plan(conn, plan["plan_id"])
    cycle_id = published["cycles"][0]["cycle_id"]
    slices = {
        row["logical_step_id"]: row["slice_id"]
        for row in loop_slices.cycle_slices(conn, wid, cycle_id)
    }
    # Raw cycle message, even if flagged cycle-visible, is not a material.
    _comment(conn, "SIBLING-RAW-SECRET", cycle_key="C1", visibility="cycle",
             authorized=True)
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=slices["impl"],
        role_slug="developer")
    text = packet.render()
    # Explicitly authorized entry material is delivered to the first Slice.
    assert "cycle-brief" in text
    # Sibling raw conversation never is.
    assert "SIBLING-RAW-SECRET" not in text
