"""表驱动鉴权矩阵（v1.71 #195）。

把散落在 API 测试里的重复 403 / 409 鉴权检查收敛成一张可读的矩阵：
每一行 = (角色类型, 任务/步骤状态, 端点/动作) -> 期望状态码。

角色类型：

- ``human``  —— 自然人（``human_headers``）；
- ``agent``  —— 真实 ``sessions`` 行（``role_slug`` 为具体角色），因此走端点
  的对象级授权，而不是 ``ANVIL_TEST_AUTH`` 旁路；
- ``system`` —— 保留伪角色 ``system`` 的真实会话；系统不是自然人，不能通过
  human-only 边界。

行里的 ``case_id`` 保留原测试场景名，映射见 ``dev/tests/contract-ownership.md``
的 #195 段；端点调用与鉴权 fixture 与原测试一致，只断言公开 HTTP 状态（以及
必要的响应 token），不依赖内部实现。
"""
from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from typing import Awaitable, Callable

import pytest

from anvil.db import open_conn
from anvil.services import runs as runs_service
from anvil.services import sandbox
from anvil.services import workflow as wf_service
from anvil.util import now_iso
from tests.api.conftest import agent_headers
from tests.conftest import (
    API,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)

pytestmark = pytest.mark.usefixtures("client")

Environ = dict
Setup = Callable[[object, object, object, Environ], Awaitable[dict]]


@dataclass(frozen=True)
class Case:
    case_id: str
    role: str            # human | agent | system
    state: str           # 任务/步骤/资源状态
    action: str          # 方法 + 端点
    expected: int
    method: str
    path: str            # 可含 {task} {wf} 等占位符
    principal: str = "developer"
    body: object | None = None
    setup: str | None = None
    note: str = ""
    body_check: Callable[[object, dict], None] | None = None


SETUPS: dict[str, Setup] = {}


def setup(name: str):
    def register(fn: Setup) -> Setup:
        SETUPS[name] = fn
        return fn

    return register


def _session(app, token: str, role: str, task_id: str | None = None) -> dict:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (token, role, None, task_id, now_iso(), "2099-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


async def _create_task(client, tid: str, **kw) -> dict:
    payload = {**task_payload(id_=tid), **kw}
    r = await client.post(f"{API}/tasks", json=payload, headers=human_headers())
    assert r.status_code == 201, (tid, r.text)
    return r.json()


async def _transition(client, tid: str, status: str) -> dict:
    r = await client.patch(f"{API}/tasks/{tid}", json={"status": status},
                           headers=human_headers())
    assert r.status_code == 200, (tid, status, r.text)
    return r.json()


async def _set_workflow_step(app, wid: str, step_id: str, status: str) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status=? WHERE workflow_id=? AND step_id=?",
            (status, wid, step_id))
        conn.commit()
    finally:
        conn.close()


async def _seed(client, app) -> Environ:
    """构建矩阵共享的基线：角色、各状态任务、workflow、run、workspace、会话。"""
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=human_headers())
    for slug in ("developer", "reviewer", "outsider", "qa-role"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=human_headers())
        assert r.status_code == 201, (slug, r.text)

    await _create_task(client, "T-TODO", assignees=["developer"], planner="developer")
    await _create_task(client, "T-MINE", assignees=["developer"], planner="developer")
    await _create_task(client, "T-OTHER", assignees=["outsider"], planner="outsider")
    await _create_task(client, "T-REVIEW", assignees=["developer"], planner="developer")
    await _create_task(client, "T-WF", assignees=["developer"], planner="developer")
    await _create_task(client, "T-DONE", assignees=["developer"])
    await _create_task(client, "T-CLOSED", assignees=["developer"])
    await _create_task(client, "T-PERM", assignees=["developer"],
                       issue_board_enabled=True)

    await _transition(client, "T-REVIEW", "in_review")
    await _transition(client, "T-DONE", "in_review")
    reviewed = await client.post(f"{API}/tasks/T-DONE/review",
                                 json={"approve": True}, headers=human_headers())
    assert reviewed.status_code == 200, reviewed.text
    cancelled = await client.post(f"{API}/tasks/T-CLOSED/cancel",
                                  headers=human_headers())
    assert cancelled.status_code == 200, cancelled.text

    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, "T-WF", {"steps": [
            {"id": "S1", "title": "执行", "role": "developer"},
            {"id": "S2", "title": "验证", "role": "reviewer"},
        ]})
        conn.execute(
            "UPDATE workflow_steps SET status='submitted' "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
        conn.execute(
            "UPDATE workflow_steps SET status='running' "
            "WHERE workflow_id=? AND step_id='S2'", (wf["id"],))
        conn.commit()
        run_other = runs_service.create_run(conn, "outsider", "T-OTHER")
        run_mine = runs_service.create_run(conn, "developer", "T-MINE")
    finally:
        conn.close()

    ws_mine = (await client.post(f"{API}/workspaces", json={"name": "perm-mine"},
                                 headers=human_headers())).json()
    await _create_task(client, "T-WS-MINE", assignees=["developer"],
                       workspace_id=ws_mine["id"])
    ws_other = (await client.post(f"{API}/workspaces", json={"name": "perm-other"},
                                  headers=human_headers())).json()
    await _create_task(client, "T-WS-OTHER", assignees=["outsider"],
                       workspace_id=ws_other["id"])

    draft = await client.post(f"{API}/board/drafts", headers=agent_headers(
        app, "outsider", "perm-draft-token"), json={
            "goal": "越权草案", "source_task": "T-OTHER", "kind": "workflow",
            "tree": {"steps": [{"id": "S1", "title": "x", "role": "outsider"}]}})
    assert draft.status_code == 201, draft.text

    return {
        "tasks": {
            "todo": "T-TODO", "mine": "T-MINE", "other": "T-OTHER",
            "review": "T-REVIEW", "done": "T-DONE", "closed": "T-CLOSED",
            "perm": "T-PERM", "ws_mine": "T-WS-MINE", "ws_other": "T-WS-OTHER",
        },
        "wf": wf["id"],
        "steps": {"submitted": "S1", "running": "S2"},
        "runs": {"mine": run_mine["id"], "other": run_other["id"]},
        "workspaces": {"mine": ws_mine["id"], "other": ws_other["id"]},
        "draft": draft.json()["id"],
        "sessions": {
            "developer": agent_headers(app, "developer", "perm-dev-token"),
            "reviewer": agent_headers(app, "reviewer", "perm-rev-token"),
            "outsider": agent_headers(app, "outsider", "perm-out-token"),
            "qa-role": agent_headers(app, "qa-role", "perm-qa-token"),
            "system": agent_headers(app, "system", "perm-system-token"),
            "bound-other": _session(app, "perm-bound-other", "outsider", "T-OTHER"),
            "bound-mine": _session(app, "perm-bound-mine", "developer", "T-MINE"),
        },
    }


# ---- 行级 setup：只为需要的行准备领域资源 --------------------------------


@setup("template")
async def _setup_template(client, app, monkeypatch, env) -> dict:
    created = await client.post(f"{API}/workflow-templates", headers=human_headers(), json={
        "name": "权限矩阵模板",
        "definition": {
            "schema_version": 1,
            "role_slots": [{"key": "executor", "label": "执行者",
                            "suggested_roles": ["developer"]}],
            "steps": [{"id": "S1", "title": "执行", "role_slot": "executor",
                       "depends_on": [], "acceptance": ["完成"]}],
        },
        "use_mode": "both",
    })
    assert created.status_code == 201, created.text
    return {"template": created.json()["id"]}


@setup("action_card")
async def _setup_action_card(client, app, monkeypatch, env) -> dict:
    created = await client.post(
        f"{API}/action-cards", headers=env["sessions"]["developer"], json={
            "kind": "task.cancel", "task_id": env["tasks"]["todo"], "reason": "权限矩阵"})
    assert created.status_code == 201, created.text
    return {"card": created.json()["id"]}


@setup("draft")
async def _setup_draft(client, app, monkeypatch, env) -> dict:
    created = await client.post(f"{API}/board/drafts", headers=human_headers(), json={
        "goal": "权限矩阵草案", "source_task": env["tasks"]["mine"],
        "kind": "workflow",
        "tree": {"steps": [{"id": "S1", "title": "执行", "role": "developer"}]}})
    assert created.status_code == 201, created.text
    return {"approve_draft": created.json()["id"]}


@setup("reminder")
async def _setup_reminder(client, app, monkeypatch, env) -> dict:
    created = await client.post(f"{API}/reminders", headers=human_headers(), json={
        "role_slug": "outsider", "kind": "at",
        "fire_at": "2030-01-01T00:00:00+00:00", "prompt": "权限矩阵提醒"})
    assert created.status_code == 201, created.text
    return {"reminder": created.json()["id"]}


@setup("lesson")
async def _setup_lesson(client, app, monkeypatch, env) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO lessons (id, content, tags_json, repo, status, created_at, "
            "source_role, source_task) VALUES (?,?,?,?,?,?,?,?)",
            ("L-PERM", "权限矩阵旧正文", "[]", "shared", "pending", now_iso(),
             "qa-role", None))
        conn.commit()
    finally:
        conn.close()
    return {"lesson": "L-PERM"}


@setup("finding_board")
async def _setup_finding_board(client, app, monkeypatch, env) -> dict:
    tid = "T-FINDINGS"
    await _create_task(client, tid, assignees=["developer", "reviewer"],
                       issue_board_enabled=True)
    added = await client.post(f"{API}/tasks/{tid}/reviewers",
                              json={"roles": ["reviewer"]}, headers=human_headers())
    assert added.status_code == 200, added.text
    await _transition(client, tid, "in_progress")
    return {"finding_task": tid}


@setup("finding_board_no_reviewer")
async def _setup_finding_board_no_reviewer(client, app, monkeypatch, env) -> dict:
    """Enabled board, no reviewers, one decided finding: human may complete."""
    tid = "T-FINDINGS-HUMAN"
    await _create_task(client, tid, assignees=["developer"],
                       issue_board_enabled=True)
    await _transition(client, tid, "in_review")
    stamp = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO task_finding_boards (task_id, status, summary, "
            "created_at, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET status='in_progress', "
            "completed_at=NULL",
            (tid, "in_progress", "待人工结单", stamp, stamp))
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, status, "
            "severity, risk_type, created_at, updated_at) "
            "VALUES ('F-MATRIX','T-FINDINGS-HUMAN','reviewer','confirmed',"
            "'high','injection',?,?)", (stamp, stamp))
        conn.commit()
    finally:
        conn.close()
    return {"human_board_task": tid}


