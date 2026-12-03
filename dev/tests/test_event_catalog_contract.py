"""v1.8x #231: published event catalog, canonical coordinates, ordering.

The event ledger is a public contract. These tests pin:

- the machine-readable catalog (JSON) to the Python source of truth;
- every statically emitted event type has a catalog entry with a payload
  schema and required coordinates;
- execution events forbid ``step_id``/``slice_key``; definition events allow
  ``step_id`` but forbid physical coordinates;
- the API row surface is canonical (``slice_id``/``cycle_id``/``loop_item_id``/
  ``attempt_id``) and never serializes legacy names for execution events;
- ordering (ascending id / cursor) and idempotency (source, source_id).
"""
from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path

import pytest

from anvil import event_catalog
from anvil.db import connect
from anvil.services import ledger
from anvil.services import workflow as wf_service

from tests.conftest import seed_task_row

DEV_ROOT = Path(__file__).resolve().parents[1]
CATALOG_JSON = DEV_ROOT / "contracts" / "event_catalog.json"

# Appendix E.3 canonical event names that the published catalog must cover.
CANONICAL_EVENTS = (
    "workflow.template.published",
    "workflow.revision.approved",
    "cycle_split_plan.published",
    "cycle.activated",
    "slice.ready",
    "run.started",
    "run.suspended",
    "working_set.published",
    "working_set.bound",
    "acceptance_evidence.recorded",
    "mention.routed",
    "reply.completed",
    "context_slot.reaped",
    "migration.quarantined",
)


def _static_emitted_types() -> list[str]:
    """Event-type string literals passed to ``ledger.emit/publish_event``."""
    types: set[str] = set()
    for path in (DEV_ROOT / "backend" / "anvil").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - defensive
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("emit", "publish_event")):
                continue
            if len(node.args) < 2:
                continue
            arg = node.args[1]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                types.add(arg.value)
    return sorted(types)


def _seed_workflow(conn) -> str:
    seed_task_row(conn, "T1")
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "work", "role": "dev"}]})
    return wf["id"]


def _row_by_id(conn, event_id: int) -> dict:
    items = ledger.list_task_events(conn, "T1", limit=500)["items"]
    return next(item for item in items if item["id"] == event_id)


# ---- Catalog source of truth ----------------------------------------------

def test_catalog_json_is_in_sync_with_module():
    rendered = event_catalog.render_json()
    assert CATALOG_JSON.read_text(encoding="utf-8") == rendered, (
        "event catalog drifted; run `python scripts/gen_event_catalog.py` "
        "from dev/")


def test_catalog_declares_schema_version():
    doc = event_catalog.catalog_document()
    assert doc["event_schema_version"] == 2
    assert doc["version"] == event_catalog.CATALOG_VERSION
    assert doc["coordinate_fields"] == list(event_catalog.COORDINATE_FIELDS)


def test_every_statically_emitted_event_type_is_catalogued():
    unknown = [name for name in _static_emitted_types()
               if event_catalog.spec_for(name) is None]
    assert unknown == [], f"event types missing from catalog: {unknown}"


def test_canonical_appendix_e_events_are_catalogued():
    missing = [name for name in CANONICAL_EVENTS
               if event_catalog.spec_for(name) is None]
    assert missing == [], f"canonical events missing: {missing}"


def test_every_event_has_payload_schema_and_coordinate_rules():
    doc = event_catalog.catalog_document()
    for spec in doc["events"] + doc["families"]:
        schema = spec["payload_schema"]
        assert schema["type"] == "object", spec["name"]
        assert isinstance(schema["properties"], dict), spec["name"]
        # A surface must be explicit; execution events require physical
        # coordinates, definition events forbid them.
        assert spec["surface"] in event_catalog.SURFACES, spec["name"]
        if spec["surface"] == "execution":
            assert spec["required_coordinates"], spec["name"]
            physical = {"slice_id", "cycle_id", "loop_item_id"}
            assert physical & set(
                spec["required_coordinates"] + spec["optional_coordinates"]), \
                spec["name"]
            assert "step_id" in spec["forbidden_payload"], spec["name"]
            assert "slice_key" in spec["forbidden_payload"], spec["name"]
        if spec["surface"] == "definition":
            assert "step_id" not in spec["forbidden_payload"], spec["name"]
            for coord in event_catalog.DEFINITION_FORBIDDEN_COORDINATES:
                assert coord in spec["forbidden_coordinates"], spec["name"]


