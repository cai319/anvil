"""WaitFacts API contract (#433): workflow steps and slices read models.

The read model exposes the same stable wait facts as ``human_wait`` and the
inbox; these tests drive the HTTP seams only and lock the additive fields.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import human_wait  # noqa: E402
from anvil.services import slice_decisions  # noqa: E402
from anvil.services import tasks as tasks_service  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload,
    task_payload,
)
from tests.api.conftest import create_workflow as _create_workflow, list_slices as _slices  # noqa: E402
from tests.inbox_support import collect_inbox, sync_todos  # noqa: E402

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()

FLAT = {
    "steps": [
        {"id": "S1", "title": "范围", "role": "pm", "depends_on": []},
        {"id": "S2", "title": "实现", "role": "developer",
         "depends_on": ["S1"]},
    ],
}


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid="T-WF"):
    r = await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=["pm", "developer"]), headers=auth_headers())
    assert r.status_code in (200, 201), r.text


def _conn(app):
    return open_conn(app.state.db_path)


async def test_workflow_steps_and_slices_expose_wait_facts(client, app):
    await _seed(client)
    await _task(client)
    wf = _create_workflow(app, "T-WF", FLAT)
    conn = _conn(app)
    try:
        decision = slice_decisions.create(
            conn, task_id="T-WF", workflow_id=wf["id"], execution_no=1,
            slice_id="S1", cycle_key="S1", loop_item_id=None, run_id=None,
            questions=[], actor="pm")
        conn.commit()
    finally:
        conn.close()

    wf_body = (await client.get(
        f"{API}/tasks/T-WF/workflow", headers=auth_headers())).json()
    steps = {s["step_id"]: s for s in wf_body["steps"]}
    assert steps["S1"]["waiting_for_human"] is True
    assert steps["S1"]["waiting_reason"] == "slice_decision"
    assert steps["S1"]["waiting_since"] == decision["created_at"]
    assert steps["S2"]["waiting_for_human"] is False
    assert steps["S2"]["waiting_reason"] is None
    assert steps["S2"]["waiting_since"] is None
    assert wf_body["waiting_for_human"] is True
    assert wf_body["waiting_reason"] == "slice_decision"
    assert wf_body["waiting_since"] == decision["created_at"]

    slices = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in slices["slices"]}
    assert by_step["S1"]["waiting_for_human"] is True
    assert by_step["S1"]["waiting_reason"] == "slice_decision"
    assert by_step["S1"]["waiting_since"] == decision["created_at"]
    assert by_step["S2"]["waiting_for_human"] is False
    assert by_step["S2"]["waiting_reason"] is None
    assert by_step["S2"]["waiting_since"] is None
    # Legacy fields remain intact.
    assert by_step["S1"]["pending_decision_id"] == decision["id"]
    assert slices["waiting_for_human"] is True
    assert slices["waiting_reason"] == "slice_decision"
    assert slices["waiting_since"] == decision["created_at"]

    # Human answer clears the read model; no second derivation remains.
    conn = _conn(app)
    try:
        slice_decisions.answer(
            conn, decision["id"], answered_by="human", answer_data={})
        conn.commit()
    finally:
        conn.close()
    slices = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in slices["slices"]}
    assert by_step["S1"]["waiting_for_human"] is False
    assert by_step["S1"]["pending_decision_id"] is None
    assert slices["waiting_for_human"] is False


async def test_workflow_and_slices_anchor_stable_across_started_at_rotation(
        client, app):
    await _seed(client)
    await _task(client, "T-MENT")
    wf = _create_workflow(app, "T-MENT", FLAT)
    conn = _conn(app)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "status, started_at) VALUES ('R-1','pm','T-MENT',?,'S1',"
            "'running',?)", (wf["id"], OLD))
        conn.execute(
            "UPDATE workflow_steps SET status='running', run_id='R-1' "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.commit()
        tasks_service.mention(
            conn, "T-MENT", "pm", "human", "请确认范围", step_id="S1",
            run_id="R-1", need_reply=True, park=True)
        mention = dict(conn.execute(
            "SELECT id, created_at FROM activities WHERE kind='mention' "
            "ORDER BY id DESC LIMIT 1").fetchone())
        rotated = (datetime.now(timezone.utc)
                   + timedelta(seconds=45)).isoformat()
        conn.execute("UPDATE runs SET started_at=? WHERE id='R-1'", (rotated,))
        conn.commit()
        conn.close()
    except Exception:
        conn.close()
        raise

    wf_body = (await client.get(
        f"{API}/workflows/{wf['id']}", headers=auth_headers())).json()
    step = next(s for s in wf_body["steps"] if s["step_id"] == "S1")
    assert step["waiting_for_human"] is True
    assert step["waiting_reason"] == "legacy_mention"
    assert step["waiting_since"] == mention["created_at"]
    assert step["waiting_since"] != rotated

    slices = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in slices["slices"]}
    assert by_step["S1"]["waiting_since"] == mention["created_at"]
    assert slices["waiting_since"] == mention["created_at"]


@pytest.mark.parametrize("case", ["gate", "decision_packet", "acceptance",
                                   "findings"])
async def test_api_inbox_and_human_wait_agree_for_wait_signals(
        client, app, case):
    from anvil import config

    await _seed(client)
    await _task(client, "T-SIG")
    definition = FLAT
    if case == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
        definition = {"steps": [
            {"id": "S0", "title": "实现", "role": "developer"},
            {"id": "S1", "title": "最终验收", "role": "pm",
             "kind": "decision", "decision_authority": "human",
             "accepts_task": True, "depends_on": ["S0"],
             "on_reject": ["S0"]},
        ]}
    wf = _create_workflow(app, "T-SIG", definition)
    conn = _conn(app)
    try:
        if case == "gate":
            conn.execute(
                "UPDATE workflow_steps SET status='submitted', gate=1, "
                "submitted_at=? WHERE workflow_id=? AND step_id='S1'",
                (OLD, wf["id"]))
            expected_kind = "gate"
        elif case in ("decision_packet", "acceptance"):
            conn.execute(
                "UPDATE workflow_steps SET status='submitted', kind='decision' "
                "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
            conn.execute(
                "INSERT INTO gate_packets (id, task_id, workflow_id, "
                "execution_no, step_id, kind, status, authority, question, "
                "created_at) VALUES ('P1','T-SIG',?,1,'S1','decision',"
                "'pending_human','human','q?',?)", (wf["id"], OLD))
            expected_kind = ("decision" if case == "decision_packet"
                             else "decision")
        else:  # findings
            conn.execute(
                "UPDATE tasks SET status='in_review' WHERE id='T-SIG'")
            conn.execute(
                "UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
            conn.execute(
                "INSERT INTO task_finding_boards (task_id, status, created_at, "
                "updated_at, completed_at) VALUES ('T-SIG','completed',?,?,?)",
                (OLD, OLD, OLD))
            conn.execute(
                "INSERT INTO task_findings (id, task_id, author_role, status, "
                "severity, risk_type, created_at, updated_at) VALUES "
                "('F1','T-SIG','reviewer','submitted','high','injection',?,?)",
                (OLD, OLD))
            expected_kind = "finding_board"
        conn.commit()

        expected_signal = {
            "gate": "gate",
            "decision_packet": "decision_packet",
            "acceptance": "acceptance",
            "findings": "findings",
        }[case]
        wf_fact = human_wait.workflow_wait_fact(conn, wf["id"])
        assert wf_fact.waiting_for_human is True
        assert wf_fact.waiting_reason == expected_signal
        items = collect_inbox(conn)["items"]
        if case == "findings":
            assert any(i["kind"] == "finding_board" for i in items)
        elif case == "acceptance":
            assert any(i["kind"] in ("decision", "gate") for i in items)
        else:
            assert any(i["kind"] == expected_kind for i in items)

        slices = _slices_result(await _slices(client, wf["id"]))
        if case == "findings":
            assert slices["waiting_for_human"] is True
            assert slices["waiting_reason"] == "findings"
            assert slices["waiting_since"] == OLD
            wf_body = (await client.get(
                f"{API}/workflows/{wf['id']}",
                headers=auth_headers())).json()
            assert wf_body["waiting_for_human"] is True
            assert wf_body["waiting_reason"] == "findings"
            assert wf_body["waiting_since"] == OLD
        else:
            by_step = {s["step_id"]: s for s in slices["slices"]}
            assert by_step["S1"]["waiting_for_human"] is True
            assert by_step["S1"]["waiting_reason"] == expected_signal
    finally:
        conn.close()


def _slices_result(body):
    return body


async def test_human_gate_decision_clears_wait_fields(client, app):
    await _seed(client)
    await _task(client, "T-GATE")
    wf = _create_workflow(app, "T-GATE", FLAT)
    conn = _conn(app)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='submitted', gate=1, "
            "submitted_at=? WHERE workflow_id=? AND step_id='S1'",
            (OLD, wf["id"]))
        conn.commit()
    finally:
        conn.close()

    wf_body = (await client.get(
        f"{API}/workflows/{wf['id']}", headers=auth_headers())).json()
    step = next(s for s in wf_body["steps"] if s["step_id"] == "S1")
    assert step["waiting_for_human"] is True
    assert step["waiting_reason"] == "gate"
    assert step["waiting_since"] == OLD

    r = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/review",
        headers=human_headers(), json={"approve": True})
    assert r.status_code == 200, r.text

    wf_body = (await client.get(
        f"{API}/workflows/{wf['id']}", headers=auth_headers())).json()
    step = next(s for s in wf_body["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    assert step["waiting_for_human"] is False
    assert step["waiting_reason"] is None
    assert step["waiting_since"] is None
    slices = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in slices["slices"]}
    assert by_step["S1"]["waiting_for_human"] is False
    assert slices["waiting_for_human"] is False


async def test_workflow_api_inbox_consistency_after_sync(client, app):
    await _seed(client)
    await _task(client, "T-SYNC")
    wf = _create_workflow(app, "T-SYNC", FLAT)
    conn = _conn(app)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='submitted', gate=1, "
            "submitted_at=? WHERE workflow_id=? AND step_id='S1'",
            (OLD, wf["id"]))
        conn.commit()
        inbox_items = collect_inbox(conn)["items"]
        assert [i["kind"] for i in inbox_items if i["kind"] == "gate"] == ["gate"]
        wf_fact = human_wait.workflow_wait_fact(conn, wf["id"])
        assert wf_fact.waiting_reason == "gate"
        step_facts = human_wait.step_wait_facts(conn, wf["id"])
        assert step_facts["S1"].waiting_reason == "gate"
        assert step_facts["S1"].waiting_since == OLD
    finally:
        conn.close()
    sync_todos(client)
    inbox = (await client.get(f"{API}/inbox", headers=auth_headers())).json()
    assert any(i["kind"] == "gate" for i in inbox["items"])