@setup("check_job")
async def _setup_check_job(client, app, monkeypatch, env) -> dict:
    return {}


@setup("poc_job")
async def _setup_poc_job(client, app, monkeypatch, env) -> dict:
    monkeypatch.setattr(sandbox, "strict_available", lambda: (True, "ready"))
    return {}


@setup("poc_job_relaxed")
async def _setup_poc_job_relaxed(client, app, monkeypatch, env) -> dict:
    monkeypatch.setattr(sandbox, "strict_available", lambda: (True, "ready"))
    created = await client.post(
        f"{API}/poc-jobs", headers=env["sessions"]["developer"], json={
            "task_id": env["tasks"]["mine"], "network": "bridge",
            "phases": {"run": [{"name": "poc", "cmd": "./poc"}]}})
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "waiting_approval"
    return {"poc": created.json()["id"]}


@setup("delegation")
async def _setup_delegation(client, app, monkeypatch, env) -> dict:
    await _create_task(client, "T-DEL", assignees=["reviewer"], planner="reviewer")
    conn = open_conn(app.state.db_path)
    try:
        wf_service.create_workflow(conn, "T-DEL", {"steps": [
            {"id": "S1", "title": "父步骤", "role": "reviewer"}]})
        conn.commit()
    finally:
        conn.close()
    return {"del_task": "T-DEL", "del_step": "S1"}


@setup("workspace_harvest")
async def _setup_workspace_harvest(client, app, monkeypatch, env) -> dict:
    ws = (await client.post(f"{API}/workspaces", json={"name": "perm-harvest"},
                            headers=human_headers())).json()
    await _create_task(client, "T-WS-KB", assignees=["outsider"],
                       workspace_id=ws["id"])
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='done' WHERE id='T-WS-KB'")
        conn.commit()
    finally:
        conn.close()
    return {"harvest_ws": ws["id"], "harvest_task": "T-WS-KB"}


DECISION_FIELDS = {
    "context": "任务量大", "decision": "观察后决定",
    "alternatives": "逐文件提交", "consequences": "失败回滚范围更大",
    "use_when": "同类文件超过 20 个时", "expected_effect": "减少往返",
    "evidence": "任务 T1 的评审记录",
}




@setup("jobs")
async def _setup_jobs(client, app, monkeypatch, env) -> dict:
    """Create one failed developer-owned job and one reviewer-owned job."""
    from anvil.services import role_generation

    def fail_generate(*_a, **_k):
        raise role_generation.RoleGenerationError(
            "permission matrix job failure", status_code=502)

    monkeypatch.setattr(role_generation, "generate_profile", fail_generate)
    manager = app.state.background_jobs
    own = manager.submit(
        "role.generate", {"slug": "developer", "brief": "权限矩阵",
                          "timeout": 5},
        idempotency_key="perm-job-key", owner_role="developer",
        owner_task_id=env["tasks"]["mine"], max_attempts=1)
    other = manager.submit(
        "role.generate", {"slug": "reviewer", "brief": "权限矩阵",
                          "timeout": 5},
        owner_role="reviewer", owner_task_id=env["tasks"]["other"],
        max_attempts=1)
    terminal = {"failed", "timed_out", "canceled", "succeeded"}
    for _ in range(200):
        if (manager.get(own["id"])["status"] in terminal
                and manager.get(other["id"])["status"] in terminal):
            break
        await asyncio.sleep(0.01)
    return {"job": own["id"], "other_job": other["id"]}

@setup("cindy_task")
async def _setup_cindy_task(client, app, monkeypatch, env) -> dict:
    await client.post(f"{API}/roles", json=role_payload("cindy"),
                      headers=human_headers())
    await _create_task(client, "T-CINDY", assignees=["developer"], planner="cindy")
    env["sessions"]["cindy"] = agent_headers(app, "cindy", "perm-cindy-token")
    return {"cindy_task": "T-CINDY"}


@setup("workspace_card")
async def _setup_workspace_card(client, app, monkeypatch, env) -> dict:
    ws = (await client.post(f"{API}/workspaces", json={"name": "perm-card"},
                            headers=human_headers())).json()
    await client.post(f"{API}/workspaces/{ws['id']}/members",
                      json={"role_slug": "developer", "access": "write"},
                      headers=human_headers())
    card = await client.post(
        f"{API}/workspaces/{ws['id']}/knowledge",
        headers=env["sessions"]["developer"], json={
            "title": "考虑使用批量提交", "tldr": "批量提交可能减少往返。",
            "kind": "decision", "fields": DECISION_FIELDS})
    assert card.status_code == 201, card.text
    return {"card_ws": ws["id"], "card": card.json()["id"],
            "card_version": card.json()["version"]}


@setup("delegation_child")
async def _setup_delegation_child(client, app, monkeypatch, env) -> dict:
    extra = await _setup_delegation(client, app, monkeypatch, env)
    child = await client.post(
        f"{API}/tasks", headers=env["sessions"]["reviewer"], json={
            "title": "委派子任务", "parent_id": "T-DEL", "parent_step_id": "S1",
            "assignee": "developer"})
    assert child.status_code == 201, child.text
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?",
                     (child.json()["id"],))
        conn.commit()
    finally:
        conn.close()
    extra["child"] = child.json()["id"]
    return extra


@setup("workspace_member")
async def _setup_workspace_member(client, app, monkeypatch, env) -> dict:
    ws = (await client.post(f"{API}/workspaces", json={"name": "perm-kb"},
                            headers=human_headers())).json()
    await client.post(f"{API}/workspaces/{ws['id']}/members",
                      json={"role_slug": "qa-role", "access": "write"},
                      headers=human_headers())
    return {"kb_ws": ws["id"]}


TOREE_FINDING = {
    "title": "权限矩阵 finding",
    "risk_type": "injection",
    "severity": "high",
    "module": "backend/api",
    "function_name": "run_command",
    "file_path": "backend/anvil/api/tasks.py",
    "line_numbers": "120-126",
    "preconditions": "攻击者能控制 task title",
    "reasoning_chain": "title 未过滤进入 shell=True。",
    "risk_description": "可执行任意本机命令。",
    "attack_path": "task title -> subprocess(shell=True)",
    "trigger_point": "创建任务时传入 title",
    "poc_status": "not_verified",
    "poc": "尚未构造可复现 PoC",
    "fix_priority": "P0",
    "fix_suggestion": "使用参数数组并禁止 shell=True。",
    "confidence": 80,
}

TASK_KNOWLEDGE = {
    "title": "跨任务知识写入",
    "tldr": "权限矩阵。",
    "kind": "task_finding",
    "fields": {
        "task_context": "当前任务", "finding": "发现 A",
        "verification": "测试验证", "reuse_scope": "当前任务",
        "use_when": "同类任务", "expected_effect": "减少排查",
        "evidence": "测试记录",
    },
}

