"""#344: snapshot GC reclaims only manifests with no protected reference.

GC must keep snapshots that an in-flight workflow map, the publish pointer,
its bound rollback target, an evaluation reference, or the retention period
still needs. Unreferenced manifests are soft-deleted through the existing purge
seam, a bounded run reports counts, and every protected run/workflow can still
resolve and verify its snapshot afterwards. ``unpinned`` diagnostic rows carry
no snapshot reference and are never deleted by manifest GC.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db, run_status
from anvil.services import governance, role_space, roles
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso


@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Publishing is gated by #333; these tests set up published snapshots.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "alpha", "depends_on": ["S1"]},
    ],
}


def _seed_role(conn, slug: str = "alpha", body: str = "v1") -> None:
    roles.create(
        conn, slug=slug, display_name=slug,
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n"
        f"身份 {body}\n"
        "<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")


def _bump(conn, slug: str, body: str) -> dict:
    home = config.AGENTS_DIR / slug
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")
    return role_space.publish(conn, slug, actor="human")


def _orphan(conn, slug: str, body: str) -> dict:
    """Create an immutable published manifest that nothing points at."""
    snap = role_space.snapshot(
        conn, slug, kind=role_space.PUBLISHED_KIND, source="test-orphan",
        status="published",
        file_overrides={"PRINCIPLES.md": f"准则 {body}\n".encode("utf-8")},
        force=True)
    snap["manifest_digest"] = snap["manifest_hash"]
    return snap


def _digest(snap: dict) -> str:
    return str(snap.get("manifest_digest") or snap.get("manifest_hash") or "")


def _task(conn, tid: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,'todo',?,?)", (tid, "任务", now, now))
    conn.commit()


def _stored_map(conn, wid: str) -> dict:
    import json
    row = conn.execute(
        "SELECT role_snapshot_map FROM workflows WHERE id=?", (wid,)).fetchone()
    raw = row["role_snapshot_map"]
    return json.loads(raw) if raw else {}


def _insert_eval_reference(conn, slug: str, version: int) -> None:
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, baseline_version, suite_id, "
        "suite_digest, verdict, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
        ("eval-gc", slug, int(version), "suite-gc", "sha256:suite",
         "inconclusive", "finished", now_iso()))
    conn.commit()


def _conn(tmp_path):
    return db.connect(str(tmp_path / "gc.db"))


def test_gc_removes_only_unreferenced_snapshot_and_keeps_references(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        # A: pinned by an in-flight workflow map.
        pub_a = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)
        assert _stored_map(conn, wf["id"])["alpha"]["version"] == pub_a["version"]
        # An in-flight run pinned to A that existed before GC runs.
        live_run = runs_service.create_run(
            conn, "alpha", "T1", step_id="S1", workflow_id=wf["id"],
            origin="step")
        assert live_run["role_snapshot_version"] == pub_a["version"]

        # B: becomes the bound rollback target when a later publish replaces it.
        pub_b = _bump(conn, "alpha", "v2")
        # P: current publish pointer (also protects; needed to bind rollback B).
        pub_p = _bump(conn, "alpha", "v3")
        status = role_space.publish_status(conn, "alpha")
        assert status["published"]["version"] == pub_p["version"]
        pointer_row = conn.execute(
            "SELECT rollback_version FROM role_publish_pointers "
            "WHERE role_slug='alpha'").fetchone()
        assert pointer_row["rollback_version"] == pub_b["version"]

        # C: referenced only by an evaluation.
        pub_c = _orphan(conn, "alpha", "eval")
        _insert_eval_reference(conn, "alpha", pub_c["version"])

        # D: unreferenced orphan.
        pub_d = _orphan(conn, "alpha", "orphan")

        result = role_space.collect_garbage(
            conn, "alpha", retention_days=0, actor="human")

        assert result["deleted"] == [pub_d["version"]]
        assert result["counts"]["deleted"] == 1
        assert result["counts"]["protected"] >= 4
        assert pub_d["version"] not in [
            int(r["version"]) for r in role_space.list_versions(
                conn, "alpha", kind=role_space.PUBLISHED_KIND)]

        # Every protected snapshot is still resolvable and digest-verified.
        for snap in (pub_a, pub_b, pub_p, pub_c):
            assert role_space.verify_version(
                conn, "alpha", snap["version"])["ok"] is True
            assert role_space.get_manifest(
                conn, "alpha", snap["version"])["manifest_hash"] == \
                _digest(snap)

        # The pre-GC in-flight run still verifies and the workflow resolves A
        # both from its stored map and through a newly created run.
        role_space.verify_run_snapshot(
            conn, "alpha", live_run["role_snapshot_version"],
            live_run["role_snapshot_digest"])
        resolved = role_space.resolve_run_snapshot(
            conn, "alpha", workflow_map=_stored_map(conn, wf["id"]))
        assert resolved.version == pub_a["version"]
        later_run = runs_service.create_run(
            conn, "alpha", "T1", step_id="S2", workflow_id=wf["id"],
            origin="step")
        assert later_run["role_snapshot_version"] == pub_a["version"]
        assert later_run["role_snapshot_digest"] == pub_a["manifest_digest"]

        # GC emitted an audit record carrying the bounded-run counts.
        actions = governance.list_audit(conn, action="role.snapshot_gc")
        assert actions, "GC must emit an audit record"
        payload = actions[0]["payload"]
        assert payload["deleted"] == [pub_d["version"]]
        assert payload["counts"]["deleted"] == 1
    finally:
        conn.close()


def test_direct_purge_honors_the_same_protection_set_as_gc(tmp_path):
    """A direct purge must not delete a bound rollback target, an in-flight
    workflow's snapshot, or a non-terminal pinned run's snapshot."""
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        # A: pinned by an in-flight workflow map (and its live run).
        pub_a = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf = wf_service.create_workflow(conn, "T1", WF_ALPHA)

        # Q: pinned only by a non-terminal standalone run (pointer moves off).
        orphan_q = _orphan(conn, "alpha", "run-pinned")
        _task(conn, "T2")
        run_q = runs_service.create_run(
            conn, "alpha", "T2", prompt="hello",
            workflow_snapshot_map={"alpha": {
                "version": orphan_q["version"],
                "manifest_digest": _digest(orphan_q)}})
        assert run_q["role_snapshot_version"] == orphan_q["version"]
        assert run_q["status"] not in run_status.TERMINAL_RUN_STATUSES

        # B: bound rollback target; P: current publish pointer.
        pub_b = _bump(conn, "alpha", "v2")
        pub_p = _bump(conn, "alpha", "v3")
        pointer_row = conn.execute(
            "SELECT rollback_version FROM role_publish_pointers "
            "WHERE role_slug='alpha'").fetchone()
        assert pointer_row["rollback_version"] == pub_b["version"]

        result = role_space.purge_versions(
            conn, "alpha",
            [pub_a["version"], pub_b["version"], pub_p["version"],
             orphan_q["version"]],
            dry_run=False)

        assert result["deleted"] == []
        reasons = {item["version"]: item["reason"] for item in result["skipped"]}
        assert reasons[pub_p["version"]] == "published"
        assert reasons[pub_a["version"]] == "protected"
        assert reasons[pub_b["version"]] == "protected"
        assert reasons[orphan_q["version"]] == "protected"
        # Protected snapshots still resolve for their references.
        for snap in (pub_a, pub_b, pub_p, orphan_q):
            assert role_space.verify_version(
                conn, "alpha", snap["version"])["ok"] is True
        role_space.verify_run_snapshot(
            conn, "alpha", run_q["role_snapshot_version"],
            run_q["role_snapshot_digest"])
    finally:
        conn.close()


def test_retention_window_protects_fresh_unreferenced_snapshot(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        orphan = _orphan(conn, "alpha", "young")

        kept = role_space.collect_garbage(conn, "alpha", retention_days=30)
        assert kept["deleted"] == []
        assert kept["counts"]["retained"] == 1
        assert role_space.verify_version(
            conn, "alpha", orphan["version"])["ok"] is True

        # Only once the retention window is zero may the orphan be reclaimed.
        swept = role_space.collect_garbage(conn, "alpha", retention_days=0)
        assert swept["deleted"] == [orphan["version"]]
        assert swept["counts"]["retained"] == 0
    finally:
        conn.close()


def test_bounded_gc_reports_counts_and_finishes_on_a_later_run(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        orphans = [_orphan(conn, "alpha", f"orphan-{i}") for i in range(3)]
        versions = [o["version"] for o in orphans]

        first = role_space.collect_garbage(
            conn, "alpha", retention_days=0, limit=2)
        assert first["deleted"] == versions[:2]
        assert first["counts"]["candidates"] == 3
        assert first["counts"]["attempted"] == 2
        assert first["counts"]["deleted"] == 2
        assert first["counts"]["remaining"] == 1
        assert first["truncated"] is True

        second = role_space.collect_garbage(
            conn, "alpha", retention_days=0, limit=2)
        assert second["deleted"] == versions[2:]
        assert second["counts"]["remaining"] == 0
        assert second["truncated"] is False
    finally:
        conn.close()


def test_gc_never_deletes_unpinned_diagnostic_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        _task(conn, "T1")
        # Migration/legacy workflow: no fixed map, explicitly marked unpinned.
        # New workflows are sealed/pinned by default (#484), so unpinned is
        # reproduced here as the legacy record it is.
        now = now_iso()
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at, role_snapshot_status) "
            "VALUES ('W-LEGACY', 'T1', ?, 'running', ?, ?, 'unpinned')",
            (json.dumps(WF_ALPHA), now, now))
        conn.commit()
        run = runs_service.create_run(
            conn, "alpha", "T1", step_id="S1", workflow_id="W-LEGACY",
            origin="step")
        assert run["role_snapshot_status"] == "unpinned"
        orphan = _orphan(conn, "alpha", "unreferenced")

        result = role_space.collect_garbage(conn, "alpha", retention_days=0)

        assert result["deleted"] == [orphan["version"]]
        assert result["retained_unpinned"]["runs"] >= 1
        wf_row = conn.execute(
            "SELECT role_snapshot_status FROM workflows WHERE id='W-LEGACY'"
        ).fetchone()
        assert wf_row["role_snapshot_status"] == "unpinned"
        run_row = conn.execute(
            "SELECT status, role_snapshot_status FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert run_row["status"] == "created"
        assert run_row["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()


def test_dry_run_reports_without_mutating_or_auditing(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_role(conn)
        orphan = _orphan(conn, "alpha", "dry")

        result = role_space.collect_garbage(
            conn, "alpha", retention_days=0, dry_run=True)
        assert result["deleted"] == [orphan["version"]]
        assert result["dry_run"] is True
        # The manifest row and directory still exist.
        assert role_space.verify_version(
            conn, "alpha", orphan["version"])["ok"] is True
        assert governance.list_audit(
            conn, action="role.snapshot_gc") == []

        # A real run then reclaims it and emits the audit record.
        real = role_space.collect_garbage(conn, "alpha", retention_days=0)
        assert real["deleted"] == [orphan["version"]]
        assert governance.list_audit(conn, action="role.snapshot_gc")
    finally:
        conn.close()
