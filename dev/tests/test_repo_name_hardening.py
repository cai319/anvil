"""仓库名路径加固（#145）：拒绝 `.`/`..`/越界路径，校验站点行为一致。

统一校验点：
- 任务创建/更新（services.tasks.create / update）
- 产物门禁（services.artifact_gate.verify_spec）
- worktree 创建（services.runs._create_worktree）
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import artifact_gate
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError, now_iso, safe_repo_segment, validate_repo_name
from tests.conftest import API, auth_headers, task_payload

MALICIOUS = [
    ".",
    "..",
    "...",
    "a/../../b",
    "a/../b",
    "../escape",
    "/etc/passwd",
    "C:\\Windows\\system32",
    "\\\\server\\share",
    "a\\..\\b",
]

VALID = ["openssl-4.0.1", "knowledge_repo", "main", "OpenSSL-4.0.1"]


def _conn(tmp_path: Path):
    return connect(str(tmp_path / "repo-hardening.db"))


def _git_init(root: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "qa@example.com"],
                   check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "QA"], check=True)
    (root / "f.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "init"], check=True)


# ---- 统一校验函数 -------------------------------------------------------


def test_validate_repo_name_rejects_dot_segments_and_escapes():
    for bad in MALICIOUS:
        with pytest.raises(ValueError):
            validate_repo_name(bad)

    for good in VALID:
        assert validate_repo_name(good) == good
    assert validate_repo_name(None) is None


def test_safe_repo_segment_is_single_component_under_root(tmp_path):
    root = (tmp_path / "repos").resolve()
    for bad in MALICIOUS:
        segment = safe_repo_segment(bad)
        assert segment and "/" not in segment and "\\" not in segment
        assert (root / segment).resolve().relative_to(root)
    for good in VALID:
        assert safe_repo_segment(good) == good


# ---- 任务创建 / 更新 ----------------------------------------------------


def test_task_create_rejects_malicious_repo(tmp_path):
    conn = _conn(tmp_path)
    for bad in MALICIOUS:
        with pytest.raises(ConflictError):
            tasks_service.create(conn, title="t", repo=bad)
        with pytest.raises(ConflictError):
            tasks_service.create(conn, title="t", source_repo=bad)


def test_task_create_accepts_valid_repo_names(tmp_path):
    conn = _conn(tmp_path)
    for i, good in enumerate(VALID):
        task = tasks_service.create(conn, id=f"OK-{i}", title="t", repo=good)
        assert task["repo"] == good


def test_task_update_rejects_malicious_repo(tmp_path):
    conn = _conn(tmp_path)
    task = tasks_service.create(conn, id="UPD-1", title="t", repo="main")
    for bad in MALICIOUS:
        with pytest.raises(ConflictError):
            tasks_service.update(conn, task["id"], repo=bad)


@pytest.mark.asyncio
async def test_api_create_task_rejects_malicious_repo(client):
    for i, bad in enumerate(MALICIOUS):
        r = await client.post(
            f"{API}/tasks",
            json=task_payload(id_=f"BAD-{i}", repo=bad),
            headers=auth_headers(),
        )
        assert r.status_code == 409, (bad, r.status_code, r.text)

    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="GOOD-API", repo="openssl-4.0.1"),
        headers=auth_headers(),
    )
    assert r.status_code == 201, r.text
    assert r.json()["repo"] == "openssl-4.0.1"


# ---- 产物门禁 -----------------------------------------------------------


def test_artifact_gate_rejects_malicious_repo(tmp_path, monkeypatch):
    repos = tmp_path / "repos"
    repos.mkdir()
    monkeypatch.setattr(config, "REPOS_DIR", repos)
    spec = {"branch": "design/v1", "files": []}
    for bad in MALICIOUS:
        result = artifact_gate.verify_spec(spec, task={"repo": bad})
        assert result["ok"] is False
        assert any(str(e).startswith("invalid_repo") for e in result["errors"])
        if "repo_path" in result:
            Path(result["repo_path"]).resolve().relative_to(repos.resolve())


# ---- worktree 创建 ------------------------------------------------------


def test_worktree_creation_rejects_repo_escape(tmp_path, monkeypatch):
    nested = tmp_path / "nested"
    repos = nested / "repos"
    repos.mkdir(parents=True)
    # 诱饵：REPOS_DIR/".." 是一个真实 git 仓库，验证旧拼接会逃出 REPOS_DIR。
    _git_init(nested)
    monkeypatch.setattr(config, "REPOS_DIR", repos)
    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,repo,created_at,updated_at) "
        "VALUES ('T1','t','todo','..',?,?)", (now, now))
    conn.commit()

    worktree = tmp_path / "escaped-worktree"
    created = runs_service._create_worktree(conn, "run-1", "qa", "T1", worktree)

    assert created is False
    assert not worktree.exists()


def test_worktree_creation_accepts_valid_repo_name(tmp_path, monkeypatch):
    repos = tmp_path / "repos"
    repos.mkdir()
    repo = repos / "main-project"
    _git_init(repo)
    monkeypatch.setattr(config, "REPOS_DIR", repos)
    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,repo,created_at,updated_at) "
        "VALUES ('T2','t','todo','main-project',?,?)", (now, now))
    conn.commit()

    worktree = tmp_path / "worktrees" / "run-2"
    worktree.parent.mkdir(parents=True)
    created = runs_service._create_worktree(conn, "run-2", "qa", "T2", worktree)

    assert created is True
    assert (worktree / "f.txt").exists()