# ---- Validation ------------------------------------------------------------

def test_validate_execution_event_accepts_canonical_coordinates():
    spec = event_catalog.validate_event(
        "run.started",
        payload={"status": "running"},
        coordinates={"task_id": "T1", "workflow_id": "W1",
                     "slice_id": "S1", "cycle_id": "C1",
                     "loop_item_id": "L1", "run_id": "R1",
                     "attempt_id": "R1"},
    )
    assert spec.surface == "execution"


def test_validate_execution_event_requires_address():
    with pytest.raises(event_catalog.EventContractError, match="slice_id"):
        event_catalog.validate_event(
            "run.started",
            payload={"status": "running"},
            coordinates={"task_id": "T1", "workflow_id": "W1",
                         "run_id": "R1"})


def test_validate_execution_event_rejects_legacy_payload_keys():
    for key in ("step_id", "slice_key"):
        with pytest.raises(event_catalog.EventContractError):
            event_catalog.validate_event(
                "slice.ready", payload={key: "S1"},
                coordinates={"task_id": "T1", "workflow_id": "W1",
                             "slice_id": "S1"})


def test_validate_definition_event_allows_step_but_forbids_execution_coords():
    event_catalog.validate_event(
        "workflow.revision.approved",
        payload={"approved_revision_id": "rev-1"},
        coordinates={"task_id": "T1", "workflow_id": "W1",
                     "step_id": "S1"})
    with pytest.raises(event_catalog.EventContractError):
        event_catalog.validate_event(
            "workflow.revision.approved",
            payload={"approved_revision_id": "rev-1"},
            coordinates={"task_id": "T1", "workflow_id": "W1",
                         "slice_id": "S1"})


def test_validate_unknown_event_fails():
    with pytest.raises(event_catalog.EventContractError, match="unknown"):
        event_catalog.validate_event("mystery.event", payload={},
                                     coordinates={})


def test_publish_event_is_strict():
    # Uses an in-memory schema to avoid touching the filesystem.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, "
        "event_type TEXT, schema_version INTEGER DEFAULT 1, task_id TEXT, "
        "workflow_id TEXT, execution_no INTEGER, step_id TEXT, slice_key TEXT, "
        "run_id TEXT, actor_type TEXT, actor TEXT, causation_id INTEGER, "
        "correlation_id TEXT, source TEXT, source_id INTEGER, "
        "payload_json TEXT DEFAULT '{}', slice_id TEXT, cycle_id TEXT, "
        "loop_item_id TEXT, attempt_id TEXT);")
    try:
        with pytest.raises(event_catalog.EventContractError):
            ledger.publish_event(conn, "run.started", task_id="T1",
                                 workflow_id="W1", payload={"status": "running"})
        event_id = ledger.publish_event(
            conn, "run.started", task_id="T1", workflow_id="W1",
            slice_id="S1", run_id="R1", attempt_id="R1",
            payload={"status": "running"})
        assert event_id > 0
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        assert row["schema_version"] == 2
        assert row["slice_id"] == "S1"
        assert row["attempt_id"] == "R1"
    finally:
        conn.close()


# ---- Published ledger row surface -----------------------------------------

