"""Slice 级决策的阻塞、答复路由、收件箱与角色状态（issue #28）。

只走 HTTP API 接缝：slice 有 pending 决策时该 slice 的 submit/decide 返回 409，
兄弟 slice 继续；human 用 ``reply_to`` 精确答复、唯一 pending 自动匹配；
agent/system mention 不清除；rework/close/archive 取消；inbox/角色状态按 slice。
"""
from __future__ import annotations

from tests.inbox_support import sync_todos

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload,
    task_payload,
)

VALID_BLOCK = {
    "questions": [
        {
            "id": "q1",
            "text": "是否按 A 方案实现？",
            "options": [
                {"key": "A", "text": "按 A 方案"},
                {"key": "B", "text": "按 B 方案"},
            ],
            "recommend": "A",
            "why": "改动更小",
        }
    ]
}


def _block(payload: dict) -> str:
    return "```anvil-questions\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def _message(body: str = "请确认实现方向") -> str:
    return f"{body}\n\n{_block(VALID_BLOCK)}"


class _Orch:
    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event))

    def resume_review(self, *args, **kwargs):
        return False


@pytest.fixture
async def seeded(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "qa"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    app.state.orchestrator = _Orch()
    return app


def _open(app):
    return open_conn(app.state.db_path)


async def _setup(client, app, tid: str, steps: list[dict]) -> dict:
    """建任务 + workflow + 每个 running slice 一个 run 与会话 token。

    ``steps`` 形如 ``[{"id": "S1", "role": "dev", "gate": False}]``。
    """
    r = await client.post(f"{API}/tasks", json=task_payload(id=tid, assignee="dev"),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = _open(app)
    try:
        definition = {
            "steps": [
                {"id": s["id"], "title": s.get("title") or s["id"],
                 "role": s["role"],
                 **({"gate": True} if s.get("gate") else {}),
                 **({"kind": s["kind"]} if s.get("kind") else {}),
                 **({"depends_on": s["depends_on"]} if s.get("depends_on") else {}),
                 **({"on_reject": s["on_reject"]} if s.get("on_reject") else {})}
                for s in steps
            ]
        }
        wf = wf_service.create_workflow(conn, tid, definition)
        runs: dict[str, dict] = {}
        base = 1_000
        for index, s in enumerate(steps):
            run_id = f"R-{tid}-{s['id']}"
            token = f"tok-{tid}-{s['id']}"
            started = f"2026-01-01T00:{index:02d}:00+00:00"
            conn.execute(
                "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
                "step_id, slice_key, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, s["role"], tid, "suspended", wf["id"], s["id"], None,
                 started))
            conn.execute(
                "UPDATE workflow_steps SET status='running', run_id=?, started_at=?, "
                "updated_at=? WHERE workflow_id=? AND step_id=?",
                (run_id, started, now_iso(), wf["id"], s["id"]))
            conn.execute(
                "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
                "VALUES (?,?,?,?,?)",
                (token, s["role"], run_id, tid, now_iso()))
            runs[s["id"]] = {"run_id": run_id, "token": token,
                             "role": s["role"], "started": started}
        conn.commit()
        return {"workflow_id": wf["id"], "task_id": tid, "runs": runs}
    finally:
        conn.close()


def _run_headers(setup: dict, sid: str) -> dict:
    return {"X-Anvil-Session": setup["runs"][sid]["token"]}


async def _request_decision(client, setup: dict, sid: str) -> dict:
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup, sid),
        json={"target": "human", "message": _message(), "decision": True})
    assert r.status_code == 200, r.text
    decisions = await _decisions(client, setup["task_id"])
    return decisions[0]


async def _decisions(client, tid: str, **params) -> list[dict]:
    r = await client.get(f"{API}/tasks/{tid}/decisions", headers=human_headers(),
                         params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def _submit(client, setup: dict, sid: str):
    return await client.post(
        f"{API}/workflows/{setup['workflow_id']}/steps/{sid}/submit",
        headers=_run_headers(setup, sid), json={"summary": f"done {sid}"})


async def _role_states(client, tid: str) -> dict[str, dict]:
    r = await client.get(f"{API}/tasks/{tid}/role-states", headers=auth_headers())
    assert r.status_code == 200, r.text
    return {row["role_slug"]: row for row in r.json()["roles"]}


async def test_pending_decision_blocks_submit_and_sibling_continues(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-BLOCK", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "qa"},
    ])
    decision = await _request_decision(client, setup, "S1")

    blocked = await _submit(client, setup, "S1")
    assert blocked.status_code == 409, blocked.text
    assert decision["id"] in blocked.text

    sibling = await _submit(client, setup, "S2")
    assert sibling.status_code == 200, sibling.text


