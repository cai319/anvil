"""委派饥饿：被治理闸门阻塞超过阈值后产生可见 inbox/mention 告警与阻塞原因。"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import child_tasks
from anvil.services import governance
from anvil.services import inbox as inbox_service
from anvil.services import starvation as starvation_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import jloads, now_iso

pytest.importorskip("anvil.graph")


def _role(conn, slug: str, *, max_parallel: int = 2) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        (slug, slug.upper(), f"/tmp/agents/{slug}",
         '{"concurrency": {"max_parallel": %d}}' % max_parallel, now, now))
    conn.commit()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "STARVATION_ALERT_SECONDS", 120)
    conn = connect(str(tmp_path / "t.db"))
    # designer 被角色级并发闸门卡住；pm/owner 本身不阻塞。
    _role(conn, "designer", max_parallel=0)
    _role(conn, "pm")
    _role(conn, "owner")
    now = now_iso()
    parent = tasks_service.create(
        conn, id="P1", title="父任务", assignees=["owner"],
        planner="pm")
    wf = workflow_service.create_workflow(conn, "P1", {"steps": [
        {"id": "S1", "title": "设计", "role": "owner"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='running', role_slug='owner', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.commit()
    tasks_service.create(
        conn, id="D1", title="委派设计稿", type="delegation",
        parent_id=parent["id"], parent_step_id="S1", assignee="designer",
        created_by="agent:owner")
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _tick(conn) -> None:
    governance.tick(conn, dispatch=True, plans_only=True)


def test_blocked_delegation_records_reason_without_alert_before_threshold(env):
    conn, _ = env
    _tick(conn)

    record = starvation_service.get(conn, "D1")
    assert record is not None
    assert "designer" in record["reason"]
    assert "concurrency" in record["reason"]
    # 未到阈值：不产生可见告警（不能每 tick 刷屏）。
    assert record["alerted_at"] is None
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='P1' AND kind='mention'"
    ).fetchone()["n"] == 0


def test_blocked_delegation_alert_after_threshold_is_visible(env):
    conn, _ = env
    _tick(conn)
    old = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    conn.execute("UPDATE task_starvation SET first_seen_at=? WHERE task_id='D1'", (old,))
    conn.commit()

    _tick(conn)

    record = starvation_service.get(conn, "D1")
    assert record["alerted_at"] is not None
    # PM 和父 step 角色都收到可见 inbox mention。
    rows = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='P1' AND kind='mention'"
    ).fetchall()
    targets = {jloads(r["payload_json"], {}).get("target") for r in rows}
    assert targets == {"pm", "owner"}
    # 审计仍保留，但不是唯一出口。
    assert conn.execute(
        "SELECT 1 FROM audit WHERE task_id='D1' AND action='delegation.starved'"
    ).fetchone() is not None

    # 子任务投影展示「被治理阻塞」及原因。
    children = child_tasks.list_children(conn, "P1")["items"]
    child = next(c for c in children if c["task_id"] == "D1")
    assert child["blocked_reason"]
    assert "concurrency" in child["blocked_reason"]
    assert child["blocked_since"]

    # L3 governance blocks stay out of the human inbox after the cutover; the
    # child projection and audit above are their visible surface.
    items = collect_inbox(conn)["items"]
    assert not [i for i in items if i["kind"] == "governance_block"]


def test_alert_renders_the_structured_claim_denial(env):
    """#306: the visible alert renders the same facts object the HTTP 409 uses."""
    conn, _ = env
    _tick(conn)

    record = starvation_service.get(conn, "D1")
    facts = record["gate_facts"]
    assert facts["work_class"] == "execution"
    assert facts["pool"] == "role"
    assert facts["pool_name"] == "role:designer"
    assert facts["current"] == 0
    assert facts["limit"] == 0

    old = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    conn.execute("UPDATE task_starvation SET first_seen_at=? WHERE task_id='D1'", (old,))
    conn.execute("UPDATE task_blockage SET first_seen_at=? WHERE task_id='D1'", (old,))
    conn.commit()
    _tick(conn)

    messages = [
        jloads(r["payload_json"], {}).get("message") or ""
        for r in conn.execute(
            "SELECT payload_json FROM activities WHERE task_id='P1' "
            "AND kind='mention'").fetchall()
    ]
    assert messages
    assert all("work_class=execution" in m for m in messages)
    assert all("pool=role:designer" in m for m in messages)

    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='D1' "
        "AND action='delegation.starved' ORDER BY id DESC LIMIT 1").fetchone()
    assert jloads(audit["payload_json"], {})["claim_denial"] == facts


def test_starvation_clears_when_delegation_leaves_todo(env):
    conn, _ = env
    _tick(conn)
    assert starvation_service.get(conn, "D1") is not None
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='D1'")
    conn.commit()
    _tick(conn)
    assert starvation_service.get(conn, "D1") is None


def test_alert_not_duplicated_after_threshold(env):
    conn, _ = env
    _tick(conn)
    old = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    conn.execute("UPDATE task_starvation SET first_seen_at=? WHERE task_id='D1'", (old,))
    conn.commit()
    _tick(conn)
    first = conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='P1' AND kind='mention'"
    ).fetchone()["n"]
    _tick(conn)
    second = conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='P1' AND kind='mention'"
    ).fetchone()["n"]
    assert first == 2
    assert second == first