CONVENTION = {
    "rule": "所有 API 变更必须同步更新 OpenAPI。",
    "scope": "当前频道",
    "rationale": "避免接口漂移。",
    "examples": ["新增字段时更新 openapi.json"],
    "verification": "评审检查 diff。",
    "exceptions": "纯内部重构可豁免。",
    "use_when": "当前频道下的接口变更任务",
    "expected_effect": "避免接口漂移",
    "evidence": "评审 diff",
    "effect_type": "reduce_rework",
}

LESSON_FIELDS = {
    "use_when": "同类任务出现相同发现时",
    "expected_effect": "减少重复排查",
    "evidence": "测试记录",
    "effect_type": "reduce_rework",
}

CHECK = {
    "task_id": "T-MINE",
    "network": "none",
    "check": {"id": "c1", "kind": "test",
              "cmd": "pytest -q --junit-xml=/out/junit.xml",
              "junit": ["junit.xml"]},
}

POC_SPEC = {"network": "none", "phases": {"run": [{"name": "poc", "cmd": "./poc"}]}}



def _check_job_reused(body: object, values: dict) -> None:
    assert isinstance(body, dict)
    assert body["id"] == values["job"]
    assert body["reused"] is True


def _check_job_retry(body: object, values: dict) -> None:
    assert isinstance(body, dict)
    assert body["id"] == values["job"]
    assert body["status"] == "queued"


def _check_job_list_owner(body: object, values: dict) -> None:
    assert isinstance(body, list)
    ids = {item["id"] for item in body}
    assert values["job"] in ids
    assert values["other_job"] not in ids
    assert all(item.get("owner_role") == "developer" for item in body)


def _check_job_list_human(body: object, values: dict) -> None:
    assert isinstance(body, list)
    ids = {item["id"] for item in body}
    assert {values["job"], values["other_job"]} <= ids


def _check_task_page_participant(body: object, _values: dict) -> None:
    assert isinstance(body, dict)
    ids = {item["id"] for item in body["items"]}
    assert "T-MINE" in ids
    assert "T-OTHER" not in ids
    assert "T-WS-OTHER" not in ids


def _check_task_page_other(body: object, _values: dict) -> None:
    assert isinstance(body, dict)
    ids = {item["id"] for item in body["items"]}
    assert "T-OTHER" in ids
    assert "T-MINE" not in ids
    assert "T-WS-MINE" not in ids


def _check_system_metrics(body: object, _values: dict) -> None:
    assert isinstance(body, dict)
    assert body["rss_bytes"] > 0
    assert "delivery_queue" in body


# ---------------------------------------------------------------------------
# 矩阵
# ---------------------------------------------------------------------------


