"""Activity and counts follow persisted remediation records, even on filtered pages."""
from unittest.mock import patch

from anvil import config
from anvil.services import execution_read_model as execution, readiness
from anvil.services import remediation_read_model as history
from tests.test_evidence_remediation import conn, _seed_shape, _starter, remed


def test_filtered_slices_share_one_full_graph_and_history(conn):
    wid = _seed_shape(conn)["id"]
    with patch.object(readiness, "slice_readiness", wraps=readiness.slice_readiness) as graph, \
            patch.object(history, "load_rows", wraps=history.load_rows) as read:
        page = execution.list_slices(conn, wid, slice_id="V", limit=1)
        assert graph.call_count == read.call_count == 1
    full = execution.list_slices(conn, wid)
    assert page["slices"] == [s for s in full["slices"] if s["slice_id"] == "V"]


def test_paused_workflow_and_disabled_attempt_are_not_completed(conn, monkeypatch):
    wid = _seed_shape(conn)["id"]
    remed.scan_workflows(conn, starter=_starter(conn, wid))
    assert history.workflow_fields(conn, wid)["evidence_remediation_in_progress"]
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", False)
    assert history.workflow_fields(conn, wid)["evidence_remediation_paused"]
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", True)
    conn.execute("UPDATE runs SET status='suspended', suspend_kind='workflow_paused' "
                 "WHERE workflow_id=?", (wid,))
    summary = history.workflow_fields(conn, wid)
    assert summary["evidence_remediation_paused"]
    assert not summary["evidence_remediation_in_progress"]


def test_distinct_records_count_once_even_when_closures_overlap(monkeypatch):
    rows = [dict(remediation_id=sid, slice_id=sid, closure_slice_ids=["V"],
                 strategy="evidence_remediation", round=1, status="completed")
            for sid in ("A", "B")]
    monkeypatch.setattr(history, "load_rows", lambda *a, **kw: rows)
    snapshot = history.RemediationSnapshot(None, "W")
    items = snapshot.attach([{"slice_id": sid} for sid in ("A", "B", "V")])
    key = "evidence_remediation_count"
    assert [item[key] for item in items] == [1, 1, 2]
    assert snapshot.aggregate_fields(items)[key] == snapshot.aggregate_fields(items[:2])[key] == 2
    assert not snapshot.summary()["evidence_remediation_paused"]
