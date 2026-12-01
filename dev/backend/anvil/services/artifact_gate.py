"""设计/契约步骤的产物落盘门禁（issue #33）。

设计类步骤的 canonical 交付根是共享分支：引擎在提交/审批时按 artifact spec
校验共享分支、commit 与 required files 的 sha256。任务工作区只是工作副本，
不参与判定。没有 artifact spec 的旧 workflow 不受影响。
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path, PurePosixPath

from .. import config
from ..util import jdumps, now_iso, safe_repo_segment, validate_repo_name

ARTIFACT_SPEC_VERSION = 1

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ArtifactSpecError(ValueError):
    """artifact spec 形状非法。"""


def parse_spec(raw, *, where: str = "artifact") -> dict | None:
    """校验并规范化步骤声明的 artifact spec；缺省返回 None。"""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, dict):
        raise ArtifactSpecError(f"{where}: artifact must be an object")
    if not raw:
        return None
    branch = str(raw.get("branch") or "").strip()
    if not branch:
        raise ArtifactSpecError(f"{where}: artifact.branch is required")
    if branch.startswith("-") or any(ch.isspace() for ch in branch):
        raise ArtifactSpecError(
            f"{where}: artifact.branch must be a plain git branch name")
    commit = str(raw.get("commit") or "").strip() or None
    if commit is not None and not _COMMIT_RE.match(commit):
        raise ArtifactSpecError(
            f"{where}: artifact.commit must be a 7-40 char hex commit sha")
    files_raw = raw.get("files")
    if files_raw is None:
        files_raw = raw.get("required_files") or []
    if not isinstance(files_raw, list):
        raise ArtifactSpecError(f"{where}: artifact.files must be a list")
    files: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(files_raw):
        if not isinstance(item, dict):
            raise ArtifactSpecError(
                f"{where}: artifact.files[{index}] must be an object")
        path = str(item.get("path") or "").strip()
        if not path:
            raise ArtifactSpecError(
                f"{where}: artifact.files[{index}].path is required")
        pure = PurePosixPath(path)
        if pure.is_absolute() or any(part == ".." for part in pure.parts):
            raise ArtifactSpecError(
                f"{where}: artifact.files[{index}].path must be a safe relative path")
        if path in seen:
            raise ArtifactSpecError(
                f"{where}: duplicate artifact file path {path!r}")
        sha = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_RE.match(sha):
            raise ArtifactSpecError(
                f"{where}: artifact.files[{index}].sha256 must be a 64-char hex sha256")
        seen.add(path)
        files.append({"path": path, "sha256": sha})
    spec = {"branch": branch, "files": files}
    if commit is not None:
        spec["commit"] = commit
    return spec


def _git(root: Path, args: list[str], *, binary: bool = False):
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True,
            text=not binary, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _rev_parse(repo: Path, branch: str) -> str | None:
    r = _git(repo, ["rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}"])
    if r is None or r.returncode != 0:
        return None
    return (r.stdout or "").strip() or None


def _commit_matches(actual: str, expected: str) -> bool:
    return actual.lower() == expected.lower() or actual.lower().startswith(expected.lower())


def _blob_sha256(repo: Path, commit: str, path: str) -> str | None:
    r = _git(repo, ["show", f"{commit}:{path}"], binary=True)
    if r is None or r.returncode != 0:
        return None
    return hashlib.sha256(r.stdout or b"").hexdigest()


def verify_spec(spec: dict, *, task: dict) -> dict:
    """按共享分支校验 artifact spec；git/文件失败以 errors 记录，不抛异常。"""
    result: dict = {
        "spec_version": ARTIFACT_SPEC_VERSION,
        "canonical_root": "branch",
        "spec": spec,
        "branch": spec.get("branch"),
        "commit": None,
        "expected_commit": spec.get("commit"),
        "repo": task.get("repo"),
        "files": [],
        "errors": [],
        "ok": False,
        "status": "failed",
        "checked_at": now_iso(),
    }
    repo_name = task.get("repo")
    if not repo_name:
        result["errors"].append("repo_not_configured")
        return result
    try:
        validate_repo_name(repo_name)
    except ValueError:
        result["errors"].append(f"invalid_repo:{repo_name}")
        return result
    repo = Path(config.REPOS_DIR) / safe_repo_segment(str(repo_name))
    result["repo_path"] = str(repo)
    if not (repo / ".git").exists():
        result["errors"].append(f"repo_missing:{repo_name}")
        return result
    branch = spec["branch"]
    commit = _rev_parse(repo, branch)
    if not commit:
        result["errors"].append(f"branch_missing:{branch}")
        return result
    result["commit"] = commit
    expected = spec.get("commit")
    if expected and not _commit_matches(commit, expected):
        result["errors"].append(f"commit_mismatch:{expected}!={commit[:12]}")
    for item in spec.get("files") or []:
        path = str(item["path"])
        expected_sha = str(item["sha256"])
        actual = _blob_sha256(repo, commit, path)
        ok = actual is not None and actual == expected_sha
        result["files"].append({
            "path": path,
            "expected_sha256": expected_sha,
            "actual_sha256": actual,
            "ok": ok,
        })
        if actual is None:
            result["errors"].append(f"file_missing:{path}")
        elif not ok:
            result["errors"].append(f"file_mismatch:{path}")
    if not result["errors"]:
        result["ok"] = True
        result["status"] = "ok"
    return result


def verification_for_step(conn, wf: dict, step: dict) -> dict | None:
    """按步骤声明的 spec 对共享分支做一次实时校验；无 spec 返回 None。"""
    spec = step.get("artifact")
    if not spec:
        return None
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
    task = dict(task_row) if task_row is not None else {}
    return verify_spec(spec, task=task)


def apply_verification(conn, workflow_id: str, step_id: str, verification: dict,
                       *, now: str | None = None) -> None:
    conn.execute(
        "UPDATE workflow_steps SET artifact_verify_json=?, updated_at=? "
        "WHERE workflow_id=? AND step_id=?",
        (jdumps(verification), now or now_iso(), workflow_id, step_id))


def bundle(spec: dict | None, verification: dict | None) -> dict:
    return {"spec": spec, "verification": verification}


def evidence_entry(verification: dict) -> dict:
    files = verification.get("files") or []
    matched = sum(1 for f in files if f.get("ok"))
    commit = verification.get("commit") or ""
    ref = f"{verification.get('branch')}@{commit[:12]}"
    if verification.get("ok"):
        label = f"共享分支产物校验通过（{matched}/{len(files)} 文件指纹匹配）"
    else:
        label = "共享分支产物校验失败：" + "；".join(
            verification.get("errors") or ["unknown"])
    return {
        "id": "engine:artifact",
        "kind": "artifact",
        "ref": ref,
        "label": label[:240],
        "digest": hashlib.sha256(jdumps(verification).encode("utf-8")).hexdigest(),
        "captured_at": verification.get("checked_at") or now_iso(),
        "fresh": True,
    }


def failure_message(verification: dict) -> str:
    errors = verification.get("errors") or ["artifact verification failed"]
    return "artifact_gate_failed: " + "; ".join(str(e) for e in errors)
