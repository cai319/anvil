"""H11 governance API: HITL metrics + noise report + L3 ops surface."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.services import human_todos as ht  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, human_headers  # noqa: E402


def _seed(app) -> None:
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-HITL','t','todo',?,?)", (stamp, stamp))
        ht.upsert(conn, object_type="task", object_id="T-HITL", action="review",
                  kind="l1_gate", source="task_review", title="最终评审",
                  task_id="T-HITL", now=stamp)
        ht.upsert(conn, kind="l3_ops", object_type="run", object_id="R-HITL",
                  action="repair", source="reconcile_self_heal",
                  title="孤儿 run 待修复", now=stamp)
        conn.execute(
            "INSERT OR IGNORE INTO activities "
            "(id, task_id, role_slug, kind, payload_json, created_at) "
            "VALUES (9001,'T-HITL','pm','mention','{}',?)", (stamp,))
        ht.upsert(conn, kind="l4_notice", object_type="mention",
                  object_id="9001", action="acknowledge_notice",
                  source="notice", title="知会", task_id="T-HITL",
                  provenance="pm_mention",
                  now=stamp)
        conn.commit()
    finally:
        conn.close()


async def test_hitl_metrics_endpoint_returns_snapshot_noise_and_ops(client, app):
    _seed(app)
    r = await client.get(f"{API}/hitl/metrics", headers=human_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["metrics"]["open"]["by_kind"]["l1_gate"] == 1
    assert body["metrics"]["open"]["by_kind"]["l3_ops"] == 1
    assert body["noise"]["total"] == 1
    assert body["noise"]["by_producer"][0]["producer"] == "pm_mention"
    assert [item["object_id"] for item in body["l3_ops"]] == ["R-HITL"]


async def test_hitl_metrics_endpoint_supports_task_scope(client, app):
    _seed(app)
    r = await client.get(
        f"{API}/hitl/metrics?task_id=T-HITL", headers=human_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["metrics"]["open"]["total"] == 2
    # The run repair todo has no task and is excluded by the task scope.
    assert body["l3_ops"] == [] or all(
        item.get("task_id") == "T-HITL" for item in body["l3_ops"])
