"""#474: canonical Flat Slice single source of truth + compatibility projection.

``workflow_slices`` is the execution fact table for Flat Step Slices (no
``cycle_id``). The legacy ``workflow_steps`` table is a same-transaction
compatibility projection: application writers update the canonical Slice and
project to steps, legacy raw step writes are mirrored by compatibility
triggers, and drift is visible to the invariant audit.

Persistent statuses stay minimal. ``ready`` / ``Blocked(reason)`` are derived
by the readiness oracle and exposed through read models, API and CLI.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.db import v18x_expand
from anvil.services import execution_read_model
from anvil.services import invariant_audit
from anvil.services import readiness
from anvil.services import roles as roles_service
from anvil.services import slice_state
from anvil.services import slices as slices_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import now_iso
from tests.conftest import advance_workflow

PARITY_COLUMNS = (
    "status", "run_id", "lease_id", "fence_token", "title", "role_slug",
    "depends_on_json", "recovery_count", "failure_reason", "next_retry_at",
    "decision_authority", "submitted_at", "started_at", "ended_at", "kind",
)


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "ssot.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','ssot','todo',?,?)", (now, now))
    for slug in ("developer", "lead", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    yield c
    c.close()


def _flat(conn, wid):
    return conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_kind='flat'",
        (wid,)).fetchone()


def _step(conn, wid, step_id):
    return conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (wid, step_id)).fetchone()


def _assert_parity(conn, wid, step_id):
    step = _step(conn, wid, step_id)
    sl = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
        (wid, step_id)).fetchone()
    assert step is not None and sl is not None
    for column in PARITY_COLUMNS:
        assert sl[column] == step[column], (
            f"projection drift on {column}: slice={sl[column]!r} "
            f"step={step[column]!r}")
    assert sl["slice_id"] == step["step_id"]
    assert sl["cycle_id"] is None
    assert sl["loop_item_id"] is None
    return step, sl


# ---- Flat Step expansion + single transaction -----------------------------


def test_flat_creation_generates_canonical_slice_without_cycle(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "flat one", "role": "developer",
             "acceptance": ["done"], "depends_on": []},
            {"id": "S2", "title": "flat two", "role": "developer",
             "acceptance": ["done"], "depends_on": ["S1"]},
        ],
    })
    sl1, sl2 = _flat(conn, wf["id"]), conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id='S2'",
        (wf["id"],)).fetchone()
    assert sl1["slice_id"] == "S1"
    assert sl1["cycle_id"] is None
    assert sl1["loop_item_id"] is None
    assert sl1["logical_step_id"] is None
    assert sl1["is_entry_slice"] == 0
    assert sl1["kind"] == "task"
    assert sl2["slice_id"] == "S2"
    assert json.loads(sl2["depends_on_json"]) == ["S1"]
    for step_id in ("S1", "S2"):
        _assert_parity(conn, wf["id"], step_id)


def test_flat_creation_projects_in_same_transaction(conn):
    """If the canonical Slice insert fails, the compatibility projection rolls back."""
    conn.execute(
        "CREATE TRIGGER trg_fail_slice_insert BEFORE INSERT ON workflow_slices "
        "BEGIN SELECT RAISE(ABORT, 'canonical slice insert failed'); END")
    conn.commit()
    try:
        with pytest.raises(Exception):
            wf_service.create_workflow(conn, "T1", {
                "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
            })
    finally:
        conn.execute("DROP TRIGGER IF EXISTS trg_fail_slice_insert")
        conn.rollback()
        conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM workflow_steps").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM workflow_slices").fetchone()[0] == 0


# ---- Canonical writers project same transaction ---------------------------


def test_lifecycle_writers_keep_slice_and_projection_in_parity(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    assert advance_workflow(conn, wf) == ["S1"]
    _assert_parity(conn, wid, "S1")

    assert workflow_state.update_step_fields(conn, wid, "S1", {
        "recovery_count": 2,
        "failure_reason": "agent_exit_1",
        "next_retry_at": "2999-01-01T00:00:00+00:00",
        "failure_note": "bounded note",
    })
    _assert_parity(conn, wid, "S1")

    assert workflow_state.transition_step(
        conn, wid, "S1", "failed", from_statuses=("running",),
        fields={"ended_at": "2026-01-01T00:00:05+00:00"})
    _assert_parity(conn, wid, "S1")
    sl = conn.execute(
        "SELECT status, recovery_count, failure_reason, next_retry_at, "
        "failure_note FROM workflow_slices WHERE workflow_id=? AND slice_id='S1'",
        (wid,)).fetchone()
    assert sl["status"] == "failed"
    assert sl["recovery_count"] == 2
    assert sl["failure_reason"] == "agent_exit_1"
    assert sl["next_retry_at"] == "2999-01-01T00:00:00+00:00"
    assert sl["failure_note"] == "bounded note"


def test_update_steps_where_bypass_updates_canonical_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    changed = workflow_state.update_steps_where(
        conn, wid, {"decision_authority": "human"},
        extra_where="step_id=?", extra_params=("S1",))
    assert changed == 1
    _assert_parity(conn, wid, "S1")
    sl = conn.execute(
        "SELECT decision_authority FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='S1'", (wid,)).fetchone()
    assert sl["decision_authority"] == "human"


def test_set_slice_decision_authority_updates_flat_decision_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "flat", "role": "developer"},
            {"id": "D1", "title": "decide", "role": "lead",
             "kind": "decision", "depends_on": ["S1"],
             "on_reject": ["S1"]},
        ],
    })
    wid = wf["id"]
    workflow_state.set_slice_decision_authority(conn, wid, "D1", "human")
    _assert_parity(conn, wid, "D1")
    sl = conn.execute(
        "SELECT decision_authority FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='D1'", (wid,)).fetchone()
    assert sl["decision_authority"] == "human"


def test_canonical_update_restores_deleted_compatibility_projection(conn):
    """The canonical Slice survives and the projection is rebuilt on write."""
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    conn.execute("DELETE FROM workflow_steps WHERE workflow_id=?", (wid,))
    conn.commit()

    assert workflow_state.transition_step(
        conn, wid, "S1", "running", from_statuses=("pending",))
    step, sl = _assert_parity(conn, wid, "S1")
    assert step["status"] == "running"
    assert sl["status"] == "running"


def test_legacy_raw_writes_mirror_both_directions(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    # Raw step write (legacy compatibility path) follows into canonical Slice.
    conn.execute(
        "UPDATE workflow_steps SET status='approved', run_id='R-LEGACY' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    _assert_parity(conn, wid, "S1")
    assert _flat(conn, wid)["status"] == "approved"

    # Raw canonical Slice write follows into the compatibility projection.
    conn.execute(
        "UPDATE workflow_slices SET status='failed', failure_reason='boom' "
        "WHERE workflow_id=? AND slice_id='S1'", (wid,))
    conn.commit()
    _assert_parity(conn, wid, "S1")
    assert _step(conn, wid, "S1")["status"] == "failed"


def test_reconcile_slice_lifecycle_fills_new_columns(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    # Simulate a pre-#474 row with no compatibility triggers active.
    conn.execute("DROP TRIGGER IF EXISTS trg_workflow_steps_sync_slice_v1")
    conn.execute("DROP TRIGGER IF EXISTS trg_workflow_slices_sync_step_v1")
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=3, decision_authority='ai' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    repaired = slice_state.reconcile_lifecycle(conn, wid)
    assert "S1" in repaired
    _assert_parity(conn, wid, "S1")


# ---- Readiness derivation + read models / API / CLI -----------------------


def test_readiness_derived_from_canonical_slices_not_persisted(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "flat one", "role": "developer"},
            {"id": "S2", "title": "flat two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    wid = wf["id"]
    assert advance_workflow(conn, wf) == ["S1"]
    # Persisted enum stays minimal; ready/blocked are derived only.
    sl2 = conn.execute(
        "SELECT status FROM workflow_slices WHERE workflow_id=? AND slice_id='S2'",
        (wid,)).fetchone()
    assert sl2["status"] == "pending"

    payload = execution_read_model.list_slices(conn, wid)
    by_id = {row["slice_id"]: row for row in payload["slices"]}
    assert by_id["S1"]["ready"] is False
    assert by_id["S2"]["ready"] is False
    assert by_id["S2"]["blocked_reason"] == readiness.DEPENDENCY
    assert by_id["S2"]["blocked"]["reason"] == "dependency"
    assert by_id["S2"]["blocked"]["object_id"] == "S1"
    assert all(row["status"] in ("pending", "running", "submitted", "approved",
                                 "skipped", "failed", "rejected")
               for row in payload["slices"])

    # Once S1 finishes, readiness flips without any persisted "ready" state.
    assert workflow_state.transition_step(
        conn, wid, "S1", "approved", from_statuses=("running",))
    payload = execution_read_model.list_slices(conn, wid)
    by_id = {row["slice_id"]: row for row in payload["slices"]}
    assert by_id["S2"]["ready"] is True
    assert by_id["S2"]["blocked_reason"] is None
    assert conn.execute(
        "SELECT status FROM workflow_slices WHERE workflow_id=? AND slice_id='S2'",
        (wid,)).fetchone()["status"] == "pending"


def test_readiness_oracle_uses_slice_snapshot_only(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    wid = wf["id"]
    rows = [dict(row) for row in conn.execute(
        "SELECT slice_id, status, role_slug, kind, gate, decision_authority, "
        "depends_on_json, recovery_count, failure_reason, next_retry_at "
        "FROM workflow_slices WHERE workflow_id=? ORDER BY slice_id", (wid,))]
    verdicts = readiness.slice_readiness(conn, wid, rows)
    assert verdicts["S2"].reason == readiness.DEPENDENCY
    assert isinstance(verdicts["S1"], readiness.Ready)


def test_explain_dispatch_exposes_slice_id_and_blocked_reason(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    wid = wf["id"]
    wf = wf_service.get_workflow(conn, wid)
    diag = wf_service.explain_dispatch(conn, wf)
    pending = {item["step_id"]: item for item in diag["pending"]}
    assert pending["S2"]["slice_id"] == "S2"
    assert pending["S2"]["blocked_reason"] == readiness.DEPENDENCY
    assert pending["S2"]["ready"] is False


def test_list_slices_exposes_lifecycle_fields(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    assert advance_workflow(conn, wf) == ["S1"]
    row = execution_read_model.list_slices(conn, wid)["slices"][0]
    assert row["slice_id"] == "S1"
    assert row["status"] == "running"
    assert row["run_id"] == "run-S1"
    assert row["slice_kind"] == "flat"
    assert "ready" in row and "blocked" in row


@pytest.mark.asyncio
async def test_flat_and_execution_slice_api_expose_blocked_reason(client, app):
    from tests.api.conftest import create_workflow
    from tests.conftest import (
        API, auth_headers, role_payload, runtime_payload, task_payload,
    )

    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "lead"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post(f"{API}/tasks",
                      json=task_payload(id="T-SSOT"),
                      headers=auth_headers())
    wf = create_workflow(app, "T-SSOT", {
        "steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    wid = wf["id"]
    r = await client.get(
        f"{API}/workflows/{wid}/flat-slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    rows = {row["slice_id"]: row for row in r.json()["slices"]}
    assert rows["S1"]["cycle_id"] is None
    assert rows["S2"]["ready"] is False
    assert rows["S2"]["blocked_reason"] == "dependency"

    r = await client.get(
        f"{API}/workflows/{wid}/execution-slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    rows = {row["slice_id"]: row for row in r.json()["slices"]}
    assert rows["S2"]["blocked_reason"] == "dependency"
    assert rows["S1"]["slice_kind"] == "flat"

    r = await client.get(
        f"{API}/workflows/{wid}/slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    rows = {row["slice_id"]: row for row in r.json()["slices"]}
    assert rows["S2"]["blocked_reason"] == "dependency"


# ---- Invariant audit parity ------------------------------------------------


def test_invariant_audit_flags_slice_projection_drift(tmp_path):
    c = connect(str(tmp_path / "drift.db"))
    try:
        now = now_iso()
        c.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','drift','todo',?,?)", (now, now))
        c.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W1','T1','{}','running',?,?)",
            (now, now))
        c.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, updated_at) VALUES ('W1','S1','flat',"
            "'developer','running',?)", (now,))
        c.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            "slice_kind, title, role_slug, status, created_at, updated_at) "
            "VALUES ('wfs-1','W1','S1','S1','flat','flat','developer',"
            "'pending',?,?)", (now, now))
        c.commit()
        report = invariant_audit.audit(c, now=now)
        drift = [v for v in report["violations"]
                 if v["invariant"] == "slice_projection_drift"]
        assert len(drift) == 1
        assert drift[0]["object_id"] == "S1"
        assert "status" in drift[0]["reason"]
        parity = v18x_expand.reconcile_execution_expand(c, "W1")
        assert parity["parity_ok"] is False
        assert parity["projection_drift"] == [
            {"slice_id": "S1", "fields": ["status"]}]
    finally:
        c.close()


def test_invariant_audit_is_clean_after_writes(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    wid = wf["id"]
    assert advance_workflow(conn, wf) == ["S1"]
    assert workflow_state.transition_step(
        conn, wid, "S1", "approved", from_statuses=("running",))
    report = invariant_audit.audit(conn)
    assert not [v for v in report["violations"]
                if v["invariant"] == "slice_projection_drift"], report


# ---- Backfill / migration compatibility ------------------------------------


def test_backfill_copies_full_lifecycle_projection(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    wid = wf["id"]
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, failure_reason='boom', "
        "failure_note='note', decision_authority='human', "
        "next_retry_at='2999-01-01T00:00:00+00:00', failure_note='note' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.execute("DELETE FROM workflow_slices WHERE workflow_id=?", (wid,))
    conn.commit()
    report = v18x_expand.backfill_execution_expand(conn, force=True)
    assert report["workflows"] == 1
    _assert_parity(conn, wid, "S1")


def test_shadow_expand_preserves_canonical_only_loop_slices(conn):
    """Re-expansion must not wipe loop Slices instantiated from a Split Plan."""
    from anvil.services import cycle_split_plan as plan_service

    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })
    wid = wf["id"]
    plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "delivers": ["d1"], "acceptance": ["a1"],
            "materials": [{"kind": "note", "ref": "n1"}],
            "slice_order": ["impl"],
            "role_overrides": {"impl": "developer"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
            ],
        }],
    })
    plan_service.publish_split_plan(conn, plan["plan_id"])
    before = conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
        "AND slice_kind='loop_slice'", (wid,)).fetchone()[0]
    assert before == 1
    v18x_expand.shadow_execution_expand(conn, wid)
    after = conn.execute(
        "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
        "AND slice_kind='loop_slice'", (wid,)).fetchall()
    assert len(after) == 1
    # The split-plan producer flat Slice is still present and projected.
    _assert_parity(conn, wid, "P1")
    # The compatibility projection alone must never authorize finalization.
    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wid,))
    conn.commit()
    wf_service._finalize_if_done(conn, wid)
    assert wf_service.get_workflow(conn, wid)["status"] == "running"


def test_slice_api_models_expose_canonical_readiness_fields(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ],
    })
    body = slices_service.read_model(conn, wf["id"])
    by_id = {row["slice_id"]: row for row in body["slices"]}
    assert by_id["S2"]["blocked_reason"] == "dependency"
    assert by_id["S1"]["ready"] is True


# ---- CLI expose lifecycle + blocked reason --------------------------------


def test_cli_slice_commands_render_lifecycle_and_blocked_reason(monkeypatch):
    from typer.testing import CliRunner

    import anvil_cli.main as cli

    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "params": params})
        return {
            "workflow_id": "WF-1",
            "slices": [{
                "slice_id": "S2", "step_id": "S2", "status": "pending",
                "slice_kind": "flat", "role_slug": "developer",
                "cycle_id": None, "logical_step_id": None,
                "ready": False, "blocked_reason": "dependency",
                "blocked": {"state": "blocked", "reason": "dependency",
                            "object_id": "S1"},
            }],
        }

    monkeypatch.setattr(cli, "_call", fake_call)
    runner = CliRunner()

    listed = runner.invoke(cli.app, ["slice", "list", "WF-1"])
    assert listed.exit_code == 0, listed.output
    assert calls[-1]["path"] == "/api/v1/workflows/WF-1/execution-slices"
    assert "S2" in listed.output
    assert "pending" in listed.output
    assert "blocked_reason=dependency" in listed.output
    assert "blocked_object=S1" in listed.output

    shown = runner.invoke(cli.app, ["slice", "show", "WF-1", "S2"])
    assert shown.exit_code == 0, shown.output
    assert calls[-1]["params"]["slice_id"] == "S2"
    assert "blocked_reason=dependency" in shown.output


def test_cli_step_show_prints_blocked_reason(monkeypatch):
    from typer.testing import CliRunner

    import anvil_cli.main as cli

    def fake_call(method, path, body=None, params=None):
        return {
            "id": "WF-1", "status": "running", "updated_at": "t",
            "steps": [{
                "step_id": "S2", "slice_id": "S2", "status": "pending",
                "role_slug": "developer", "title": "第二步",
                "cycle_key": None, "ready": False,
                "blocked_reason": "dependency",
            }],
            "dispatch": {"pending": [{
                "step_id": "S2", "slice_id": "S2",
                "status": "pending", "reasons": ["dependency=S1:pending"],
                "ready": False, "blocked_reason": "dependency",
                "blocked": {"state": "blocked", "reason": "dependency",
                            "object_id": "S1"},
            }]},
        }

    monkeypatch.setattr(cli, "_call", fake_call)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["step", "show", "WF-1"])
    assert result.exit_code == 0, result.output
    assert "blocked_reason=dependency" in result.output


def test_offline_migration_projects_flat_slice_lifecycle_parity(tmp_path):
    from anvil import db

    now = "2026-01-01T00:00:00+00:00"
    source = tmp_path / "v4.db"
    c = db.connect(str(source))
    try:
        c.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('schema.version','4',?) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at", (now,))
        c.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','mig','todo',?,?)", (now, now))
        c.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, "
            "updated_at) VALUES ('developer','developer','/tmp',?,?)",
            (now, now))
        c.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES "
            "('W1','T1','{\"steps\": [{\"id\": \"S1\"}]}','running',?,?)",
            (now, now))
        c.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, recovery_count, failure_reason, "
            "decision_authority, kind, updated_at) VALUES "
            "('W1','S1','flat','developer','failed',2,'agent_exit_1',"
            "'human','task',?)", (now,))
        c.commit()
    finally:
        c.close()
    target = tmp_path / "v5.db"
    summary = db.migrate_offline(str(source), str(target))
    assert summary["ok"] is True, summary
    tgt = db.connect(str(target))
    try:
        step = tgt.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id='W1' "
            "AND step_id='S1'").fetchone()
        sl = tgt.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id='W1' "
            "AND slice_id='S1'").fetchone()
        assert sl is not None
        assert sl["cycle_id"] is None
        assert sl["loop_item_id"] is None
        for column in PARITY_COLUMNS:
            assert sl[column] == step[column], column
    finally:
        tgt.close()


def test_no_second_runtime_update_writer_for_slice_or_step_state():
    """#474: canonical Slice and compatibility projection share one writer."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1] / "backend" / "anvil"
    slice_update = re.compile(r"UPDATE\s+workflow_slices\b", re.IGNORECASE)
    step_update = re.compile(r"UPDATE\s+workflow_steps\b", re.IGNORECASE)
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[:1] == ("db",):
            continue
        if rel.as_posix() == "services/workflow_state.py":
            continue
        text = path.read_text(encoding="utf-8")
        for pattern, label in ((slice_update, "workflow_slices"),
                               (step_update, "workflow_steps")):
            if pattern.search(text):
                offenders.append(f"{rel.as_posix()}: UPDATE {label}")
    assert offenders == [], (
        "workflow slice/step lifecycle writes must go through "
        "services.workflow_state:\n" + "\n".join(offenders))


def test_flat_decision_readiness_derives_awaiting_human_from_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "S1", "title": "work", "role": "developer"},
            {"id": "D1", "title": "decide", "role": "lead",
             "kind": "decision", "depends_on": ["S1"],
             "on_reject": ["S1"], "decision_authority": "human"},
        ],
    })
    wid = wf["id"]
    assert advance_workflow(conn, wf) == ["S1"]
    assert workflow_state.transition_step(
        conn, wid, "S1", "approved", from_statuses=("running",))
    row = next(
        item for item in execution_read_model.list_slices(conn, wid)["slices"]
        if item["slice_id"] == "D1")
    assert row["kind"] == "decision"
    assert row["decision_authority"] == "human"
    assert row["blocked_reason"] == readiness.AWAITING_HUMAN
    assert row["blocked"]["state"] == "blocked"
