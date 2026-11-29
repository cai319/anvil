"""设计步骤产物门禁的 API 接缝：packet 暴露 branch/commit/指纹，审批被拦截后可放行。"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from anvil import config
from anvil.db import open_conn
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

REPO = "main-project"


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    _git(root, "config", "user.email", "qa@example.com")
    _git(root, "config", "user.name", "QA")


def _commit(root: Path, branch: str, files: dict[str, str], message: str) -> str:
    _git(root, "checkout", "-q", "-B", branch)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _seed(client, task_id: str = "T-ART") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id=task_id, assignees=["developer"]), headers=auth_headers())


@pytest.mark.asyncio
async def test_artifact_gate_api_blocks_approval_until_branch_matches(client, app):
    repo = Path(config.REPOS_DIR) / REPO
    old = "design v1.0\n"
    new = "design v1.1 final\n"
    _init_repo(repo)
    _commit(repo, "main", {"docs/design.md": old}, "v1.0")
    _commit(repo, "design/v1.1", {"docs/design.md": old}, "stale v1.1")

    await _seed(client)
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("developer"), json={
        "goal": "artifact gate", "source_task": "T-ART", "kind": "workflow",
        "tree": {"steps": [{
            "id": "S1", "title": "设计定稿", "role": "developer", "gate": True,
            "artifact": {
                "branch": "design/v1.1",
                "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
            },
        }]},
    })
    assert draft.status_code == 201, draft.text
    approved = await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                                 json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wf = (await client.get(f"{API}/tasks/T-ART/workflow",
                           headers=auth_headers())).json()
    conn = open_conn(app.state.db_path)
    conn.execute("UPDATE workflow_steps SET status='running' "
                 "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    conn.close()

    submitted = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/submit",
        headers=auth_headers("developer"), json={"summary": "设计完成"})
    assert submitted.status_code == 200, submitted.text

    packet = await client.get(
        f"{API}/workflows/{wf['id']}/steps/S1/packet", headers=human_headers())
    assert packet.status_code == 200, packet.text
    body = packet.json()
    assert body["packet"]["artifact"]["spec"]["branch"] == "design/v1.1"
    verification = body["packet"]["artifact"]["verification"]
    assert verification["ok"] is False
    assert verification["files"][0]["path"] == "docs/design.md"
    assert body["step"]["artifact_verification"]["ok"] is False

    blocked = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/review", headers=human_headers(),
        json={"approve": True, "feedback": "通过"})
    assert blocked.status_code == 409, blocked.text
    assert "artifact_gate_failed" in blocked.text

    commit = _commit(repo, "design/v1.1", {"docs/design.md": new}, "v1.1")
    passed = await client.post(
        f"{API}/workflows/{wf['id']}/steps/S1/review", headers=human_headers(),
        json={"approve": True, "feedback": "通过"})
    assert passed.status_code == 200, passed.text
    step = next(s for s in passed.json()["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    verification = step["artifact_verification"]
    assert verification["ok"] is True
    assert verification["commit"] == commit
    assert verification["files"][0]["actual_sha256"] == _sha(new)
