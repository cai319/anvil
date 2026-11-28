"""多 loop 与嵌套 loop 端到端（issue #26）。

一个 workflow 可以声明多个 loop-mode step（如交付 loop + 集成 loop），loop
body 里的逻辑步骤也可以再声明 loop（如 sub-module 验证 loop）。创建时递归展开为
loop header + slice 行，完成状态按 slice 聚合；本文件只走公开接缝：workflow 服务
创建 + HTTP 读模型 + scheduler 推进。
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

# 交付 loop + 集成 loop：集成依赖交付 header。
MULTI = {
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["c1", "c2"],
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
        },
        {
            "id": "integrate",
            "title": "集成循环",
            "depends_on": ["deliver"],
            "loop": {
                "cycles": ["i1"],
                "body": [{"id": "run", "title": "集成", "role": "pm"}],
            },
        },
    ]
}

# 嵌套：交付 loop 的 verify 是一个按 sub-module 的验证 loop。
NESTED = {
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["c1", "c2"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer"},
                    {
                        "id": "verify",
                        "title": "验证",
                        "role": "tester",
                        "depends_on": ["implement"],
                        "loop": {
                            "cycles": ["m1", "m2"],
                            "body": [
                                {"id": "check", "title": "子模块检查",
                                 "role": "tester"},
                            ],
                        },
                    },
                ],
            },
        }
    ]
}


def _serial_or_parallel(concurrency: str) -> dict:
    return {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "concurrency": concurrency,
            "cycles": ["c1", "c2"],
            "body": [
                {"id": "implement", "role": "developer"},
                {"id": "test", "role": "tester", "depends_on": ["implement"]},
            ],
        },
    }]}


class _Orch:
    def pump(self, *args, **kwargs):
        pass

    def resume_review(self, *args, **kwargs):
        return False


async def _seed(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester", "pm"):
        await client.post("/api/v1/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid: str) -> None:
    r = await client.post("/api/v1/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


def _create_workflow(app, tid: str, definition: dict) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, tid, definition)
        conn.commit()
        return wf
    finally:
        conn.close()


async def _slices(client, wid: str) -> dict:
    r = await client.get(f"/api/v1/workflows/{wid}/slices",
                         headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()


async def _steps(client, wid: str) -> list[dict]:
    r = await client.get(f"/api/v1/workflows/{wid}", headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()["steps"]


def _scheduler_advance(app) -> None:
    conn = open_conn(app.state.db_path)
    try:
        Scheduler(app.state.db_path, _Orch())._advance_workflows(conn)
        conn.commit()
    finally:
        conn.close()


async def _submit(client, wid: str, step_id: str, role: str) -> None:
    r = await client.post(
        f"/api/v1/workflows/{wid}/steps/{step_id}/submit",
        headers=auth_headers(role),
        json={"summary": f"{step_id} 完成"})
    assert r.status_code == 200, r.text


async def test_two_loops_expand_and_integration_waits_for_delivery(client, app):
    await _seed(client)
    await _task(client, "T-MULTI")
    wf = _create_workflow(app, "T-MULTI", MULTI)

    steps = await _steps(client, wf["id"])
    headers = [s for s in steps if s["slice_kind"] == "loop_header"]
    assert [h["step_id"] for h in headers] == ["deliver", "integrate"]

    body = await _slices(client, wf["id"])
    assert [s["step_id"] for s in body["slices"]] == [
        "deliver.c1.implement", "deliver.c1.test",
        "deliver.c2.implement", "deliver.c2.test",
        "integrate.i1.run",
    ]
    loops = {loop["loop_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"deliver", "integrate"}
    assert loops["deliver"]["cycles"] == ["c1", "c2"]
    assert loops["deliver"]["body"] == ["implement", "test"]
    assert loops["integrate"]["cycles"] == ["i1"]
    assert loops["deliver"]["parent_loop_id"] is None
    assert loops["integrate"]["parent_loop_id"] is None

    # 交付 loop 未完成前，集成 loop 的 slice 不能被派发。
    _scheduler_advance(app)
    by_step = {s["step_id"]: s for s in (await _slices(client, wf["id"]))["slices"]}
    assert by_step["deliver.c1.implement"]["status"] == "running"
    assert by_step["integrate.i1.run"]["status"] == "pending"

    for step_id, role in (
        ("deliver.c1.implement", "developer"),
        ("deliver.c1.test", "tester"),
        ("deliver.c2.implement", "developer"),
        ("deliver.c2.test", "tester"),
    ):
        _scheduler_advance(app)
        by_step = {s["step_id"]: s for s in (await _slices(client, wf["id"]))["slices"]}
        assert by_step[step_id]["status"] == "running"
        await _submit(client, wf["id"], step_id, role)

    # 交付 header 聚合完成后，集成 loop 开始。
    _scheduler_advance(app)
    by_step = {s["step_id"]: s for s in (await _slices(client, wf["id"]))["slices"]}
    assert by_step["integrate.i1.run"]["status"] == "running"
    await _submit(client, wf["id"], "integrate.i1.run", "pm")

    body = await _slices(client, wf["id"])
    loops = {loop["loop_id"]: loop for loop in body["loops"]}
    assert loops["deliver"]["status"] == "approved"
    assert loops["integrate"]["status"] == "approved"
    conn = open_conn(app.state.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert status["status"] == "done"


async def test_nested_loop_expands_under_parent_slice_with_unique_contexts(client, app):
    await _seed(client)
    await _task(client, "T-NESTED")
    wf = _create_workflow(app, "T-NESTED", NESTED)

    steps = await _steps(client, wf["id"])
    headers = {s["step_id"]: s for s in steps if s["slice_kind"] == "loop_header"}
    assert set(headers) == {"deliver", "deliver.c1.verify", "deliver.c2.verify"}
    assert headers["deliver"]["parent_slice_id"] is None
    assert headers["deliver.c1.verify"]["parent_slice_id"] == "deliver"
    assert headers["deliver.c1.verify"]["loop_id"] == "deliver.c1.verify"
    assert headers["deliver.c1.verify"]["cycle_key"] == "c1"
    assert headers["deliver.c1.verify"]["body_step_id"] == "verify"

    body = await _slices(client, wf["id"])
    step_ids = [s["step_id"] for s in body["slices"]]
    assert step_ids == [
        "deliver.c1.implement",
        "deliver.c1.verify.m1.check",
        "deliver.c1.verify.m2.check",
        "deliver.c2.implement",
        "deliver.c2.verify.m1.check",
        "deliver.c2.verify.m2.check",
    ]
    by_step = {s["step_id"]: s for s in body["slices"]}
    # 嵌套 slice 的父 slice 是它所处的嵌套 loop header。
    assert by_step["deliver.c1.verify.m1.check"]["parent_slice_id"] == "deliver.c1.verify"
    assert by_step["deliver.c2.verify.m2.check"]["parent_slice_id"] == "deliver.c2.verify"
    assert by_step["deliver.c1.implement"]["parent_slice_id"] is None
    for slice_ in body["slices"]:
        if ".verify." in slice_["step_id"]:
            expected = ("deliver.c1.verify" if ".c1." in slice_["step_id"]
                        else "deliver.c2.verify")
            assert slice_["loop_id"] == expected
        else:
            assert slice_["loop_id"] == "deliver"
    # context key 按 slice 行唯一。
    keys = [s["context_key"] for s in body["slices"]]
    assert len(keys) == len(set(keys)) == 6
    for slice_ in body["slices"]:
        assert slice_["context_key"] == f"T-NESTED::slice::{slice_['step_id']}"

    loops = {loop["loop_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"deliver", "deliver.c1.verify", "deliver.c2.verify"}
    assert loops["deliver"]["parent_loop_id"] is None
    assert loops["deliver"]["depth"] == 0
    assert loops["deliver.c1.verify"]["parent_loop_id"] == "deliver"
    assert loops["deliver.c1.verify"]["depth"] == 1
    assert loops["deliver.c1.verify"]["body"] == ["check"]
    assert loops["deliver.c1.verify"]["cycles"] == ["m1", "m2"]
    # 外层 loop 的聚合覆盖嵌套子树。
    assert loops["deliver"]["slice_count"] == 6
    assert loops["deliver"]["done_count"] == 0

    # 串行嵌套：c1 的 verify 嵌套 loop 完成后才进入 c2。
    for step_id, role in (
        ("deliver.c1.implement", "developer"),
        ("deliver.c1.verify.m1.check", "tester"),
        ("deliver.c1.verify.m2.check", "tester"),
        ("deliver.c2.implement", "developer"),
        ("deliver.c2.verify.m1.check", "tester"),
        ("deliver.c2.verify.m2.check", "tester"),
    ):
        _scheduler_advance(app)
        by_step = {s["step_id"]: s for s in (await _slices(client, wf["id"]))["slices"]}
        assert by_step[step_id]["status"] == "running", step_id
        await _submit(client, wf["id"], step_id, role)

    body = await _slices(client, wf["id"])
    loops = {loop["loop_id"]: loop for loop in body["loops"]}
    for loop in loops.values():
        assert loop["status"] == "approved", loop["loop_id"]
    assert loops["deliver"]["done_count"] == 6
    conn = open_conn(app.state.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert status["status"] == "done"


async def test_serial_cycles_chain_but_parallel_cycles_overlap(client, app):
    await _seed(client)
    await _task(client, "T-SERIAL")
    serial = _create_workflow(app, "T-SERIAL", _serial_or_parallel("serial"))
    serial_steps = {s["step_id"]: s for s in await _steps(client, serial["id"])}
    assert serial_steps["deliver.c2.implement"]["depends_on"] == [
        "deliver.c1.test"]

    _scheduler_advance(app)
    await _submit(client, serial["id"], "deliver.c1.implement", "developer")
    _scheduler_advance(app)
    by_step = {s["step_id"]: s for s in (await _slices(client, serial["id"]))["slices"]}
    assert by_step["deliver.c1.test"]["status"] == "running"
    # 串行：c2 的首个 slice 必须等 c1 的终止 slice。
    assert by_step["deliver.c2.implement"]["status"] == "pending"

    # 角色是全局串行的，先跑完 serial workflow，避免占用 tester/developer。
    for step_id, role in (
        ("deliver.c1.test", "tester"),
        ("deliver.c2.implement", "developer"),
        ("deliver.c2.test", "tester"),
    ):
        _scheduler_advance(app)
        await _submit(client, serial["id"], step_id, role)

    await _task(client, "T-PARALLEL")
    parallel = _create_workflow(app, "T-PARALLEL", _serial_or_parallel("parallel"))
    parallel_steps = {s["step_id"]: s for s in await _steps(client, parallel["id"])}
    assert "deliver.c1.test" not in parallel_steps["deliver.c2.implement"]["depends_on"]

    _scheduler_advance(app)
    await _submit(client, parallel["id"], "deliver.c1.implement", "developer")
    _scheduler_advance(app)
    by_step = {s["step_id"]: s for s in (await _slices(client, parallel["id"]))["slices"]}
    # 并行：c2 的首个 slice 不必等 c1 完成；不同角色可同时运行。
    assert by_step["deliver.c1.test"]["status"] == "running"
    assert by_step["deliver.c2.implement"]["status"] == "running"
    loops = {loop["loop_id"]: loop for loop in
             (await _slices(client, parallel["id"]))["loops"]}
    assert loops["deliver"]["concurrency"] == "parallel"


async def test_nested_loop_depth_is_bounded(client, app):
    await _seed(client)
    await _task(client, "T-DEPTH")
    spec = {"id": "leaf", "role": "developer"}
    for level in range(4):
        spec = {"id": f"L{level}", "loop": {"cycles": ["c"], "body": [spec]}}
    with pytest.raises(ConflictError, match="nesting depth"):
        _create_workflow(app, "T-DEPTH", {"steps": [spec]})


async def test_nested_loop_validates_roles_cycles_and_body_dag(client, app):
    await _seed(client)
    await _task(client, "T-NESTED-BAD")

    bad_role = {"steps": [{
        "id": "outer", "loop": {"cycles": ["c"], "body": [
            {"id": "inner", "loop": {"cycles": ["m"], "body": [
                {"id": "check", "role": "ghost-role"}]}},
        ]},
    }]}
    with pytest.raises(ConflictError, match="ghost-role"):
        _create_workflow(app, "T-NESTED-BAD", bad_role)

    empty_cycles = {"steps": [{
        "id": "outer", "loop": {"cycles": ["c"], "body": [
            {"id": "inner", "loop": {"cycles": [], "body": [
                {"id": "check", "role": "tester"}]}},
        ]},
    }]}
    with pytest.raises(ConflictError, match="cycles"):
        _create_workflow(app, "T-NESTED-BAD", empty_cycles)

    cyclic_body = {"steps": [{
        "id": "outer", "loop": {"cycles": ["c"], "body": [
            {"id": "inner", "loop": {"cycles": ["m"], "body": [
                {"id": "a", "role": "developer", "depends_on": ["b"]},
                {"id": "b", "role": "tester", "depends_on": ["a"]},
            ]}},
        ]},
    }]}
    with pytest.raises(ConflictError, match="cycle"):
        _create_workflow(app, "T-NESTED-BAD", cyclic_body)


async def test_duplicate_top_level_loop_ids_are_rejected(client, app):
    await _seed(client)
    await _task(client, "T-DUP")
    definition = {"steps": [
        {"id": "same", "loop": {"cycles": ["a"], "body": [
            {"id": "x", "role": "developer"}]}},
        {"id": "same", "loop": {"cycles": ["b"], "body": [
            {"id": "y", "role": "tester"}]}},
    ]}
    with pytest.raises(ConflictError, match="duplicate"):
        _create_workflow(app, "T-DUP", definition)