CASES: tuple[Case, ...] = (
    # --- human-only 边界（agent/system 403，human 2xx） -------------------
    Case("security_hardening.runtime_register_agent", "agent", "n/a",
         "POST /runtimes", 403, "post", f"{API}/runtimes",
         body=runtime_payload("rt-denied"),
         note="原 test_runtime_registration_is_human_only"),
    Case("security_hardening.runtime_register_human", "human", "n/a",
         "POST /runtimes", 201, "post", f"{API}/runtimes",
         body=runtime_payload("rt-human"), note="原 test_runtime_registration_is_human_only"),
    Case("runtimes.default_set_agent", "agent", "n/a",
         "PUT /runtimes/default", 403, "put", f"{API}/runtimes/default",
         body={"id": "claude-code"}, note="原 test_default_runtime_set_requires_human"),
    Case("runtimes.default_set_human", "human", "n/a",
         "PUT /runtimes/default", 200, "put", f"{API}/runtimes/default",
         body={"id": "claude-code"}, note="原 test_default_runtime_get_and_set"),
    Case("runtime_models.read_agent", "agent", "n/a",
         "GET /runtimes/{rid}/models", 403, "get",
         f"{API}/runtimes/claude-code/models", note="模型列表限人工用户"),
    Case("runtime_models.read_human", "human", "n/a",
         "GET /runtimes/{rid}/models", 200, "get",
         f"{API}/runtimes/claude-code/models", note="模型列表限人工用户"),
    Case("security_hardening.runtime_definition_read_agent", "agent", "n/a",
         "GET /runtimes/{rid}/definition", 403, "get",
         f"{API}/runtimes/claude-code/definition",
         note="原 test_runtime_definition_and_events_are_human_only"),
    Case("security_hardening.runtime_definition_read_human", "human", "n/a",
         "GET /runtimes/{rid}/definition", 200, "get",
         f"{API}/runtimes/claude-code/definition",
         note="原 test_runtime_definition_and_events_are_human_only"),
    Case("runtime_definition.put_agent", "agent", "n/a",
         "PUT /runtimes/{rid}/definition", 403, "put",
         f"{API}/runtimes/codeagent/definition",
         body={"yaml": "id: codeagent"}, note="原 test_definition_put_requires_human"),
    Case("sandbox.status_agent", "agent", "n/a",
         "GET /sandbox/status", 403, "get", f"{API}/sandbox/status",
         note="原 test_sandbox_status_human_only"),
    Case("sandbox.status_human", "human", "n/a",
         "GET /sandbox/status", 200, "get", f"{API}/sandbox/status",
         note="原 test_sandbox_status_human_only"),
    Case("sandbox.self_check_agent", "agent", "n/a",
         "POST /sandbox/self-check", 403, "post", f"{API}/sandbox/self-check",
         note="原 test_sandbox_self_check_records_audit"),
    Case("sandbox.self_check_human", "human", "n/a",
         "POST /sandbox/self-check", 200, "post", f"{API}/sandbox/self-check",
         note="原 test_sandbox_self_check_records_audit"),
    Case("reconcile.read_agent", "agent", "n/a",
         "GET /system/reconcile", 403, "get", f"{API}/system/reconcile",
         note="原 test_reconcile_read_denied_for_agent_token"),
    Case("reconcile.read_human", "human", "n/a",
         "GET /system/reconcile", 200, "get", f"{API}/system/reconcile",
         note="原 test_reconcile_read_denied_for_agent_token"),
    Case("reconcile.repair_agent", "agent", "n/a",
         "POST /system/reconcile/repair", 403, "post",
         f"{API}/system/reconcile/repair", body={"action": "stale_runs"},
         note="原 test_reconcile_read_and_stale_run_repair"),
    Case("reconcile.repair_human", "human", "n/a",
         "POST /system/reconcile/repair", 200, "post",
         f"{API}/system/reconcile/repair", body={"action": "stale_runs"},
         note="原 test_reconcile_read_and_stale_run_repair"),
    Case("templates.list_agent", "agent", "n/a",
         "GET /workflow-templates", 403, "get", f"{API}/workflow-templates",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("templates.list_human", "human", "n/a",
         "GET /workflow-templates", 200, "get", f"{API}/workflow-templates",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("templates.delete_agent", "agent", "n/a",
         "DELETE /workflow-templates/{tid}", 403, "delete",
         f"{API}/workflow-templates/{{template}}", setup="template",
         note="原 test_agent_cannot_delete_template"),
    Case("templates.delete_human", "human", "n/a",
         "DELETE /workflow-templates/{tid}", 204, "delete",
         f"{API}/workflow-templates/{{template}}", setup="template",
         note="原 test_agent_cannot_delete_template"),
    Case("mcp.list_agent", "agent", "n/a",
         "GET /mcp/servers", 403, "get", f"{API}/mcp/servers",
         note="原 test_mcp_env_never_returned_and_reads_are_human_only"),
    Case("mcp.list_human", "human", "n/a",
         "GET /mcp/servers", 200, "get", f"{API}/mcp/servers",
         note="原 test_mcp_env_never_returned_and_reads_are_human_only"),
    Case("mcp.create_agent", "agent", "n/a",
         "POST /mcp/servers", 403, "post", f"{API}/mcp/servers",
         body={"name": "denied-mcp", "command": "echo"},
         note="原 test_mcp_env_never_returned_and_reads_are_human_only"),
    Case("mcp.create_human", "human", "n/a",
         "POST /mcp/servers", 201, "post", f"{API}/mcp/servers",
         body={"name": "human-mcp", "command": "echo"},
         note="原 test_mcp_env_never_returned_and_reads_are_human_only"),
    Case("tokens.reset_agent", "agent", "n/a",
         "POST /tokens/reset", 403, "post", f"{API}/tokens/reset",
         note="原 test_token_counter_reset_is_two_scope"),
    Case("tokens.reset_human", "human", "n/a",
         "POST /tokens/reset", 200, "post", f"{API}/tokens/reset",
         note="原 test_token_counter_reset_is_two_scope"),
    Case("security_human_only.approve_draft_agent", "agent", "pending",
         "POST /board/drafts/approve", 403, "post", f"{API}/board/drafts/approve",
         body={"draft_ids": ["{approve_draft}"]}, setup="draft",
         note="原 test_agent_cannot_approve_drafts_or_budget"),
    Case("security_human_only.approve_draft_human", "human", "pending",
         "POST /board/drafts/approve", 200, "post", f"{API}/board/drafts/approve",
         body={"draft_ids": ["{approve_draft}"]}, setup="draft",
         note="原 test_agent_cannot_approve_drafts_or_budget"),
    Case("budget.put_agent", "agent", "n/a",
         "PUT /budget", 403, "put", f"{API}/budget",
         body={"max_parallel_system": 6},
         note="原 test_agent_cannot_approve_drafts_or_budget"),
    Case("budget.put_human", "human", "n/a",
         "PUT /budget", 200, "put", f"{API}/budget",
         body={"max_parallel_system": 6},
         note="原 test_agent_cannot_approve_drafts_or_budget"),
    Case("feature_group.agent", "agent", "n/a",
         "PUT /features", 403, "put", f"{API}/features",
         body={"keys": ["experience_capture"], "value": True}, note="仅人类可组合调整功能"),
    Case("feature_group.human", "human", "n/a",
         "PUT /features", 200, "put", f"{API}/features",
         body={"keys": ["experience_capture"], "value": True}, note="人类组合调整功能"),
    Case("role_runtime.put_agent", "agent", "n/a",
         "PUT /roles/{slug}/runtime", 403, "put", f"{API}/roles/developer/runtime",
         body={"id": "claude-code"}, note="原 test_update_role_runtime_requires_human"),
    Case("role_runtime.put_human", "human", "n/a",
         "PUT /roles/{slug}/runtime", 200, "put", f"{API}/roles/developer/runtime",
         body={"id": "claude-code"}, note="原 test_update_role_runtime_preserves_definition"),
    Case("role_session_reset.agent", "agent", "n/a",
         "POST /roles/{slug}/session-reset", 403, "post",
         f"{API}/roles/developer/session-reset",
         note="原 test_role_session_reset_requires_human"),
    Case("role_session_reset.human", "human", "n/a",
         "POST /roles/{slug}/session-reset", 200, "post",
         f"{API}/roles/developer/session-reset",
         note="原 test_role_session_reset_clears_stored_session"),
    Case("knowledge.cards_agent", "agent", "n/a",
         "GET /knowledge/cards", 403, "get", f"{API}/knowledge/cards",
         note="原 test_cards_requires_human"),
    Case("knowledge.cards_human", "human", "n/a",
         "GET /knowledge/cards", 200, "get", f"{API}/knowledge/cards",
         note="原 test_cards_requires_human"),
    Case("knowledge.task_cards_agent", "agent", "n/a",
         "GET /knowledge/task-cards", 403, "get", f"{API}/knowledge/task-cards",
         note="原 test_task_cards_requires_human"),
    Case("knowledge.task_cards_human", "human", "n/a",
         "GET /knowledge/task-cards", 200, "get", f"{API}/knowledge/task-cards",
         note="原 test_task_cards_requires_human"),
    Case("knowledge.stats_agent", "agent", "n/a",
         "GET /knowledge/stats", 403, "get", f"{API}/knowledge/stats",
         note="原 test_knowledge_stats_cover_usage_and_coverage"),
    Case("knowledge.stats_human", "human", "n/a",
         "GET /knowledge/stats", 200, "get", f"{API}/knowledge/stats",
         note="原 test_knowledge_stats_cover_usage_and_coverage"),
    Case("work_items.list_agent", "agent", "n/a",
         "GET /work-items", 403, "get", f"{API}/work-items",
         note="原 test_work_items_requires_human"),
    Case("work_items.list_human", "human", "n/a",
         "GET /work-items", 200, "get", f"{API}/work-items",
         note="原 test_work_items_requires_human"),
    Case("audit.list_agent", "agent", "n/a",
         "GET /audit", 403, "get", f"{API}/audit",
         note="原 test_agent_cannot_read_global_audit"),
    Case("audit.list_human", "human", "n/a",
         "GET /audit", 200, "get", f"{API}/audit",
         note="原 test_agent_cannot_read_global_audit"),
    Case("action_card.approve_agent", "agent", "pending",
         "POST /action-cards/{id}/approve", 403, "post",
         f"{API}/action-cards/{{card}}/approve", setup="action_card",
         note="原 test_agent_prepares_human_executes"),
    Case("action_card.approve_human", "human", "pending",
         "POST /action-cards/{id}/approve", 200, "post",
         f"{API}/action-cards/{{card}}/approve", setup="action_card",
         note="原 test_agent_prepares_human_executes"),
    Case("avatar.put_agent", "agent", "n/a",
         "PUT /roles/{slug}/avatar", 403, "put", f"{API}/roles/developer/avatar",
         body={"avatar": "big-smile:ace"}, note="原 test_role_avatar"),
    Case("avatar.put_human", "human", "n/a",
         "PUT /roles/{slug}/avatar", 200, "put", f"{API}/roles/developer/avatar",
         body={"avatar": "big-smile:ace"}, note="原 test_role_avatar"),

    # --- 任务/步骤 review：角色 × 状态 ------------------------------------
    Case("security_human_only.review_task_agent", "agent", "in_review",
         "POST /tasks/{tid}/review", 403, "post", f"{API}/tasks/{{task}}/review",
         body={"approve": True}, note="原 test_agent_cannot_review_task"),
    Case("security_human_only.review_task_system", "system", "in_review",
         "POST /tasks/{tid}/review", 403, "post", f"{API}/tasks/{{task}}/review",
         principal="system", body={"approve": True},
         note="系统伪角色不是自然人"),
    Case("security_human_only.review_task_human", "human", "in_review",
         "POST /tasks/{tid}/review", 200, "post", f"{API}/tasks/{{task}}/review",
         body={"approve": True}, note="原 test_agent_cannot_review_task"),
    Case("task_state.review_todo_human", "human", "todo",
         "POST /tasks/{tid}/review", 409, "post", f"{API}/tasks/{{task}}/review",
         body={"approve": True}, note="状态不满足 review"),
    Case("task_state.review_done_human", "human", "done",
         "POST /tasks/{tid}/review", 409, "post", f"{API}/tasks/{{task}}/review",
         body={"approve": True}, note="终态不可再 review"),
    Case("security_human_only.patch_task_agent", "agent", "todo",
         "PATCH /tasks/{tid}", 403, "patch", f"{API}/tasks/{{task}}",
         body={"title": "hack"}, note="原 test_agent_cannot_delete_or_patch_task"),
    Case("security_human_only.patch_task_human", "human", "todo",
         "PATCH /tasks/{tid}", 200, "patch", f"{API}/tasks/{{task}}",
         body={"title": "renamed"}, note="原 test_agent_cannot_delete_or_patch_task"),
    Case("security_human_only.delete_task_agent", "agent", "todo",
         "DELETE /tasks/{tid}", 403, "delete", f"{API}/tasks/{{task}}",
         note="原 test_agent_cannot_delete_or_patch_task"),
    Case("security_human_only.delete_task_human", "human", "todo",
         "DELETE /tasks/{tid}", 204, "delete", f"{API}/tasks/{{task}}",
         note="原 test_agent_cannot_delete_or_patch_task"),
    Case("security_human_only.review_step_agent", "agent", "submitted",
         "POST /workflows/{wid}/steps/{sid}/review", 403, "post",
         f"{API}/workflows/{{wf}}/steps/{{step}}/review",
         body={"approve": True},
         note="原 test_agent_cannot_review_workflow_gate"),
    Case("security_human_only.review_step_system", "system", "submitted",
         "POST /workflows/{wid}/steps/{sid}/review", 403, "post",
         f"{API}/workflows/{{wf}}/steps/{{step}}/review",
         principal="system", body={"approve": True},
         note="系统伪角色不是自然人"),
    Case("security_human_only.review_step_human", "human", "submitted",
         "POST /workflows/{wid}/steps/{sid}/review", 200, "post",
         f"{API}/workflows/{{wf}}/steps/{{step}}/review",
         body={"approve": True},
         note="原 test_agent_cannot_review_workflow_gate"),
    Case("task_state.review_step_running_human", "human", "running",
         "POST /workflows/{wid}/steps/{sid}/review", 409, "post",
         f"{API}/workflows/{{wf}}/steps/{{step}}/review",
         body={"approve": True}, note="步骤未等待 review → 409"),
    Case("task_state.done_cancel_human", "human", "done",
         "POST /tasks/{tid}/cancel", 409, "post", f"{API}/tasks/{{task}}/cancel",
         note="原 test_done_is_final"),
    Case("task_state.done_reopen_human", "human", "done",
         "POST /tasks/{tid}/reopen", 409, "post", f"{API}/tasks/{{task}}/reopen",
         note="原 test_done_is_final"),
    Case("task_state.done_unclaim_human", "human", "done",
         "POST /tasks/{tid}/unclaim", 409, "post", f"{API}/tasks/{{task}}/unclaim",
         note="原 test_done_is_final"),
    Case("task_state.done_patch_human", "human", "done",
         "PATCH /tasks/{tid}", 409, "patch", f"{API}/tasks/{{task}}",
         body={"status": "closed"}, note="原 test_done_is_final"),
    Case("task_state.closed_cancel_human", "human", "closed",
         "POST /tasks/{tid}/cancel", 409, "post", f"{API}/tasks/{{task}}/cancel",
         note="原 test_closed_only_reopens_to_todo"),
    Case("task_state.closed_patch_human", "human", "closed",
         "PATCH /tasks/{tid}", 409, "patch", f"{API}/tasks/{{task}}",
         body={"status": "todo"}, note="原 test_closed_only_reopens_to_todo"),
    Case("task_state.closed_unclaim_human", "human", "closed",
         "POST /tasks/{tid}/unclaim", 409, "post", f"{API}/tasks/{{task}}/unclaim",
         note="原 test_closed_only_reopens_to_todo"),
    Case("task_state.closed_reopen_human", "human", "closed",
         "POST /tasks/{tid}/reopen", 200, "post", f"{API}/tasks/{{task}}/reopen",
         note="原 test_closed_only_reopens_to_todo"),

    # --- 任务范围读取 / 写入 ----------------------------------------------
    Case("conformance.task_read_participant", "agent", "participant",
         "GET /tasks/{tid}", 200, "get", f"{API}/tasks/{{task}}",
         note="原 test_agent_task_list_and_read_are_scoped"),
    Case("conformance.task_read_non_participant", "agent", "non_participant",
         "GET /tasks/{tid}", 403, "get", f"{API}/tasks/{{task}}",
         note="原 test_agent_task_list_and_read_are_scoped"),
    Case("conformance.timeline_participant", "agent", "participant",
         "GET /tasks/{tid}/timeline", 200, "get", f"{API}/tasks/{{task}}/timeline",
         note="原 test_agent_reads_are_scoped_to_participating_tasks"),
    Case("conformance.timeline_non_participant", "agent", "non_participant",
         "GET /tasks/{tid}/timeline", 403, "get", f"{API}/tasks/{{task}}/timeline",
         note="原 test_agent_reads_are_scoped_to_participating_tasks"),
    Case("task_knowledge.read_participant", "agent", "participant",
         "GET /tasks/{tid}/knowledge", 200, "get", f"{API}/tasks/{{task}}/knowledge",
         note="原 test_agent_must_be_participant_to_read"),
    Case("task_knowledge.read_non_participant", "agent", "non_participant",
         "GET /tasks/{tid}/knowledge", 403, "get", f"{API}/tasks/{{task}}/knowledge",
         note="原 test_agent_must_be_participant_to_read"),
    Case("task_knowledge.write_non_participant", "agent", "non_participant",
         "POST /tasks/{tid}/knowledge", 403, "post", f"{API}/tasks/{{task}}/knowledge",
         body=TASK_KNOWLEDGE, note="原 test_knowledge_harvest_reminders"),
    Case("task_knowledge_repos.participant", "agent", "participant",
         "GET /tasks/{tid}/knowledge-repos", 200, "get",
         f"{API}/tasks/{{task}}/knowledge-repos",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("task_knowledge_repos.non_participant", "agent", "non_participant",
         "GET /tasks/{tid}/knowledge-repos", 403, "get",
         f"{API}/tasks/{{task}}/knowledge-repos",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("security_hardening.run_read_own", "agent", "participant",
         "GET /runs/{rid}", 200, "get", f"{API}/runs/{{run}}",
         note="原 test_agent_reads_are_scoped_to_participating_tasks"),
    Case("security_hardening.run_read_other", "agent", "non_participant",
         "GET /runs/{rid}", 403, "get", f"{API}/runs/{{run}}",
         note="原 test_agent_reads_are_scoped_to_participating_tasks"),
    Case("security_hardening.workspace_read_participant", "agent", "participant",
         "GET /workspaces/{wid}", 200, "get", f"{API}/workspaces/{{ws}}",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("security_hardening.workspace_read_non_participant", "agent", "non_participant",
         "GET /workspaces/{wid}", 403, "get", f"{API}/workspaces/{{ws}}",
         note="原 test_read_endpoint_authorization_matrix"),
    Case("security_hardening.board_draft_non_participant", "agent", "non_participant",
         "GET /board/drafts/{id}", 403, "get", f"{API}/board/drafts/{{draft}}",
         note="原 test_agent_cannot_read_other_tasks_board_drafts"),
    Case("security_hardening.inbox_bound_other_task", "agent", "bound",
         "GET /me/inbox?task_id={tid}", 403, "get",
         f"{API}/me/inbox?task_id={{task}}", principal="bound-other",
         note="原 test_run_token_cannot_read_another_task_inbox"),
    Case("security_hardening.inbox_bound_own_task", "agent", "bound",
         "GET /me/inbox?task_id={tid}", 200, "get",
         f"{API}/me/inbox?task_id={{task}}", principal="bound-other",
         note="原 test_run_token_cannot_read_another_task_inbox"),
    Case("deliverables.write_participant", "agent", "participant",
         "POST /tasks/{tid}/deliverables", 201, "post",
         f"{API}/tasks/{{task}}/deliverables",
         body={"kind": "file", "ref": "work/y.txt", "title": "允许"},
         note="原 test_agent_non_participant_cannot_write_but_participant_can"),
    Case("deliverables.write_non_participant", "agent", "non_participant",
         "POST /tasks/{tid}/deliverables", 403, "post",
         f"{API}/tasks/{{task}}/deliverables",
         body={"kind": "file", "ref": "work/x.txt", "title": "越权"},
         note="原 test_agent_non_participant_cannot_write_but_participant_can"),
    Case("deliverables.write_human", "human", "non_participant",
         "POST /tasks/{tid}/deliverables", 201, "post",
         f"{API}/tasks/{{task}}/deliverables",
         body={"kind": "note", "ref": "note-1", "title": "人工备注"},
         note="原 test_human_can_manage_explicit_deliverables"),
    Case("context_note.non_participant", "agent", "non_participant",
         "POST /tasks/{tid}/note", 403, "post", f"{API}/tasks/{{task}}/note",
         body={"body": "越权备注"}, note="原 test_context_note_permission_and_future_prompt"),

    # --- 创建 / 编排守卫 ---------------------------------------------------
    Case("subtask_guard.top_level_agent", "agent", "n/a",
         "POST /tasks", 403, "post", f"{API}/tasks",
         body={"title": "顶层任务"}, note="原 test_agent_cannot_create_top_level_task"),
    Case("subtask_guard.foreign_parent_agent", "agent", "non_participant_parent",
         "POST /tasks", 403, "post", f"{API}/tasks",
         body={"title": "越权子任务", "parent_id": "T-OTHER"},
         note="原 test_agent_cannot_create_under_foreign_task"),
    Case("subtask_guard.own_parent_agent", "agent", "participant_parent",
         "POST /tasks", 201, "post", f"{API}/tasks",
         body={"title": "子任务", "parent_id": "T-MINE"},
         note="原 test_agent_can_create_subtask_under_own_task"),
    Case("subtask_guard.override_repo_agent", "agent", "participant_parent",
         "POST /tasks", 409, "post", f"{API}/tasks",
         body={"title": "改 repo 子任务", "parent_id": "T-MINE", "repo": "other-repo"},
         note="原 test_agent_cannot_override_parent_repo"),
    Case("subtask_guard.override_branch_agent", "agent", "participant_parent",
         "POST /tasks", 409, "post", f"{API}/tasks",
         body={"title": "改 branch 子任务", "parent_id": "T-MINE",
               "base_branch": "dev"},
         note="原 test_agent_cannot_override_parent_workspace_or_branch"),
    Case("subtask_guard.override_branch_human", "human", "participant_parent",
         "POST /tasks", 409, "post", f"{API}/tasks",
         body={"title": "human 改 repo", "parent_id": "T-MINE", "repo": "other-repo"},
         note="原 test_human_subtask_cannot_override_parent_repo"),
    Case("issue_board.agent_create_board_task", "agent", "n/a",
         "POST /tasks", 403, "post", f"{API}/tasks",
         body={**task_payload(id_="T-IB-AGENT"), "issue_board_enabled": True},
         note="原 test_issue_board_api 权限段"),
    Case("reviewers.assign_agent", "agent", "perm",
         "POST /tasks/{tid}/reviewers", 403, "post",
         f"{API}/tasks/{{task}}/reviewers", body={"roles": ["reviewer"]},
         note="原 test_issue_board_api 权限段"),
    Case("reviewers.assign_human", "human", "perm",
         "POST /tasks/{tid}/reviewers", 200, "post",
         f"{API}/tasks/{{task}}/reviewers", body={"roles": ["reviewer"]},
         note="原 test_issue_board_api 权限段"),
    Case("reminders.create_other_role_agent", "agent", "n/a",
         "POST /reminders", 403, "post", f"{API}/reminders",
         body={"role_slug": "outsider", "kind": "at",
               "fire_at": "2030-01-01T00:00:00+00:00", "prompt": "代排"},
         note="原 test_agent_cannot_create_reminder_for_another_role"),
    Case("reminders.update_other_agent", "agent", "n/a",
         "PUT /reminders/{id}", 403, "put", f"{API}/reminders/{{reminder}}",
         body={"prompt": "偷改"}, setup="reminder",
         note="原 test_agent_cannot_read_update_delete_or_fire_another_roles_reminder"),
    Case("reminders.delete_other_agent", "agent", "n/a",
         "DELETE /reminders/{id}", 403, "delete", f"{API}/reminders/{{reminder}}",
         setup="reminder",
         note="原 test_agent_cannot_read_update_delete_or_fire_another_roles_reminder"),
    Case("reminders.fire_other_agent", "agent", "n/a",
         "POST /reminders/{id}/fire-now", 403, "post",
         f"{API}/reminders/{{reminder}}/fire-now", setup="reminder",
         note="原 test_agent_cannot_read_update_delete_or_fire_another_roles_reminder"),
    Case("runs.create_agent", "agent", "n/a",
         "POST /runs", 403, "post", f"{API}/runs",
         body={"role_slug": "developer", "task_id": "T-MINE"},
         note="原 test_agent_cannot_start_run_for_another_role"),
    Case("conformance.dispatch_agent", "agent", "todo",
         "POST /tasks/{tid}/dispatch", 403, "post",
         f"{API}/tasks/{{task}}/dispatch", note="原 test_agent_cannot_dispatch_or_plan_task"),
    Case("conformance.plan_agent", "agent", "todo",
         "POST /tasks/{tid}/plan", 403, "post", f"{API}/tasks/{{task}}/plan",
         note="原 test_agent_cannot_dispatch_or_plan_task"),

    Case("security_hardening.comment_bound_none_agent", "agent", "non_participant",
         "POST /tasks/{tid}/comment", 403, "post", f"{API}/tasks/{{task}}/comment",
         body={"body": "x"}, note="原 test_role_token_cannot_touch_unrelated_bound_task"),
    Case("security_hardening.comment_participant_agent", "agent", "participant",
         "POST /tasks/{tid}/comment", 200, "post", f"{API}/tasks/{{task}}/comment",
         body={"body": "x"}, note="原 test_role_token_cannot_touch_unrelated_bound_task"),
    Case("conformance.diff_non_participant", "agent", "non_participant",
         "GET /tasks/{tid}/diff", 403, "get", f"{API}/tasks/{{task}}/diff",
         note="原 test_agent_reads_are_scoped_to_participating_tasks"),
    Case("conformance.workspace_tree_participant", "agent", "participant",
         "GET /workspaces/{wid}/tree", 200, "get", f"{API}/workspaces/{{ws}}/tree",
         note="原 test_agent_workspace_reads_require_a_participating_task"),
    Case("conformance.workspace_tree_non_participant", "agent", "non_participant",
         "GET /workspaces/{wid}/tree", 403, "get", f"{API}/workspaces/{{ws}}/tree",
         note="原 test_agent_workspace_reads_require_a_participating_task"),
    Case("memory.search_cross_task_agent", "agent", "non_participant",
         "GET /me/knowledge/search?q=jwt&task_id={tid}", 403, "get",
         f"{API}/me/knowledge/search?q=jwt&task_id={{task}}",
         note="原 test_memory 未绑定跨任务读取"),
    Case("m4_completion.claim_bound_other", "agent", "bound",
         "POST /tasks/{tid}/claim", 403, "post", f"{API}/tasks/{{task}}/claim",
         principal="bound-other", body={},
         note="原 test_m4_completion 绑定任务之外的操作被拒"),
    Case("role_suggestion.assign_existing_non_planner", "agent", "non_participant_parent",
         "POST /tasks/{tid}/assign-existing", 403, "post",
         f"{API}/tasks/{{task}}/assign-existing", body={"roles": ["developer"]},
         note="原 test_assign_existing_rejects_non_planner"),
    Case("role_expand.agent_without_approval", "agent", "n/a",
         "POST /roles/expand", 403, "post", f"{API}/roles/expand",
         body={"brief": "绕过审批", "task_id": "T-MINE"},
         note="原 test_expand_requires_approved_role_suggestion"),
    Case("role_expand.human_forbidden", "human", "n/a",
         "POST /roles/expand", 403, "post", f"{API}/roles/expand",
         body={"brief": "human"}, note="原 test_expand_quota_and_human_forbidden"),
    Case("workflow_templates.create_agent", "agent", "n/a",
         "POST /workflow-templates", 403, "post", f"{API}/workflow-templates",
         body={"name": "agent 模板"},
         note="原 test_template_mutations_require_human"),
    Case("board_draft.create_cross_task", "agent", "non_participant",
         "POST /board/drafts", 403, "post", f"{API}/board/drafts",
         body={"goal": "跨任务", "source_task": "T-OTHER", "kind": "workflow",
               "tree": {"steps": [{"id": "S1", "title": "x",
                                   "role": "developer"}]}},
         note="原 test_board_draft_created_by_comes_from_principal"),
    Case("board_draft.create_participant", "agent", "participant",
         "POST /board/drafts", 201, "post", f"{API}/board/drafts",
         body={"goal": "参与任务", "source_task": "T-MINE", "kind": "workflow",
               "tree": {"steps": [{"id": "S1", "title": "x",
                                   "role": "developer"}]}},
         note="原 test_board_draft_created_by_comes_from_principal"),
    Case("workspace_knowledge.approve_agent", "agent", "proposed",
         "POST /workspaces/{wid}/knowledge/{id}/approve", 403, "post",
         f"{API}/workspaces/{{card_ws}}/knowledge/{{card}}/approve",
         body={"expected_version": "{card_version}"}, setup="workspace_card",
         note="原 test_agent_proposes_and_cannot_approve"),
    Case("knowledge.forced_status_agent", "agent", "cindy_task",
         "POST /tasks/{tid}/knowledge", 403, "post",
         f"{API}/tasks/{{cindy_task}}/knowledge", principal="cindy",
         body={**TASK_KNOWLEDGE, "status": "active"}, setup="cindy_task",
         note="原 test_cindy_can_propose_task_knowledge_only"),
    Case("delegation.owner_cannot_accept", "agent", "in_review",
         "POST /tasks/{tid}/delegation/accept", 403, "post",
         f"{API}/tasks/{{child}}/delegation/accept", setup="delegation_child",
         note="原 test_delegator_accepts_but_owner_cannot"),
    Case("delegation.wrong_parent_step_role", "agent", "parent_step",
         "POST /tasks", 403, "post", f"{API}/tasks",
         body={"title": "越权委派", "parent_id": "{del_task}",
               "parent_step_id": "{del_step}", "assignee": "developer"},
         setup="delegation", note="原 test_delegation parent-step role"),
    Case("delegation.parent_step_role_human", "human", "parent_step",
         "POST /tasks", 403, "post", f"{API}/tasks",
         body={"title": "人类代建", "parent_id": "{del_task}",
               "parent_step_id": "{del_step}", "assignee": "developer"},
         setup="delegation", note="原 test_delegation human 不能代建"),
    Case("workspace_knowledge.harvest_non_member", "agent", "non_member",
         "POST /workspaces/{wid}/knowledge/harvest", 403, "post",
         f"{API}/workspaces/{{harvest_ws}}/knowledge/harvest",
         body={"task_id": "{harvest_task}"}, setup="workspace_harvest",
         note="原 test_workspace_knowledge 跨频道 harvest"),

    # --- 领域所有权 --------------------------------------------------------
    Case("lesson.fill_non_owner", "agent", "pending",
         "POST /lessons/{id}/fill", 403, "post", f"{API}/lessons/{{lesson}}/fill",
         principal="outsider",
         body={"title": "非本人补全", "tldr": "x", "fields": LESSON_FIELDS},
         setup="lesson", note="原 test_harvesting_role_can_fill_lesson_fields"),
    Case("subagent.read_other_role", "agent", "n/a",
         "GET /roles/{slug}/subagents", 403, "get", f"{API}/roles/outsider/subagents",
         note="原 test_subagent_read_endpoints"),
    Case("workspace_knowledge.create_non_member", "agent", "non_member",
         "POST /workspaces/{wid}/knowledge", 403, "post",
         f"{API}/workspaces/{{kb_ws}}/knowledge",
         body={"title": "跨频道知识", "tldr": "不应写入", "kind": "convention",
               "fields": CONVENTION},
         setup="workspace_member",
         note="原 test_workspace_knowledge 跨频道写入"),
    Case("check_jobs.create_unbound_agent", "agent", "unbound",
         "POST /check-jobs", 403, "post", f"{API}/check-jobs",
         body={k: v for k, v in CHECK.items() if k != "task_id"},
         note="原 test_agent_check_requires_bound_task"),
    Case("check_jobs.create_bound_agent", "agent", "bound",
         "POST /check-jobs", 201, "post", f"{API}/check-jobs", body=CHECK,
         note="原 test_agent_check_requires_bound_task"),
    Case("poc_jobs.create_unbound_agent", "agent", "unbound",
         "POST /poc-jobs", 403, "post", f"{API}/poc-jobs", body=POC_SPEC,
         setup="poc_job", note="原 test_agent_cannot_create_unbound_job"),
    Case("poc_jobs.create_bound_agent", "agent", "bound",
         "POST /poc-jobs", 201, "post", f"{API}/poc-jobs",
         body={**POC_SPEC, "task_id": "T-MINE"}, setup="poc_job",
         note="原 test_agent_safe_job_and_human_approval"),
    Case("poc_jobs.list_unbound_agent", "agent", "unbound",
         "GET /poc-jobs", 403, "get", f"{API}/poc-jobs", setup="poc_job",
         note="原 test_agent_unbound_job_denied"),
    Case("poc_jobs.list_bound_agent", "agent", "bound",
         "GET /poc-jobs?task_id=T-MINE", 200, "get",
         f"{API}/poc-jobs?task_id=T-MINE", setup="poc_job",
         note="原 test_agent_read_requires_task_scope"),
    Case("poc_jobs.approve_agent", "agent", "waiting_approval",
         "POST /poc-jobs/{id}/approve", 403, "post",
         f"{API}/poc-jobs/{{poc}}/approve", setup="poc_job_relaxed",
         note="原 test_agent_cannot_approve_or_reject"),
    Case("poc_jobs.approve_human", "human", "waiting_approval",
         "POST /poc-jobs/{id}/approve", 200, "post",
         f"{API}/poc-jobs/{{poc}}/approve", setup="poc_job_relaxed",
         note="原 test_agent_safe_job_and_human_approval"),
    Case("poc_jobs.reject_agent", "agent", "waiting_approval",
         "POST /poc-jobs/{id}/reject", 403, "post",
         f"{API}/poc-jobs/{{poc}}/reject", setup="poc_job_relaxed",
         note="原 test_agent_cannot_approve_or_reject"),
    Case("findings.create_non_reviewer", "agent", "in_progress",
         "POST /tasks/{tid}/findings", 403, "post",
         f"{API}/tasks/{{finding_task}}/findings", body=TOREE_FINDING,
         setup="finding_board", note="原 test_issue_board_end_to_end"),
    Case("findings.create_human", "human", "in_progress",
         "POST /tasks/{tid}/findings", 403, "post",
         f"{API}/tasks/{{finding_task}}/findings", body=TOREE_FINDING,
         setup="finding_board", note="原 test_issue_board_end_to_end"),
    Case("findings.create_reviewer", "agent", "in_progress",
         "POST /tasks/{tid}/findings", 201, "post",
         f"{API}/tasks/{{finding_task}}/findings", principal="reviewer",
         body=TOREE_FINDING, setup="finding_board",
         note="原 test_issue_board_end_to_end"),
    Case("issue_board.complete_non_reviewer", "agent", "in_progress",
         "POST /tasks/{tid}/findings/complete", 403, "post",
         f"{API}/tasks/{{finding_task}}/findings/complete",
         principal="developer", body={"summary": "by developer"},
         setup="finding_board",
         note="service permission: non-reviewer agents stay 403"),
    Case("issue_board.complete_reviewer", "agent", "in_progress",
         "POST /tasks/{tid}/findings/complete", 200, "post",
         f"{API}/tasks/{{finding_task}}/findings/complete",
         principal="reviewer", body={"summary": "reviewer summary"},
         setup="finding_board",
         note="reviewer completion flow unchanged"),
    Case("issue_board.complete_human_reviewer_bound", "human", "in_progress",
         "POST /tasks/{tid}/findings/complete", 403, "post",
         f"{API}/tasks/{{finding_task}}/findings/complete",
         body={"summary": "human cannot bypass reviewer"},
         setup="finding_board",
         note="human fallback only when no reviewer is bound"),
    Case("issue_board.complete_human_no_reviewer", "human", "in_progress",
         "POST /tasks/{tid}/findings/complete", 200, "post",
         f"{API}/tasks/{{human_board_task}}/findings/complete",
         body={"summary": "human final summary"},
         setup="finding_board_no_reviewer",
         note="safe human completion: no reviewers + all findings decided"),

    # --- v1.87.5 review fixes: new endpoints + agent scoping --------------
    Case("system_metrics.agent", "agent", "n/a",
         "GET /system/metrics", 403, "get", f"{API}/system/metrics",
         note="进程级性能指标仅人类可见"),
    Case("system_metrics.system", "system", "n/a",
         "GET /system/metrics", 403, "get", f"{API}/system/metrics",
         principal="system", note="系统伪角色不是自然人"),
    Case("system_metrics.human", "human", "n/a",
         "GET /system/metrics", 200, "get", f"{API}/system/metrics",
         body_check=_check_system_metrics,
         note="人类可读系统性能指标"),
    Case("diagnostics.agent", "agent", "n/a",
         "GET /system/diagnostics", 403, "get", f"{API}/system/diagnostics",
         note="运行日志仅人类可见"),
    Case("diagnostics.human", "human", "n/a",
         "GET /system/diagnostics", 200, "get", f"{API}/system/diagnostics",
         note="人类可读运行日志"),
    Case("frontend_metrics.agent", "agent", "n/a",
         "POST /system/frontend-metrics", 403, "post",
         f"{API}/system/frontend-metrics",
         body={"client_id": "perm-agent", "requests_total": 1},
         note="前端链路指标写入仅人类可用"),
    Case("frontend_metrics.human", "human", "n/a",
         "POST /system/frontend-metrics", 200, "post",
         f"{API}/system/frontend-metrics",
         body={"client_id": "perm-human", "requests_total": 1},
         note="人类可上报前端链路指标"),
    Case("system_invariants.agent", "agent", "n/a",
         "GET /system/invariants", 403, "get", f"{API}/system/invariants",
         note="全局执行不变量审计仅人类可见"),
    Case("system_invariants.human", "human", "n/a",
         "GET /system/invariants", 200, "get", f"{API}/system/invariants",
         note="人类可读执行不变量审计"),
    Case("jobs.submit_agent", "agent", "n/a",
         "POST /jobs", 403, "post", f"{API}/jobs",
         body={"kind": "role.generate",
               "payload": {"slug": "developer", "brief": "x"}},
         note="通用后台作业提交仅人类可用"),
    Case("jobs.submit_human_idempotent", "human", "n/a",
         "POST /jobs", 202, "post", f"{API}/jobs",
         body={"kind": "role.generate",
               "payload": {"slug": "developer", "brief": "权限矩阵"},
               "idempotency_key": "perm-job-key"},
         setup="jobs", body_check=_check_job_reused,
         note="幂等键复用同一后台作业"),
    Case("jobs.get_owner_agent", "agent", "owner",
         "GET /jobs/{id}", 200, "get", f"{API}/jobs/{{job}}",
         principal="developer", setup="jobs",
         note="owner 角色可读自己的后台作业"),
    Case("jobs.get_other_agent", "agent", "other",
         "GET /jobs/{id}", 403, "get", f"{API}/jobs/{{job}}",
         principal="reviewer", setup="jobs",
         note="其他角色不能读不属于自己的后台作业"),
    Case("jobs.get_system", "system", "other",
         "GET /jobs/{id}", 403, "get", f"{API}/jobs/{{job}}",
         principal="system", setup="jobs",
         note="系统伪角色不是作业 owner"),
    Case("jobs.get_human", "human", "owner",
         "GET /jobs/{id}", 200, "get", f"{API}/jobs/{{job}}",
         setup="jobs", note="人类可读任意后台作业"),
    Case("jobs.retry_other_agent", "agent", "other",
         "POST /jobs/{id}/retry", 403, "post",
         f"{API}/jobs/{{job}}/retry", principal="reviewer", setup="jobs",
         note="其他角色不能重试不属于自己的后台作业"),
    Case("jobs.retry_owner_agent", "agent", "owner",
         "POST /jobs/{id}/retry", 200, "post",
         f"{API}/jobs/{{job}}/retry", principal="developer", setup="jobs",
         body_check=_check_job_retry,
         note="owner 角色可重试自己的失败后台作业"),
    Case("jobs.retry_human", "human", "owner",
         "POST /jobs/{id}/retry", 200, "post",
         f"{API}/jobs/{{job}}/retry", setup="jobs",
         note="人类可重试任意失败后台作业"),
    Case("jobs.list_owner_agent", "agent", "owner",
         "GET /jobs", 200, "get", f"{API}/jobs",
         principal="developer", setup="jobs",
         body_check=_check_job_list_owner,
         note="角色列表只返回自己的后台作业"),
    Case("jobs.list_human", "human", "owner",
         "GET /jobs", 200, "get", f"{API}/jobs",
         setup="jobs", body_check=_check_job_list_human,
         note="人类列表可见全部后台作业"),
    Case("task_page.participant_agent", "agent", "participant",
         "GET /tasks/page?scope=all", 200, "get",
         f"{API}/tasks/page?scope=all", principal="developer",
         body_check=_check_task_page_participant,
         note="任务分页只返回 agent 参与的任务"),
    Case("task_page.non_participant_agent", "agent", "non_participant",
         "GET /tasks/page?scope=all", 200, "get",
         f"{API}/tasks/page?scope=all", principal="outsider",
         body_check=_check_task_page_other,
         note="任务分页对非参与任务过滤而非泄露"),
    Case("task_page.human", "human", "n/a",
         "GET /tasks/page", 200, "get", f"{API}/tasks/page",
         note="人类可读任务分页"),
    Case("workflow_summary.task_participant_agent", "agent", "participant",
         "GET /tasks/{tid}/workflow/summary", 200, "get",
         f"{API}/tasks/T-WF/workflow/summary", principal="developer",
         note="参与任务的 agent 可读工作流摘要"),
    Case("workflow_summary.task_non_participant_agent", "agent",
         "non_participant", "GET /tasks/{tid}/workflow/summary", 403, "get",
         f"{API}/tasks/T-WF/workflow/summary", principal="outsider",
         note="非参与任务的 agent 不能读工作流摘要"),
    Case("workflow_summary.workflow_participant_agent", "agent", "participant",
         "GET /workflows/{wid}/summary", 200, "get",
         f"{API}/workflows/{{wf}}/summary", principal="developer",
         note="参与任务的 agent 可按 workflow id 读摘要"),
    Case("workflow_summary.workflow_non_participant_agent", "agent",
         "non_participant", "GET /workflows/{wid}/summary", 403, "get",
         f"{API}/workflows/{{wf}}/summary", principal="outsider",
         note="非参与任务的 agent 不能按 workflow id 读摘要"),
    Case("workflow_summary.human", "human", "n/a",
         "GET /tasks/{tid}/workflow/summary", 200, "get",
         f"{API}/tasks/T-WF/workflow/summary",
         note="人类可读工作流摘要"),
)


def _fmt(value, values: dict):
    if isinstance(value, str):
        return value.format(**values)
    if isinstance(value, dict):
        return {k: _fmt(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_fmt(v, values) for v in value]
    return value


def _headers(case: Case, env: Environ) -> dict:
    if case.role == "human":
        return human_headers()
    return env["sessions"][case.principal]


def _values(case: Case, env: Environ, extra: dict) -> dict:
    tasks = env["tasks"]
    values = {
        "task": tasks["review"] if case.state == "in_review" else tasks["todo"],
        "wf": env["wf"],
        "step": env["steps"]["submitted"],
        "run": env["runs"]["mine"],
        "ws": env["workspaces"]["mine"],
        "draft": env["draft"],
    }
    if case.state == "done":
        values["task"] = tasks["done"]
    elif case.state == "closed":
        values["task"] = tasks["closed"]
    elif case.state == "participant":
        values["task"] = tasks["mine"]
        values["run"] = env["runs"]["mine"]
        values["ws"] = env["workspaces"]["mine"]
    elif case.state == "non_participant":
        values["task"] = tasks["other"]
        values["run"] = env["runs"]["other"]
        values["ws"] = env["workspaces"]["other"]
    elif case.state == "non_participant_parent":
        values["task"] = tasks["other"]
    elif case.state == "participant_parent":
        values["task"] = tasks["mine"]
    elif case.state == "running":
        values["step"] = env["steps"]["running"]
    elif case.state == "bound":
        # bound-other 会话绑定 T-OTHER；查询 T-MINE 越权。
        values["task"] = tasks["mine"]
        if case.case_id.endswith("own_task"):
            values["task"] = tasks["other"]
    elif case.state == "perm":
        values["task"] = tasks["perm"]
    elif case.state == "in_progress":
        values["task"] = extra.get("finding_task", tasks["todo"])
    values.update(extra)
    return values


def test_matrix_rows_are_well_formed():
    ids = [case.case_id for case in CASES]
    assert len(ids) == len(set(ids)), "matrix case_id 必须唯一"
    for case in CASES:
        assert case.role in ("human", "agent", "system"), case.case_id
        assert case.expected in (200, 201, 202, 204, 403, 409), case.case_id


async def _run_case(client, app, monkeypatch, case: Case):
    env = await _seed(client, app)
    extra: dict = {}
    if case.setup:
        extra = await SETUPS[case.setup](client, app, monkeypatch, env)

    values = _values(case, env, extra)
    path = case.path.format(**values)
    kwargs: dict = {"headers": _headers(case, env)}
    if case.body is not None:
        kwargs["json"] = _fmt(case.body, values)
    response = await getattr(client, case.method)(path, **kwargs)
    assert response.status_code == case.expected, (
        f"{case.case_id}: expected {case.expected}, got {response.status_code} "
        f"({case.action}) {response.text}")
    if case.body_check is not None:
        case.body_check(response.json(), values)


@pytest.mark.parametrize("case", CASES, ids=[c.case_id for c in CASES])
async def test_permission_matrix(client, app, monkeypatch, case: Case):
    await _run_case(client, app, monkeypatch, case)


REVIEW_CASE_IDS = {
    "system_metrics.agent", "system_metrics.system", "system_metrics.human",
    "jobs.submit_agent", "jobs.submit_human_idempotent",
    "jobs.get_owner_agent", "jobs.get_other_agent", "jobs.get_system",
    "jobs.get_human", "jobs.retry_other_agent", "jobs.retry_owner_agent",
    "jobs.retry_human", "jobs.list_owner_agent", "jobs.list_human",
    "task_page.participant_agent", "task_page.non_participant_agent",
    "task_page.human", "workflow_summary.task_participant_agent",
    "workflow_summary.task_non_participant_agent",
    "workflow_summary.workflow_participant_agent",
    "workflow_summary.workflow_non_participant_agent",
    "workflow_summary.human",
}
REVIEW_CASES = tuple(case for case in CASES if case.case_id in REVIEW_CASE_IDS)


@pytest.mark.parametrize(
    "case", REVIEW_CASES, ids=[c.case_id for c in REVIEW_CASES])
async def test_v187_review_permission_cases(client, app, monkeypatch,
                                            case: Case):
    await _run_case(client, app, monkeypatch, case)


def test_v187_review_permission_cases_are_present():
    ids = {case.case_id for case in CASES}
    expected = {
        "system_metrics.agent", "system_metrics.system",
        "system_metrics.human",
        "jobs.submit_agent", "jobs.submit_human_idempotent",
        "jobs.get_owner_agent", "jobs.get_other_agent", "jobs.get_system",
        "jobs.get_human", "jobs.retry_other_agent",
        "jobs.retry_owner_agent", "jobs.retry_human",
        "jobs.list_owner_agent", "jobs.list_human",
        "task_page.participant_agent", "task_page.non_participant_agent",
        "task_page.human",
        "workflow_summary.task_participant_agent",
        "workflow_summary.task_non_participant_agent",
        "workflow_summary.workflow_participant_agent",
        "workflow_summary.workflow_non_participant_agent",
        "workflow_summary.human",
    }
    assert expected <= ids
    assert len(CASES) >= 160
