"""设计步骤产物落盘门禁（issue #33）：共享分支 canonical + 文件指纹。

服务/调度接缝测试：通过 workflow service 的 create/advance/submit/review/decide
驱动，验证 artifact spec 在提交与审批时的行为。
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import reviews
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, jdumps, now_iso

REPO = "design-repo"


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _init_repo(root: Path, branch: str = "main") -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch, str(root)], check=True)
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


def _task(conn, tid: str = "T1", repo: str = REPO) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,repo,created_at,updated_at) "
        "VALUES (?,?, 'todo',?,?,?)",
        (tid, "设计任务", repo, now, now))
    conn.commit()


def _repo_with_stale_branch(tmp_path: Path) -> tuple[Path, str, str]:
    """共享分支 design/v1.1 仍指向 v1.0 文档；返回 (repo, old_text, new_text)。"""
    repo = Path(config.REPOS_DIR) / REPO
    old = "design v1.0\n"
    new = "design v1.1 final\n"
    _init_repo(repo)
    _commit(repo, "main", {"docs/design.md": old}, "v1.0")
    _commit(repo, "design/v1.1", {"docs/design.md": old}, "stale v1.1")
    return repo, old, new


def test_gate_blocks_approval_when_shared_branch_is_stale(tmp_path):
    repo, _old, new = _repo_with_stale_branch(tmp_path)
    conn = connect(str(tmp_path / "a.db"))
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "设计定稿", "role": "designer", "gate": True,
        "artifact": {
            "branch": "design/v1.1",
            "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
        },
    }]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf = wf_service.submit_step(conn, wf["id"], "S1", "designer", "设计完成")

    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "submitted"
    assert step["artifact_verification"]["ok"] is False

    with pytest.raises(ConflictError) as exc:
        wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    assert "artifact_gate_failed" in str(exc.value)

    wf = wf_service.get_workflow(conn, wf["id"])
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "submitted"
    assert step["artifact_verification"]["ok"] is False
    packet = reviews.latest_packet(conn, wf["id"], "S1")
    old_evidence = next(
        e for e in packet["evidence"] if e["id"] == "engine:artifact")
    assert old_evidence["label"].startswith("共享分支产物校验失败")

    # 修好共享分支后再审批：步骤通过，评审包里的 artifact evidence 同步刷新，
    # 不能继续展示上一次的失败结论。
    _commit(repo, "design/v1.1", {"docs/design.md": new}, "v1.1")
    wf = wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    packet = reviews.latest_packet(conn, wf["id"], "S1")
    evidence = next(
        e for e in packet["evidence"] if e["id"] == "engine:artifact")
    assert evidence["label"].startswith("共享分支产物校验通过")
    assert "artifact_gate_failed" not in evidence["label"]
    assert packet["evidence_digest"] == hashlib.sha256(
        jdumps(packet["evidence"]).encode("utf-8")).hexdigest()


def _repo_with_v11() -> tuple[str, str]:
    repo = Path(config.REPOS_DIR) / REPO
    old = "design v1.0\n"
    new = "design v1.1 final\n"
    _init_repo(repo)
    _commit(repo, "main", {"docs/design.md": old}, "v1.0")
    commit = _commit(repo, "design/v1.1", {"docs/design.md": new}, "v1.1")
    return new, commit


def test_gate_passes_when_branch_commit_and_fingerprint_match(tmp_path):
    new, commit = _repo_with_v11()
    conn = connect(str(tmp_path / "ok.db"))
    _task(conn)
    spec = {
        "branch": "design/v1.1",
        "commit": commit,
        "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
    }
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "设计定稿", "role": "designer", "gate": True,
        "artifact": spec,
    }]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf = wf_service.submit_step(conn, wf["id"], "S1", "designer", "设计完成")
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["artifact_verification"]["ok"] is True

    wf = wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"

    packet = reviews.latest_packet(conn, wf["id"], "S1")
    assert packet["artifact"]["spec"]["branch"] == "design/v1.1"
    verification = packet["artifact"]["verification"]
    assert verification["ok"] is True
    assert verification["commit"] == commit
    assert verification["files"][0]["actual_sha256"] == _sha(new)
    assert verification["files"][0]["expected_sha256"] == _sha(new)


def test_loop_body_artifact_spec_propagates_to_each_cycle(tmp_path):
    """loop body 里的设计 step 每个 cycle 都是独立 slice，artifact spec 不能被丢弃。"""
    new, commit = _repo_with_v11()
    conn = connect(str(tmp_path / "loop.db"))
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("designer", "Designer", str(tmp_path / "designer"), "{}", now, now))
    conn.commit()
    spec = {
        "branch": "design/v1.1",
        "commit": commit,
        "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
    }
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "L", "title": "设计循环", "loop": {
            "cycles": ["c1", "c2"],
            "body": [{
                "id": "D", "title": "设计定稿", "role": "designer",
                "gate": True, "artifact": spec,
            }],
        },
    }]})
    steps = {s["step_id"]: s for s in wf["steps"]}
    assert steps["L"]["artifact"] is None
    for sid in ("L.c1.D", "L.c2.D"):
        assert steps[sid]["artifact"]["branch"] == "design/v1.1"
        assert steps[sid]["artifact"]["files"][0]["path"] == "docs/design.md"


def test_legacy_step_without_artifact_spec_is_unaffected(tmp_path):
    conn = connect(str(tmp_path / "legacy.db"))
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "实现", "role": "dev", "gate": True,
    }]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf = wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    assert step["artifact"] is None
    assert step["artifact_verification"] is None


def test_non_gate_step_blocks_submit_when_shared_branch_is_stale(tmp_path):
    _repo, _old, new = _repo_with_stale_branch(tmp_path)
    conn = connect(str(tmp_path / "nongate.db"))
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "设计定稿", "role": "designer",
        "artifact": {
            "branch": "design/v1.1",
            "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
        },
    }]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(conn, wf["id"], "S1", "designer", "设计完成")
    assert "artifact_gate_failed" in str(exc.value)
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "S1")
    assert step["status"] == "running"


def test_decision_step_approval_requires_matching_artifact(tmp_path):
    _repo, _old, new = _repo_with_stale_branch(tmp_path)
    conn = connect(str(tmp_path / "decide.db"))
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "设计验收", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "artifact": {
             "branch": "design/v1.1",
             "files": [{"path": "docs/design.md", "sha256": _sha(new)}],
         }},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "实现完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    with pytest.raises(ConflictError) as exc:
        wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "通过")
    assert "artifact_gate_failed" in str(exc.value)


def test_artifact_gate_migration_is_additive_and_idempotent(tmp_path):
    path = str(tmp_path / "mig.db")
    connect(path).close()
    conn = connect(path)  # 再次打开会重跑迁移：不得因列已存在而失败
    step_cols = {r[1] for r in conn.execute("PRAGMA table_info(workflow_steps)")}
    packet_cols = {r[1] for r in conn.execute("PRAGMA table_info(gate_packets)")}
    assert {"artifact_json", "artifact_verify_json"} <= step_cols
    assert "artifact_json" in packet_cols


def test_artifact_spec_validation_rejects_bad_fingerprint(tmp_path):
    conn = connect(str(tmp_path / "spec.db"))
    _task(conn)
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", {"steps": [{
            "id": "S1", "title": "设计", "role": "designer", "gate": True,
            "artifact": {
                "branch": "design/v1.1",
                "files": [{"path": "docs/design.md", "sha256": "not-a-sha"}],
            },
        }]})
    assert "sha256" in str(exc.value)
