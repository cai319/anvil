"""v1.8x #212: approved revision + Meeple binding shadow tables."""
from __future__ import annotations

from anvil.db import connect
from anvil.services import workflow as wf_service
from anvil.util import now_iso


def _conn(tmp_path):
    c = connect(str(tmp_path / "rev.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','rev','todo',?,?)", (now, now))
    c.commit()
    return c


def test_creation_writes_revision_and_pointer(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", {
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        row = conn.execute(
            "SELECT * FROM workflow_revisions WHERE workflow_id=?",
            (wf["id"],)).fetchone()
        assert row is not None
        assert row["revision_no"] == 1
        assert row["status"] == "approved"
        pointer = conn.execute(
            "SELECT approved_revision_id FROM workflows WHERE id=?",
            (wf["id"],)).fetchone()["approved_revision_id"]
        assert pointer == row["revision_id"]
        assert wf_service.get_workflow(conn, wf["id"])["id"] == wf["id"]
    finally:
        conn.close()


def test_template_mapping_is_snapshotted(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", {
            "template": {
                "id": "tpl-1", "version": 3,
                "role_mapping": {"meeple_dev": "developer"},
            },
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        rev = conn.execute(
            "SELECT revision_id, template_id, template_version, "
            "meeple_role_binding_json FROM workflow_revisions "
            "WHERE workflow_id=?", (wf["id"],)).fetchone()
        assert rev["template_id"] == "tpl-1"
        assert rev["template_version"] == 3
        assert '"meeple_dev": "developer"' in rev["meeple_role_binding_json"]
        binding = conn.execute(
            "SELECT role_slug FROM workflow_revision_meeple_bindings "
            "WHERE revision_id=? AND meeple_key='meeple_dev'",
            (rev["revision_id"],)).fetchone()
        assert binding["role_slug"] == "developer"
        current = conn.execute(
            "SELECT role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=? AND meeple_key='meeple_dev'",
            (wf["id"],)).fetchone()
        assert current["role_slug"] == "developer"
    finally:
        conn.close()


# ---- #251/#252: logical revision + approved binding materialization -------


V2 = {
    "schema_version": 2,
    "meeple_slots": [
        {"meeple_key": "meeple_impl", "label": "实现者"},
        {"meeple_key": "meeple_verify", "label": "验证者"},
    ],
    "steps": [
        {"step_id": "S1", "kind": "split_plan", "title": "拆分",
         "meeple_slot": "meeple_impl"},
        {"step_id": "S2", "kind": "loop", "title": "交付",
         "split_plan_producer_step_id": "S1",
         "loop": {"loop_key": "L1", "loop_kind": "delivery", "body": [
             {"logical_step_id": "L1_impl", "title": "实现",
              "meeple_slot": "meeple_impl"},
             {"logical_step_id": "L1_verify", "title": "验证",
              "meeple_slot": "meeple_verify", "depends_on": ["L1_impl"]},
         ]}},
    ],
}


def _template_env(tmp_path):
    from anvil.services import roles as roles_service
    from anvil.services import templates as templates_service
    conn = connect(str(tmp_path / "tpl-rev.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','rev','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "ops"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    tpl = templates_service.create_template(conn, "v2", definition=V2)
    templates_service.publish(conn, tpl["id"])
    result = templates_service.apply_to_task(
        conn, "T1", tpl["id"], 1,
        {"meeple_impl": "developer", "meeple_verify": "tester"},
        actor="human")
    return conn, result["workflow"]["id"]


def test_revision_stores_logical_layer_and_contract_hides_cycles(tmp_path):
    from anvil.services import workflow_contract
    conn, wid = _template_env(tmp_path)
    try:
        rev = conn.execute(
            "SELECT definition_json, definition_layer FROM workflow_revisions "
            "WHERE workflow_id=?", (wid,)).fetchone()
        assert rev["definition_layer"] == "logical"
        stored = __import__("json").loads(rev["definition_json"])
        assert stored["meeple_slots"][0]["meeple_key"] == "meeple_impl"
        assert all("role" not in step for step in stored["steps"])

        contract = workflow_contract.contract_read_model(conn, wid)
        assert contract["definition_layer"] == "logical"
        assert contract["legacy_expanded"] is False
        assert contract["has_cycles"] is False
        step_ids = [step["step_id"] for step in contract["steps"]]
        assert step_ids == ["S1", "S2"]
        assert not any(".C" in sid for sid in step_ids)
        loop = next(s for s in contract["steps"] if s["step_id"] == "S2")
        assert [s["logical_step_id"] for s in loop["logical_steps"]] == [
            "L1_impl", "L1_verify"]
        assert loop["logical_steps"][0]["role_slug"] == "developer"
    finally:
        conn.close()


def _loop_env(tmp_path):
    from anvil.services import roles as roles_service
    conn = connect(str(tmp_path / "loop-rev.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','rev','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "ops"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    from anvil.services import tasks as tasks_service
    tasks_service.assign_roles(conn, "T1", ["developer", "tester"])
    # #473: Meeple-marked workflows must produce Cycles through a Split Plan
    # (`cycles.from_step`), never a static cycle list.
    wf = wf_service.create_workflow(conn, "T1", {
        "schema_version": 2,
        "meeple_role_binding": {
            "meeple_impl": "developer", "meeple_verify": "tester"},
        "logical_definition": V2,
        "steps": [
            {"id": "S1", "title": "拆分", "role": "developer",
             "kind": "plan_slices"},
            {"id": "S2", "title": "交付", "role": "developer",
             "depends_on": ["S1"],
             "loop": {
                 "loop_key": "L1", "kind": "delivery",
                 "cycles": {"from_step": "S1"},
                 "roles": {"L1_impl": "developer", "L1_verify": "tester"},
                 "body": [
                     {"id": "L1_impl", "title": "实现", "role": "developer"},
                     {"id": "L1_verify", "title": "验证", "role": "tester",
                      "depends_on": ["L1_impl"]},
                 ]}},
        ],
    })
    wf_service.advance(
        conn, wf["id"],
        starter=lambda role, task_id, prompt, step: {
            "id": f"run-{step['step_id']}"})
    wf = wf_service.apply_slice_plan(conn, wf["id"], "S1", "developer", {
        "rationale": "split plan fixture",
        "cycles": [{
            "key": "C1", "title": "C1", "delivers": ["d1"],
            "acceptance": ["a1"], "entry": ["entry"],
            "slice_order": ["L1_impl", "L1_verify"],
            "entry_logical_step_id": "L1_impl",
        }],
    })
    return conn, wf["id"]


def test_binding_change_requires_reapproval_and_rematerializes_roles(tmp_path):
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow_contract
    conn, wid = _loop_env(tmp_path)
    try:
        tasks_service.add_assignees(conn, "T1", ["ops"])
        contract = workflow_contract.bind_roles(
            conn, wid, {"meeple_impl": "ops", "meeple_verify": "tester"},
            actor="human")
        assert contract["revision_status"] == "draft"
        assert contract["binding_changed"] is True
        wf = conn.execute(
            "SELECT approved_revision_id FROM workflows WHERE id=?",
            (wid,)).fetchone()
        assert wf["approved_revision_id"] is None
        # Execution still has the old role until human re-approves.
        row = conn.execute(
            "SELECT role_slug FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()
        assert row["role_slug"] == "developer"

        approved = workflow_contract.approve_revision(
            conn, wid, actor="human")
        assert approved["revision_status"] == "approved"
        assert approved["binding_changed"] is False
        rows = {
            row["step_id"]: row["role_slug"] for row in conn.execute(
                "SELECT step_id, role_slug FROM workflow_steps WHERE workflow_id=?",
                (wid,))
        }
        assert rows["S1"] == "ops"
        assert rows["S2.C1.L1_impl"] == "ops"
        assert rows["S2.C1.L1_verify"] == "tester"
        exec_definition = __import__("json").loads(conn.execute(
            "SELECT definition_json FROM workflows WHERE id=?",
            (wid,)).fetchone()["definition_json"])
        by_id = {step["id"]: step for step in exec_definition["steps"]}
        assert by_id["S1"]["role"] == "ops"
        assert by_id["S2"]["loop"]["roles"]["L1_impl"] == "ops"
    finally:
        conn.close()


def test_legacy_expanded_revision_is_marked(tmp_path):
    from anvil.services import workflow_contract
    conn, wid = _template_env(tmp_path)
    try:
        conn.execute(
            "UPDATE workflow_revisions SET definition_layer='legacy_expanded' "
            "WHERE workflow_id=?", (wid,))
        conn.commit()
        contract = workflow_contract.contract_read_model(conn, wid)
        assert contract["definition_layer"] == "legacy_expanded"
        assert contract["legacy_expanded"] is True
    finally:
        conn.close()
