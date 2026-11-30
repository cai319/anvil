"""Refactor loop 阶段规则（issue #75 / T18）。

``schema_version=2`` 的 refactor loop 必须按 expand → migrate → contract 表达：
恰好一个 ``phase=expand`` 且在最前、至少一个 ``phase=migrate``、恰好一个
``phase=contract`` 且在最后，并且 contract 必须直接或经 blocked_by 链覆盖全部
migrate cycle。读模型暴露每个 cycle 的 ``phase`` 供审批页展示三阶段。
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
    c = connect(str(tmp_path / "refactor-loop.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','重构循环','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _cycle(key: str, phase: str | None, blocked_by: list[str] | None = None) -> dict:
    cycle: dict = {
        "key": key,
        "title": key,
        "delivers": [f"{key} 的交付物"],
        "acceptance": [f"{key} 的验收通过"],
    }
    if phase is not None:
        cycle["phase"] = phase
    if blocked_by is not None:
        cycle["blocked_by"] = blocked_by
    return cycle


def _refactor(cycles: list, *, kind: str = "refactor") -> dict:
    loop = {"kind": kind, "roles": copy.deepcopy(ROLES),
            "cycles": copy.deepcopy(cycles)}
    return {
        "schema_version": 2,
        "steps": [{"id": "rewrite", "title": "跨层改名", "loop": loop}],
    }


# 合法的三阶段：expand → migrate → migrate → contract，contract 经链式
# blocked_by 覆盖所有 migrate。
VALID = [
    _cycle("expand", "expand"),
    _cycle("migrate_a", "migrate", ["expand"]),
    _cycle("migrate_b", "migrate", ["migrate_a"]),
    _cycle("contract", "contract", ["migrate_b"]),
]


def test_valid_refactor_plan_is_accepted_and_expands(conn):
    wf = wf_service.create_workflow(conn, "T1", _refactor(VALID))

    body = [s for s in wf["steps"] if s["slice_kind"] == "loop_body"]
    # 4 个 cycle × 默认 body 4 阶段。
    assert len(body) == 16
    assert body[0]["step_id"] == "rewrite.expand.implement"
    assert body[-1]["step_id"] == "rewrite.contract.decide"


def test_refactor_phase_is_exposed_in_cycle_read_model(conn):
    wf = wf_service.create_workflow(conn, "T1", _refactor(VALID))

    payload = slices_service.read_model(conn, wf["id"])
    phases = {cycle["cycle_key"]: cycle["phase"] for cycle in payload["cycles"]}
    assert phases == {
        "expand": "expand",
        "migrate_a": "migrate",
        "migrate_b": "migrate",
        "contract": "contract",
    }


def test_contract_may_block_directly_on_every_migrate(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("migrate_a", "migrate", ["expand"]),
        _cycle("migrate_b", "migrate", ["expand"]),
        _cycle("contract", "contract", ["migrate_a", "migrate_b"]),
    ]
    wf_service.create_workflow(conn, "T1", _refactor(cycles))


def test_missing_expand_is_rejected(conn):
    cycles = [
        _cycle("migrate_a", "migrate"),
        _cycle("contract", "contract", ["migrate_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "expand" in str(exc.value)


def test_multiple_expand_is_rejected(conn):
    cycles = [
        _cycle("expand_a", "expand"),
        _cycle("expand_b", "expand"),
        _cycle("migrate_a", "migrate", ["expand_a"]),
        _cycle("contract", "contract", ["migrate_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "expand" in str(exc.value)


def test_expand_must_be_first(conn):
    cycles = [
        _cycle("migrate_a", "migrate"),
        _cycle("expand", "expand"),
        _cycle("contract", "contract", ["migrate_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "first" in str(exc.value)


def test_missing_migrate_is_rejected(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("contract", "contract", ["expand"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "migrate" in str(exc.value)


def test_missing_contract_is_rejected(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("migrate_a", "migrate", ["expand"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "contract" in str(exc.value)


def test_multiple_contract_is_rejected(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("migrate_a", "migrate", ["expand"]),
        _cycle("contract_a", "contract", ["migrate_a"]),
        _cycle("contract_b", "contract", ["contract_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "contract" in str(exc.value)


def test_contract_must_be_last(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("contract", "contract", ["expand"]),
        _cycle("migrate_a", "migrate", ["expand"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "last" in str(exc.value)


def test_contract_must_cover_all_migrate_transitively(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("migrate_a", "migrate", ["expand"]),
        _cycle("migrate_b", "migrate", ["expand"]),
        # contract 只覆盖 migrate_a，漏掉 migrate_b。
        _cycle("contract", "contract", ["migrate_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    message = str(exc.value)
    assert "contract" in message
    assert "migrate_b" in message


def test_cycle_phase_is_required_for_refactor(conn):
    cycle = _cycle("expand", None)
    cycles = [cycle, _cycle("migrate_a", "migrate"), _cycle("contract", "contract")]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert ".phase" in str(exc.value)


def test_unknown_cycle_phase_is_rejected(conn):
    cycles = [
        _cycle("expand", "expand"),
        _cycle("migrate_a", "deploy"),
        _cycle("contract", "contract", ["migrate_a"]),
    ]
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", _refactor(cycles))
    assert "deploy" in str(exc.value)


def test_refactor_cycles_cannot_be_an_artifact_reference(conn):
    definition = _refactor(VALID)
    definition["steps"][0]["loop"]["cycles"] = {"artifact": "latest"}
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "expand" in str(exc.value)


def test_non_refactor_loop_does_not_require_phase(conn):
    """phase 只对 refactor 强制；交付 loop 的 cycle 规则保持不变。"""
    wf = wf_service.create_workflow(conn, "T1", _refactor(VALID, kind="delivery"))
    phases = {
        cycle["cycle_key"]: cycle["phase"]
        for cycle in slices_service.read_model(conn, wf["id"])["cycles"]
    }
    # 非 refactor 定义里出现的 phase 只在合法时透出。
    assert phases == {
        "expand": "expand",
        "migrate_a": "migrate",
        "migrate_b": "migrate",
        "contract": "contract",
    }
