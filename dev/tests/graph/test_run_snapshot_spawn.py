"""#337: wake/spawn refuses to invoke the model when the pinned snapshot drifted.

The run is created with a published snapshot; if that immutable snapshot later
goes missing or its manifest digest no longer matches, the wake must mark the
run failed before spawning any process. No live-file fallback.
"""
from __future__ import annotations

from anvil import config
from anvil.db import open_conn
from anvil.services import role_space
from tests.graph.conftest import open_run, seed_task_run


def _publish(env):
    conn = open_conn(env["db_path"])
    try:
        home = config.AGENTS_DIR / "dev"
        (home / "instruction.md").write_text("身份 SNAP\n", encoding="utf-8")
        (home / "PRINCIPLES.md").write_text("准则 SNAP\n", encoding="utf-8")
        return role_space.publish(conn, "dev", actor="human")
    finally:
        conn.close()


def test_wake_does_not_spawn_when_pinned_snapshot_is_missing(env, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    # Publishing is gated by #333; these tests set up a published snapshot.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    published = _publish(env)
    run = seed_task_run(env, "T-SNAP")
    assert run["role_snapshot_version"] == published["version"]
    assert run["role_snapshot_digest"] == published["manifest_digest"]

    (role_space.version_dir("dev", published["version"])
     / role_space.MANIFEST_NAME).unlink()

    env["orch"].pump(env["db_path"], run["id"], "wake", {})

    r = open_run(env, run["id"])
    assert r["status"] == "failed"
    assert r["failure_class"] == "role_snapshot_unavailable"
    assert env["fake"].spawned == []


def test_wake_does_not_spawn_when_manifest_digest_drifted(env, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    # Publishing is gated by #333; these tests set up a published snapshot.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    published = _publish(env)
    run = seed_task_run(env, "T-DRIFT")

    (role_space.version_dir("dev", published["version"])
     / role_space.MANIFEST_NAME).write_text(
        '{"tampered": true}', encoding="utf-8")

    env["orch"].pump(env["db_path"], run["id"], "wake", {})

    r = open_run(env, run["id"])
    assert r["status"] == "failed"
    assert r["failure_class"] == "role_snapshot_unavailable"
    assert env["fake"].spawned == []
