"""Deliverable completeness, directory entries and zip archive endpoints."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.services import task_workspace  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


async def _seed(client, tid: str, steps: list[dict]) -> dict:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id=tid, assignees=["dev"]), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("dev"), json={
        "goal": "deliverable contract", "source_task": tid, "kind": "workflow",
        "tree": {"steps": steps},
    })
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wf = await client.get(f"{API}/tasks/{tid}/workflow", headers=auth_headers())
    return wf.json()


def _touch(tid: str, rel: str, text: str = "x") -> None:
    path = task_workspace.path_for(tid) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


async def test_workflow_step_exposes_deliverable_contract(client):
    steps = [{
        "id": "S3", "title": "实现", "role": "dev",
        "deliverables": [
            {"category": "source", "ref": "work/game"},
            {"category": "tests", "ref": "work/tests", "required": False},
        ],
    }]
    wf = await _seed(client, "T-DLV-CONTRACT", steps)
    step = wf["steps"][0]
    assert [item["category"] for item in step["deliverables"]] == [
        "source", "tests"]


async def test_completeness_reports_missing_core_categories(client):
    steps = [{"id": "S3", "title": "实现", "role": "dev", "deliverables": [
        {"category": "source", "ref": "work/game"},
        {"category": "design", "ref": "docs/spec"},
    ]}]
    await _seed(client, "T-DLV-MISS", steps)

    response = await client.get(
        f"{API}/tasks/T-DLV-MISS/deliverables/completeness",
        headers=auth_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["complete"] is False
    assert body["missing"] == ["source", "design"]


async def test_directory_entries_and_archive_are_bounded_and_authed(client):
    steps = [{"id": "S3", "title": "实现", "role": "dev"}]
    await _seed(client, "T-DLV-DIR", steps)
    _touch("T-DLV-DIR", "work/game/index.html", "<html>ok</html>")
    _touch("T-DLV-DIR", "work/game/js/main.js", "console.log(1)")

    created = await client.post(
        f"{API}/tasks/T-DLV-DIR/deliverables",
        json={"kind": "artifact", "title": "源码", "ref": "work/game",
              "deliverable_category": "source"},
        headers=human_headers())
    assert created.status_code == 201, created.text
    did = created.json()["id"]

    entries = await client.get(
        f"{API}/tasks/T-DLV-DIR/deliverables/{did}/entries",
        headers=auth_headers())
    assert entries.status_code == 200, entries.text
    body = entries.json()
    assert body["count"] == 2
    assert {item["path"] for item in body["entries"]} == {
        "index.html", "js/main.js"}

    archive = await client.get(
        f"{API}/tasks/T-DLV-DIR/deliverables/{did}/archive",
        headers=auth_headers())
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    assert archive.content[:2] == b"PK"
