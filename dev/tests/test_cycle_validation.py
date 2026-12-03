"""Cycle 交付物/验收校验（issue #70 / T13）。

``schema_version=2`` 的每个 cycle 必须写成对象，并声明非空 ``delivers`` 与
``acceptance``；缺失或为空时以字段路径拒绝。没有 schema_version（或 =1）的旧
定义继续接受字符串 cycles，保持只读兼容。
"""
from __future__ import annotations

import copy

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import slices as slices_service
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
    c = connect(str(tmp_path / "cycle-validation.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','cycle 校验','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _v2_definition(cycles: list, **loop_extra) -> dict:
    loop = {"kind": "delivery", "roles": copy.deepcopy(ROLES),
            "cycles": copy.deepcopy(cycles),
            "body": [
                {"id": "implement", "role": "developer"},
                {"id": "verify", "role": "tester", "depends_on": ["implement"]},
                {"id": "fix", "role": "developer", "depends_on": ["verify"]},
                {"id": "decide", "role": "pm", "kind": "decision",
                 "depends_on": ["fix"], "on_reject": ["implement"]},
            ]}
    loop.update(loop_extra)
    return {
        "schema_version": 2,
        "steps": [{"id": "deliver", "title": "交付循环", "loop": loop}],
    }


def _valid_cycle(**overrides) -> dict:
    cycle = {
        "key": "c1",
        "title": "单标签筛选",
        "delivers": ["用户在频道页选一个标签，列表只显示该标签任务"],
        "acceptance": ["选中后列表即时收窄", "刷新后筛选保持"],
    }
    cycle.update(overrides)
    return cycle


def test_v2_cycle_missing_delivers_is_rejected(conn):
    cycle = _valid_cycle()
    cycle.pop("delivers")
    with pytest.raises(ConflictError, match=r"cycles\[0\]\.delivers"):
        wf_service.create_workflow(conn, "T1", _v2_definition([cycle]))


def test_v2_cycle_empty_delivers_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"cycles\[0\]\.delivers"):
        wf_service.create_workflow(
            conn, "T1", _v2_definition([_valid_cycle(delivers=[])]))


def test_v2_cycle_missing_acceptance_is_rejected(conn):
    cycle = _valid_cycle()
    cycle.pop("acceptance")
    with pytest.raises(ConflictError, match=r"cycles\[0\]\.acceptance"):
        wf_service.create_workflow(conn, "T1", _v2_definition([cycle]))


def test_v2_cycle_empty_acceptance_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"cycles\[0\]\.acceptance"):
        wf_service.create_workflow(
            conn, "T1", _v2_definition([_valid_cycle(acceptance=[])]))


def test_v2_string_cycle_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"cycles\[0\]"):
        wf_service.create_workflow(conn, "T1", _v2_definition(["c1"]))


def test_v2_cycle_delivers_and_acceptance_are_exposed(conn):
    wf = wf_service.create_workflow(conn, "T1", _v2_definition([_valid_cycle()]))

    payload = slices_service.read_model(conn, wf["id"])
    by_key = {cycle["cycle_key"]: cycle for cycle in payload["cycles"]}
    assert by_key["c1"]["title"] == "单标签筛选"
    assert by_key["c1"]["delivers"] == [
        "用户在频道页选一个标签，列表只显示该标签任务"]
    assert by_key["c1"]["acceptance"] == [
        "选中后列表即时收窄", "刷新后筛选保持"]


def test_legacy_string_cycles_remain_readable(conn):
    definition = {
        "steps": [{
            "id": "deliver", "title": "交付循环",
            "loop": {
                "cycles": ["c1", "c2"],
                "body": [{"id": "implement", "role": "developer"}],
            },
        }],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)

    payload = slices_service.read_model(conn, wf["id"])
    assert [cycle["cycle_key"] for cycle in payload["cycles"]] == ["c1", "c2"]
    for cycle in payload["cycles"]:
        assert cycle["delivers"] == []
        assert cycle["acceptance"] == []
