"""#473: Split Plan-only Cycle production and exact validation.

A new workflow with a Loop Step declares a Split Planner producer and consumes
its runtime Cycle Split Plan. The approved Loop Body Logical Steps are the
single source of truth: every cycle must cover the exact Logical Steps, respect
their dependencies, declare materials and a valid first slice, stay within
limits and only use authorized role overrides.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import cycle_split_plan as plan_service
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

BODY = [
    {"id": "impl", "title": "实现", "role": "developer"},
    {"id": "verify", "title": "验证", "role": "tester",
     "depends_on": ["impl"]},
]


def _definition(body: list[dict] | None = None, *,
                producer: str = "P1") -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": producer, "title": "切片计划", "role": "developer",
             "kind": "plan_slices", "acceptance": ["切片清单完整"]},
            {"id": "deliver", "title": "交付循环", "depends_on": [producer],
             "loop": {
                 "kind": "delivery",
                 "concurrency": "serial",
                 "roles": {"impl": "developer", "verify": "tester"},
                 "cycles": {"from_step": producer},
                 "body": body if body is not None else BODY,
             }},
        ],
    }


def _conn(tmp_path, definition: dict | None = None):
    conn = connect(str(tmp_path / "split-only.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','split','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "auditor", "observer"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", definition or _definition())
    return conn, wf["id"]


def _cycle(**overrides) -> dict:
    cycle = {
        "cycle_key": "C1",
        "title": "C1",
        "delivers": ["可演示"],
        "acceptance": ["验收通过"],
        "materials": [{"kind": "note", "ref": "note-1"}],
        "slice_order": ["impl", "verify"],
        "entry_logical_step_id": "impl",
    }
    cycle.update(overrides)
    return cycle


def _plan(*cycles: dict) -> dict:
    return {"cycles": list(cycles) if cycles else [_cycle()]}


def _submit(conn, wid, plan):
    return plan_service.submit_split_plan(conn, wid, "deliver", "P1", plan)


def test_valid_split_plan_publishes_exact_body_coverage(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        submitted = _submit(conn, wid, _plan())
        assert submitted["state"] == "planned"
        published = plan_service.publish_split_plan(conn, submitted["plan_id"])
        assert published["state"] == "published"
        assert [c["cycle_key"] for c in published["cycles"]] == ["C1"]
        cycle = published["cycles"][0]
        assert cycle["entry_logical_step_id"] == "impl"
        rows = {
            row["logical_step_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM workflow_slices WHERE workflow_id=? "
                "AND cycle_id=?", (wid, cycle["cycle_id"]))
        }
        assert set(rows) == {"impl", "verify"}
        # The approved Loop Body Role is inherited when no override is given.
        assert rows["impl"]["role_slug"] == "developer"
        assert rows["verify"]["role_slug"] == "tester"
        assert json.loads(rows["verify"]["depends_on_json"]) == [
            rows["impl"]["slice_id"]]
        assert json.loads(rows["impl"]["depends_on_json"]) == ["P1"]
    finally:
        conn.close()


def test_loop_key_alias_resolves_to_approved_loop(tmp_path):
    # A template-compiled loop keeps both the readable loop_key and step id.
    definition = _definition()
    definition["steps"][1]["loop"]["loop_key"] = "L1"
    conn, wid = _conn(tmp_path, definition)
    try:
        submitted = plan_service.submit_split_plan(
            conn, wid, "L1", "P1", _plan())
        canonical = plan_service._hid("loop_", wid, "deliver")
        assert submitted["loop_item_id"] == canonical
    finally:
        conn.close()


def test_missing_logical_step_is_rejected_without_writes(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        bad = _plan(_cycle(slice_order=["impl"],
                           entry_logical_step_id="impl"))
        with pytest.raises(ConflictError, match="missing.*verify"):
            _submit(conn, wid, bad)
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 0
    finally:
        conn.close()


def test_extra_logical_step_is_rejected_without_writes(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        bad = _plan(_cycle(slice_order=["impl", "verify", "ghost"]))
        with pytest.raises(ConflictError, match="extra.*ghost"):
            _submit(conn, wid, bad)
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
    finally:
        conn.close()


def test_duplicate_logical_step_is_rejected(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        bad = _plan(_cycle(slice_order=["impl", "impl", "verify"]))
        with pytest.raises(ConflictError, match="duplicate"):
            _submit(conn, wid, bad)
    finally:
        conn.close()


def test_dependency_order_and_declared_deps_are_validated(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        reversed_order = _plan(_cycle(
            slice_order=["verify", "impl"],
            entry_logical_step_id="verify"))
        with pytest.raises(ConflictError, match="depends|order|first"):
            _submit(conn, wid, reversed_order)

        wrong_declared = _plan(_cycle(logical_steps=[
            {"logical_step_id": "impl", "depends_on": []},
            {"logical_step_id": "verify", "depends_on": ["ghost"]},
        ]))
        with pytest.raises(ConflictError, match="depends_on"):
            _submit(conn, wid, wrong_declared)

        missing_declared = _plan(_cycle(logical_steps=[
            {"logical_step_id": "impl", "depends_on": []},
            {"logical_step_id": "verify", "depends_on": []},
        ]))
        with pytest.raises(ConflictError, match="depends_on"):
            _submit(conn, wid, missing_declared)
    finally:
        conn.close()


def test_first_slice_must_be_entry_and_a_root(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        entry_not_first = _plan(_cycle(
            slice_order=["impl", "verify"],
            entry_logical_step_id="verify"))
        with pytest.raises(ConflictError, match="entry_logical_step_id|first"):
            _submit(conn, wid, entry_not_first)

        unknown_entry = _plan(_cycle(entry_logical_step_id="ghost"))
        with pytest.raises(ConflictError, match="entry_logical_step_id"):
            _submit(conn, wid, unknown_entry)
    finally:
        conn.close()


def test_materials_are_required_and_must_read_needs_archive(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        pattern = r"material|物料"
        for bad_cycle in (
            _cycle(materials=[]),
            _cycle(materials=[{"kind": "note", "ref": ""}]),
            _cycle(materials=[{"kind": "file", "ref": "a", "must_read": True}]),
        ):
            with pytest.raises(ConflictError, match=pattern):
                _submit(conn, wid, _plan(bad_cycle))
        # Digest or archived_path satisfies must_read.
        ok = _submit(conn, wid, _plan(_cycle(materials=[
            {"kind": "file", "ref": "a", "must_read": True,
             "digest": "sha256:abc"}])))
        assert ok["state"] == "planned"
    finally:
        conn.close()


def test_cycle_and_slice_limits_are_enforced(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        too_many_cycles = _plan(*[
            _cycle(cycle_key=f"C{i}", blocked_by=([f"C{i - 1}"] if i else []))
            for i in range(51)
        ])
        with pytest.raises(ConflictError, match="50"):
            _submit(conn, wid, too_many_cycles)
    finally:
        conn.close()

    body = [
        {"id": "a", "role": "developer"},
        {"id": "b", "role": "developer", "depends_on": ["a"]},
        {"id": "c", "role": "tester", "depends_on": ["b"]},
        {"id": "d", "role": "tester", "depends_on": ["c"]},
        {"id": "e", "role": "developer", "depends_on": ["d"]},
    ]
    (tmp_path / "limits").mkdir()
    conn2, wid2 = _conn(tmp_path / "limits", _definition(body=body))
    try:
        cycles = []
        for i in range(41):
            cycles.append(_cycle(
                cycle_key=f"C{i}",
                blocked_by=([f"C{i - 1}"] if i else []),
                slice_order=["a", "b", "c", "d", "e"],
                entry_logical_step_id="a"))
        with pytest.raises(ConflictError, match="200"):
            _submit(conn2, wid2, {"cycles": cycles})
    finally:
        conn2.close()


def test_role_overrides_require_body_keys_and_authorized_roles(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        with pytest.raises(ConflictError, match="role_overrides"):
            _submit(conn, wid, _plan(_cycle(role_overrides={"ghost": "tester"})))

        with pytest.raises(ConflictError, match="role_overrides|authorized|role"):
            _submit(conn, wid, _plan(_cycle(
                role_overrides={"impl": "observer"})))

        with pytest.raises(ConflictError, match="role"):
            _submit(conn, wid, _plan(_cycle(
                role_overrides={"impl": "missing-role"})))

        with pytest.raises(ConflictError, match="role"):
            _submit(conn, wid, _plan(_cycle(
                role_overrides={"impl": ""})))

        submitted = _submit(conn, wid, _plan(_cycle(
            role_overrides={"impl": "developer", "verify": "tester"})))
        published = plan_service.publish_split_plan(conn, submitted["plan_id"])
        rows = {
            row["logical_step_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM workflow_slices WHERE workflow_id=? AND "
                "cycle_id=?", (wid, published["cycles"][0]["cycle_id"]))
        }
        assert rows["impl"]["role_slug"] == "developer"
        assert rows["impl"]["role_binding_source"] == "cycle"
    finally:
        conn.close()


def test_role_override_cannot_equal_verifier(tmp_path):
    body = [
        {"id": "impl", "role": "developer", "reviewer": "auditor"},
        {"id": "verify", "role": "tester", "depends_on": ["impl"]},
    ]
    conn, wid = _conn(tmp_path, _definition(body=body))
    try:
        with pytest.raises(ConflictError, match="verifier|role"):
            _submit(conn, wid, _plan(_cycle(
                role_overrides={"impl": "auditor"})))
    finally:
        conn.close()


def test_producer_must_match_approved_split_planner(tmp_path):
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "developer",
             "kind": "plan_slices"},
            {"id": "P2", "title": "另一个计划", "role": "developer",
             "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "roles": {"impl": "developer", "verify": "tester"},
                 "cycles": {"from_step": "P1"},
                 "body": BODY,
             }},
        ],
    }
    conn, wid = _conn(tmp_path, definition)
    try:
        with pytest.raises(ConflictError, match="producer|from_step"):
            plan_service.submit_split_plan(
                conn, wid, "deliver", "P2", _plan())
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
    finally:
        conn.close()


def test_submit_and_publish_are_idempotent(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        first = _submit(conn, wid, _plan())
        second = _submit(conn, wid, _plan())
        assert first["plan_id"] == second["plan_id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 1

        published = plan_service.publish_split_plan(conn, first["plan_id"])
        again = plan_service.publish_split_plan(conn, first["plan_id"])
        assert again["state"] == "published"
        assert len(again["cycles"]) == len(published["cycles"]) == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND cycle_id IS NOT NULL", (wid,)).fetchone()[0] == 2
    finally:
        conn.close()


def test_publish_revalidates_and_rejects_without_partial_writes(
        tmp_path, monkeypatch):
    conn, wid = _conn(tmp_path)
    try:
        plan = _submit(conn, wid, _plan())
        # The approved loop body changes after submit: publish must re-check.
        definition = _definition(body=[
            {"id": "impl", "role": "developer"},
            {"id": "verify", "role": "tester", "depends_on": ["impl"]},
            {"id": "decide", "role": "developer", "depends_on": ["verify"]},
        ])
        conn.execute(
            "UPDATE workflows SET definition_json=? WHERE id=?",
            (json.dumps(definition, ensure_ascii=False), wid))
        conn.commit()
        with pytest.raises(ConflictError):
            plan_service.publish_split_plan(conn, plan["plan_id"])
        row = conn.execute(
            "SELECT state FROM cycle_split_plans WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()
        assert row["state"] == "rejected"
        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND cycle_id IS NOT NULL", (wid,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_republish_failure_rolls_back_to_previous_cycles(tmp_path, monkeypatch):
    conn, wid = _conn(tmp_path)
    try:
        first = _submit(conn, wid, _plan(_cycle(title="v1")))
        plan_service.publish_split_plan(conn, first["plan_id"])
        revised = _submit(conn, wid, _plan(_cycle(title="v2")))

        from anvil.services import loop_slices
        monkeypatch.setattr(
            loop_slices, "instantiate_cycle_slices",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        with pytest.raises(RuntimeError):
            plan_service.publish_split_plan(conn, revised["plan_id"])

        rows = conn.execute(
            "SELECT title, split_plan_id FROM cycles WHERE workflow_id=?",
            (wid,)).fetchall()
        assert [row["title"] for row in rows] == ["v1"]
        assert {row["split_plan_id"] for row in rows} == {first["plan_id"]}
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND cycle_id IS NOT NULL", (wid,)).fetchone()[0] == 2
        assert conn.execute(
            "SELECT state FROM cycle_split_plans WHERE plan_id=?",
            (revised["plan_id"],)).fetchone()["state"] == "planned"
    finally:
        conn.close()


def test_legacy_static_cycle_workflow_remains_split_plan_read_compatible(tmp_path):
    """Old static-cycle workflows remain read-compatible for legacy plans."""
    definition = {
        "steps": [
            {"id": "P1", "title": "split", "role": "developer",
             "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环", "loop": {
                "cycles": ["seed"],
                "body": [{"id": "impl", "title": "实现",
                          "role": "developer"}]}},
        ],
    }
    conn, wid = _conn(tmp_path, definition)
    try:
        # Legacy mode keeps the historical loose Shape validation.
        legacy_plan = {
            "cycles": [{
                "cycle_key": "C1", "title": "C1",
                "materials": [{"kind": "note", "ref": "n"}],
                "slice_order": ["impl"],
            }],
        }
        submitted = _submit(conn, wid, legacy_plan)
        published = plan_service.publish_split_plan(conn, submitted["plan_id"])
        assert [c["cycle_key"] for c in published["cycles"]] == ["C1"]
    finally:
        conn.close()


def _template(loop_extra: dict | None = None,
              producer_kind: str = "split_plan") -> dict:
    loop = {
        "loop_key": "L1",
        "loop_kind": "delivery",
        "body": [
            {"logical_step_id": "L1_impl", "title": "实现",
             "meeple_slot": "meeple_impl", "subagent_hint": False},
            {"logical_step_id": "L1_verify", "title": "验证",
             "meeple_slot": "meeple_verify", "depends_on": ["L1_impl"],
             "subagent_hint": False},
        ],
    }
    loop.update(loop_extra or {})
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "steps": [
            {"step_id": "P1", "kind": producer_kind, "title": "切片计划",
             "meeple_slot": "meeple_impl"},
            {"step_id": "S2", "kind": "loop", "title": "交付",
             "split_plan_producer_step_id": "P1", "depends_on": ["P1"],
             "loop": loop},
        ],
    }


def test_template_rejects_static_and_artifact_cycle_lists():
    from anvil.services.template_v2 import (
        compile_template_v2, validate_template_v2,
    )

    for cycles in (
        [{"key": "C1", "delivers": ["x"], "acceptance": ["y"]}],
        {"artifact": "latest"},
        {"from_step": "P1", "artifact": "latest"},
    ):
        definition = _template({"cycles": cycles})
        issues = validate_template_v2(definition)
        relevant = [
            i for i in issues
            if i["code"] in ("legacy_cycles_source", "forbidden_v2_field")
            and i["severity"] == "error"
        ]
        assert relevant, cycles
        messages = " ".join(i["message"] for i in relevant)
        assert "Split Plan" in messages or "Split Planner" in messages
        with pytest.raises(ConflictError, match="Split Plan|cycles"):
            compile_template_v2(definition, {
                "meeple_impl": "developer", "meeple_verify": "tester"})


def test_template_loop_requires_a_split_plan_producer_step():
    from anvil.services.template_v2 import validate_template_v2

    non_producer = _template(producer_kind="flat")
    issues = validate_template_v2(non_producer)
    assert "invalid_split_plan_producer" in {
        i["code"] for i in issues if i["severity"] == "error"}

    missing = _template()
    missing["steps"][1].pop("split_plan_producer_step_id")
    issues = validate_template_v2(missing)
    assert "missing_split_plan_producer" in {
        i["code"] for i in issues if i["severity"] == "error"}


def test_new_workflow_rejects_static_and_artifact_cycles_at_creation(tmp_path):
    conn = connect(str(tmp_path / "new-wf.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','new','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    try:
        for cycles in (
            [{"key": "C1", "delivers": ["x"], "acceptance": ["y"]}],
            {"artifact": "latest"},
        ):
            definition = _definition()
            definition["meeple_role_binding"] = {
                "meeple_impl": "developer", "meeple_verify": "tester"}
            definition["steps"][1]["loop"]["cycles"] = cycles
            with pytest.raises(ConflictError, match="Split Planner|static|artifact"):
                wf_service.create_workflow(conn, "T1", definition)
    finally:
        conn.close()


def test_flat_template_workflow_needs_no_split_planner(tmp_path):
    from anvil.services.template_v2 import compile_template_v2

    template = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"}],
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "单点修改",
             "meeple_slot": "meeple_impl", "acceptance": ["测试通过"],
             "subagent_hint": False},
        ],
    }
    compiled = compile_template_v2(template, {"meeple_impl": "developer"})
    compiled["meeple_role_binding"] = {"meeple_impl": "developer"}
    conn = connect(str(tmp_path / "flat-wf.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','flat','todo',?,?)", (now, now))
    for slug in ("developer",):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    try:
        wf = wf_service.create_workflow(conn, "T1", compiled)
        assert [s["step_id"] for s in wf["steps"]] == ["S1"]
        assert all(s["slice_kind"] not in ("loop_header", "loop_body")
                   for s in wf["steps"])
        assert not any(s.get("kind") == "plan_slices" for s in wf["steps"])
    finally:
        conn.close()


def test_cli_split_plan_submit_publish_and_read_paths(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from anvil_cli import workflow_cmds
    from anvil_cli.main import app as cli_app

    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(_plan()), encoding="utf-8")
    calls: list[tuple[str, str, object]] = []

    def fake_call(method, path, body=None, **_kwargs):
        calls.append((method, path, body))
        if method == "POST" and path.endswith("/cycle-split-plans"):
            return {"plan_id": "plan-1", "state": "planned"}
        if method == "POST" and path.endswith("/plan-1/publish"):
            return {
                "plan_id": "plan-1", "state": "published",
                "loop_item_id": "loop_1",
                "cycles": [{"cycle_key": "C1",
                            "entry_logical_step_id": "impl"}],
            }
        if method == "GET" and path.endswith("/split-plan-context"):
            return {
                "limits": {"max_cycles": 50, "max_slices": 200},
                "loops": [{
                    "loop_item_id": "loop_1", "step_id": "S2",
                    "loop_key": "L1",
                    "cycles_source": {"kind": "from_step", "from_step": "P1"},
                    "split_plan_producer_step_id": "P1",
                    "legacy_cycle_source": False,
                    "logical_steps": [
                        {"logical_step_id": "impl", "title": "实现",
                         "depends_on": [], "role_slug": "developer"},
                        {"logical_step_id": "verify", "title": "验证",
                         "depends_on": ["impl"], "role_slug": "tester"},
                    ],
                }],
            }
        if method == "GET" and path.endswith("/cycle-split-plans"):
            return {"workflow_id": "W1", "plans": [
                {"plan_id": "plan-1", "state": "published",
                 "loop_item_id": "loop_1",
                 "cycles": [{"cycle_key": "C1"}]}]}
        raise AssertionError((method, path))

    monkeypatch.setattr(workflow_cmds, "_call", fake_call)
    runner = CliRunner()
    result = runner.invoke(cli_app, [
        "workflow", "split-plan", "W1", "--file", str(plan_file),
        "--loop-item-id", "L1", "--producer-slice-id", "P1", "--publish",
    ])
    assert result.exit_code == 0, result.output
    assert "state=published" in result.output
    assert "C1" in result.output
    submit_body = calls[0][2]
    assert submit_body["loop_item_id"] == "L1"
    assert submit_body["producer_slice_id"] == "P1"
    assert submit_body["cycles"]

    context = runner.invoke(
        cli_app, ["workflow", "split-context", "W1"])
    assert context.exit_code == 0, context.output
    assert "producer=P1" in context.output
    assert "impl" in context.output and "verify" in context.output

    plans = runner.invoke(cli_app, ["workflow", "split-plans", "W1"])
    assert plans.exit_code == 0, plans.output
    assert "plan-1" in plans.output and "published" in plans.output


def test_prompts_teach_split_plan_only_exact_validation():
    from anvil.graph.render import PLANNING_PROTOCOL
    from anvil.services import workflow as wf_service

    assert "Split Planner" in PLANNING_PROTOCOL
    assert "Cycle Split Plan" in PLANNING_PROTOCOL
    assert "精确覆盖" in PLANNING_PROTOCOL
    for needle in ("slice_order", "depends_on", "materials",
                   "entry_logical_step_id", "role_overrides", "200",
                   "50"):
        assert needle in PLANNING_PROTOCOL, needle

    conn = None
    import tempfile
    from anvil.db import connect
    tmp = tempfile.mkdtemp()
    conn = connect(f"{tmp}/prompt.db")
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','split','todo',?,?)", (now, now))
        for slug in ("developer", "tester"):
            roles_service.create(conn, slug=slug, display_name=slug,
                                 definition={})
        conn.commit()
        wf = wf_service.create_workflow(conn, "T1", _definition())
        step = next(s for s in wf["steps"] if s["step_id"] == "P1")
        prompt = wf_service.step_prompt(
            wf, step, {"id": "T1", "title": "拆分", "description": ""})
        assert "Split Planner" in prompt
        assert "Cycle Split Plan" in prompt
        assert "impl" in prompt and "verify" in prompt
        assert "slice_order" in prompt
        assert "role_overrides" in prompt
        assert "anvil workflow split-plan" in prompt
    finally:
        conn.close()


def test_role_overrides_reassign_authorized_roles(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        submitted = _submit(conn, wid, _plan(_cycle(
            role_overrides={"impl": "tester", "verify": "developer"})))
        published = plan_service.publish_split_plan(conn, submitted["plan_id"])
        cycle_id = published["cycles"][0]["cycle_id"]
        rows = {
            row["logical_step_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM workflow_slices WHERE workflow_id=? AND "
                "cycle_id=?", (wid, cycle_id))
        }
        assert rows["impl"]["role_slug"] == "tester"
        assert rows["impl"]["role_binding_source"] == "cycle"
        assert rows["verify"]["role_slug"] == "developer"
        assert rows["verify"]["role_binding_source"] == "cycle"
    finally:
        conn.close()
