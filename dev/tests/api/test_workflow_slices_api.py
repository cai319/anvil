"""Slice/cycle 读模型 API（issue #23）。

每个 ``workflow_steps`` 行是一个 slice；同一 ``slice_key`` 的行归为一个 cycle。
本文件只通过 HTTP 读模型 + scheduler 推进接缝观察行为，迁移回填用 DB 接缝重跑。
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import init_schema, open_conn  # noqa: E402
from anvil.db.v18x_expand import backfill_execution_expand  # noqa: E402
from anvil.scheduler import Scheduler  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.services import workflow_state  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import create_workflow as _create_workflow, list_slices as _slices

FLAT = {
    "steps": [
        {"id": "S1", "title": "需求基线", "role": "pm", "depends_on": []},
        {"id": "S2", "title": "实现", "role": "developer", "depends_on": ["S1"]},
    ],
}

SLICED = {
    "slices": [
        {
            "id": "A",
            "title": "认证模块",
            "execute_role": "auditor",
            "verify_role": "reviewer",
            "fix_role": "developer",
            "decision_role": "lead",
        },
        {
            "id": "B",
            "title": "支付模块",
            "execute_role": "auditor",
            "verify_role": "reviewer",
            "fix_role": "developer",
            "decision_role": "lead",
        },
    ],
}


class _Orch:
    def pump(self, *args, **kwargs):
        pass

    def resume_review(self, *args, **kwargs):
        return False


async def _seed(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer", "lead", "auditor", "reviewer"):
        await client.post("/api/v1/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid: str) -> None:
    r = await client.post("/api/v1/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


async def test_flat_workflow_exposes_one_slice_per_step(client, app):
    await _seed(client)
    await _task(client, "T-FLAT")
    wf = _create_workflow(app, "T-FLAT", FLAT)

    body = await _slices(client, wf["id"])

    assert body["workflow_id"] == wf["id"]
    assert [s["step_id"] for s in body["slices"]] == ["S1", "S2"]
    by_step = {s["step_id"]: s for s in body["slices"]}
    for step_id in ("S1", "S2"):
        s = by_step[step_id]
        assert s["slice_kind"] == "plain"
        assert s["cycle_key"] == step_id      # 无 slice_key 的平铺步骤自成一个 cycle
        assert s["logical_step_id"] == step_id
        assert s["slice_id"] == step_id
        assert s["parent_slice_id"] is None
        assert s["loop_item_id"] is None
        assert s["slice_index"] == 0
        assert s["status"] == "pending"
        assert s["run_id"] is None
        # 平铺步骤也是独立 slice：拥有自己的上下文槽（不再回退到 task 级）。
        assert s["context_key"] == f"T-FLAT::slice::{step_id}"
        assert s["pending_decision_id"] is None

    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert set(cycles) == {"S1", "S2"}
    for cycle in cycles.values():
        assert cycle["slice_count"] == 1
        assert cycle["done_count"] == 0
        assert cycle["pending_decision_count"] == 0
        assert cycle["status"] == "pending"

    assert body["loops"] == []


async def test_sliced_workflow_groups_steps_into_cycles(client, app):
    await _seed(client)
    await _task(client, "T-SLICED")
    wf = _create_workflow(app, "T-SLICED", SLICED)

    body = await _slices(client, wf["id"])

    assert [s["step_id"] for s in body["slices"]] == [
        "A.scope", "A.execute", "A.verify", "A.fix", "A.verify2", "A.decide",
        "B.scope", "B.execute", "B.verify", "B.fix", "B.verify2", "B.decide",
    ]
    assert [c["cycle_key"] for c in body["cycles"]] == ["A", "B"]
    assert {c["slice_count"] for c in body["cycles"]} == {6}
    for slice_ in body["slices"]:
        assert slice_["cycle_key"] in ("A", "B")
        assert slice_["logical_step_id"] == slice_["step_id"]
        assert slice_["slice_kind"] == "plain"
        # per-slice 上下文：key 用 step_id（slice 行），而不是 cycle。
        assert slice_["context_key"] == f"T-SLICED::slice::{slice_['step_id']}"
    # 旧数据尚未展开 loop 行；读模型保留空数组供后续 ticket 填充。
    assert body["loops"] == []


def _scheduler_advance(app) -> None:
    conn = open_conn(app.state.db_path)
    try:
        Scheduler(app.state.db_path, _Orch())._advance_workflows(conn)
        conn.commit()
    finally:
        conn.close()


async def test_scheduler_advance_is_visible_in_read_model(client, app):
    await _seed(client)
    await _task(client, "T-SCHED")
    wf = _create_workflow(app, "T-SCHED", FLAT)

    _scheduler_advance(app)
    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    assert by_step["S1"]["status"] == "running"
    assert by_step["S1"]["run_id"]
    assert by_step["S1"]["context_key"] == "T-SCHED::slice::S1"
    assert by_step["S2"]["status"] == "pending"
    assert by_step["S2"]["context_key"] == "T-SCHED::slice::S2"
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["S1"]["status"] == "running"
    assert cycles["S1"]["done_count"] == 0

    # 人工评审通过后（调度器/评审写入的状态），下一轮推进 S2。
    conn = open_conn(app.state.db_path)
    try:
        workflow_state.transition_step(
            conn, wf["id"], "S1", "approved", allow_any_status=True,
            allow_terminal_source=True)
        conn.commit()
    finally:
        conn.close()
    _scheduler_advance(app)

    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    assert by_step["S1"]["status"] == "approved"
    assert by_step["S2"]["status"] == "running"
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["S1"]["status"] == "approved"
    assert cycles["S1"]["done_count"] == 1
    assert cycles["S2"]["status"] == "running"


def _seed_legacy_rows(app) -> None:
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-LEGACY','legacy','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
            "VALUES ('W-LEGACY','T-LEGACY','{}','running',?,?)", (now, now))
        rows = (
            # static slice：同一 slice_key 两行
            ("A.scope", "dev", "A", None),
            ("A.verify", "qa", "A", None),
            # 旧 plan_slices 动态展开：plan_step_id + slice_key
            ("P1.a.execute", "dev", "a", "P1"),
            ("P1.a.verify", "qa", "a", "P1"),
            # 平铺步骤：无 slice_key
            ("S9", "dev", None, None),
        )
        for step_id, role, slice_key, source_step_id in rows:
            conn.execute(
                "INSERT INTO workflow_steps "
                "(workflow_id,step_id,title,role_slug,status,slice_key,"
                " source_step_id,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                ("W-LEGACY", step_id, step_id, role, "pending",
                 slice_key, source_step_id, now))
        conn.commit()
    finally:
        conn.close()
    _force_backfill(app)


def _force_backfill(app) -> None:
    """Legacy rows seeded directly into workflow_steps after startup.

    v1.8x reads the canonical execution tables; force the one-time backfill so
    these hand-written legacy fixtures are mirrored before reading.
    """
    conn = open_conn(app.state.db_path)
    try:
        backfill_execution_expand(conn, force=True)
        conn.commit()
    finally:
        conn.close()


def _slice_columns(app) -> list[tuple]:
    conn = open_conn(app.state.db_path)
    try:
        return [tuple(row) for row in conn.execute(
            "SELECT step_id, cycle_key, slice_kind, body_step_id, parent_slice_id, "
            "loop_id, loop_header_id, slice_index FROM workflow_steps "
            "WHERE workflow_id='W-LEGACY' ORDER BY rowid")]
    finally:
        conn.close()


async def test_backfill_is_idempotent_and_legacy_rows_are_readable(client, app):
    _seed_legacy_rows(app)

    conn = open_conn(app.state.db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()
    first = _slice_columns(app)

    assert first == [
        ("A.scope", "A", "plain", "A.scope", None, None, None, 0),
        ("A.verify", "A", "plain", "A.verify", None, None, None, 1),
        ("P1.a.execute", "a", "plain", "P1.a.execute", None, None, None, 0),
        ("P1.a.verify", "a", "plain", "P1.a.verify", None, None, None, 1),
        ("S9", "S9", "plain", "S9", None, None, None, 0),
    ]

    # 再跑一次迁移不得改变已回填的值。
    conn = open_conn(app.state.db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()
    assert _slice_columns(app) == first
    _force_backfill(app)

    body = await _slices(client, "W-LEGACY")
    assert [s["step_id"] for s in body["slices"]] == [
        "A.scope", "A.verify", "P1.a.execute", "P1.a.verify", "S9",
    ]
    assert [c["cycle_key"] for c in body["cycles"]] == ["A", "a", "S9"]
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["A"]["slice_count"] == 2
    assert cycles["a"]["slice_count"] == 2
    assert cycles["S9"]["slice_count"] == 1
    assert body["slices"][0]["context_key"] == "T-LEGACY::slice::A.scope"
    assert body["slices"][-1]["context_key"] == "T-LEGACY::slice::S9"


async def test_slices_unknown_workflow_returns_404(client):
    r = await client.get("/api/v1/workflows/no-such-wf/slices",
                         headers=auth_headers())
    assert r.status_code == 404


def _seed_loop_rows(app) -> None:
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-LOOP','loop','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
            "VALUES ('W-LOOP','T-LOOP','{}','running',?,?)", (now, now))
        rows = (
            # loop header：聚合节点，不进入 slices。
            ("L1", "lead", "L1", "L1", "L1", "loop_header", "pending"),
            ("L1.a.implement", "dev", "a", "L1", "implement", "loop_body", "approved"),
            ("L1.a.test", "qa", "a", "L1", "test", "loop_body", "running"),
            ("L1.b.implement", "dev", "b", "L1", "implement", "loop_body", "pending"),
        )
        for step_id, role, cycle_key, loop_id, body_id, kind, status in rows:
            conn.execute(
                "INSERT INTO workflow_steps "
                "(workflow_id,step_id,title,role_slug,status,cycle_key,slice_key,"
                " loop_id,loop_header_id,body_step_id,slice_kind,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("W-LOOP", step_id, step_id, role, status, cycle_key, cycle_key,
                 loop_id, loop_id, body_id, kind, now))
        conn.commit()
    finally:
        conn.close()
    _force_backfill(app)


async def test_loop_rows_aggregate_without_treating_header_as_slice(client, app):
    _seed_loop_rows(app)

    body = await _slices(client, "W-LOOP")

    assert [s["step_id"] for s in body["slices"]] == [
        "L1.a.implement", "L1.a.test", "L1.b.implement",
    ]
    assert [c["cycle_key"] for c in body["cycles"]] == ["a", "b"]
    assert body["loops"] == [{
        "loop_item_id": "L1",
        "title": "L1",
        "kind": None,
        "parent_loop_item_id": None,
        "depth": 0,
        "status": "running",
        "cycles": ["a", "b"],
        "body": ["implement", "test"],
        "concurrency": "serial",
        "slice_count": 3,
        "done_count": 1,
        "ever_done_count": 1,
        "rework_in_progress_count": 0,
        "rework_round": 0,
        "pending_decision_count": 0,
        "evidence_remediation_count": 0,
        "evidence_remediation_in_progress": False,
        "evidence_remediation_paused": False,
        "evidence_remediation_round": 0,
        "evidence_remediation_strategy": None,
        "evidence_remediation_next_at": None,
        "evidence_remediation_target_slice_ids": [],
        "context_remediation_count": 0,
        "context_remediation_in_progress": False,
        "context_remediation_paused": False,
        "context_remediation_round": 0,
        "context_remediation_strategy": None,
        "context_remediation_next_at": None,
        "context_remediation_target_slice_ids": [],
        "attention_cycle_keys": ["a"],
        "active_cycle_keys": ["a"],
        "attention_cycle_count": 1,
        "active_cycle_count": 1,
        "failed_cycle_keys": [],
        "retrying_cycle_keys": [],
        "lane_queued_cycle_keys": [],
        "rework_cycle_keys": [],
        "running_cycle_keys": ["a"],
        "ready_cycle_keys": ["b"],
        "failed_cycle_count": 0,
        "retrying_cycle_count": 0,
        "lane_queued_cycle_count": 0,
        "rework_cycle_count": 0,
        "running_cycle_count": 1,
        "ready_cycle_count": 1,
        "ready_slice_count": 1,
        "parallel_capable": True,
        "blocked_predecessors": [],
    }]


def _seed_loop_kind_rows(app) -> None:
    """loop header 的规格里带 kind：读模型应把它与 cycles/concurrency 一起暴露。"""
    now = now_iso()
    definition = {
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "concurrency": "parallel",
                "body": [
                    {"id": "implement", "title": "实现"},
                    {"id": "verify", "title": "验证"},
                ],
            },
        }]
    }
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-KIND','kind','in_progress',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
            "VALUES ('W-KIND','T-KIND',?,'running',?,?)",
            (json.dumps(definition), now, now))
        rows = (
            ("deliver", "lead", None, "deliver", None, "loop_header"),
            ("deliver.c1.implement", "dev", "c1", "deliver", "implement", "loop_body"),
            ("deliver.c1.verify", "qa", "c1", "deliver", "verify", "loop_body"),
            ("deliver.c2.implement", "dev", "c2", "deliver", "implement", "loop_body"),
        )
        for step_id, role, cycle_key, loop_id, body_id, kind in rows:
            conn.execute(
                "INSERT INTO workflow_steps "
                "(workflow_id,step_id,title,role_slug,status,cycle_key,slice_key,"
                " loop_id,loop_header_id,body_step_id,slice_kind,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("W-KIND", step_id, step_id, role, "pending", cycle_key, cycle_key,
                 loop_id, loop_id, body_id, kind, now))
        conn.commit()
    finally:
        conn.close()
    _force_backfill(app)


async def test_loop_read_model_exposes_kind_cycles_and_concurrency(client, app):
    """#69：loop 读模型带 kind，与 cycles/body/concurrency 一起供工作流页聚合展示。"""
    _seed_loop_kind_rows(app)

    body = await _slices(client, "W-KIND")

    assert body["loops"] == [{
        "loop_item_id": "deliver",
        "title": "交付循环",
        "kind": "delivery",
        "parent_loop_item_id": None,
        "depth": 0,
        "status": "pending",
        "cycles": ["c1", "c2"],
        "body": ["implement", "verify"],
        "concurrency": "parallel",
        "slice_count": 3,
        "done_count": 0,
        "ever_done_count": 0,
        "rework_in_progress_count": 0,
        "rework_round": 0,
        "pending_decision_count": 0,
        "evidence_remediation_count": 0,
        "evidence_remediation_in_progress": False,
        "evidence_remediation_paused": False,
        "evidence_remediation_round": 0,
        "evidence_remediation_strategy": None,
        "evidence_remediation_next_at": None,
        "evidence_remediation_target_slice_ids": [],
        "context_remediation_count": 0,
        "context_remediation_in_progress": False,
        "context_remediation_paused": False,
        "context_remediation_round": 0,
        "context_remediation_strategy": None,
        "context_remediation_next_at": None,
        "context_remediation_target_slice_ids": [],
        "attention_cycle_keys": [],
        "active_cycle_keys": [],
        "attention_cycle_count": 0,
        "active_cycle_count": 0,
        "failed_cycle_keys": [],
        "retrying_cycle_keys": [],
        "lane_queued_cycle_keys": [],
        "rework_cycle_keys": [],
        "running_cycle_keys": [],
        "ready_cycle_keys": ["c1"],
        "failed_cycle_count": 0,
        "retrying_cycle_count": 0,
        "lane_queued_cycle_count": 0,
        "rework_cycle_count": 0,
        "running_cycle_count": 0,
        "ready_cycle_count": 1,
        "ready_slice_count": 2,
        "parallel_capable": True,
        "blocked_predecessors": [],
    }]
    assert [c["cycle_key"] for c in body["cycles"]] == ["c1", "c2"]


