"""L2 API: 任务交付件自动聚合 + 鉴权文件端点路径安全。

Seam: 真实 FastAPI client + 临时 SQLite + 现有 seed factories。只断言公开 API
返回（状态码 / 内容 / 条目形状），不碰内部 helper。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("anvil.main")
from anvil import config
from anvil.db import open_conn
from anvil.services import task_workspace
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


async def _seed_task_and_workflow(client, tid: str, *, role: str = "developer",
                                  steps: list[dict] | None = None) -> dict:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(role), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=[role]), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers(role), json={
        "goal": "deliverables", "source_task": tid, "kind": "workflow",
        "tree": {"steps": steps or [{"id": "S1", "title": "实现", "role": role}]},
    })
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wf = await client.get(f"{API}/tasks/{tid}/workflow", headers=auth_headers())
    assert wf.status_code == 200, wf.text
    return wf.json()


async def _submit_evidence(client, app, wf: dict, sid: str, evidence: list[dict],
                           *, role: str = "developer") -> None:
    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id=?",
        (wf["id"], sid))
    conn.commit()
    conn.close()
    resp = await client.post(
        f"{API}/workflows/{wf['id']}/steps/{sid}/submit",
        headers=auth_headers(role),
        json={"summary": "完成", "evidence": evidence})
    assert resp.status_code == 200, resp.text


def _set_evidence(app, wf: dict, sid: str, evidence: list[dict]) -> None:
    """直接写 evidence_json，模拟历史/外部写入的任意 ref（含不安全路径）。"""
    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET evidence_json=? WHERE workflow_id=? AND step_id=?",
        (json.dumps(evidence), wf["id"], sid))
    conn.commit()
    conn.close()


def _set_slice_spec(app, wf: dict, sid: str, deliverables: list[str]) -> None:
    """写入切片 spec 的 deliverables 路径（scope 步骤提交后的持久化形态）。"""
    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET slice_spec_json=? "
        "WHERE workflow_id=? AND step_id=?",
        (json.dumps({"acceptance": [], "deliverables": deliverables,
                     "stubs": []}), wf["id"], sid))
    conn.commit()
    conn.close()


def _set_artifact(app, wf: dict, sid: str, files: list[str]) -> None:
    """写入设计步骤 artifact spec（branch/files/sha256/commit）。"""
    conn = open_conn(app.state.db_path)
    spec = {"branch": "design/v1", "files": [
        {"path": path, "sha256": "0" * 64} for path in files]}
    conn.execute(
        "UPDATE workflow_steps SET artifact_json=? "
        "WHERE workflow_id=? AND step_id=?",
        (json.dumps(spec), wf["id"], sid))
    conn.commit()
    conn.close()


async def _first_deliverable_id(client, tid: str) -> str:
    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    assert items, res.text
    return items[0]["id"]


@pytest.mark.asyncio
async def test_deliverables_aggregates_file_artifact_url_and_dedupes(client, app):
    tid = "T-DEL-AGG"
    wf = await _seed_task_and_workflow(client, tid)
    await _submit_evidence(client, app, wf, "S1", [
        {"kind": "file", "ref": "work/out.txt", "label": "输出文件"},
        {"kind": "artifact", "ref": "build/pkg.whl", "label": "构建产物"},
        {"kind": "url", "ref": "https://example.com/doc", "label": "外部文档"},
        {"kind": "url", "ref": "javascript:alert(1)", "label": "坏链接"},
        {"kind": "note", "ref": "note-1", "label": "备注不应出现"},
        {"kind": "file", "ref": "work/out.txt", "label": "重复文件"},
    ])

    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["task_id"] == tid
    assert body["count"] == 3
    assert body["by_kind"] == {"file": 1, "artifact": 1, "url": 1}

    kinds = {item["kind"] for item in body["items"]}
    assert kinds == {"file", "artifact", "url"}   # note 被排除

    file_item = next(item for item in body["items"] if item["kind"] == "file")
    # 同 (kind, ref) 去重，保留第一次出现的说明。
    assert file_item["title"] == "输出文件"
    assert file_item["ref"] == "work/out.txt"
    assert file_item["source"] == "实现"          # 来源步骤标题
    assert "description" in file_item
    assert file_item["openable"] is True

    artifact = next(item for item in body["items"] if item["kind"] == "artifact")
    assert artifact["openable"] is False
    url = next(item for item in body["items"] if item["kind"] == "url")
    assert url["ref"] == "https://example.com/doc"
    assert url["openable"] is False
    # 非 http(s) 的自动 URL 不进入读模型，避免前端渲染成可点击脚本。
    assert all(not item["ref"].startswith("javascript:")
               for item in body["items"])


@pytest.mark.asyncio
async def test_deliverables_includes_slice_spec_paths(client, app):
    tid = "T-DEL-SLICE"
    wf = await _seed_task_and_workflow(client, tid)
    _set_slice_spec(app, wf, "S1", ["src/auth/service.py", "docs/design.md"])

    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["count"] == 2
    items = {item["ref"]: item for item in body["items"]}
    assert set(items) == {"src/auth/service.py", "docs/design.md"}
    declared = items["src/auth/service.py"]
    assert declared["kind"] == "file"
    assert declared["openable"] is True
    assert declared["source"] == "实现"
    assert declared["step_id"] == "S1"


@pytest.mark.asyncio
async def test_deliverables_includes_design_artifact_files(client, app):
    tid = "T-DEL-ARTIFACT"
    wf = await _seed_task_and_workflow(client, tid)
    _set_artifact(app, wf, "S1", ["docs/design.md", "src/auth/service.py"])

    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["count"] == 2
    assert body["by_kind"] == {"file": 0, "artifact": 2, "url": 0}
    items = {item["ref"]: item for item in body["items"]}
    design = items["docs/design.md"]
    assert design["kind"] == "artifact"
    assert design["openable"] is False
    assert design["source"] == "实现"


@pytest.mark.asyncio
async def test_deliverables_dedupes_slice_and_artifact_against_evidence(client, app):
    tid = "T-DEL-DEDUPE"
    wf = await _seed_task_and_workflow(client, tid)
    await _submit_evidence(client, app, wf, "S1", [
        # 冗余分隔符经 normalized_ref 折叠后应与切片声明同键。
        {"kind": "file", "ref": "src//auth/service.py", "label": "实现文件"},
        {"kind": "artifact", "ref": "docs/design.md", "label": "设计产物"},
    ])
    _set_slice_spec(app, wf, "S1", ["src/auth/service.py", "src/auth/extra.py"])
    _set_artifact(app, wf, "S1", ["docs/design.md"])

    res = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    # 重叠项折叠：file 归一化后与证据同键；artifact 同键；新增 extra.py 保留。
    assert body["count"] == 3
    assert body["by_kind"] == {"file": 2, "artifact": 1, "url": 0}
    files = {i["ref"]: i for i in body["items"] if i["kind"] == "file"}
    assert set(files) == {"src//auth/service.py", "src/auth/extra.py"}
    artifact = next(i for i in body["items"] if i["kind"] == "artifact")
    # 证据条目先出现，保留其说明。
    assert files["src//auth/service.py"]["title"] == "实现文件"
    assert artifact["title"] == "设计产物"


@pytest.mark.asyncio
async def test_slice_declared_file_opens_via_deterministic_id(client, app):
    tid = "T-DEL-SLICE-OPEN"
    wf = await _seed_task_and_workflow(client, tid)
    target = task_workspace.path_for(tid) / "src" / "auth" / "service.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("login stub", encoding="utf-8")
    _set_slice_spec(app, wf, "S1", ["src/auth/service.py"])

    did = await _first_deliverable_id(client, tid)
    first = await client.get(f"{API}/tasks/{tid}/deliverables", headers=auth_headers())
    assert [i["id"] for i in first.json()["items"]] == [did]
    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == 200, res.text
    assert res.content == b"login stub"


@pytest.mark.asyncio
async def test_deliverables_classify_core_and_process(client, app):
    tid = "T-DEL-CATEGORY"
    wf = await _seed_task_and_workflow(client, tid)
    await _submit_evidence(client, app, wf, "S1", [
        {"kind": "file", "ref": "work/out.txt", "label": "输出文件"},
        {"kind": "artifact", "ref": "build/pkg.whl", "label": "构建产物"},
        {"kind": "url", "ref": "https://example.com/doc", "label": "外部文档"},
    ])

    body = (await client.get(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers())).json()
    assert body["count"] == 3
    assert body["core_count"] == 2          # URL 与产品区 artifact 算核心
    assert body["process_count"] == 1       # work/ 下的过程文件
    assert body["by_category"] == {"core": 2, "process": 1}
    categories = {item["kind"]: item["category"] for item in body["items"]}
    assert categories == {"file": "process", "artifact": "core", "url": "core"}
    assert all(item["finding_id"] is None for item in body["items"])


@pytest.mark.asyncio
async def test_deliverables_product_paths_are_core(client, app):
    tid = "T-DEL-PRODUCT-CORE"
    wf = await _seed_task_and_workflow(client, tid)
    await _submit_evidence(client, app, wf, "S1", [
        {"kind": "file", "ref": "src/main.py", "label": "源码入口"},
        {"kind": "artifact", "ref": "dist", "label": "构建产物"},
        {"kind": "file", "ref": "work/run.log", "label": "运行日志"},
        {"kind": "artifact", "ref": "tests/fixtures", "label": "测试夹具"},
    ])

    body = (await client.get(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers())).json()
    categories = {item["ref"]: item["category"] for item in body["items"]}
    assert categories == {
        "src/main.py": "core",
        "dist": "core",
        "work/run.log": "process",
        "tests/fixtures": "process",
    }
    assert body["core_count"] == 2
    assert body["process_count"] == 2


@pytest.mark.asyncio
async def test_declared_and_design_outputs_promote_process_to_core(client, app):
    tid = "T-DEL-PROMOTE"
    wf = await _seed_task_and_workflow(client, tid)
    # 证据先出现为 process；同键的切片声明/设计产物随后把它提升为 core。
    _set_evidence(app, wf, "S1", [
        {"kind": "file", "ref": "src//auth/service.py", "label": "实现文件",
         "description": "证据说明"},
        {"kind": "artifact", "ref": "docs/design.md", "label": "设计产物"},
    ])
    _set_slice_spec(app, wf, "S1", ["src/auth/service.py"])
    _set_artifact(app, wf, "S1", ["docs/design.md"])

    body = (await client.get(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers())).json()
    assert body["count"] == 2
    assert body["core_count"] == 2
    assert body["process_count"] == 0
    items = {(item["kind"], item["ref"]): item for item in body["items"]}
    promoted = items[("file", "src//auth/service.py")]
    assert promoted["category"] == "core"
    # 提升保留先出现者的标题/说明/稳定 id（引用仍可解析）。
    assert promoted["title"] == "实现文件"
    assert promoted["description"] == "证据说明"
    assert promoted["id"].startswith("dlv_")
    assert items[("artifact", "docs/design.md")]["category"] == "core"


@pytest.mark.asyncio
async def test_deliverables_empty_without_workflow(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("developer"), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-DEL-EMPTY", assignees=["developer"]), headers=auth_headers())

    res = await client.get(f"{API}/tasks/T-DEL-EMPTY/deliverables", headers=auth_headers())
    assert res.status_code == 200, res.text
    assert res.json()["count"] == 0
    assert res.json()["items"] == []


@pytest.mark.asyncio
async def test_file_deliverable_opens_via_authenticated_endpoint(client, app):
    tid = "T-DEL-FILE"
    wf = await _seed_task_and_workflow(client, tid)
    workspace = task_workspace.path_for(tid)
    target = workspace / "work" / "out.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("hello deliverables", encoding="utf-8")
    await _submit_evidence(client, app, wf, "S1", [
        {"kind": "file", "ref": "work/out.txt", "label": "输出文件"}])

    did = await _first_deliverable_id(client, tid)
    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == 200, res.text
    assert res.content == b"hello deliverables"


@pytest.mark.asyncio
async def test_file_endpoint_allows_absolute_path_under_repo_root(client, app):
    tid = "T-DEL-ABS-OK"
    wf = await _seed_task_and_workflow(client, tid)
    repo_file = Path(config.REPOS_DIR) / "pkg" / "out.txt"
    repo_file.parent.mkdir(parents=True, exist_ok=True)
    repo_file.write_text("repo file", encoding="utf-8")
    _set_evidence(app, wf, "S1", [
        {"kind": "file", "ref": str(repo_file), "label": "仓库内绝对路径"}])

    did = await _first_deliverable_id(client, tid)
    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == 200, res.text
    assert res.content == b"repo file"


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe_ref, expected_status", [
    ("../../etc/passwd", 400),
    ("work/../../escape.txt", 400),
    ("/etc/passwd", 400),
    ("work", 400),                       # 目录
    ("work/link.txt", 400),              # symlink 逃逸
    ("work/missing.txt", 404),           # 不存在的文件
])
async def test_file_endpoint_rejects_unsafe_paths(client, app, unsafe_ref, expected_status):
    tid = "T-DEL-UNSAFE"
    wf = await _seed_task_and_workflow(client, tid)
    workspace = task_workspace.path_for(tid)
    (workspace / "work").mkdir(parents=True, exist_ok=True)
    link = workspace / "work" / "link.txt"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to("/etc/hosts")
    _set_evidence(app, wf, "S1", [
        {"kind": "file", "ref": unsafe_ref, "label": "危险路径"}])

    did = await _first_deliverable_id(client, tid)
    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == expected_status, res.text


@pytest.mark.asyncio
async def test_file_endpoint_404_for_non_file_kind(client, app):
    tid = "T-DEL-URL"
    wf = await _seed_task_and_workflow(client, tid)
    await _submit_evidence(client, app, wf, "S1", [
        {"kind": "url", "ref": "https://example.com/x", "label": "链接"}])

    did = await _first_deliverable_id(client, tid)
    res = await client.get(
        f"{API}/tasks/{tid}/deliverables/{did}/file", headers=auth_headers())
    assert res.status_code == 404, res.text
