"""Loop 硬上限（issue #68 / T11）：schema_version>=2 的规模约束。

仅 v2 定义受 3/2/6/50/200 上限约束：顶层 loop ≤3、嵌套深度 ≤2（顶层记第
1 层）、body 2–6、显式 cycles ≤50、递归展开 slice ≤200。越界时抛
ConflictError，信息必须点出 loop/cycle 并给出拆分建议。

旧定义（无 schema_version 或 =1）保持既有行为：body≥1、字符串 cycles、
嵌套上限 MAX_LOOP_DEPTH=3。
"""
from __future__ import annotations

import copy

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

ROLES = {
    "implement": "developer",
    "verify": "tester",
    "fix": "developer",
    "decide": "pm",
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "loop-limits.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','循环上限','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _cycle(key: str) -> dict:
    """schema_version=2 要求 cycle 是带 delivers/acceptance 的对象。"""
    return {
        "key": key,
        "title": key,
        "delivers": [f"{key} 的交付物"],
        "acceptance": [f"{key} 的验收通过"],
    }


def _cycles(count: int) -> list[dict]:
    return [_cycle(f"c{i}") for i in range(count)]


def _loop(*, kind="delivery", roles=None, body=None, cycles=None, **extra) -> dict:
    loop = {"kind": kind, "roles": copy.deepcopy(ROLES if roles is None else roles)}
    loop["cycles"] = [_cycle("c1")] if cycles is None else cycles
    # 服务端不再生成默认 body；上限测试统一给一个显式两阶段 body。
    loop["body"] = body if body is not None else [
        _leaf("build"), _leaf("check", "tester")]
    loop.update(extra)
    return loop


def _v2(*steps) -> dict:
    """steps 为 (loop_id, loop) 二元组。"""
    return {
        "schema_version": 2,
        "steps": [
            {"id": loop_id, "title": loop_id, "loop": loop}
            for loop_id, loop in steps
        ],
    }


def _leaf(step_id: str, role: str = "developer") -> dict:
    return {"id": step_id, "role": role}


def _body_slices(wf: dict) -> list[dict]:
    return [s for s in wf["steps"] if s["slice_kind"] == "loop_body"]


# ---- 顶层 loop ≤3 ---------------------------------------------------------

def test_v2_rejects_more_than_three_top_level_loops(conn):
    definition = _v2(*[(f"L{i}", _loop()) for i in range(1, 5)])

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "4 top-level loops" in msg
    for loop_id in ("L1", "L2", "L3", "L4"):
        assert loop_id in msg
    assert "at most 3" in msg
    assert "split" in msg.lower()


def test_v2_accepts_exactly_three_top_level_loops_with_six_step_body(conn):
    body = [_leaf(f"s{i}") for i in range(6)]
    definition = _v2(*[(f"L{i}", _loop(body=body)) for i in range(1, 4)])

    wf = wf_service.create_workflow(conn, "T1", definition)

    assert len(_body_slices(wf)) == 3 * 6


# ---- 嵌套深度 ≤2（顶层记第 1 层）-------------------------------------------

def test_v2_rejects_nesting_deeper_than_two(conn):
    deep = _loop(body=[_leaf("a"), _leaf("b", "tester")])
    middle = _loop(body=[_leaf("check", "tester"), {"id": "deep", "loop": deep}])
    top = _loop(body=[_leaf("build"), {"id": "mid", "loop": middle}])
    definition = _v2(("deliver", top))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "deliver.mid.deep" in msg
    assert "depth" in msg.lower()
    assert "2 levels" in msg
    assert "split" in msg.lower()


def test_v2_accepts_one_level_of_nesting(conn):
    nested = _loop(body=[_leaf("x"), _leaf("y", "tester")])
    top = _loop(cycles=[_cycle("c1")], body=[_leaf("build"), {"id": "inner", "loop": nested}])
    definition = _v2(("deliver", top))

    wf = wf_service.create_workflow(conn, "T1", definition)

    # 外层 1 cycle × (1 叶子 + 内层 1×2 叶子) = 3 个切片。
    assert len(_body_slices(wf)) == 3


# ---- body 2–6 -------------------------------------------------------------

@pytest.mark.parametrize("count", [1, 7])
def test_v2_rejects_body_outside_two_to_six(conn, count):
    body = [_leaf(f"s{i}") for i in range(count)]
    definition = _v2(("deliver", _loop(body=body)))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "deliver" in msg
    assert f"body has {count} step" in msg
    assert "2–6 body steps" in msg
    assert "split" in msg.lower()


# ---- 显式 cycles ≤50 ------------------------------------------------------

def test_v2_rejects_more_than_fifty_cycles(conn):
    cycles = _cycles(51)
    definition = _v2(("deliver", _loop(cycles=cycles)))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "deliver" in msg
    assert "51 explicit cycles" in msg
    assert "limit of 50" in msg
    assert "split" in msg.lower()


def test_v2_accepts_exactly_fifty_cycles(conn):
    cycles = _cycles(50)
    definition = _v2(("deliver", _loop(cycles=cycles, body=[_leaf("a"), _leaf("b")])))

    wf = wf_service.create_workflow(conn, "T1", definition)

    assert len(_body_slices(wf)) == 50 * 2


# ---- 递归展开 slice ≤200 --------------------------------------------------

def test_v2_rejects_more_than_two_hundred_expanded_slices(conn):
    cycles = _cycles(50)
    body = [_leaf(f"s{i}") for i in range(5)]  # 50 × 5 = 250 > 200
    definition = _v2(("deliver", _loop(cycles=cycles, body=body)))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "deliver" in msg
    assert "200" in msg
    assert "split" in msg.lower()


def test_v2_accepts_exactly_two_hundred_expanded_slices(conn):
    cycles = _cycles(50)
    body = [_leaf(f"s{i}") for i in range(4)]  # 50 × 4 = 200
    definition = _v2(("deliver", _loop(cycles=cycles, body=body)))

    wf = wf_service.create_workflow(conn, "T1", definition)

    assert len(_body_slices(wf)) == 200


# ---- 旧定义保持原行为 ------------------------------------------------------

def test_legacy_definition_ignores_v2_caps(conn):
    """无 schema_version：4 个顶层 loop、51 个字符串 cycles、body=1 都应被接受。"""
    steps = []
    for loop_id in ("L1", "L2", "L3", "L4"):
        steps.append({
            "id": loop_id,
            "title": loop_id,
            "loop": {
                "cycles": [f"{loop_id}-c{i}" for i in range(51)],
                "body": [_leaf("implement")],
            },
        })

    wf = wf_service.create_workflow(conn, "T1", {"steps": steps})

    assert len(_body_slices(wf)) == 4 * 51
