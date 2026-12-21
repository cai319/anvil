"""Evidence seam (H1): resolve/autofill, guard integration, persistence.

Tests exercise the public service seam (``evidence.resolve`` / ``autofill``) and
the workflow submit / decision-answer paths that consume it.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import decision_packet as dp
from anvil.services import evidence
from anvil.services import reviews
from anvil.services import roles as roles_service
from anvil.services import slice_decisions
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, jdumps, now_iso

from tests.conftest import seed_task_row as _task


def _conn(tmp_path):
    return connect(str(tmp_path / "ev.db"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_file(root, rel: str, text: str = "ok") -> tuple[str, str]:
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel, _sha(text)


def _bind_repo(conn, repo: str = "demo", task_id: str = "T1") -> Path:
    """Bind a shared knowledge repo to a task and return its on-disk root."""
    from anvil.services import repo_knowledge

    root = repo_knowledge.repo_dir(repo)
    root.mkdir(parents=True, exist_ok=True)
    now = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO task_knowledge_repos "
        "(task_id, repo, source, status, confidence, score, "
        "matched_tags_json, scope, is_primary, created_at, updated_at) "
        "VALUES (?, ?, 'human', 'applied', 1.0, 0, '[]', 'shared', 1, ?, ?)",
        (task_id, repo, now, now))
    conn.commit()
    return root


def _repo_file(conn, rel: str = "reports/out.txt",
               text: str = "ok") -> tuple[str, str]:
    return _write_file(_bind_repo(conn), rel, text)


def _seed_job(conn, *, task_id: str = "T1", job_id: str = "J1",
              rel: str = "reports/run.txt", text: str = "job output",
              artifact_dir=None, run_id: str | None = None) -> tuple[str, str]:
    now = now_iso()
    digest = _sha(text)
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, artifact_dir, run_id, created_at, updated_at) "
        "VALUES (?, 'check', ?, 'dev', '{}', 'spec-hash', 'succeeded', ?, ?, ?, ?)",
        (job_id, task_id, str(artifact_dir) if artifact_dir else None,
         run_id, now, now))
    conn.execute(
        "INSERT INTO sandbox_job_artifacts (job_id, rel_path, size_bytes, "
        "sha256, created_at) VALUES (?,?,?,?,?)",
        (job_id, rel, len(text.encode("utf-8")), digest, now))
    conn.commit()
    return f"{job_id}/{rel}", digest


def _seed_roles(conn):
    for slug in ("dev", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, text=True)


def _run_with_worktree(conn, tmp_path: Path, *, task_id: str = "T1",
                       run_id: str = "R1") -> Path:
    worktree = tmp_path / "run-worktree"
    worktree.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(worktree)], check=True)
    _git(worktree, "config", "user.email", "t@example.com")
    _git(worktree, "config", "user.name", "T")
    (worktree / "base.txt").write_text("base", encoding="utf-8")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-qm", "base")
    (worktree / "reports").mkdir()
    (worktree / "reports" / "new.txt").write_text("new", encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, worktree_path, "
        "started_at) VALUES (?,?,?, 'running', ?, ?)",
        (run_id, "dev", task_id, str(worktree), now_iso()))
    conn.commit()
    return worktree


# ---- resolve -------------------------------------------------------------


def test_resolve_valid_file_ref_with_matching_sha256(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    rel, digest = _repo_file(conn)

    resolved = evidence.resolve(
        conn, [{"kind": "file", "ref": rel, "sha256": digest}], task_id="T1")

    assert resolved.ok
    entry = resolved.entries[0]
    assert entry["kind"] == "file"
    assert entry["ref"] == rel
    assert entry["digest"] == digest
    assert entry["fresh"] is True


def test_resolve_rejects_another_tasks_repo_file(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _task(conn, "T2")
    root = _bind_repo(conn, "other", task_id="T2")
    rel, digest = _write_file(root, "reports/other.txt")

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "file", "ref": rel, "sha256": digest}],
            task_id="T1")

    assert exc.value.code == "evidence_not_found"


def test_resolve_rejects_legacy_sha_mismatch(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    rel, _digest = _repo_file(conn)

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "note", "ref": rel, "sha256": "0" * 64}],
            task_id="T1")

    assert exc.value.code == "evidence_sha256_mismatch"


def test_resolve_file_ref_under_run_worktree(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    worktree = _run_with_worktree(conn, tmp_path)

    resolved = evidence.resolve(
        conn, [{"kind": "file", "ref": "reports/new.txt"}],
        task_id="T1", run_id="R1")

    assert resolved.ok
    assert resolved.entries[0]["ref"] == "reports/new.txt"
    assert resolved.entries[0]["digest"] == _sha("new")


def test_resolve_rejects_missing_file_with_actionable_error(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "file", "ref": "reports/missing.txt"}], task_id="T1")

    assert exc.value.code == "evidence_not_found"
    assert "reports/missing.txt" in str(exc.value)


def test_resolve_rejects_sha256_mismatch(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    rel, _digest = _repo_file(conn)

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "file", "ref": rel, "sha256": "0" * 64}],
            task_id="T1")

    assert exc.value.code == "evidence_sha256_mismatch"


def test_resolve_rejects_unsafe_file_paths(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "file", "ref": "../secret.txt"}], task_id="T1")

    assert exc.value.code == "evidence_unsafe_path"


def test_resolve_url_is_format_checked_only(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)

    # .invalid never resolves; a valid entry proves no network fetch happened.
    resolved = evidence.resolve(
        conn, [{"kind": "url", "ref": "https://example.invalid/proof?x=1"}],
        task_id="T1")
    assert resolved.ok

    for bad in ("javascript:alert(1)", "file:///etc/passwd", "not-a-url"):
        with pytest.raises(evidence.EvidenceResolutionError) as exc:
            evidence.resolve(
                conn, [{"kind": "url", "ref": bad}], task_id="T1")
        assert exc.value.code == "evidence_url_invalid"


def test_resolve_artifact_from_explicit_deliverable(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables (id, task_id, kind, title, ref, "
        "created_at, updated_at) VALUES ('D1','T1','artifact','包','dist/app.tar.gz',?,?)",
        (now, now))
    conn.commit()

    resolved = evidence.resolve(
        conn, [{"kind": "artifact", "ref": "dist/app.tar.gz"}], task_id="T1")

    assert resolved.ok
    assert resolved.entries[0]["source"] == "deliverable"


def test_resolve_artifact_from_workflow_artifact_spec(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    digest = "a" * 64
    wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1", "title": "设计", "role": "dev",
        "artifact": {"branch": "design/v1", "files": [
            {"path": "docs/design.md", "sha256": digest}]}}]})

    resolved = evidence.resolve(
        conn, [{"kind": "artifact", "ref": "docs/design.md",
                "sha256": digest}], task_id="T1")

    assert resolved.ok
    assert resolved.entries[0]["digest"] == digest
    assert resolved.entries[0]["source"] == "artifact_spec"


def test_resolve_job_artifact_and_hash(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    job_ref, digest = _seed_job(conn)

    resolved = evidence.resolve(
        conn, [{"kind": "job", "ref": job_ref, "sha256": digest}], task_id="T1")
    assert resolved.ok
    assert resolved.entries[0]["kind"] == "job"

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(
            conn, [{"kind": "job", "ref": job_ref, "sha256": "0" * 64}],
            task_id="T1")
    assert exc.value.code == "evidence_sha256_mismatch"


def test_resolve_rejects_job_from_another_task(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _task(conn, "T2")
    job_ref, _digest = _seed_job(conn, task_id="T2")

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        evidence.resolve(conn, [{"kind": "job", "ref": job_ref}], task_id="T1")

    assert exc.value.code == "evidence_job_not_found"


def test_resolve_accepts_existing_packet_evidence(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, authority, question, evidence_json, created_at) "
        "VALUES ('P1','T1','W1',1,'S1','gate','human','q?',?,?)",
        (jdumps([{"kind": "file", "ref": "reports/archived.txt",
                  "digest": _sha("archived")}]), now))
    conn.commit()

    resolved = evidence.resolve(
        conn, [{"kind": "file", "ref": "reports/archived.txt"}], task_id="T1")

    assert resolved.ok
    assert resolved.entries[0]["source"] == "packet_evidence"


# ---- autofill ------------------------------------------------------------


def test_autofill_from_run_worktree(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _run_with_worktree(conn, tmp_path)

    refs = evidence.autofill(conn, task_id="T1", run_id="R1")

    files = [r for r in refs if r["kind"] == "file"]
    assert any(r["ref"].endswith("reports/new.txt") for r in files)
    # Autofilled refs are resolvable by construction.
    assert evidence.resolve(conn, refs, task_id="T1", run_id="R1").ok


def test_autofill_from_sandbox_job_artifacts(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    job_ref, digest = _seed_job(conn, run_id="R1")

    refs = evidence.autofill(conn, task_id="T1", run_id="R1")

    jobs = [r for r in refs if r["kind"] == "job"]
    assert jobs and jobs[0]["ref"] == job_ref
    assert jobs[0]["sha256"] == digest


def test_autofill_from_explicit_deliverables_and_packet_evidence(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables (id, task_id, kind, title, ref, "
        "created_at, updated_at) VALUES ('D1','T1','artifact','包','dist/app.tar.gz',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, authority, question, evidence_json, created_at) "
        "VALUES ('P1','T1','W1',1,'S1','gate','human','q?',?,?)",
        (jdumps([{"kind": "url", "ref": "https://example.invalid/report"}]), now))
    conn.commit()

    refs = evidence.autofill(conn, task_id="T1")

    assert any(r["kind"] == "artifact" and r["ref"] == "dist/app.tar.gz" for r in refs)
    assert any(r["kind"] == "url"
               and r["ref"] == "https://example.invalid/report" for r in refs)


def test_autofill_never_invents_external_urls(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)

    assert evidence.autofill(conn, task_id="T1") == []


# ---- guard integration ---------------------------------------------------


def _guard(conn, *, task_id="T1", run_id=None):
    step = {"step_id": "S1", "evidence_required": True, "run_id": run_id}
    packet = {"task_id": task_id, "evidence": []}
    return dp.packet_trigger_facts(
        step, packet, conn=conn, task_id=task_id, run_id=run_id)


def test_guard_autofill_suppresses_evidence_missing(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_job(conn)

    assert "evidence_missing" not in _guard(conn)


def test_guard_still_triggers_when_evidence_unresolved(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)

    assert "evidence_missing" in _guard(conn)


def test_guard_counts_resolved_packet_evidence(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    packet = {"task_id": "T1", "evidence": [
        {"kind": "file", "ref": "reports/archived.txt",
         "digest": _sha("archived"), "fresh": True}]}
    # No file on disk, but the packet already holds the evidence reference.
    now = now_iso()
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, authority, question, evidence_json, created_at) "
        "VALUES ('P1','T1','W1',1,'S1','gate','human','q?',?,?)",
        (jdumps(packet["evidence"]), now))
    conn.commit()

    step = {"step_id": "S1", "evidence_required": True}
    triggers = dp.packet_trigger_facts(
        step, packet, conn=conn, task_id="T1")
    assert "evidence_missing" not in triggers


def test_guard_keeps_legacy_test_evidence_valid(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    step = {"step_id": "S1", "evidence_required": True}
    packet = {"task_id": "T1", "evidence": [
        {"kind": "test", "ref": "pytest -q", "fresh": True}]}
    triggers = dp.packet_trigger_facts(
        step, packet, conn=conn, task_id="T1")
    assert "evidence_missing" not in triggers


def test_guard_accepts_legacy_prefixed_digest(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    rel, digest = _repo_file(conn)
    step = {"step_id": "S1", "evidence_required": True}
    packet = {"task_id": "T1", "evidence": [
        {"kind": "note", "ref": rel, "digest": f"sha256:{digest}",
         "fresh": True}]}
    triggers = dp.packet_trigger_facts(
        step, packet, conn=conn, task_id="T1")
    assert "evidence_missing" not in triggers


# ---- submit / answer persistence ----------------------------------------


def test_submit_autofills_evidence_when_missing(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    job_ref, digest = _seed_job(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    wf = wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")

    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"
    assert step["evidence"][0]["kind"] == "job"
    assert step["evidence"][0]["ref"] == job_ref
    assert step["evidence"][0]["digest"] == digest


def test_submit_persists_resolved_evidence_in_packet(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    rel, digest = _repo_file(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "评审", "role": "dev", "gate": True,
         "reviewer": "lead", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成",
        evidence=[{"kind": "file", "ref": rel, "sha256": digest}])

    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["evidence"][0]["ref"] == rel
    packet = reviews.latest_packet(conn, wf["id"], "S1")
    assert any(e.get("ref") == rel and e.get("digest") == digest
               for e in packet["evidence"])


def test_submit_keeps_legacy_evidence_payloads(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成",
        evidence=[{"kind": "test", "ref": "pytest -q"}])

    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step["evidence"][0]["kind"] == "test"
    assert step["evidence"][0]["ref"] == "pytest -q"


def test_submit_required_step_rejects_unresolvable_file(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    with pytest.raises(reviews.EvidenceError) as exc:
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "完成",
            evidence=[{"kind": "file", "ref": "reports/missing.txt"}])

    assert "evidence_not_found" in str(exc.value)


def test_submit_optional_step_keeps_declarative_evidence(tmp_path):
    """Non-required steps keep the historical declarative evidence contract."""
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成",
        evidence=[{"kind": "file", "ref": "work/out.txt"},
                  {"kind": "url", "ref": "javascript:alert(1)"}])

    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert [e["ref"] for e in step["evidence"]] == [
        "work/out.txt", "javascript:alert(1)"]


def test_submit_missing_evidence_returns_structured_error(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "evidence_required": True},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")

    message = str(exc.value)
    assert "evidence_missing" in message
    assert "kind" in message and "ref" in message


def test_decision_step_attaches_resolved_evidence_to_packet(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    _seed_roles(conn)
    rel, digest = _repo_file(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "验收", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})

    wf = wf_service.decide_step(
        conn, wf["id"], "D1", "lead", True, "证据充分",
        evidence=[{"kind": "file", "ref": rel, "sha256": digest}])

    step = next(s for s in wf["steps"] if s["step_id"] == "D1")
    assert step["status"] == "approved"
    packet = reviews.latest_packet(conn, wf["id"], "D1")
    assert any(e.get("ref") == rel and e.get("digest") == digest
               for e in packet["evidence"])
    decision = reviews.decisions_for_step(conn, wf["id"], "D1")[-1]
    assert decision["evidence_digest"] == packet["evidence_digest"]


def test_decision_answer_attaches_resolved_evidence(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    rel, digest = _repo_file(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, state, created_at) VALUES ('DR1','T1','W1',1,'S1','pending',?)",
        (now,))
    conn.commit()

    answered = slice_decisions.answer(
        conn, "DR1", answered_by="human", answer_data={"text": "可以"},
        evidence=[{"kind": "file", "ref": rel, "sha256": digest}])

    assert answered["answer"]["text"] == "可以"
    entry = answered["answer"]["evidence"][0]
    assert entry["kind"] == "file"
    assert entry["ref"] == rel
    assert entry["digest"] == digest


def test_decision_answer_rejects_unresolvable_evidence(tmp_path):
    conn = _conn(tmp_path)
    _task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, state, created_at) VALUES ('DR1','T1','W1',1,'S1','pending',?)",
        (now,))
    conn.commit()

    with pytest.raises(evidence.EvidenceResolutionError) as exc:
        slice_decisions.answer(
            conn, "DR1", answered_by="human", answer_data={"text": "可以"},
            evidence=[{"kind": "file", "ref": "reports/missing.txt"}])

    assert exc.value.code == "evidence_not_found"
    # The failed resolution must not consume the pending decision.
    assert slice_decisions.get(conn, "DR1")["state"] == "pending"


def test_decision_answer_autofills_when_supplied_refs_are_stale(tmp_path):
    """H1 parity: a stale answer ref falls back to task-owned artifacts."""
    conn = _conn(tmp_path)
    _task(conn)
    _run_with_worktree(conn, tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, state, created_at) VALUES ('DR-AF','T1','W1',1,'S1','pending',?)",
        (now,))
    conn.commit()

    answered = slice_decisions.answer(
        conn, "DR-AF", answered_by="human", answer_data={"text": "可以"},
        evidence=[{"kind": "file", "ref": "reports/missing.txt"}],
        run_id="R1")

    refs = [entry.get("ref") for entry in answered["answer"]["evidence"]]
    assert "reports/new.txt" in refs


def test_loop_autofill_isolates_current_run_from_task_and_sibling_evidence(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _run_with_worktree(conn, tmp_path)
        conn.execute("UPDATE runs SET step_id='auth.review' WHERE id='R1'")
        job, _ = _seed_job(conn, run_id="R1")
        _seed_job(conn, job_id="unbound")
        _seed_job(conn, job_id="sibling", run_id="R2")
        refs = evidence.autofill(conn, task_id="T1", run_id="R1",
                                 step_id="auth.review", run_only=True)
        assert {item["ref"] for item in refs} == {"reports/new.txt", job}
        assert not evidence.autofill(conn, task_id="T1", run_id="R1",
                                     step_id="pay.review", run_only=True)
        assert not evidence.autofill(conn, task_id="T1", run_only=True)
    finally:
        conn.close()