async def test_pending_decision_blocks_decide(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-DECIDE", [
        {"id": "E1", "role": "dev"},
        {"id": "D1", "role": "qa", "kind": "decision", "depends_on": ["E1"],
         "on_reject": ["E1"]},
    ])
    decision = await _request_decision(client, setup, "D1")

    r = await client.post(
        f"{API}/workflows/{setup['workflow_id']}/steps/D1/decide",
        headers=_run_headers(setup, "D1"), json={"approve": True})
    assert r.status_code == 409, r.text
    assert decision["id"] in r.text


async def test_answer_with_decision_id_unblocks_and_wakes_slice_run(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-ANSWER", [{"id": "S1", "role": "dev"}])
    decision = await _request_decision(client, setup, "S1")

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按推荐方案 A 做",
              "reply_to": decision["id"], "answer": {"q1": "A"}})
    assert r.status_code == 200, r.text

    answered = (await _decisions(client, setup["task_id"], state="answered"))[0]
    assert answered["id"] == decision["id"]
    assert answered["answered_by"] == "human"
    assert answered["answered_at"]
    assert answered["answer"] == {"q1": "A"}
    # 精确唤醒该 slice 的 run，而不是共享/其它 slice 的 run。
    assert app.state.orchestrator.pumped == [
        (setup["runs"]["S1"]["run_id"], "resume")]

    unblocked = await _submit(client, setup, "S1")
    assert unblocked.status_code == 200, unblocked.text


async def test_free_text_auto_matches_only_when_unique(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-UNIQUE", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "dev"},
    ])
    first = await _request_decision(client, setup, "S1")

    # 唯一 pending：自由文本 @角色 自动匹配。
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按 A 方案"})
    assert r.status_code == 200, r.text
    answered = await _decisions(client, setup["task_id"], state="answered")
    assert [d["id"] for d in answered] == [first["id"]]

    # 同时存在两条 pending 时不再唯一：自由文本不自动匹配，必须点卡答复。
    second = await _request_decision(client, setup, "S1")
    third = await _request_decision(client, setup, "S2")
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按 B 方案"})
    assert r.status_code == 200, r.text
    pending = {d["id"] for d in await _decisions(client, setup["task_id"], state="pending")}
    assert pending == {second["id"], third["id"]}

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按 B 方案",
              "reply_to": third["id"]})
    assert r.status_code == 200, r.text
    pending = {d["id"] for d in await _decisions(client, setup["task_id"], state="pending")}
    assert pending == {second["id"]}


async def test_agent_and_system_mentions_never_clear_decision(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-AGENT", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "qa"},
    ])
    decision = await _request_decision(client, setup, "S1")

    # agent 带 reply_to 的 mention 也不得清除 human 决策。
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup, "S2"),
        json={"target": "dev", "message": "我替你决定，按 A",
              "reply_to": decision["id"]})
    assert r.status_code == 200, r.text
    # agent 的自由文本 mention 同样不得自动匹配。
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup, "S2"),
        json={"target": "dev", "message": "按 A"})
    assert r.status_code == 200, r.text

    pending = await _decisions(client, setup["task_id"], state="pending")
    assert [d["id"] for d in pending] == [decision["id"]]


async def test_rework_and_close_cancel_pending_decisions(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-CANCEL", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "dev"},
    ])
    first = await _request_decision(client, setup, "S1")

    # rework：把 slice 标为 rejected 后人工重试，pending 决策取消。
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='rejected' WHERE workflow_id=? "
            "AND step_id='S1'", (setup["workflow_id"],))
        conn.commit()
    finally:
        conn.close()
    r = await client.post(
        f"{API}/workflows/{setup['workflow_id']}/steps/S1/retry",
        headers=human_headers(), json={})
    assert r.status_code == 200, r.text
    cancelled = await _decisions(client, setup["task_id"], state="cancelled")
    assert [d["id"] for d in cancelled] == [first["id"]]

    # close：终止任务时取消剩余 pending 决策。
    second = await _request_decision(client, setup, "S2")
    r = await client.post(f"{API}/tasks/{setup['task_id']}/cancel",
                          headers=human_headers(), json={})
    assert r.status_code == 200, r.text
    cancelled = await _decisions(client, setup["task_id"], state="cancelled")
    assert second["id"] in {d["id"] for d in cancelled}
    assert await _decisions(client, setup["task_id"], state="pending") == []


