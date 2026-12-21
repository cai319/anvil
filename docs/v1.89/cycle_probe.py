"""Copy to dev/tests/test_cycle_probe.py in each archive. Run pytest -s."""
import json
import time

import pytest

from anvil.services import cycle_split_plan, workflow
from tests.conftest import advance_workflow
from tests.test_evidence_contract_split_plan import _workflow_with_body_contracts, conn


@pytest.mark.parametrize("size", [1, 10, 50])
def test_cycle_probe(conn, size):
    wid = _workflow_with_body_contracts(conn)
    assert advance_workflow(conn, workflow.get_workflow(conn, wid)) == ["P1"]
    cycles = [dict(key=f"C{i}", delivers=[f"report-{i}"], acceptance=["verified"],
                   entry=[f"record-{i}"], blocked_by=[]) for i in range(size)]
    workflow.apply_slice_plan(conn, wid, "P1", "lead", {"cycles": cycles})
    lid = conn.execute("SELECT loop_item_id FROM cycles WHERE workflow_id=?", (wid,)).fetchone()[0]

    plan = json.loads(conn.execute(
        "SELECT plan_json FROM cycle_split_plans WHERE workflow_id=?", (wid,)).fetchone()[0])

    def projection():
        assert not cycle_split_plan._runtime_contract_projection_updates(conn, wid, lid, plan)

    def read():
        stored, materials = cycle_split_plan._existing_cycle_context(conn, wid, lid)
        assert len(stored) == len(materials) == size
        assert all(materials[f"C{i}"][0]["ref"] == f"record-{i}" for i in range(size))

    def reconcile():
        assert cycle_split_plan.repair_runtime_split_plans(conn, wid) == 0

    for fn in (read, reconcile, projection):
        queries = []
        conn.set_trace_callback(queries.append)
        try:
            fn()
        finally:
            conn.set_trace_callback(None)
        for _ in range(3):
            fn()
        samples = []
        for _ in range(50):
            start = time.perf_counter_ns()
            fn()
            samples.append(time.perf_counter_ns() - start)
        print("CYCLE_PROBE", json.dumps(dict(
            cycles=size, operation=fn.__name__, sql=len(queries), samples_ns=samples)))
