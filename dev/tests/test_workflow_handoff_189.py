"""Run the original PM -> developer + tester -> developer flow across DB reopen."""
import pytest

from anvil.services import role_space, runs, workflow
from tests.test_workflow import WF
from tests.test_workflow_snapshot_map import (
    _bump, _conn, _seed_role, _starter, _strategy_publishing, _task,
)


@pytest.mark.parametrize("first,second", [("S2", "S3"), ("S3", "S2")])
def test_parallel_handoff_preserves_run_ownership_and_pinned_roles(
        tmp_path, _strategy_publishing, first, second):
    db = _conn(tmp_path)
    owners = {s["id"]: s["role"] for s in WF["steps"]}
    snapshots = {}
    run_ids = {}

    def advance(*expected):
        result = workflow.advance(db, wid, starter=_starter(db, wid))
        assert result["started"] == list(expected)
        for sid in expected:
            row = db.execute(
                "SELECT * FROM runs WHERE workflow_id=? AND step_id=?", (wid, sid)
            ).fetchone()
            assert row["role_slug"] == owners[sid]
            assert row["role_snapshot_digest"] == snapshots[owners[sid]]["manifest_digest"]
            run_ids[sid] = row["id"]
            assert runs.set_status(db, row["id"], "running", from_statuses=("created",))

    def submit(sid):
        return workflow.submit_step(db, wid, sid, owners[sid], f"{sid} 完成", run_id=run_ids[sid])

    try:
        for role in dict.fromkeys(owners.values()):
            _seed_role(db, role)
            snapshots[role] = role_space.publish(db, role, actor="human")
        _task(db)
        wid = workflow.create_workflow(db, "T1", WF)["id"]
        advance("S1")
        submit("S1")
        advance()
        db.close()
        db = _conn(tmp_path)
        advance()
        workflow.review_step(db, wid, "S1", approve=True)
        advance("S2", "S3")
        submit(first)
        advance()
        db.close()
        db = _conn(tmp_path)
        assert runs.get_run(db, run_ids[second])["status"] == "running"
        assert _bump(db, "developer", "v2")["version"] != snapshots["developer"]["version"]
        advance()
        submit(second)
        advance("S4")
        assert submit("S4")["status"] == "done"
        advance()
        assert db.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()[0] == "in_review"
        assert db.execute("SELECT count(*) FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0] == 4
        assert len(set(run_ids.values())) == 4
    finally:
        db.close()
