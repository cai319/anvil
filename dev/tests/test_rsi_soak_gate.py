"""P3.1 evaluation-gated promotion + SOAKING auto-rollback tests."""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import proposals, role_space, roles, rsi
from anvil.util import now_iso


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_EVALUATION", True)
    monkeypatch.setattr(config, "ROLE_RSI_AUTO_ROLLBACK", True)
    # These tests exercise Strategy promotion, so publishing must be on.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


def _seed(conn):
    roles.create(conn, slug="rsi-role", display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})
    home = config.AGENTS_DIR / "rsi-role"
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则\n", encoding="utf-8")


def _strategy_candidate(conn):
    edit = {
        "operator": "replace_strategy_block", "tier": "human_approval",
        "target": "instruction.strategy", "content_md": "策略 v2",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "predicted_effect": {"dimension": "quality", "direction": "up",
                             "magnitude": 0.1},
    }
    return proposals.create_candidate(
        conn, "rsi-role", cycle_id="C-1", edits=[edit],
        tier="human_approval", base_version=1)


def _eval_run(conn, candidate_id: str, verdict: str = "promote", *,
              baseline_digest: str = "sha256:baseline") -> str:
    rid = f"E-{verdict}"
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
        "suite_digest, baseline_digest, candidate_digest, eval_config_digest, "
        "verdict, status, created_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, "rsi-role", candidate_id, "", "sha256:suite", baseline_digest,
         "sha256:candidate", "sha256:config", verdict, "done",
         now_iso(), now_iso()))
    conn.commit()
    return rid


def test_promotion_requires_promote_eval_for_strategy(tmp_path):
    conn = db.connect(str(tmp_path / "gate.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        cand = _strategy_candidate(conn)
        proposals.transition_candidate(conn, cand["id"], "pending")
        with pytest.raises(ValueError):
            rsi.promote_candidate(conn, cand["id"])
        rid = _eval_run(conn, cand["id"], "inconclusive")
        proposals.attach_eval(conn, cand["id"], rid)
        with pytest.raises(ValueError):
            rsi.promote_candidate(conn, cand["id"])
        rid = _eval_run(
            conn, cand["id"], "promote",
            baseline_digest=baseline["content_hash"])
        proposals.attach_eval(conn, cand["id"], rid)
        version = rsi.promote_candidate(conn, cand["id"])
        assert "策略 v2" in (
            config.AGENTS_DIR / "rsi-role" / "instruction.md").read_text(
                encoding="utf-8")
        assert version["status"] == "active"
    finally:
        conn.close()


def _task(conn, tid: str, *, status: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?)", (tid, tid, status, now_iso(), now_iso()))
    conn.commit()


def _add_task_run(conn, tid: str, status: str, version: int, rid: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?)", (tid, tid, status, now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, origin, "
        "role_space_version, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
        (rid, "rsi-role", tid, "completed", "task", version,
         now_iso(), now_iso()))
    conn.commit()


def _publish(conn, body: str) -> dict:
    home = config.AGENTS_DIR / "rsi-role"
    (home / "PRINCIPLES.md").write_text(body, encoding="utf-8")
    return role_space.publish(conn, "rsi-role", actor="human")


def test_soak_check_rolls_back_to_publish_time_target(tmp_path):
    """#340: auto-rollback targets the snapshot bound when the watched release
    was published, not a version re-inferred later."""
    conn = db.connect(str(tmp_path / "soak.db"))
    try:
        _seed(conn)
        v1 = role_space.publish(conn, "rsi-role", actor="human")
        _add_task_run(conn, "T-V1", "done", v1["version"], "R-V1")
        # Publishing v2 binds v1 as its rollback target.
        v2 = _publish(conn, "准则 v2\n")
        _add_task_run(conn, "T-V2", "closed", v2["version"], "R-V2")

        result = rsi.soak_check(
            conn, "rsi-role", v2["version"], min_runs=1, noise=0.05)
        assert result["action"] == "rolled_back"
        assert result["from_version"] == v2["version"]
        assert result["to_version"] == v1["version"]
        pointer = role_space.publish_status(
            conn, "rsi-role")["published"]
        assert pointer["version"] == v1["version"]
        assert pointer["manifest_digest"] == v1["manifest_digest"]
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='rsi.auto_rollback'"
        ).fetchone()[0] == 1
        from anvil.services import governance
        rolled = [r for r in governance.list_audit(conn, role="rsi-role")
                  if r["action"] == "role.rollback"]
        assert rolled and rolled[0]["payload"]["version"] == v1["version"]
    finally:
        conn.close()


def test_soak_attributes_real_create_run_rows_to_the_published_version(tmp_path):
    """A run created by the real seam is attributed to the snapshot it read, so
    auto-rollback can match actual runs (not the live active evolution version)."""
    from anvil.services import runs as runs_service

    conn = db.connect(str(tmp_path / "real-soak.db"))
    try:
        _seed(conn)
        v1 = role_space.publish(conn, "rsi-role", actor="human")
        _task(conn, "T-R1", status="done")
        run1 = runs_service.create_run(conn, "rsi-role", "T-R1")
        assert run1["role_space_version"] == v1["version"]

        v2 = _publish(conn, "准则 v2\n")
        _task(conn, "T-R2", status="closed")
        run2 = runs_service.create_run(conn, "rsi-role", "T-R2")
        assert run2["role_space_version"] == v2["version"]

        result = rsi.soak_check(
            conn, "rsi-role", v2["version"], min_runs=1, noise=0.05)
        assert result["action"] == "rolled_back"
        assert result["to_version"] == v1["version"]
    finally:
        conn.close()


def test_stale_soak_check_cannot_overwrite_a_later_release(tmp_path):
    """A check that watched v2 must not roll back once v3 is published."""
    conn = db.connect(str(tmp_path / "stale.db"))
    try:
        _seed(conn)
        v1 = role_space.publish(conn, "rsi-role", actor="human")
        v2 = _publish(conn, "准则 v2\n")
        v3 = _publish(conn, "准则 v3\n")
        _add_task_run(conn, "T-V2", "closed", v2["version"], "R-V2")

        result = rsi.soak_check(
            conn, "rsi-role", v2["version"], min_runs=1, noise=0.05)
        assert result["action"] == "hold"
        assert result["reason"] == "pointer_changed"
        # The later release is untouched.
        pointer = role_space.publish_status(
            conn, "rsi-role")["published"]
        assert pointer["version"] == v3["version"]
        from anvil.services import governance
        assert not [r for r in governance.list_audit(conn, role="rsi-role")
                    if r["action"] == "role.rollback"]
    finally:
        conn.close()
