"""L2 API: 任务交付件显式登记（表 + CRUD）与自动聚合按 (kind, ref) 合并。

Seam: 真实 FastAPI client + 临时 SQLite；断言公开 API 返回（状态码 / 条目形状 /
合并结果）与写权限，不碰内部 helper。自动条目通过 workflow step evidence 产生，
显式条目通过 POST/PATCH/DELETE。显式条目覆盖同键自动条目的标题/说明/来源。
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn
from anvil.services import deliverables, task_workspace
from anvil.util import now_iso
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


async def _seed_task(client, tid: str = "T-DEL-CRUD",
                     assignees: tuple[str, ...] = ("developer",)) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for role in assignees:
        await client.post(f"{API}/roles", json=role_payload(role), headers=auth_headers())
    resp = await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=list(assignees)), headers=auth_headers())
    assert resp.status_code == 201, resp.text


async def _seed_workflow_evidence(client, app, tid: str, evidence: list[dict],
                                  *, role: str = "developer") -> dict:
    await _seed_task(client, tid, assignees=(role,))
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers(role), json={
        "goal": "deliverables", "source_task": tid, "kind": "workflow",
        "tree": {"steps": [{"id": "S1", "title": "实现", "role": role}]},
    })
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wf = (await client.get(f"{API}/tasks/{tid}/workflow", headers=auth_headers())).json()

    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id=?",
        (wf["id"], "S1"))
    conn.commit()
    conn.close()
    resp = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/submit",
        headers=auth_headers(role),
        json={"summary": "完成", "evidence": evidence})
    assert resp.status_code == 200, resp.text
    return wf


def _session(app, token: str, role: str, task_id: str | None = None) -> dict:
    """真实会话 token：命中 sessions 表后按角色做对象级授权（非测试旁路）。"""
    conn = open_conn(app.state.db_path)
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


async def _list(client, tid: str) -> dict:
    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.asyncio
async def test_explicit_deliverable_crud_roundtrip(client, app):
    tid = "T-DEL-CRUD"
    await _seed_task(client, tid)

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "title": "最终报告", "description": "含结论与风险",
        "ref": "work/report.md"})
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["origin"] == "explicit"
    assert item["editable"] is True
    assert item["title"] == "最终报告"
    assert item["ref"] == "work/report.md"
    assert item["openable"] is True
    assert item["created_by"] == "qa-role"
    did = item["id"]

    body = await _list(client, tid)
    assert body["count"] == 1
    assert body["items"][0]["id"] == did
    assert body["items"][0]["source"]
    assert body["by_kind"]["file"] == 1

    patched = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=auth_headers(),
        json={"title": "改名报告", "description": "新说明"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "改名报告"
    assert patched.json()["description"] == "新说明"
    assert (await _list(client, tid))["items"][0]["title"] == "改名报告"

    deleted = await client.delete(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=auth_headers())
    assert deleted.status_code == 204, deleted.text
    assert (await _list(client, tid))["count"] == 0


@pytest.mark.asyncio
async def test_explicit_entry_overrides_auto_entry_by_kind_and_ref(client, app):
    tid = "T-DEL-MERGE"
    await _seed_workflow_evidence(client, app, tid, [
        {"kind": "file", "ref": "work/out.txt", "label": "自动标题",
         "description": "自动说明"}])

    auto = await _list(client, tid)
    assert auto["count"] == 1
    auto_item = auto["items"][0]
    assert auto_item["origin"] == "auto"
    assert auto_item["editable"] is False

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/out.txt", "title": "人工标题",
        "description": "人工说明"})
    assert created.status_code == 201, created.text

    merged = await _list(client, tid)
    assert merged["count"] == 1
    item = merged["items"][0]
    assert item["id"] == created.json()["id"]
    assert item["origin"] == "explicit"
    assert item["editable"] is True
    # 显式说明优先，自动条目不再重复堆叠。
    assert item["title"] == "人工标题"
    assert item["description"] == "人工说明"
    assert "显式登记" in item["source"]


@pytest.mark.asyncio
async def test_duplicate_explicit_key_is_conflict_after_normalization(client, app):
    tid = "T-DEL-DUP"
    await _seed_task(client, tid)
    first = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/out.txt", "title": "第一次"})
    assert first.status_code == 201, first.text

    dup = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "./work/out.txt", "title": "第二次"})
    assert dup.status_code == 409, dup.text


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"kind": "file", "ref": "work/out.txt"},                       # 缺 title
    {"kind": "file", "ref": "work/out.txt", "title": "   "},       # 空白 title
    {"kind": "file", "title": "标题"},                             # 缺 ref
    {"kind": "file", "ref": "   ", "title": "标题"},               # 空白 ref
    {"kind": "bogus", "ref": "work/out.txt", "title": "标题"},     # 非法 kind
    {"kind": "url", "ref": "ftp://example.com/x", "title": "链接"},  # 非 http(s)
    {"kind": "url", "ref": "not-a-url", "title": "链接"},
])
async def test_create_rejects_invalid_fields(client, app, payload):
    tid = "T-DEL-INVALID"
    await _seed_task(client, tid)
    res = await client.post(f"{API}/tasks/{tid}/deliverables",
                            headers=auth_headers(), json=payload)
    assert res.status_code == 422, res.text


@pytest.mark.asyncio
async def test_agent_non_participant_cannot_write_but_participant_can(client, app):
    tid = "T-DEL-PERM"
    await _seed_task(client, tid, assignees=("developer",))

    intruder = _session(app, "intruder-token", "intruder")
    denied = await client.post(f"{API}/tasks/{tid}/deliverables", headers=intruder, json={
        "kind": "file", "ref": "work/x.txt", "title": "越权"})
    assert denied.status_code == 403, denied.text

    participant = _session(app, "developer-token", "developer")
    allowed = await client.post(f"{API}/tasks/{tid}/deliverables", headers=participant, json={
        "kind": "file", "ref": "work/y.txt", "title": "参与角色登记"})
    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["created_by"] == "developer"


@pytest.mark.asyncio
async def test_human_can_manage_explicit_deliverables(client, app):
    tid = "T-DEL-HUMAN"
    await _seed_task(client, tid)
    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=human_headers(), json={
        "kind": "note", "ref": "note-1", "title": "人工备注", "description": "补充说明"})
    assert created.status_code == 201, created.text
    assert created.json()["created_by"] == "human"
    did = created.json()["id"]

    patched = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=human_headers(),
        json={"description": "改过的说明"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "改过的说明"

    assert (await client.delete(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=human_headers())).status_code == 204


@pytest.mark.asyncio
async def test_auto_entries_are_read_only_through_explicit_endpoints(client, app):
    tid = "T-DEL-READONLY"
    await _seed_workflow_evidence(client, app, tid, [
        {"kind": "file", "ref": "work/out.txt", "label": "自动"}])
    auto_id = (await _list(client, tid))["items"][0]["id"]

    patched = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{auto_id}", headers=auth_headers(),
        json={"title": "试图改自动条目"})
    assert patched.status_code == 404, patched.text

    deleted = await client.delete(
        f"{API}/tasks/{tid}/deliverables/{auto_id}", headers=auth_headers())
    assert deleted.status_code == 404, deleted.text


@pytest.mark.asyncio
async def test_explicit_file_opens_via_authenticated_file_endpoint(client, app):
    tid = "T-DEL-EXPLICIT-FILE"
    await _seed_task(client, tid)
    workspace = task_workspace.path_for(tid)
    target = workspace / "work" / "report.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("explicit deliverables", encoding="utf-8")

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/report.md", "title": "报告"})
    assert created.status_code == 201, created.text
    did = created.json()["id"]

    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == 200, res.text
    assert res.content == b"explicit deliverables"


def _insert_finding(app, tid: str, fid: str, *, task_id: str | None = None) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            (fid, task_id or tid, "auditor", now_iso(), now_iso()))
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_explicit_deliverable_links_and_clears_finding(client, app):
    tid = "T-DEL-FINDING"
    await _seed_task(client, tid)
    _insert_finding(app, tid, "F-1")

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "poc/repro.py", "title": "PoC 脚本",
        "finding_id": "F-1"})
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["finding_id"] == "F-1"
    assert item["category"] == "core"
    did = item["id"]

    # finding 关联条目从任务交付件页移出。
    listed = await _list(client, tid)
    assert listed["count"] == 0
    assert listed["items"] == []
    assert listed["core_count"] == 0

    # 显式清空：PATCH null 解除关联，条目回到任务页。
    cleared = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=auth_headers(),
        json={"finding_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["finding_id"] is None
    assert (await _list(client, tid))["count"] == 1
    assert (await _list(client, tid))["items"][0]["finding_id"] is None

    # 重新关联后可以再次解除，行保留。
    relinked = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{did}", headers=auth_headers(),
        json={"finding_id": "F-1"})
    assert relinked.status_code == 200, relinked.text
    assert relinked.json()["finding_id"] == "F-1"
    assert (await _list(client, tid))["count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("finding_id", ["F-missing", "F-other-task"])
async def test_finding_link_rejects_missing_or_cross_task(client, app, finding_id):
    tid = "T-DEL-FINDING-BAD"
    await _seed_task(client, tid)
    if finding_id == "F-other-task":
        _insert_finding(app, "T-OTHER-TASK", finding_id, task_id="T-OTHER-TASK")

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/x.txt", "title": "越界", "finding_id": finding_id})
    assert created.status_code == 422, created.text

    ok = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/x.txt", "title": "正常"})
    assert ok.status_code == 201, ok.text
    patched = await client.patch(
        f"{API}/tasks/{tid}/deliverables/{ok.json()['id']}",
        headers=auth_headers(), json={"finding_id": finding_id})
    assert patched.status_code == 422, patched.text


@pytest.mark.asyncio
async def test_explicit_override_of_process_auto_entry_is_core(client, app):
    tid = "T-DEL-MERGE-CORE"
    await _seed_workflow_evidence(client, app, tid, [
        {"kind": "file", "ref": "work/out.txt", "label": "自动标题"}])

    auto = await _list(client, tid)
    assert auto["items"][0]["category"] == "process"
    assert auto["process_count"] == 1

    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": "work/out.txt", "title": "人工标题"})
    assert created.status_code == 201, created.text

    merged = await _list(client, tid)
    assert merged["count"] == 1
    assert merged["core_count"] == 1
    assert merged["process_count"] == 0
    assert merged["items"][0]["origin"] == "explicit"
    assert merged["items"][0]["category"] == "core"


@pytest.mark.asyncio
async def test_explicit_absolute_workspace_path_dedupes_auto_relative(client, app):
    tid = "T-DEL-ABS-DEDUPE"
    await _seed_workflow_evidence(client, app, tid, [
        {"kind": "file", "ref": "docs/spec/rules.md", "label": "自动标题"}])

    absolute = str(task_workspace.path_for(tid) / "docs/spec/rules.md")
    created = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": absolute, "title": "人工标题"})
    assert created.status_code == 201, created.text

    merged = await _list(client, tid)
    assert merged["count"] == 1
    assert merged["items"][0]["origin"] == "explicit"
    assert merged["items"][0]["title"] == "人工标题"
    assert merged["items"][0]["category"] == "core"


@pytest.mark.asyncio
async def test_explicit_deliverables_are_capped_at_category_level(client, app):
    """按属性分类登记；超过上限拒绝逐文件堆叠。"""
    tid = "T-DEL-CAP"
    await _seed_task(client, tid)
    conn = open_conn(app.state.db_path)
    try:
        for index in range(deliverables.MAX_EXPLICIT_DELIVERABLES):
            deliverables.create_explicit(
                conn, tid, kind="artifact", title=f"类别 {index}",
                ref=f"category-{index}", description="类别入口")
    finally:
        conn.close()

    resp = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "artifact", "title": "再来一个文件", "ref": "category-extra"})
    assert resp.status_code == 422, resp.text
    assert "按属性分类" in resp.text