def test_execution_event_row_is_canonical_and_has_no_legacy_names(tmp_path):
    conn = connect(str(tmp_path / "ev.db"))
    try:
        wid = _seed_workflow(conn)
        event_id = ledger.emit(
            conn, "step.started", task_id="T1", workflow_id=wid,
            step_id="S1", run_id="run-1", actor_type="role", actor="dev",
            payload={"status": "running"})
        assert event_id > 0
        row = _row_by_id(conn, event_id)
        assert row["event_schema_version"] == 2
        assert row["slice_id"] == "S1"
        assert row["attempt_id"] == "run-1"
        # Execution events never publish the legacy names.
        assert "step_id" not in row
        assert "slice_key" not in row
        assert "step_id" not in row["payload"]
        assert "slice_key" not in row["payload"]
        # Legacy DB columns still exist for old readers (expand phase).
        raw = conn.execute("SELECT step_id FROM events WHERE id=?",
                           (event_id,)).fetchone()
        assert raw["step_id"] == "S1"
    finally:
        conn.close()


def test_definition_event_row_keeps_step_id_but_no_execution_coords(tmp_path):
    conn = connect(str(tmp_path / "def.db"))
    try:
        wid = _seed_workflow(conn)
        event_id = ledger.emit(
            conn, "workflow.revision.approved", task_id="T1",
            workflow_id=wid, step_id="S1",
            payload={"approved_revision_id": "rev-1"})
        row = _row_by_id(conn, event_id)
        assert row["event_type"] == "workflow.revision.approved"
        assert row["step_id"] == "S1"  # definition-only coordinate
        assert row["slice_id"] is None
        assert row["cycle_id"] is None
        assert row["attempt_id"] is None
    finally:
        conn.close()


def test_cycle_and_loop_coordinates_are_projected_for_loop_slice(tmp_path):
    conn = connect(str(tmp_path / "loop.db"))
    try:
        wid = _seed_workflow(conn)
        # Turn the seeded Flat Slice shadow row into a loop Slice.
        conn.execute(
            "UPDATE workflow_slices SET slice_kind='loop', logical_step_id='LS', "
            "cycle_id='C1', loop_item_id='L1' "
            "WHERE workflow_id=? AND slice_id='S1'", (wid,))
        conn.commit()
        event_id = ledger.emit(
            conn, "step.started", task_id="T1", workflow_id=wid,
            step_id="S1", payload={"status": "running"})
        row = _row_by_id(conn, event_id)
        assert row["slice_id"] == "S1"
        assert row["cycle_id"] == "C1"
        assert row["loop_item_id"] == "L1"
    finally:
        conn.close()


# ---- Ordering and idempotency ---------------------------------------------

def test_events_are_ordered_by_id_and_cursor_is_exclusive(tmp_path):
    conn = connect(str(tmp_path / "order.db"))
    try:
        _seed_workflow(conn)
        ids = [ledger.emit(conn, "message.comment", task_id="T1",
                           payload={"body": f"m{i}"}) for i in range(3)]
        # Skip the events emitted while seeding the workflow.
        rows = ledger.list_task_events(conn, "T1", after_id=ids[0] - 1, limit=2)
        assert [r["id"] for r in rows["items"]] == ids[:2]
        assert rows["has_more"] is True
        nxt = ledger.list_task_events(conn, "T1", after_id=ids[1], limit=2)
        assert [r["id"] for r in nxt["items"]] == ids[2:]
        assert all(a["id"] < b["id"] for a, b in
                   zip(rows["items"], rows["items"][1:]))
    finally:
        conn.close()


def test_event_source_id_is_idempotent(tmp_path):
    conn = connect(str(tmp_path / "idem.db"))
    try:
        _seed_workflow(conn)
        ledger.emit(conn, "message.comment", task_id="T1",
                    source="test", source_id=7, payload={"body": "once"})
        with pytest.raises(sqlite3.IntegrityError):
            ledger.emit(conn, "message.comment", task_id="T1",
                        source="test", source_id=7, payload={"body": "twice"})
        count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE source='test' AND source_id=7"
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()
