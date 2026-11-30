"""Loop schema v2（issue #66 / T09）：kind、roles 与服务端默认 body。

新定义声明 ``schema_version=2`` 后，step-level loop 必须写 kind 与 roles；
省略 body 时服务端按 kind 生成默认阶段序列并写回 definition。
没有 schema_version 的旧定义保持原行为：body 必填、cycles 可为字符串。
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
    c = connect(str(tmp_path / "loop-kinds.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','循环类型','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


# T18：refactor loop 必须按 expand → migrate → contract 表达（issue #75）。
_REFACTOR_CYCLES = [
    {"key": "expand", "title": "展开", "phase": "expand",
     "delivers": ["盘点待改名符号"], "acceptance": ["清单可复核"]},
    {"key": "migrate", "title": "迁移", "phase": "migrate",
     "blocked_by": ["expand"],
     "delivers": ["调用方改用新名"], "acceptance": ["旧名无残留"]},
    {"key": "contract", "title": "收敛", "phase": "contract",
     "blocked_by": ["migrate"],
     "delivers": ["删除兼容层"], "acceptance": ["CI 全绿"]},
]


def _v2_definition(kind: str, *, roles: dict | None = None,
                   body: list | None = None, **loop_extra) -> dict:
    # schema_version=2 要求每个 cycle 写非空 delivers/acceptance（issue #70）。
    if kind == "refactor":
        cycles = copy.deepcopy(_REFACTOR_CYCLES)
    else:
        cycles = [{"key": "c1", "title": "迭代一",
                   "delivers": ["可演示的交付物"],
                   "acceptance": ["验收标准可验证"]}]
    loop = {"kind": kind, "roles": copy.deepcopy(ROLES if roles is None else roles),
            "cycles": cycles}
    if body is not None:
        loop["body"] = copy.deepcopy(body)
    loop.update(loop_extra)
    return {
        "schema_version": 2,
        "steps": [{"id": "deliver", "title": "交付循环", "loop": loop}],
    }


def _cycle(key: str) -> dict:
    return {"key": key, "title": key,
            "delivers": [f"{key} 的交付物"],
            "acceptance": [f"{key} 的验收通过"]}


def _valid_v2_for_kind(kind: str) -> tuple[dict, str]:
    """按 T17 放置规则构造合法定义，返回 (definition, 目标 loop 坐标)。

    verification 只能嵌套在交付 loop body 里；integration 只能顶层且依赖交付
    loop header。其余 kind 保持顶层。
    """
    base = _v2_definition(kind)
    if kind not in ("verification", "integration"):
        return base, "deliver"
    delivery = {
        "kind": "delivery",
        "roles": copy.deepcopy(ROLES),
        "cycles": [_cycle("c1")],
    }
    if kind == "verification":
        nested = base["steps"][0]["loop"]
        nested["cycles"] = [_cycle("m1")]
        delivery["body"] = [
            {"id": "implement", "title": "实现", "role": "developer"},
            {"id": "verify", "title": "验证", "depends_on": ["implement"],
             "loop": nested},
        ]
        return {
            "schema_version": 2,
            "steps": [{"id": "deliver", "title": "交付循环", "loop": delivery}],
        }, "deliver.c1.verify"
    integration = base["steps"][0]["loop"]
    integration["cycles"] = [_cycle("i1")]
    return {
        "schema_version": 2,
        "steps": [
            {"id": "deliver", "title": "交付循环", "loop": delivery},
            {"id": "integrate", "title": "集成循环",
             "depends_on": ["deliver"], "loop": integration},
        ],
    }, "integrate"


def _stored_loop(wf: dict) -> dict:
    return wf["definition"]["steps"][0]["loop"]


def _stored_loop_of_kind(wf: dict, kind: str) -> dict:
    for step in wf["definition"]["steps"]:
        loop = step.get("loop") if isinstance(step, dict) else None
        if isinstance(loop, dict) and loop.get("kind") == kind:
            return loop
    raise AssertionError(f"no {kind} loop in expanded definition")


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("delivery", [
            ("implement", "task", "developer", []),
            ("verify", "task", "tester", ["implement"]),
            ("fix", "task", "developer", ["verify"]),
            ("decide", "decision", "pm", ["fix"]),
        ]),
        ("refactor", [
            ("implement", "task", "developer", []),
            ("verify", "task", "tester", ["implement"]),
            ("fix", "task", "developer", ["verify"]),
            ("decide", "decision", "pm", ["fix"]),
        ]),
        ("verification", [
            ("verify", "task", "tester", []),
            ("fix", "task", "developer", ["verify"]),
        ]),
        ("integration", [
            ("verify", "task", "tester", []),
            ("decide", "decision", "pm", ["verify"]),
        ]),
    ],
)
def test_default_body_is_generated_per_kind(conn, kind, expected):
    definition, prefix = _valid_v2_for_kind(kind)
    wf = wf_service.create_workflow(conn, "T1", definition)

    body = _stored_loop_of_kind(wf, kind)["body"]
    assert [
        (step["id"], step.get("kind") or "task", step["role"],
         step.get("depends_on") or [])
        for step in body
    ] == expected

    # 决策步骤需要 rework 目标：交付/重构退回实现，集成退回验证。
    decide = body[-1] if body[-1].get("kind") == "decision" else None
    if kind in ("delivery", "refactor"):
        assert decide["on_reject"] == ["implement"]
    elif kind == "integration":
        assert decide["on_reject"] == ["verify"]

    # 展开后的 slice 也来自生成的 body（每个 cycle × body step）。
    cycle_keys = [cycle["key"] for cycle in _stored_loop_of_kind(wf, kind)["cycles"]]
    ids = [step["step_id"] for step in wf["steps"]
           if step["slice_kind"] == "loop_body"
           and step["step_id"].startswith(prefix + ".")]
    assert ids == [
        f"{prefix}.{cycle_key}.{step_id}"
        for cycle_key in cycle_keys for step_id, *_ in expected]


def test_generated_body_is_written_back_for_auditability(conn):
    wf = wf_service.create_workflow(conn, "T1", _v2_definition("delivery"))

    stored = _stored_loop(wf)
    assert [step["id"] for step in stored["body"]] == [
        "implement", "verify", "fix", "decide"]
    # cycles 也保留在 definition 中，方便审批页回看。
    assert stored["kind"] == "delivery"
    assert stored["roles"] == ROLES


def test_explicit_body_is_preserved(conn):
    body = [
        {"id": "build", "role": "developer"},
        {"id": "check", "role": "tester", "depends_on": ["build"]},
        {"id": "ship", "role": "pm", "kind": "decision", "depends_on": ["check"],
         "on_reject": ["build"]},
    ]
    wf = wf_service.create_workflow(
        conn, "T1", _v2_definition("delivery", body=body))

    assert [step["id"] for step in _stored_loop(wf)["body"]] == [
        "build", "check", "ship"]


def test_missing_kind_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["steps"][0]["loop"].pop("kind")
    with pytest.raises(ConflictError, match=r"\.kind"):
        wf_service.create_workflow(conn, "T1", definition)


def test_unknown_kind_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"kind .*invalid"):
        wf_service.create_workflow(conn, "T1", _v2_definition("deploy"))


def test_missing_roles_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["steps"][0]["loop"].pop("roles")
    with pytest.raises(ConflictError, match=r"\.roles"):
        wf_service.create_workflow(conn, "T1", definition)


def test_missing_required_role_for_kind_is_rejected(conn):
    roles = {"implement": "developer", "verify": "tester", "fix": "developer"}
    with pytest.raises(ConflictError, match=r"roles\.decide"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery", roles=roles))


def test_unknown_role_slug_is_rejected(conn):
    roles = dict(ROLES, verify="ghost-role")
    with pytest.raises(ConflictError, match="ghost-role"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery", roles=roles))


def test_onboarding_role_cannot_be_used(conn):
    roles_service.create(conn, slug="cindy", display_name="Cindy",
                         definition={"kind": "onboarding"})
    roles = dict(ROLES, decide="cindy")
    with pytest.raises(ConflictError, match="onboarding"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery", roles=roles))


def test_unsupported_schema_version_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["schema_version"] = 3
    with pytest.raises(ConflictError, match="schema_version"):
        wf_service.create_workflow(conn, "T1", definition)


def test_legacy_definition_without_schema_version_still_requires_body(conn):
    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {"cycles": ["c1"]},
    }]}
    with pytest.raises(ConflictError, match="body"):
        wf_service.create_workflow(conn, "T1", definition)


def test_legacy_definition_keeps_string_cycles_and_no_roles(conn):
    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "cycles": ["c1", "c2"],
            "body": [{"id": "implement", "role": "developer"}],
        },
    }]}
    wf = wf_service.create_workflow(conn, "T1", definition)
    ids = [step["step_id"] for step in wf["steps"] if step["slice_kind"] == "loop_body"]
    assert ids == ["deliver.c1.implement", "deliver.c2.implement"]
