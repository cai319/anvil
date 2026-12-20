"""Loop-mode 单 loop 端到端（issue #25）。

一个 step 可声明 loop 模式：body 是逻辑步骤序列，cycles 是显式列表或任务拆分
artifact。创建 workflow 时展开为 1 个 loop header + 每个 cycle × body step 一个
slice。本文件只走公开接缝：workflow 服务创建 + HTTP 读模型 + scheduler 推进。
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.scheduler import Scheduler  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, role_payload, runtime_payload, task_payload,
)

from functools import partial
from tests.api.conftest import create_workflow as _create_workflow, seed_runtime_roles, list_slices as _slices
_seed = partial(seed_runtime_roles, slugs=("developer", "tester", "pm"))

# 3 cycles × 2 body steps：交付循环按 sub-issue 迭代，cycle 内实现后立即测试。
LOOP = {
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["c1", "c2", "c3"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer"},
                    {
                        "id": "test",
                        "title": "验证",
                        "role": "tester",
                        "depends_on": ["implement"],
                    },
                ],
            },
        }
    ]
}

# T10 (issue #67)：schema_version=2 的交付 loop 写 kind/roles/cycles 与显式
# body（实现→验证→修复→决策，仅为本测试的阶段选择），跨 cycle 展开。
V2_DELIVERY = {
    "schema_version": 2,
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": {
                    "implement": "developer",
                    "verify": "tester",
                    "fix": "developer",
                    "decide": "pm",
                },
                "cycles": [
                    {"key": "c1", "title": "单标签筛选",
                     "delivers": ["选中单个标签后列表收窄"],
                     "acceptance": ["列表只显示该标签任务"]},
                    {"key": "c2", "title": "多标签筛选",
                     "delivers": ["可同时选中多个标签"],
                     "acceptance": ["结果匹配任一已选标签"]},
                    {"key": "c3", "title": "筛选持久化",
                     "delivers": ["筛选状态写入本地"],
                     "acceptance": ["刷新后筛选保持"]},
                ],
                "body": [
                    {"id": "implement", "role": "developer"},
                    {"id": "verify", "role": "tester",
                     "depends_on": ["implement"]},
                    {"id": "fix", "role": "developer", "depends_on": ["verify"]},
                    {"id": "decide", "role": "pm", "kind": "decision",
                     "depends_on": ["fix"], "on_reject": ["implement"]},
                ],
            },
        }
    ],
}

V2_BODY = ("implement", "verify", "fix", "decide")


class _Orch:
    def pump(self, *args, **kwargs):
        pass

    def resume_review(self, *args, **kwargs):
        return False


async def _task(client, tid: str) -> None:
    r = await client.post("/api/v1/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


def _evidence(tid: str) -> list[dict]:
    from anvil.services import task_workspace
    ref = ".anvil/evidence.md"
    target = task_workspace.path_for(tid) / ref
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("evidence", encoding="utf-8")
    return [{"kind": "file", "ref": ref}]


def _scheduler_advance(app) -> None:
    conn = open_conn(app.state.db_path)
    try:
        Scheduler(app.state.db_path, _Orch())._advance_workflows(conn)
        conn.commit()
    finally:
        conn.close()


async def test_loop_step_expands_to_header_and_slices(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-EXPAND")
    wf = _create_workflow(app, "T-LOOP-EXPAND", LOOP)

    body = await _slices(client, wf["id"])

    # workflow 步骤里是 1 个 header + 6 个 slice 行。
    r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert len(steps) == 7
    headers = [s for s in steps if s["slice_kind"] == "loop_header"]
    assert [h["step_id"] for h in headers] == ["deliver"]

    # header 是聚合节点，不是 slice：不出现在 slices 中。
    assert [s["step_id"] for s in body["slices"]] == [
        "deliver.c1.implement", "deliver.c1.test",
        "deliver.c2.implement", "deliver.c2.test",
        "deliver.c3.implement", "deliver.c3.test",
    ]
    by_step = {s["step_id"]: s for s in body["slices"]}
    for slice_ in body["slices"]:
        assert slice_["slice_kind"] == "loop_body"
        assert slice_["loop_item_id"] == "deliver"
        assert slice_["loop_item_id"] == "deliver"
        assert slice_["parent_slice_id"] is None
        assert slice_["cycle_key"].startswith("c")
        assert slice_["logical_step_id"] in ("implement", "test")
        assert slice_["context_key"] == f"T-LOOP-EXPAND::slice::{slice_['step_id']}"

    # cycle 内切片顺序由 body 依赖决定。
    assert by_step["deliver.c1.implement"]["slice_index"] == 0
    assert by_step["deliver.c1.test"]["slice_index"] == 1

    # cycles：3 个，每个 2 个 slice。
    assert [c["cycle_key"] for c in body["cycles"]] == ["c1", "c2", "c3"]
    for cycle in body["cycles"]:
        assert cycle["loop_item_id"] == "deliver"
        assert cycle["slice_count"] == 2
        assert cycle["done_count"] == 0
        assert cycle["status"] == "pending"

    # loops：1 个，聚合 3 个 cycle 与 body 逻辑步骤。
    assert body["loops"] == [{
        "loop_item_id": "deliver",
        "title": "交付循环",
        "kind": None,
        "parent_loop_item_id": None,
        "depth": 0,
        "status": "pending",
        "cycles": ["c1", "c2", "c3"],
        "body": ["implement", "test"],
        "concurrency": "serial",
        "slice_count": 6,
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
        "ready_slice_count": 1,
        "parallel_capable": False,
        "blocked_predecessors": [],
    }]


async def test_loop_slices_run_serially_and_header_completes(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-RUN")
    wf = _create_workflow(app, "T-LOOP-RUN", LOOP)

    # body 依赖映射到同一 cycle；cycle 串行：c1 完成后才开始 c2。
    expected = [
        "deliver.c1.implement", "deliver.c1.test",
        "deliver.c2.implement", "deliver.c2.test",
        "deliver.c3.implement", "deliver.c3.test",
    ]
    roles = {
        "implement": "developer",
        "test": "tester",
    }
    evidence = _evidence("T-LOOP-RUN")
    for step_id in expected:
        _scheduler_advance(app)
        body = await _slices(client, wf["id"])
        running = [s["step_id"] for s in body["slices"] if s["status"] == "running"]
        assert running == [step_id], f"expected only {step_id}, got {running}"
        body_step = step_id.rsplit(".", 1)[1]
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/steps/{step_id}/submit",
            headers=auth_headers(roles[body_step]),
            json={"summary": f"{step_id} 完成", "evidence": evidence})
        assert r.status_code == 200, r.text

    # 所有 slice 完成后：header 聚合完成，workflow done。
    body = await _slices(client, wf["id"])
    assert body["loops"][0]["status"] == "approved"
    assert body["loops"][0]["done_count"] == 6
    assert [c["status"] for c in body["cycles"]] == ["approved", "approved", "approved"]
    assert all(c["done_count"] == 2 for c in body["cycles"])

    conn = open_conn(app.state.db_path)
    try:
        header = conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='deliver'",
            (wf["id"],)).fetchone()
        status = conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert header["status"] == "approved"
    assert status["status"] == "done"


async def test_v2_default_body_expands_to_header_and_twelve_slices(client, app):
    """T10：省略 body 的 v2 交付 loop 按 3 cycles × 4 默认阶段展开。"""
    await _seed(client)
    await _task(client, "T-V2-EXPAND")
    wf = _create_workflow(app, "T-V2-EXPAND", V2_DELIVERY)

    expected = [f"deliver.{cycle}.{body}" for cycle in ("c1", "c2", "c3")
                for body in V2_BODY]

    r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert [s["step_id"] for s in steps if s["slice_kind"] == "loop_header"] == [
        "deliver"]
    assert [s["step_id"] for s in steps if s["slice_kind"] == "loop_body"] == expected

    body = await _slices(client, wf["id"])
    assert [s["step_id"] for s in body["slices"]] == expected
    # 读模型聚合：1 个 loop、3 个 cycle、每个 cycle 4 个 slice。
    assert body["loops"] == [{
        "loop_item_id": "deliver",
        "title": "交付循环",
        "kind": "delivery",
        "parent_loop_item_id": None,
        "depth": 0,
        "status": "pending",
        "cycles": ["c1", "c2", "c3"],
        "body": list(V2_BODY),
        "concurrency": "serial",
        "slice_count": 12,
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
        "ready_slice_count": 1,
        "parallel_capable": False,
        "blocked_predecessors": [],
    }]
    assert [c["cycle_key"] for c in body["cycles"]] == ["c1", "c2", "c3"]
    assert all(c["slice_count"] == 4 for c in body["cycles"])

    # 串行 cycle：下一个 cycle 的根依赖上一个 cycle 的决策切片。
    by_id = {s["step_id"]: s for s in steps}
    assert by_id["deliver.c2.implement"]["depends_on"] == ["deliver.c1.decide"]
    assert by_id["deliver.c3.implement"]["depends_on"] == ["deliver.c2.decide"]


async def test_v2_default_body_scheduler_advances_cycles_in_dependency_order(
        client, app):
    """T10：调度器按依赖推进默认 body，跨 cycle 串行，决策切片也可推进。"""
    await _seed(client)
    await _task(client, "T-V2-RUN")
    wf = _create_workflow(app, "T-V2-RUN", V2_DELIVERY)
    roles = {"implement": "developer", "verify": "tester",
             "fix": "developer", "decide": "pm"}
    evidence = _evidence("T-V2-RUN")

    async def _running() -> list[str]:
        body = await _slices(client, wf["id"])
        return [s["step_id"] for s in body["slices"] if s["status"] == "running"]

    for cycle in ("c1", "c2", "c3"):
        for body_step in V2_BODY:
            step_id = f"deliver.{cycle}.{body_step}"
            _scheduler_advance(app)
            assert await _running() == [step_id], f"expected only {step_id}"
            if body_step == "decide":
                r = await client.post(
                    f"/api/v1/workflows/{wf['id']}/steps/{step_id}/decide",
                    headers=auth_headers("pm"),
                    json={"approve": True, "feedback": "通过"})
            else:
                r = await client.post(
                    f"/api/v1/workflows/{wf['id']}/steps/{step_id}/submit",
                    headers=auth_headers(roles[body_step]),
                    json={"summary": f"{step_id} 完成",
                          "evidence": evidence})
            assert r.status_code == 200, r.text

    _scheduler_advance(app)
    body = await _slices(client, wf["id"])
    assert body["loops"][0]["status"] == "approved"
    assert body["loops"][0]["done_count"] == 12
    assert [c["status"] for c in body["cycles"]] == ["approved"] * 3


async def test_v2_children_alias_expands_like_steps(client, app):
    """T10：`children` 是 `steps` 的兼容别名，v2 loop 也必须同样展开。"""
    await _seed(client)
    await _task(client, "T-V2-CHILDREN")
    definition = {**V2_DELIVERY, "children": V2_DELIVERY["steps"]}
    definition.pop("steps")
    wf = _create_workflow(app, "T-V2-CHILDREN", definition)

    expected = [f"deliver.{cycle}.{body}" for cycle in ("c1", "c2", "c3")
                for body in V2_BODY]
    r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert [s["step_id"] for s in steps if s["slice_kind"] == "loop_header"] == [
        "deliver"]
    assert [s["step_id"] for s in steps if s["slice_kind"] == "loop_body"] == expected

    body = await _slices(client, wf["id"])
    assert [s["step_id"] for s in body["slices"]] == expected
    assert body["loops"][0]["slice_count"] == 12


async def test_loop_rejects_empty_cycles(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-EMPTY")
    bad = {"steps": [{
        "id": "L", "title": "空循环",
        "loop": {"cycles": [], "body": [
            {"id": "implement", "role": "developer"}]},
    }]}
    with pytest.raises(ConflictError, match="cycles"):
        _create_workflow(app, "T-LOOP-EMPTY", bad)


async def test_loop_rejects_cyclic_body(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-CYCLE")
    bad = {"steps": [{
        "id": "L", "title": "环形 body",
        "loop": {
            "cycles": ["c1"],
            "body": [
                {"id": "a", "role": "developer", "depends_on": ["b"]},
                {"id": "b", "role": "tester", "depends_on": ["a"]},
            ],
        },
    }]}
    with pytest.raises(ConflictError, match="cycle"):
        _create_workflow(app, "T-LOOP-CYCLE", bad)


async def test_loop_rejects_unknown_body_role(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-ROLE")
    bad = {"steps": [{
        "id": "L", "title": "非法角色",
        "loop": {"cycles": ["c1"], "body": [
            {"id": "implement", "role": "ghost-role"}]},
    }]}
    with pytest.raises(ConflictError, match="ghost-role"):
        _create_workflow(app, "T-LOOP-ROLE", bad)


async def test_loop_rejects_unknown_body_dependency(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-DEP")
    bad = {"steps": [{
        "id": "L", "title": "未知依赖",
        "loop": {"cycles": ["c1"], "body": [
            {"id": "implement", "role": "developer", "depends_on": ["missing"]}]},
    }]}
    with pytest.raises(ConflictError, match="missing"):
        _create_workflow(app, "T-LOOP-DEP", bad)


async def test_multiple_loops_expand_independently(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-MULTI")
    multi = {"steps": [
        {"id": "L1", "title": "循环一", "loop": {
            "cycles": ["a"], "body": [{"id": "x", "role": "developer"}]}},
        {"id": "L2", "title": "循环二", "loop": {
            "cycles": ["b"], "body": [{"id": "y", "role": "tester"}]}},
    ]}
    wf = _create_workflow(app, "T-LOOP-MULTI", multi)
    r = await client.get(f"/api/v1/workflows/{wf['id']}/slices",
                         headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["step_id"] for s in body["slices"]] == ["L1.a.x", "L2.b.y"]
    assert [loop["loop_item_id"] for loop in body["loops"]] == ["L1", "L2"]


async def test_loop_accepts_declared_parallel_cycles(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-PAR")
    definition = {"steps": [{
        "id": "L", "title": "并行循环",
        "loop": {"concurrency": "parallel", "cycles": ["c1", "c2"], "body": [
            {"id": "implement", "role": "developer"}]},
    }]}
    wf = _create_workflow(app, "T-LOOP-PAR", definition)
    r = await client.get(f"/api/v1/workflows/{wf['id']}/slices",
                         headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["loops"][0]["concurrency"] == "parallel"
    # 并行 cycle 不串联：cycle 2 的根 slice 不依赖 cycle 1 的终止 slice。
    wf_r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    steps = {s["step_id"]: s for s in wf_r.json()["steps"]}
    assert steps["L.c1.implement"]["depends_on"] == []
    assert steps["L.c2.implement"]["depends_on"] == []


async def test_loop_cycles_can_come_from_task_split_artifact(client, app):
    from anvil.services import board as board_service

    await _seed(client)
    await _task(client, "T-LOOP-ART")
    conn = open_conn(app.state.db_path)
    try:
        draft = board_service.create_draft(
            conn, "交付拆分",
            {"title": "交付", "children": [
                {"id": "s1", "title": "子任务一"},
                {"id": "s2", "title": "子任务二"},
                {"id": "s3", "title": "子任务三"},
            ]},
            created_by="human", source_task="T-LOOP-ART", kind="tasks")
    finally:
        conn.close()

    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "cycles": {"artifact": draft["id"]},
            "body": [{"id": "implement", "role": "developer"}],
        },
    }]}
    wf = _create_workflow(app, "T-LOOP-ART", definition)
    body = await _slices(client, wf["id"])

    assert [c["cycle_key"] for c in body["cycles"]] == ["s1", "s2", "s3"]
    assert body["loops"][0]["cycles"] == ["s1", "s2", "s3"]
    assert [s["step_id"] for s in body["slices"]] == [
        "deliver.s1.implement", "deliver.s2.implement", "deliver.s3.implement",
    ]
    # artifact 子任务标题成为 cycle 标题的一部分。
    joined = " ".join(c["title"] or "" for c in body["cycles"])
    for expected in ("子任务一", "子任务二", "子任务三"):
        assert expected in joined


async def test_loop_header_gates_downstream_steps(client, app):
    await _seed(client)
    await _task(client, "T-LOOP-GATE")
    definition = {"steps": [
        {"id": "deliver", "title": "交付循环", "loop": {
            "cycles": ["c1", "c2"],
            "body": [{"id": "implement", "role": "developer"}],
        }},
        {"id": "integrate", "title": "集成", "role": "pm",
         "depends_on": ["deliver"]},
    ]}
    wf = _create_workflow(app, "T-LOOP-GATE", definition)

    _scheduler_advance(app)
    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    # 首个 slice 运行；下游集成步骤必须等 loop header 聚合完成。
    assert by_step["deliver.c1.implement"]["status"] == "running"
    assert by_step["deliver.c2.implement"]["status"] == "pending"

    for step_id in ("deliver.c1.implement", "deliver.c2.implement"):
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/steps/{step_id}/submit",
            headers=auth_headers("developer"),
            json={"summary": f"{step_id} 完成"})
        assert r.status_code == 200, r.text
        _scheduler_advance(app)

    # header 在所有 slice 完成后聚合为 approved，下游才能派发。
    _scheduler_advance(app)
    body = await _slices(client, wf["id"])
    by_step = {s["step_id"]: s for s in body["slices"]}
    assert body["loops"][0]["status"] == "approved"
    conn = open_conn(app.state.db_path)
    try:
        header = conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='deliver'",
            (wf["id"],)).fetchone()
        integrate = conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='integrate'",
            (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert header["status"] == "approved"
    assert integrate["status"] == "running"