async def test_archive_cancels_pending_decision(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-ARCH", [{"id": "S1", "role": "dev"}])
    decision = await _request_decision(client, setup, "S1")

    # 归档只对 done/closed 生效；先落终态再归档，pending 决策必须取消。
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE tasks SET status='done' WHERE id=?", (setup["task_id"],))
        conn.commit()
    finally:
        conn.close()
    r = await client.post(f"{API}/tasks/{setup['task_id']}/archive",
                          headers=human_headers(), json={})
    assert r.status_code == 200, r.text
    cancelled = await _decisions(client, setup["task_id"], state="cancelled")
    assert [d["id"] for d in cancelled] == [decision["id"]]


async def test_inbox_lists_pending_decision_once_and_clears(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-INBOX", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "qa", "gate": True},
    ])
    decision = await _request_decision(client, setup, "S1")
    # 另一个 slice 走完提交，形成正式 gate 条目，与 in-step 决策同列收件箱。
    assert (await _submit(client, setup, "S2")).status_code == 200

    sync_todos(client)
    r = await client.get(f"{API}/inbox", headers=human_headers())
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    slice_items = [i for i in items if i["kind"] == "slice_decision"]
    assert len(slice_items) == 1
    item = slice_items[0]
    assert item["task_id"] == setup["task_id"]
    assert item["meta"]["decision_id"] == decision["id"]
    assert item["meta"]["slice_id"] == "S1"
    assert item["meta"]["cycle_key"] == "S1"
    # 不作为普通 @human mention 重复出现。
    assert not [i for i in items
                if i["kind"] == "mention" and i["task_id"] == setup["task_id"]]
    # 正式 gate 仍在同一收件箱。
    assert [i for i in items if i["kind"] == "gate"
            and i["task_id"] == setup["task_id"]]

    # 答复后收件箱条目清除。
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按 A", "reply_to": decision["id"]})
    assert r.status_code == 200, r.text
    sync_todos(client)
    r = await client.get(f"{API}/inbox", headers=human_headers())
    assert not [i for i in r.json()["items"] if i["kind"] == "slice_decision"]


async def test_role_state_waiting_only_for_latest_slice(client, seeded):
    app = seeded
    setup = await _setup(client, app, "T-ROLE", [
        {"id": "S1", "role": "dev"},
        {"id": "S2", "role": "dev"},
    ])
    decision = await _request_decision(client, setup, "S1")

    # 最新 run 在 S1（等着人工）→ waiting_human。
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE runs SET started_at='2026-01-02T00:00:00+00:00' WHERE id=?",
            (setup["runs"]["S1"]["run_id"],))
        conn.commit()
    finally:
        conn.close()
    states = await _role_states(client, setup["task_id"])
    assert states["dev"]["state"] == "waiting_human"

    # 角色在更新的 S2 run 上继续工作：最新 run 为准，不再显示等待人工。
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE runs SET started_at='2026-01-03T00:00:00+00:00' "
            "WHERE id=?", (setup["runs"]["S2"]["run_id"],))
        conn.commit()
    finally:
        conn.close()
    states = await _role_states(client, setup["task_id"])
    assert states["dev"]["state"] != "waiting_human"

    # 答复后即使最新 run 回到 S1，也不显示等待人工。
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE runs SET started_at='2026-01-04T00:00:00+00:00' "
            "WHERE id=?", (setup["runs"]["S1"]["run_id"],))
        conn.commit()
    finally:
        conn.close()
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "dev", "message": "按 A", "reply_to": decision["id"]})
    assert r.status_code == 200, r.text
    states = await _role_states(client, setup["task_id"])
    assert states["dev"]["state"] != "waiting_human"
