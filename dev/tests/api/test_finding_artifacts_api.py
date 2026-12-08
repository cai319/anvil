"""L2 API: finding 关联产物（显式交付件 + POC artifacts）与单 finding 隔离。

Seam: 真实 FastAPI client + 临时 SQLite。finding 通过 DB 插入（本测试只验证
读模型归集），POC 作业/产物直接落表，交付件走公开 POST/PATCH/DELETE。
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)
from tests.api.conftest import agent_headers

pytestmark = pytest.mark.usefixtures("client")


async def _seed_task(client, tid: str = "T-FA") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("developer"), headers=auth_headers())
    resp = await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=["developer"]), headers=human_headers())
    assert resp.status_code == 201, resp.text


def _enable_board(app, tid: str) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET issue_board_enabled=1 WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()


def _insert_finding(app, fid: str, tid: str) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO task_findings (id, task_id, author_role, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            (fid, tid, "auditor", now_iso(), now_iso()))
        conn.commit()
    finally:
        conn.close()


def _insert_poc_job(app, job_id: str, tid: str, fid: str, *, kind: str = "poc",
                    artifacts: list[tuple[str, int]] | None = None) -> None:
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sandbox_jobs "
            "(id, kind, task_id, finding_id, created_by, created_by_type, tier, "
            " profile, spec_json, spec_hash, status, approval_status, "
            " created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, kind, tid, fid, "human", "human", "strict", "safe",
             "{}", "hash", "succeeded", "not_required", now, now))
        for rel_path, size in artifacts or []:
            conn.execute(
                "INSERT INTO sandbox_job_artifacts "
                "(job_id, rel_path, size_bytes, sha256, created_at) "
                "VALUES (?,?,?,?,?)",
                (job_id, rel_path, size, "0" * 64, now))
        conn.commit()
    finally:
        conn.close()


async def _link_deliverable(client, tid: str, ref: str, fid: str) -> dict:
    resp = await client.post(f"{API}/tasks/{tid}/deliverables", headers=auth_headers(), json={
        "kind": "file", "ref": ref, "title": ref, "finding_id": fid})
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_finding_artifacts_isolated_per_finding(client, app):
    tid = "T-FA"
    await _seed_task(client, tid)
    _insert_finding(app, "F-1", tid)
    _insert_finding(app, "F-2", tid)
    await _link_deliverable(client, tid, "poc/f1.py", "F-1")
    await _link_deliverable(client, tid, "poc/f2.py", "F-2")
    _insert_poc_job(app, "job-f1", tid, "F-1", artifacts=[
        ("out/f1.log", 12), ("out/f1.bin", 34)])
    _insert_poc_job(app, "job-f2", tid, "F-2", artifacts=[("out/f2.log", 56)])
    # check 作业不归到 finding，即使 finding_id 非空。
    _insert_poc_job(app, "chk-f1", tid, "F-1", kind="check",
                    artifacts=[("out/check.log", 1)])

    res = await client.get(
        f"{API}/tasks/{tid}/findings/F-1/artifacts", headers=human_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["task_id"] == tid
    assert body["finding_id"] == "F-1"
    assert body["deliverable_count"] == 1
    assert [d["ref"] for d in body["deliverables"]] == ["poc/f1.py"]
    assert all(d["finding_id"] == "F-1" for d in body["deliverables"])
    assert body["poc_artifact_count"] == 2
    assert body["count"] == 3
    assert [job["id"] for job in body["poc_jobs"]] == ["job-f1"]
    artifacts = body["poc_jobs"][0]["artifacts"]
    assert [a["rel_path"] for a in artifacts] == ["out/f1.bin", "out/f1.log"]
    assert all(a["job_id"] == "job-f1" for a in artifacts)
    assert all(a["removed_at"] is None for a in artifacts)

    # F2 只能看到自己的交付件与产物。
    other = (await client.get(
        f"{API}/tasks/{tid}/findings/F-2/artifacts", headers=human_headers())).json()
    assert [d["ref"] for d in other["deliverables"]] == ["poc/f2.py"]
    assert [job["id"] for job in other["poc_jobs"]] == ["job-f2"]
    assert other["poc_artifact_count"] == 1

    # 任务交付件页同时排除 F1/F2 关联条目。
    listing = (await client.get(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers())).json()
    assert listing["count"] == 0
    assert listing["items"] == []


@pytest.mark.asyncio
async def test_finding_artifacts_empty_structure(client, app):
    tid = "T-FA-EMPTY"
    await _seed_task(client, tid)
    _insert_finding(app, "F-empty", tid)

    res = await client.get(
        f"{API}/tasks/{tid}/findings/F-empty/artifacts", headers=human_headers())
    assert res.status_code == 200, res.text
    assert res.json() == {
        "task_id": tid, "finding_id": "F-empty", "count": 0,
        "deliverable_count": 0, "poc_artifact_count": 0,
        "deliverables": [], "poc_jobs": [],
        # H2: resolved evidence is additive on the artifact view.
        "evidence": [],
    }


@pytest.mark.asyncio
async def test_finding_artifacts_404_for_finding_of_other_task(client, app):
    tid = "T-FA-404"
    await _seed_task(client, tid)
    await _seed_task(client, "T-FA-OTHER")
    _insert_finding(app, "F-other", "T-FA-OTHER")

    res = await client.get(
        f"{API}/tasks/{tid}/findings/F-other/artifacts", headers=human_headers())
    assert res.status_code == 404, res.text

    missing = await client.get(
        f"{API}/tasks/{tid}/findings/F-nope/artifacts", headers=human_headers())
    assert missing.status_code == 404, missing.text


@pytest.mark.asyncio
async def test_finding_artifacts_403_for_non_participant_agent(client, app):
    tid = "T-FA-403"
    await _seed_task(client, tid)
    _insert_finding(app, "F-1", tid)
    intruder = agent_headers(app, "intruder", "intruder-token")

    res = await client.get(
        f"{API}/tasks/{tid}/findings/F-1/artifacts", headers=intruder)
    assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_deleting_finding_unlinks_deliverables_and_keeps_rows(client, app):
    tid = "T-FA-DELETE"
    await _seed_task(client, tid)
    _enable_board(app, tid)
    _insert_finding(app, "F-del", tid)
    deliverable = await _link_deliverable(client, tid, "poc/f-del.py", "F-del")
    _insert_poc_job(app, "job-del", tid, "F-del", artifacts=[("out/del.log", 7)])

    deleted = await client.delete(
        f"{API}/tasks/{tid}/findings/F-del", headers=human_headers())
    assert deleted.status_code == 204, deleted.text

    # 交付件保留并回到任务页，finding_id 清空。
    listing = (await client.get(
        f"{API}/tasks/{tid}/deliverables", headers=auth_headers())).json()
    assert listing["count"] == 1
    assert listing["items"][0]["id"] == deliverable["id"]
    assert listing["items"][0]["finding_id"] is None

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT finding_id FROM task_deliverables WHERE id=?",
            (deliverable["id"],)).fetchone()
        assert row is not None and row["finding_id"] is None
        # POC 作业保持现状（不级联删除）。
        assert conn.execute(
            "SELECT 1 FROM sandbox_jobs WHERE id='job-del'").fetchone() is not None
    finally:
        conn.close()

    # finding 已删除：产物端点返回 404。
    gone = await client.get(
        f"{API}/tasks/{tid}/findings/F-del/artifacts", headers=human_headers())
    assert gone.status_code == 404, gone.text
