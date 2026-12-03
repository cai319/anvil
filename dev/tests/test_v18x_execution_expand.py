"""v1.8x #208: execution identity shadow tables.

The new ``workflow_slices``/``workflow_nodes`` tables are additive. Creating a
workflow must populate them from the existing ``workflow_steps`` rows without
changing any v1.7x read path.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.db.v18x_expand import reconcile_execution_expand
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

LOOP = {
    "schema_version": 2,
    "steps": [{
        "id": "deliver",
        "title": "delivery loop",
        "loop": {
            "kind": "delivery",
            "concurrency": "serial",
            "roles": {"impl": "developer", "verify": "tester"},
            "cycles": [
                {"key": "C1", "title": "C1", "delivers": ["d1"],
                 "acceptance": ["a1"]},
                {"key": "C2", "title": "C2", "delivers": ["d2"],
                 "acceptance": ["a2"]},
            ],
            "body": [
                {"id": "impl", "title": "implement", "role": "developer",
                 "subagent_hint": False},
                {"id": "verify", "title": "verify", "role": "tester",
                 "depends_on": ["impl"], "subagent_hint": False},
            ],
        },
    }],
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "expand.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','expand','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(
            c, slug=slug, display_name=slug, definition={})
    c.commit()
    yield c
    c.close()


def _old_rows(conn, wid):
    return conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? "
        "AND COALESCE(slice_kind,'plain') <> 'loop_header' ORDER BY step_id",
        (wid,),
    ).fetchall()


def test_flat_step_shadows_one_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    old = _old_rows(conn, wf["id"])
    new = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? ORDER BY slice_id",
        (wf["id"],),
    ).fetchall()
    assert len(old) == len(new) == 1
    assert new[0]["slice_id"] == "S1"
    assert new[0]["step_id"] == "S1"
    assert new[0]["slice_kind"] == "flat"
    assert new[0]["cycle_id"] is None
    assert new[0]["logical_step_id"] is None
    assert new[0]["is_entry_slice"] == 0
    nodes = conn.execute(
        "SELECT node_kind, step_id FROM workflow_nodes WHERE workflow_id=?",
        (wf["id"],),
    ).fetchall()
    assert [(row["node_kind"], row["step_id"]) for row in nodes] == [
        ("flat_step", "S1")]


def test_loop_expansion_shadows_cycles_and_logical_steps(conn):
    wf = wf_service.create_workflow(conn, "T1", LOOP)
    old = _old_rows(conn, wf["id"])
    new = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? ORDER BY slice_id",
        (wf["id"],),
    ).fetchall()
    assert len(old) == len(new)
    assert {row["step_id"] for row in old} == {row["slice_id"] for row in new}

    loop_rows = [row for row in new if row["slice_kind"] == "loop_slice"]
    assert loop_rows, "expected loop slices from the expanded workflow"
    assert all(row["cycle_id"] for row in loop_rows)
    assert all(row["loop_item_id"] for row in loop_rows)
    assert all(row["logical_step_id"] for row in loop_rows)

    # The same logical step in different cycles must be a different Slice.
    by_logical: dict[str, set[str]] = {}
    for row in loop_rows:
        by_logical.setdefault(row["logical_step_id"], set()).add(row["slice_id"])
    assert any(len(ids) > 1 for ids in by_logical.values())

    entry_per_cycle: dict[str, int] = {}
    for row in loop_rows:
        entry_per_cycle.setdefault(row["cycle_id"], 0)
        entry_per_cycle[row["cycle_id"]] += int(row["is_entry_slice"] or 0)
    assert set(entry_per_cycle.values()) == {1}

    nodes = conn.execute(
        "SELECT node_kind FROM workflow_nodes WHERE workflow_id=?",
        (wf["id"],),
    ).fetchall()
    kinds = {row["node_kind"] for row in nodes}
    assert "loop_step" in kinds
    assert "logical_step" in kinds


def test_reconciliation_matches_old_and_shadow(conn):
    wf = wf_service.create_workflow(conn, "T1", LOOP)
    report = reconcile_execution_expand(conn, wf["id"])
    assert report["old_count"] == report["new_count"]
    assert report["missing_in_shadow"] == []
    assert report["extra_in_shadow"] == []
