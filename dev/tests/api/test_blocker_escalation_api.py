"""#307: HTTP adapter for one escalation per blocker.

The existing ``POST /tasks/{tid}/mention`` endpoint accepts an additive
``blocker`` payload and delegates evidence/dedupe/routing to the blockage
escalation seam.  Existing mention behaviour is untouched when the key is
absent.
"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import auth_headers, human_headers
from tests.inbox_support import sync_todos

pytest.importorskip("anvil.main")


API = "/api/v1"


def _seed_task(app, tid: str = "T-BLK", *, status: str = "in_progress") -> None:
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id, title, status, parent_step_id, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (tid, "阻塞升级任务", status, "S1", now, now))
        conn.commit()
    finally:
        conn.close()


def _blocker(reason: str, *, run_id: str = "R1", **extra) -> dict:
    body = {
        "reason": reason,
        "failure_class": "quota_exhausted",
        "run_id": run_id,
        "log_tail_ref": {"kind": "run_log", "run_id": run_id,
                         "log_path": f"/tmp/{run_id}.log", "offset": 0},
    }
    body.update(extra)
    return {"blocker": body}


async def test_l2_without_evidence_is_rejected_with_structured_error(client, app):
    _seed_task(app)
    r = await client.post(
        f"{API}/tasks/T-BLK/mention",
        json={"blocker": {"reason": "HTTP 409 Conflict: permission deadlock"}},
        headers=auth_headers("pm"))
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "insufficient_evidence"
    assert detail["details"]["reason_kind"] == "http_conflict_transcript"

    inbox = await client.get(f"{API}/inbox", headers=human_headers())
    assert inbox.json()["items"] == []


async def test_three_http_senders_merge_into_one_inbox_card(client, app):
    _seed_task(app)
    for sender, run_id in (("pm", "R1"), ("qa", "R2"), ("owner", "R3")):
        r = await client.post(
            f"{API}/tasks/T-BLK/mention",
            json=_blocker("quota exhausted (TPD)", run_id=run_id),
            headers=auth_headers(sender))
        assert r.status_code == 200, r.text

    body = (await client.get(f"{API}/inbox", headers=human_headers())).json()
    blockers = [item for item in body["items"] if item["kind"] == "blocker"]
    assert len(blockers) == 1
    item = blockers[0]
    assert item["todo_kind"] == "l2_request"
    assert item["meta"]["can_dismiss"]
    assert not item["meta"]["recovery_options"]
    assert item["meta"]["parent_step_id"] == "S1"
    assert [c["sender"] for c in item["meta"]["contributors"]] == [
        "pm", "qa", "owner"]
    assert item["history"]
    assert len(item["evidence_refs"]) >= 3


async def test_platform_defect_routes_to_l3_and_stays_out_of_inbox(client, app):
    _seed_task(app)
    r = await client.post(
        f"{API}/tasks/T-BLK/mention",
        json={"blocker": {
            "reason": "runtime environment broken: spawn EPERM",
            "failure_class": "runtime_env_error"}},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    inbox = (await client.get(f"{API}/inbox", headers=human_headers())).json()
    assert inbox["items"] == []

    todos = (await client.get(
        f"{API}/human-todos?kind=l3_ops", headers=human_headers())).json()
    assert todos["count"] == 1
    assert todos["items"][0]["object_type"] == "blocker"
    assert todos["items"][0]["kind"] == "l3_ops"


async def test_plain_mention_without_blocker_keeps_existing_shape(client, app):
    _seed_task(app)
    r = await client.post(
        f"{API}/tasks/T-BLK/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    sync_todos(app)
    body = (await client.get(f"{API}/inbox", headers=human_headers())).json()
    kinds = [item["kind"] for item in body["items"]]
    assert "mention" in kinds
    assert "blocker" not in kinds


@pytest.mark.parametrize(("failure", "option", "expected"), [
    ("agent_error", "retry_slice", "pending"),
    ("rework_escalated", "retry_cycle", "pending"),
    ("rework_escalated", "skip_slice", "skipped"),
    ("rework_escalated", "revise_with_cindy", "failed"),
])
async def test_failed_cycle_recovery_from_inbox(client, app, failure, option, expected):
    """Existing Cycle cards must work without an active circuit or an agent Run."""
    from anvil.services import canonical_steps, durable_recovery, rework_closure
    from tests.api.conftest import create_workflow, seed_runtime_roles
    from tests.runtime_model import loop_failure_definition

    _seed_task(app)
    await seed_runtime_roles(client, ("developer",))
    definition = loop_failure_definition(cycle_keys=("C1", "C2"))
    definition["steps"][0]["loop"]["body"][1].update(
        id="finish", title="整理交付", role="developer")
    wf = create_workflow(app, "T-BLK", definition)
    wid = wf["id"]
    sid = "deliver.C1.finish"
    conn = open_conn(app.state.db_path)
    try:
        decision = failure == "rework_escalated"
        conn.execute("UPDATE workflow_steps SET status='approved' "
                     "WHERE workflow_id=? AND step_id='deliver.C1.implement'", (wid,))
        conn.execute(
            "UPDATE workflow_steps SET status='failed', kind=?, failure_reason=?, "
            "rework_count=3, recovery_count=11, ended_at=? WHERE workflow_id=? AND step_id=?",
            ("decision" if decision else "task", failure, now_iso(), wid, sid))
        step = canonical_steps.get_step_row(conn, wid, sid)
        if decision:
            gate = rework_closure.record_step_escalation(conn, wf, step, count=3)
        durable_recovery.record_terminal_failure(conn, wf, step, failure_class=failure)
        conn.commit()
        items = (await client.get(f"{API}/inbox", headers=human_headers())).json()["items"]
        card = next(it for it in items if it["id"].startswith("step_failure:"))
        meta = card["meta"]
        assert not meta["can_dismiss"]
        options = list(durable_recovery.OPTION_ORDER)
        assert meta["recovery_options"] == (options[1:] if decision else options)
        url = f"{API}/human-todos/{card['todo_id']}"
        body = {"option": option, "step_id": sid, "updated_at": meta["todo_updated_at"]}
        denied = await client.post(url + "/dismiss", headers=human_headers())
        assert denied.status_code == 409
        if decision:
            denied = await client.post(url + "/recover", headers=human_headers(),
                                       json={**body, "option": "retry_slice"})
            assert denied.status_code == 409
            assert denied.json()["detail"]["code"] == "recovery_unavailable"
        resp = await client.post(url + "/recover", headers=human_headers(), json=body)
        assert resp.status_code == 200, resp.text
        assert resp.json()["state"] == "resolved"
        assert canonical_steps.get_step_row(conn, wid, sid)["status"] == expected
        assert canonical_steps.get_step_row(
            conn, wid, "deliver.C1.implement")["status"] == "approved"
        # Serial C2 stays in the failed dependency closure while Cindy plans.
        downstream = canonical_steps.get_step_row(conn, wid, "deliver.C2.implement")
        assert downstream["status"] == ("skipped" if expected == "failed" else "pending")
        if decision:
            from anvil.services import human_todos
            state = human_todos.get(conn, gate.id).state.value
            assert state == ("open" if option == "revise_with_cindy" else "resolved")
    finally:
        conn.close()