async def test_slice_completion_writes_cycle_summary(client, app):
    """slice 完成（提交即通过）时，把该 cycle 的进度压缩为可种子化的摘要。"""
    await _seed(client)
    await _task(client, "T-SUM")
    wf = _create_workflow(app, "T-SUM", SLICED)

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='running' "
            "WHERE workflow_id=? AND step_id='A.scope'", (wf["id"],))
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"/api/v1/workflows/{wf['id']}/steps/A.scope/submit",
        headers=auth_headers("lead"),
        json={"summary": "范围与验收基线已确认"})
    assert r.status_code == 200, r.text
    step = next(s for s in r.json()["steps"] if s["step_id"] == "A.scope")
    assert step["status"] == "approved"

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT content, cycle_key FROM notes WHERE task_id='T-SUM' "
            "AND kind='task_snapshot' AND cycle_key='A' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["cycle_key"] == "A"
    assert "A.scope" in row["content"]
    assert "范围与验收基线已确认" in row["content"]


LOOP_CRITERIA = {
    "schema_version": 2,
    "steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "kind": "delivery",
            "roles": {"implement": "developer", "verify": "reviewer",
                      "fix": "developer", "decide": "pm"},
            "body": [
                {"id": "implement", "role": "developer"},
                {"id": "verify", "role": "reviewer",
                 "depends_on": ["implement"]},
            ],
            "entry": ["整轮迭代开始前数据可用"],
            "acceptance": ["全部迭代完成后可演示"],
            "cycles": [{
                "key": "c1",
                "title": "单标签筛选",
                "delivers": ["用户可按单个标签筛选任务"],
                "acceptance": ["选中后列表即时收窄"],
                "entry": ["频道页可正常加载"],
            }],
        },
    }],
}


