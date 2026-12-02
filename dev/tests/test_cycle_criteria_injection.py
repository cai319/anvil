"""T15（issue #72）：迭代准则注入 + cycle_spec_json。

loop/cycle 级 entry/acceptance 是整个 cycle 的迭代要求，注入该 cycle 下的每个
slice 的 ``## 迭代要求（cycle）`` 区块，并要求 slice 结合自身阶段细化准则，而不是
把 cycle 要求逐字复制成 slice 验收。每个 loop body 行保存 ``cycle_spec_json``
（key/title/delivers/acceptance/phase/blocked_by），读模型暴露 cycle 要求。
"""
from __future__ import annotations

import copy
import json

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import slices as slices_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

ROLES = {
    "implement": "developer",
    "verify": "tester",
    "fix": "developer",
    "decide": "pm",
}

CYCLE_BLOCK_HEADER = "## 迭代要求（cycle）"


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "cycle-criteria.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','迭代准则','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _definition() -> dict:
    loop = {
        "kind": "delivery",
        "roles": copy.deepcopy(ROLES),
        "entry": ["整轮迭代开始前数据可用"],
        "acceptance": ["全部迭代完成后可演示"],
        "body": [
            {"id": "implement", "role": "developer"},
            {"id": "verify", "role": "tester", "depends_on": ["implement"]},
            {"id": "fix", "role": "developer", "depends_on": ["verify"]},
            {"id": "decide", "role": "pm", "kind": "decision",
             "depends_on": ["fix"], "on_reject": ["implement"]},
        ],
        "cycles": [
            {
                "key": "c1",
                "title": "单标签筛选",
                "delivers": ["用户在频道页选一个标签，列表只显示该标签任务"],
                "acceptance": ["选中后列表即时收窄", "刷新后筛选保持"],
                "entry": ["频道页可正常加载"],
            },
            {
                "key": "c2",
                "title": "多标签筛选",
                "delivers": ["可同时选中多个标签"],
                "acceptance": ["结果匹配任一已选标签"],
                "entry": ["单标签筛选已发布"],
                "blocked_by": ["c1"],
            },
        ],
    }
    return {
        "schema_version": 2,
        "steps": [{"id": "deliver", "title": "交付循环", "loop": loop}],
    }


def _by_id(wf: dict) -> dict:
    return {s["step_id"]: s for s in wf["steps"]}


def test_cycle_requirements_injected_into_every_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    by_id = _by_id(wf)

    body_ids = {
        "c1": ["deliver.c1.implement", "deliver.c1.verify",
               "deliver.c1.fix", "deliver.c1.decide"],
        "c2": ["deliver.c2.implement", "deliver.c2.verify",
               "deliver.c2.fix", "deliver.c2.decide"],
    }
    for step_ids in body_ids.values():
        for step_id in step_ids:
            instructions = by_id[step_id]["instructions"]
            assert CYCLE_BLOCK_HEADER in instructions, step_id
            # 要求 slice 结合自身阶段细化，而不是照抄。
            assert "细化" in instructions and "照抄" in instructions, step_id

    # loop 级要求对每个 cycle 的 slice 都注入。
    for step_id in body_ids["c1"] + body_ids["c2"]:
        assert "整轮迭代开始前数据可用" in by_id[step_id]["instructions"]
        assert "全部迭代完成后可演示" in by_id[step_id]["instructions"]

    # cycle 级要求只注入本 cycle 的 slice。
    assert "频道页可正常加载" in by_id["deliver.c1.implement"]["instructions"]
    assert "频道页可正常加载" not in by_id["deliver.c2.implement"]["instructions"]
    assert "单标签筛选已发布" in by_id["deliver.c2.verify"]["instructions"]

    # 准则不得逐字复制成 slice 验收。
    for step in by_id.values():
        if step.get("slice_kind") != "loop_body":
            continue
        acceptance = step["acceptance"]
        assert "选中后列表即时收窄" not in acceptance
        assert "整轮迭代开始前数据可用" not in acceptance


def test_cycle_spec_json_persisted_per_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())

    rows = conn.execute(
        "SELECT step_id, cycle_spec_json FROM workflow_steps "
        "WHERE workflow_id=? AND slice_kind='loop_body' ORDER BY rowid",
        (wf["id"],)).fetchall()
    specs = {row["step_id"]: json.loads(row["cycle_spec_json"]) for row in rows}
    assert specs, "loop body rows must persist cycle_spec_json"

    impl = specs["deliver.c1.implement"]
    for key in ("key", "title", "delivers", "acceptance", "phase", "blocked_by"):
        assert key in impl, key
    assert impl["key"] == "c1"
    assert impl["title"] == "单标签筛选"
    assert impl["phase"] == "implement"
    assert impl["delivers"] == ["用户在频道页选一个标签，列表只显示该标签任务"]
    assert impl["acceptance"] == ["选中后列表即时收窄", "刷新后筛选保持"]
    assert impl["blocked_by"] == []

    assert specs["deliver.c1.verify"]["phase"] == "verify"
    assert specs["deliver.c1.fix"]["phase"] == "fix"
    assert specs["deliver.c1.decide"]["phase"] == "decide"
    assert specs["deliver.c2.implement"]["blocked_by"] == ["c1"]


def test_read_model_exposes_cycle_spec(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())

    payload = slices_service.read_model(conn, wf["id"])
    by_step = {s["step_id"]: s for s in payload["slices"]}
    spec = by_step["deliver.c1.implement"]["cycle_spec"]
    for key in ("key", "delivers", "acceptance", "phase", "blocked_by"):
        assert key in spec, key
    assert spec["phase"] == "implement"

    cycles = {c["cycle_key"]: c for c in payload["cycles"]}
    assert cycles["c1"]["entry"] == ["频道页可正常加载"]
    assert cycles["c1"]["blocked_by"] == []
    assert cycles["c2"]["blocked_by"] == ["c1"]


def test_no_cycle_block_without_criteria(conn):
    definition = {
        "steps": [{
            "id": "deliver",
            "loop": {
                "cycles": ["c1"],
                "body": [{"id": "implement", "role": "developer"}],
            },
        }],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    by_id = _by_id(wf)
    assert CYCLE_BLOCK_HEADER not in by_id["deliver.c1.implement"]["instructions"]
