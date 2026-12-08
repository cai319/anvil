"""Slice 级人工决策创建与查询（issue #27）。

只走 HTTP API + workflow 读模型接缝：角色在自己的 slice run 里执行
``task mention --to human --decision``，API 自动填坐标；非法问题块 400；
无块生成通用卡；决策出现在查询 API 与 slice 读模型。
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil import config as app_config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.services import mention_intent  # noqa: E402
from anvil.services import tasks as tasks_service  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError, now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, interrupt_audits, role_payload,
    runtime_payload, task_payload,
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


def _message(body: str = "请确认实现方向", block: dict | None = VALID_BLOCK) -> str:
    return f"{body}\n\n{_block(block)}" if block is not None else body


class _Orch:
    def pump(self, *args, **kwargs):
        pass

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


async def _setup_slice(client, app, tid: str = "T-DEC", *,
                       step_id: str = "S1", role: str = "dev") -> dict:
    r = await client.post(f"{API}/tasks", json=task_payload(id=tid, assignee=role),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = _open(app)
    try:
        wf = wf_service.create_workflow(
            conn, tid, {"steps": [{"id": step_id, "title": "实现", "role": role}]})
        run_id = f"R-{tid}"
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
            "slice_key, started_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, role, tid, "running", wf["id"], step_id, None, now_iso()))
        token = f"tok-{tid}"
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES (?,?,?,?,?)",
            (token, role, run_id, tid, now_iso()))
        conn.commit()
        return {"workflow_id": wf["id"], "step_id": step_id, "run_id": run_id,
                "token": token, "task_id": tid}
    finally:
        conn.close()


def _run_headers(setup: dict) -> dict:
    return {"X-Anvil-Session": setup["token"]}


async def _decisions(client, tid: str, **params) -> list[dict]:
    r = await client.get(f"{API}/tasks/{tid}/decisions", headers=human_headers(),
                         params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _timeline_mentions(conn, tid: str) -> list[dict]:
    rows = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id=? AND kind='mention' "
        "ORDER BY id", (tid,)).fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


async def test_decision_created_from_slice_run_with_coordinates(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": _message(), "decision": True})
    assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 1
    item = items[0]
    assert item["state"] == "pending"
    assert item["task_id"] == setup["task_id"]
    assert item["workflow_id"] == setup["workflow_id"]
    assert item["execution_no"] == 1
    assert item["slice_id"] == "S1"
    assert item["parent_slice_id"] is None
    assert item["cycle_key"] == "S1"
    assert item["loop_item_id"] is None
    assert item["run_id"] == setup["run_id"]
    assert item["questions"][0]["recommend"] == "A"
    assert [o["key"] for o in item["questions"][0]["options"]] == ["A", "B"]
    assert item["answer"] is None

    # 时间线 payload 带 decision_id，UI 卡据此渲染。
    conn = _open(app)
    try:
        payloads = _timeline_mentions(conn, setup["task_id"])
    finally:
        conn.close()
    assert payloads[-1]["target"] == "human"
    assert payloads[-1]["decision_id"] == item["id"]


@pytest.mark.parametrize("block", [
    # 0 题
    {"questions": []},
    # 4 题
    {"questions": [VALID_BLOCK["questions"][0]] * 4},
    # 只有 1 个选项
    {"questions": [{"text": "选？", "options": [{"key": "A", "text": "A"}],
                    "recommend": "A"}]},
    # 5 个选项
    {"questions": [{"text": "选？", "options": [
        {"key": k, "text": k} for k in "ABCDE"], "recommend": "A"}]},
    # recommend 不在 option keys
    {"questions": [{"text": "选？", "options": [
        {"key": "A", "text": "A"}, {"key": "B", "text": "B"}], "recommend": "C"}]},
    # 缺 recommend
    {"questions": [{"text": "选？", "options": [
        {"key": "A", "text": "A"}, {"key": "B", "text": "B"}]}]},
    # 空 text
    {"questions": [{"text": "", "options": [
        {"key": "A", "text": "A"}, {"key": "B", "text": "B"}], "recommend": "A"}]},
])
async def test_invalid_question_block_returns_400(client, seeded, block):
    app = seeded
    setup = await _setup_slice(client, app)

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": _message(block=block),
              "decision": True})
    assert r.status_code == 400, r.text
    assert await _decisions(client, setup["task_id"]) == []


async def test_malformed_question_block_json_returns_400(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human",
              "message": "请确认\n```anvil-questions\n{not json}\n```",
              "decision": True})
    assert r.status_code == 400, r.text


async def test_no_block_creates_generic_decision(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": "需要你决定是否继续",
              "decision": True})
    assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 1
    assert items[0]["state"] == "pending"
    assert items[0]["questions"] == []  # 通用卡
    assert items[0]["slice_id"] == "S1"


async def test_decision_requires_human_target(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "qa", "message": _message(), "decision": True})
    assert r.status_code == 400, r.text
    assert await _decisions(client, setup["task_id"]) == []


async def test_decision_forbidden_for_human_sender(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    # 人类身份（测试旁路）不能设置 decision，且旁路不带 run 上下文。
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=human_headers(),
        json={"target": "human", "message": _message(), "decision": True})
    assert r.status_code == 400, r.text
    assert await _decisions(client, setup["task_id"]) == []


async def test_decision_requires_slice_run_context(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    conn = _open(app)
    try:
        # 指向一个没有 workflow/step 坐标的普通 run。
        conn.execute(
            "UPDATE runs SET workflow_id=NULL, step_id=NULL WHERE id=?",
            (setup["run_id"],))
        conn.commit()
    finally:
        conn.close()
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": _message(), "decision": True})
    assert r.status_code == 400, r.text


async def test_new_decision_supersedes_previous_pending(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    for _ in range(2):
        r = await client.post(
            f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
            json={"target": "human", "message": _message(), "decision": True})
        assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 2
    pending = [item for item in items if item["state"] == "pending"]
    superseded = [item for item in items if item["state"] == "superseded"]
    assert len(pending) == 1 and len(superseded) == 1
    assert superseded[0]["superseded_by"] == pending[0]["id"]
    assert await _decisions(client, setup["task_id"], state="pending") == [pending[0]]


async def test_slice_read_model_exposes_pending_decision(client, seeded):
    app = seeded
    setup = await _setup_slice(client, app)
    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": _message(), "decision": True})
    assert r.status_code == 200, r.text
    item = (await _decisions(client, setup["task_id"]))[0]

    s = await client.get(f"{API}/workflows/{setup['workflow_id']}/slices",
                         headers=auth_headers())
    assert s.status_code == 200, s.text
    body = s.json()
    sl = {x["step_id"]: x for x in body["slices"]}["S1"]
    assert sl["pending_decision_id"] == item["id"]
    cycle = {c["cycle_key"]: c for c in body["cycles"]}["S1"]
    assert cycle["pending_decision_count"] == 1


async def test_mention_strip_prefers_display_name_and_respects_boundary(client, seeded):
    app = seeded
    # qa 的 display_name 以 slug 为前缀，验证剥离时优先匹配更长的显示名。
    await client.post(f"{API}/roles", json=role_payload(
        "qa1", display_name="QA1 审核角色"), headers=auth_headers())
    setup = await _setup_slice(client, app)

    r = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "qa1", "message": "@QA1 审核角色 请复核"})
    assert r.status_code == 200, r.text

    r2 = await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": "@humanity 请保留前缀"})
    assert r2.status_code == 200, r2.text

    conn = _open(app)
    try:
        payloads = _timeline_mentions(conn, setup["task_id"])
    finally:
        conn.close()
    assert payloads[-2]["message"] == "请复核"
    assert payloads[-1]["message"] == "@humanity 请保留前缀"


# ---- interrupt necessity on slice decisions (P3b) ------------------------


def _interrupt_audits(app) -> list[dict]:
    conn = _open(app)
    try:
        return interrupt_audits(conn)
    finally:
        conn.close()


def _exhaust_recovery(app, setup: dict) -> None:
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE runs SET recovery_count=? WHERE id=?",
            (app_config.RUN_AUTO_RECOVER_MAX_ATTEMPTS, setup["run_id"]))
        conn.execute(
            "UPDATE workflow_steps SET recovery_count=? "
            "WHERE workflow_id=? AND step_id=?",
            (app_config.AUTO_RECOVER_MAX_ATTEMPTS, setup["workflow_id"],
             setup["step_id"]))
        conn.commit()
    finally:
        conn.close()


async def _decision_mention(client, setup: dict, **body):
    return await client.post(
        f"{API}/tasks/{setup['task_id']}/mention", headers=_run_headers(setup),
        json={"target": "human", "message": _message(), "decision": True,
              **body})


async def test_decision_policy_flag_off_keeps_decision_and_audits(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", False,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-OFF")

    r = await _decision_mention(client, setup)
    assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 1 and items[0]["state"] == "pending"

    # One minimal audit smoke for this producer path; the policy matrix lives
    # in tests/test_interrupt_policy.py.
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["producer"] == "api.tasks.decisions.mention_task"
    assert audits[0]["kind"] == "slice_decision"
    assert audits[0]["requested_strength"] == "decide"

    conn = _open(app)
    try:
        payload = _timeline_mentions(conn, setup["task_id"])[-1]
    finally:
        conn.close()
    assert payload["decision_id"] == items[0]["id"]


async def test_decision_policy_retry_available_uses_local_recovery(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-LOCAL")

    with pytest.raises(ConflictError) as exc:
        await _decision_mention(client, setup)

    assert "decision_local_recovery: retry" in str(exc.value)
    assert await _decisions(client, setup["task_id"]) == []
    conn = _open(app)
    try:
        assert _timeline_mentions(conn, setup["task_id"]) == []
    finally:
        conn.close()
    audits = _interrupt_audits(app)
    assert len(audits) == 1
    assert audits[0]["disposition"] == "local_recovery"


async def test_decision_policy_downgrades_to_question_mention(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-ASK")
    _exhaust_recovery(app, setup)

    r = await _decision_mention(client, setup)
    assert r.status_code == 200, r.text

    # No pending decision: the question is asked as a mention instead.
    assert await _decisions(client, setup["task_id"]) == []

    conn = _open(app)
    try:
        payload = _timeline_mentions(conn, setup["task_id"])[-1]
    finally:
        conn.close()
    assert payload.get("decision_id") is None
    assert payload["reply_required"] is True
    resolved = mention_intent.resolve(payload)
    assert resolved.intent is mention_intent.MentionIntent.ASK
    assert (resolved.question_block.status
            is mention_intent.QuestionBlockStatus.RENDERABLE)
    assert resolved.question_block.questions


async def test_decision_policy_keeps_irreversible_decision(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-IRREV")

    r = await _decision_mention(
        client, setup, interrupt_hints={"irreversible": True})
    assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 1 and items[0]["state"] == "pending"


async def test_decision_policy_keeps_core_deliverable_decision(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-CORE")

    r = await _decision_mention(
        client, setup, interrupt_hints={"core_deliverable": True})
    assert r.status_code == 200, r.text

    items = await _decisions(client, setup["task_id"])
    assert len(items) == 1 and items[0]["state"] == "pending"


async def test_decision_policy_notify_still_rejects_both_flags(
        client, seeded, monkeypatch):
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-NOTIFY")

    r = await _decision_mention(client, setup, notify=True)
    assert r.status_code == 400, r.text
    assert await _decisions(client, setup["task_id"]) == []
    assert _interrupt_audits(app) == []


async def test_decision_policy_audit_rolls_back_with_failed_mention(
        client, seeded, monkeypatch):
    """The audit rides the mention transaction while no decision is created."""
    app = seeded
    monkeypatch.setattr(
        app_config, "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", True,
        raising=False)
    setup = await _setup_slice(client, app, "T-P3B-TX")
    _exhaust_recovery(app, setup)

    def boom(*args, **kwargs):
        raise RuntimeError("mention write failed")

    monkeypatch.setattr(tasks_service, "mention", boom)
    with pytest.raises(RuntimeError):
        await _decision_mention(client, setup)

    assert _interrupt_audits(app) == []
    assert await _decisions(client, setup["task_id"]) == []
