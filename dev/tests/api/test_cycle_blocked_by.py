"""Cycle 间阻塞关系（issue #71 / T14）。

``schema_version=2`` 的 cycle 可用 ``blocked_by`` 引用同 loop 内更早的 cycle：
显式阻塞覆盖隐式串行链；无 ``blocked_by`` 时仍按 ``concurrency`` 串行/独立。
未知 key、自依赖、重复、环都必须在创建时以字段路径拒绝。展开后阻塞关系映射为
slice 依赖，读模型按 cycle 暴露 ``blocked_by``。
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, role_payload, runtime_payload, task_payload,
)

from functools import partial
from tests.api.conftest import create_workflow as _create_workflow, seed_runtime_roles
_seed = partial(seed_runtime_roles, slugs=("developer", "tester", "pm"))

ROLES = {
    "implement": "developer",
    "verify": "tester",
    "fix": "developer",
    "decide": "pm",
}

_ABSENT = object()


def _cycle(key: str, blocked_by=_ABSENT) -> dict:
    cycle = {
        "key": key,
        "title": f"{key} 迭代",
        "delivers": [f"{key} 可演示"],
        "acceptance": [f"{key} 验收通过"],
    }
    if blocked_by is not _ABSENT:
        cycle["blocked_by"] = blocked_by
    return cycle


def _definition(cycles: list, concurrency: str = "serial") -> dict:
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": dict(ROLES),
                "cycles": cycles,
                "body": [
                    {"id": "implement", "role": "developer"},
                    {"id": "verify", "role": "tester",
                     "depends_on": ["implement"]},
                    {"id": "fix", "role": "developer", "depends_on": ["verify"]},
                    {"id": "decide", "role": "pm", "kind": "decision",
                     "depends_on": ["fix"], "on_reject": ["implement"]},
                ],
                "concurrency": concurrency,
            },
        }],
    }


async def _task(client, tid: str) -> None:
    r = await client.post("/api/v1/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


async def _steps(client, wid: str) -> dict[str, dict]:
    r = await client.get(f"/api/v1/workflows/{wid}", headers=auth_headers())
    assert r.status_code == 200, r.text
    return {s["step_id"]: s for s in r.json()["steps"]}


async def _cycles(client, wid: str) -> dict[str, dict]:
    r = await client.get(f"/api/v1/workflows/{wid}/slices",
                         headers=auth_headers())
    assert r.status_code == 200, r.text
    return {c["cycle_key"]: c for c in r.json()["cycles"]}


async def test_explicit_empty_blocked_by_overrides_serial_chain(client, app):
    """blocked_by: [] 的 cycle 不等前一个 cycle；没有 blocked_by 的仍串行。"""
    await _seed(client)
    await _task(client, "T-DAG-OVERRIDE")
    wf = _create_workflow(app, "T-DAG-OVERRIDE", _definition([
        _cycle("c1"),
        _cycle("c2", []),
        _cycle("c3"),
    ]))

    steps = await _steps(client, wf["id"])
    assert steps["deliver.c1.implement"]["depends_on"] == []
    # c2 显式无阻塞：覆盖 c1 -> c2 的隐式串行链。
    assert steps["deliver.c2.implement"]["depends_on"] == []
    # c3 没写 blocked_by：仍按串行默认等待前一个声明 cycle。
    assert steps["deliver.c3.implement"]["depends_on"] == [
        "deliver.c2.decide"]


async def test_blocked_by_maps_blockers_to_slice_dependencies(client, app):
    """显式 blocked_by 映射为阻塞 cycle 终止 slice 的依赖，支持多个阻塞。"""
    await _seed(client)
    await _task(client, "T-DAG-MAP")
    wf = _create_workflow(app, "T-DAG-MAP", _definition([
        _cycle("c1"),
        _cycle("c2", ["c1"]),
        _cycle("c3", ["c1", "c2"]),
        _cycle("c4", []),
    ]))

    steps = await _steps(client, wf["id"])
    assert steps["deliver.c2.implement"]["depends_on"] == [
        "deliver.c1.decide"]
    assert steps["deliver.c3.implement"]["depends_on"] == [
        "deliver.c1.decide", "deliver.c2.decide"]
    assert steps["deliver.c4.implement"]["depends_on"] == []


async def test_parallel_loop_honors_explicit_blocked_by(client, app):
    """parallel loop 中未阻塞 cycle 独立推进，显式 blocked_by 仍生效。"""
    await _seed(client)
    await _task(client, "T-DAG-PARALLEL")
    wf = _create_workflow(app, "T-DAG-PARALLEL", _definition([
        _cycle("c1"),
        _cycle("c2", ["c1"]),
        _cycle("c3"),
    ], concurrency="parallel"))

    steps = await _steps(client, wf["id"])
    assert steps["deliver.c1.implement"]["depends_on"] == []
    assert steps["deliver.c2.implement"]["depends_on"] == [
        "deliver.c1.decide"]
    assert steps["deliver.c3.implement"]["depends_on"] == []


async def test_read_model_exposes_cycle_blocked_by(client, app):
    await _seed(client)
    await _task(client, "T-DAG-READ")
    wf = _create_workflow(app, "T-DAG-READ", _definition([
        _cycle("c1"),
        _cycle("c2", ["c1"]),
    ]))

    cycles = await _cycles(client, wf["id"])
    assert cycles["c1"]["blocked_by"] == []
    assert cycles["c2"]["blocked_by"] == ["c1"]


@pytest.mark.parametrize(("cycles", "match"), [
    ([_cycle("c1"), _cycle("c2", ["nope"])],
     r"cycles\[1\]\.blocked_by.*unknown"),
    ([_cycle("c1", ["c1"])], r"cycles\[0\]\.blocked_by.*itself"),
    ([_cycle("c1"), _cycle("c2", ["c1", "c1"])],
     r"cycles\[1\]\.blocked_by.*duplicate"),
    ([_cycle("c1", ["c2"]), _cycle("c2", ["c1"])],
     r"cycles\[0\]\.blocked_by.*earlier"),
    # 引用一个从未声明的 key：同样是未知引用。
    ([_cycle("c1", ["c2"])], r"cycles\[0\]\.blocked_by.*unknown"),
    ([_cycle("c1"), _cycle("c1")], r"duplicate cycle key"),
    ([_cycle("c1", "c2")], r"cycles\[0\]\.blocked_by.*list"),
    ([_cycle("c1", [""])], r"cycles\[0\]\.blocked_by\[0\]"),
])
async def test_invalid_blocked_by_is_rejected(client, app, cycles, match):
    """未知/自依赖/重复/环/前向引用/非列表都在创建时按字段路径拒绝。"""
    await _seed(client)
    await _task(client, "T-DAG-BAD")
    conn = open_conn(app.state.db_path)
    try:
        with pytest.raises(ConflictError, match=match):
            wf_service.create_workflow(conn, "T-DAG-BAD", _definition(cycles))
    finally:
        conn.close()