def _criteria_comment(app, step_id: str, role: str, body: str) -> None:
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at, step_id, slice_key, cycle_key) "
            "VALUES ('T-CRIT',?, 'comment', ?, ?, ?, 'c1', 'c1')",
            (role, json.dumps({"body": body}, ensure_ascii=False), now, step_id))
        conn.commit()
    finally:
        conn.close()


async def test_slice_criteria_exposed_and_missing_does_not_block_submit(client, app):
    """#73：读模型暴露 slice 细化准则；缺失只提醒，提交照常成功。"""
    await _seed(client)
    await _task(client, "T-CRIT")
    wf = _create_workflow(app, "T-CRIT", LOOP_CRITERIA)

    # 未记录时：每个 slice 有非阻断提醒，cycle 级要求仍可见。
    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    assert by_step["deliver.c1.implement"]["criteria"]["present"] is False
    assert by_step["deliver.c1.implement"]["criteria"]["warning"]
    assert body["cycles"][0]["entry"] == ["频道页可正常加载"]

    _criteria_comment(
        app, "deliver.c1.implement", "developer",
        "```anvil-slice-criteria\n"
        '{"entry":["频道页可正常加载"],"acceptance":["选中后即时收窄"]}\n```')
    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    criteria = by_step["deliver.c1.implement"]["criteria"]
    assert criteria["present"] is True
    assert criteria["acceptance"] == ["选中后即时收窄"]

    # 缺失准则不阻断 submit。
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='running' "
            "WHERE workflow_id=? AND step_id='deliver.c1.verify'", (wf["id"],))
        conn.commit()
    finally:
        conn.close()
    r = await client.post(
        f"/api/v1/workflows/{wf['id']}/steps/deliver.c1.verify/submit",
        headers=auth_headers("reviewer"), json={"summary": "验证完成"})
    assert r.status_code == 200, r.text
