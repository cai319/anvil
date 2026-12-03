"""Loop kind 放置规则（issue #74 / T17）。

``schema_version=2`` 的 loop 除了 kind/roles/规模上限，还受放置约束：

- ``verification`` 只能嵌套在交付或验证 loop 的 body 里，不能作为顶层 loop；
- ``integration`` 只能作为顶层 loop，且必须 ``depends_on`` 一个交付 loop header。

旧定义（无 schema_version 或 =1）保持原有行为，不受这些规则影响。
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
    c = connect(str(tmp_path / "loop-placement.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','循环放置','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _cycle(key: str = "c1") -> dict:
    return {"key": key, "title": key,
            "delivers": [f"{key} 的交付物"],
            "acceptance": [f"{key} 的验收通过"]}


def _default_body(kind: str) -> list[dict]:
    """测试用显式 body；服务端不再按 kind 生成默认阶段。"""
    if kind == "verification":
        return [
            {"id": "verify", "role": "tester"},
            {"id": "fix", "role": "developer", "depends_on": ["verify"]},
        ]
    if kind == "integration":
        return [
            {"id": "verify", "role": "tester"},
            {"id": "decide", "role": "pm", "kind": "decision",
             "depends_on": ["verify"], "on_reject": ["verify"]},
        ]
    return [
        {"id": "implement", "role": "developer"},
        {"id": "verify", "role": "tester", "depends_on": ["implement"]},
        {"id": "fix", "role": "developer", "depends_on": ["verify"]},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["fix"], "on_reject": ["implement"]},
    ]


def _loop(kind: str, *, body: list | None = None,
          cycles: list | None = None, roles: dict | None = None) -> dict:
    loop = {
        "kind": kind,
        "roles": copy.deepcopy(ROLES if roles is None else roles),
        "cycles": [_cycle()] if cycles is None else cycles,
        "body": body if body is not None else _default_body(kind),
    }
    return loop


def _step(loop_id: str, loop: dict, *, depends_on: list | None = None) -> dict:
    step = {"id": loop_id, "title": loop_id, "loop": loop}
    if depends_on is not None:
        step["depends_on"] = depends_on
    return step


def _v2(*steps: dict) -> dict:
    return {"schema_version": 2, "steps": list(steps)}


def _headers(wf: dict) -> list[dict]:
    return [s for s in wf["steps"] if s.get("slice_kind") == "loop_header"]


def _body_ids(wf: dict) -> list[str]:
    return [s["step_id"] for s in wf["steps"] if s.get("slice_kind") == "loop_body"]


# ---- 顶层 verification 被拒 -------------------------------------------------

def test_top_level_verification_is_rejected(conn):
    definition = _v2(_step("verify-all", _loop("verification")))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "verify-all" in msg
    assert "verification" in msg
    assert "nested" in msg.lower()


# ---- integration 必须依赖交付 loop header ----------------------------------

def test_integration_without_dependency_is_rejected(conn):
    definition = _v2(_step("integrate", _loop("integration")))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "integrate" in msg
    assert "integration" in msg
    assert "depends_on" in msg
    assert "delivery" in msg


def test_integration_depending_on_a_non_delivery_step_is_rejected(conn):
    setup = {"id": "setup", "title": "准备", "role": "developer"}
    definition = _v2(
        setup,
        _step("integrate", _loop("integration"), depends_on=["setup"]),
    )

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "integrate" in msg
    assert "delivery loop" in msg


def test_nested_integration_is_rejected(conn):
    body = [
        {"id": "implement", "role": "developer"},
        {"id": "integrate", "depends_on": ["implement"],
         "loop": _loop("integration")},
    ]
    definition = _v2(_step("deliver", _loop("delivery", body=body)))

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "integrate" in msg
    assert "top-level" in msg.lower()


def test_top_level_integration_after_delivery_expands_and_is_exposed(conn):
    definition = _v2(
        _step("deliver", _loop("delivery", cycles=[_cycle("c1")])),
        _step("integrate", _loop("integration", cycles=[_cycle("i1")]),
              depends_on=["deliver"]),
    )

    wf = wf_service.create_workflow(conn, "T1", definition)

    headers = _headers(wf)
    assert [h["step_id"] for h in headers] == ["deliver", "integrate"]
    assert [h["depends_on"] for h in headers] == [[], ["deliver"]]
    assert _body_ids(wf) == [
        "deliver.c1.implement", "deliver.c1.verify",
        "deliver.c1.fix", "deliver.c1.decide",
        "integrate.i1.verify", "integrate.i1.decide",
    ]

    read = slices_service.read_model(conn, wf["id"])
    loops = {loop["loop_item_id"]: loop for loop in read["loops"]}
    assert loops["integrate"]["kind"] == "integration"
    assert loops["integrate"]["parent_loop_item_id"] is None
    assert loops["integrate"]["body"] == ["verify", "decide"]
    assert loops["deliver"]["kind"] == "delivery"


# ---- 嵌套 verification 展开正确 -------------------------------------------

def test_nested_verification_inside_delivery_expands_and_is_exposed(conn):
    body = [
        {"id": "implement", "role": "developer"},
        {"id": "verify", "depends_on": ["implement"],
         "loop": _loop("verification", cycles=[_cycle("m1")])},
    ]
    definition = _v2(
        _step("deliver", _loop("delivery", cycles=[_cycle("c1")], body=body)))

    wf = wf_service.create_workflow(conn, "T1", definition)

    headers = _headers(wf)
    assert [h["step_id"] for h in headers] == ["deliver", "deliver.c1.verify"]
    nested_header = headers[1]
    assert nested_header["depends_on"] == ["deliver.c1.implement"]
    assert nested_header["parent_slice_id"] == "deliver"

    # 嵌套验证 loop 的显式 body 是 验证→修复，展开在该 cycle 的 verify 步骤下。
    assert _body_ids(wf) == [
        "deliver.c1.implement",
        "deliver.c1.verify.m1.verify",
        "deliver.c1.verify.m1.fix",
    ]

    read = slices_service.read_model(conn, wf["id"])
    loops = {loop["loop_item_id"]: loop for loop in read["loops"]}
    nested = loops["deliver.c1.verify"]
    assert nested["kind"] == "verification"
    assert nested["parent_loop_item_id"] == "deliver"
    assert nested["depth"] == 1
    assert nested["body"] == ["verify", "fix"]


def test_verification_inside_integration_is_rejected(conn):
    integration_body = [
        {"id": "regress", "role": "tester"},
        {"id": "deep", "depends_on": ["regress"],
         "loop": _loop("verification")},
    ]
    definition = _v2(
        _step("deliver", _loop("delivery", cycles=[_cycle("c1")])),
        _step("integrate",
              _loop("integration", cycles=[_cycle("i1")], body=integration_body),
              depends_on=["deliver"]),
    )

    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)

    msg = str(exc.value)
    assert "deep" in msg
    assert "verification" in msg
    assert "delivery" in msg


# ---- 旧定义保持原行为 ------------------------------------------------------

def test_legacy_top_level_verification_still_runs(conn):
    definition = {"steps": [{
        "id": "verify-all", "title": "验证循环",
        "loop": {"cycles": ["v1"],
                 "body": [{"id": "check", "role": "tester"}]},
    }]}

    wf = wf_service.create_workflow(conn, "T1", definition)

    assert _body_ids(wf) == ["verify-all.v1.check"]
