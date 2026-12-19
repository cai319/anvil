"""v1.8x #242: the public Slice/Cycle read model reads canonical v5 tables only.

This regression converts a v4 fixture offline, then deletes the legacy
``workflow_steps`` rows before reading. If ``services.slices.read_model`` still
fell back to ``workflow_steps`` the response would be empty; reading from
``workflow_slices`` / ``workflow_nodes`` / ``cycles`` keeps it intact.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from anvil import db
from anvil.services import slices as slices_service

NOW = "2026-01-01T00:00:00+00:00"


def _v4_source(path: Path) -> Path:
    """Build a minimal v4 database (schema.version=4) for the offline converter."""
    conn = db.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('schema.version','4',?) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at", (NOW,))
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1','迁移读模型','todo',?,?)", (NOW, NOW))
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, "
            "updated_at) VALUES ('r1','r1','/tmp',?,?)", (NOW, NOW))
        definition = {
            "steps": [
                {"id": "S1", "title": "S1", "role": "r1"},
                {"id": "L1", "title": "交付循环", "role": "r1", "loop": {
                    "kind": "delivery",
                    "body": [
                        {"id": "impl", "title": "实现", "role": "r1"},
                        {"id": "verify", "title": "验证", "role": "r1"},
                    ],
                }},
            ],
        }
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W1','T1',?,'running',?,?)",
            (json.dumps(definition), NOW, NOW))
        spec_c1 = {
            "key": "C1", "title": "认证", "delivers": ["登录可用"],
            "acceptance": ["认证用例通过"], "entry": ["数据库可连接"],
            "blocked_by": [],
        }
        spec_c2 = {
            "key": "C2", "title": "支付", "delivers": ["支付可用"],
            "acceptance": ["支付用例通过"], "entry": ["认证完成"],
            "blocked_by": ["C1"],
        }
        rows = (
            # step_id, slice_kind, loop_id, cycle_key, body_step, index, spec
            ("S1", "plain", None, None, None, None, None),
            ("L1", "loop_header", "L1", None, None, None, None),
            ("L1.C1.impl", "loop_body", "L1", "C1", "impl", 0, spec_c1),
            ("L1.C1.verify", "loop_body", "L1", "C1", "verify", 1, spec_c1),
            ("L1.C2.impl", "loop_body", "L1", "C2", "impl", 0, spec_c2),
            ("L1.C2.verify", "loop_body", "L1", "C2", "verify", 1, spec_c2),
        )
        for step_id, kind, loop_id, cycle_key, body, index, spec in rows:
            conn.execute(
                "INSERT INTO workflow_steps "
                "(workflow_id, step_id, title, role_slug, kind, slice_kind, "
                " loop_id, loop_header_id, cycle_key, body_step_id, slice_index, "
                " slice_key, cycle_spec_json, status, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("W1", step_id, step_id, "r1", "task", kind, loop_id, loop_id,
                 cycle_key, body, index, cycle_key or step_id,
                 json.dumps(spec) if spec else None, "pending", NOW))
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def converted(tmp_path) -> Path:
    source = _v4_source(tmp_path / "v4.db")
    target = tmp_path / "v5.db"
    summary = db.migrate_offline(str(source), str(target))
    assert summary["target_version"] == 5
    assert summary["counts"]["slices"]["written"] == 5
    # Opening initializes the v5 database (idempotent).
    db.connect(str(target)).close()
    return target


def _drop_legacy_steps(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("DELETE FROM workflow_steps")
        conn.commit()
    finally:
        conn.close()


def test_converted_v5_read_model_never_needs_workflow_steps(converted):
    _drop_legacy_steps(converted)
    conn = db.connect(str(converted))
    try:
        assert db.schema_version(conn) == 5
        body = slices_service.read_model(conn, "W1")
    finally:
        conn.close()

    assert body is not None
    assert [s["step_id"] for s in body["slices"]] == [
        "S1", "L1.C1.impl", "L1.C1.verify", "L1.C2.impl", "L1.C2.verify"]
    by_step = {s["step_id"]: s for s in body["slices"]}
    flat = by_step["S1"]
    assert flat["slice_kind"] == "plain"
    assert flat["loop_item_id"] is None
    assert flat["cycle_key"] == "S1"
    assert flat["context_key"] == "T1::slice::S1"
    impl = by_step["L1.C1.impl"]
    assert impl["slice_kind"] == "loop_body"
    assert impl["loop_item_id"] == "L1"
    assert impl["cycle_key"] == "C1"
    assert impl["logical_step_id"] == "impl"
    assert impl["slice_index"] == 0
    assert impl["cycle_spec"]["key"] == "C1"
    assert impl["cycle_spec"]["delivers"] == ["登录可用"]
    assert impl["cycle_spec"]["phase"] == "implement"

    loops = {loop["loop_item_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"L1"}
    assert loops["L1"]["title"] == "交付循环"
    assert loops["L1"]["kind"] == "delivery"
    assert loops["L1"]["cycles"] == ["C1", "C2"]
    assert loops["L1"]["body"] == ["impl", "verify"]
    assert loops["L1"]["slice_count"] == 4
    assert loops["L1"]["parent_loop_item_id"] is None

    cycles = {cycle["cycle_key"]: cycle for cycle in body["cycles"]}
    assert cycles["C1"]["loop_item_id"] == "L1"
    assert cycles["C1"]["delivers"] == ["登录可用"]
    assert cycles["C1"]["acceptance"] == ["认证用例通过"]
    assert cycles["C1"]["entry"] == ["数据库可连接"]
    assert cycles["C2"]["blocked_by"] == ["C1"]


def test_missing_loop_node_coordinates_fall_back_to_loop_headers(converted):
    """Upgraded DBs without workflow_nodes loop_step rows must still nest loop
    slices instead of rendering them flat and standalone."""
    conn = db.connect(str(converted))
    try:
        conn.execute(
            "DELETE FROM workflow_nodes WHERE workflow_id='W1' "
            "AND node_kind='loop_step'")
        conn.commit()
        body = slices_service.read_model(conn, "W1")
    finally:
        conn.close()
    by_step = {s["step_id"]: s for s in body["slices"]}
    impl = by_step["L1.C1.impl"]
    assert impl["loop_item_id"] == "L1"
    assert impl["slice_kind"] == "loop_body"
    loops = {loop["loop_item_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"L1"}
    assert loops["L1"]["slice_count"] == 4


def test_canonical_hashed_slices_without_loop_nodes_still_resolve_loop(converted):
    """Canonical Cycle Split Plan slices use hashed ``slice_id``/``step_id``
    (``step_id == loop_item_id``). If the loop_step node row is absent, the
    public read model must still resolve the loop via the deterministic loop
    header hash instead of flattening every cycle slice into standalone steps."""
    conn = db.connect(str(converted))
    try:
        conn.execute(
            "UPDATE workflow_slices SET slice_id='sl_' || substr(slice_id, -8), "
            "step_id=loop_item_id "
            "WHERE workflow_id='W1' AND loop_item_id IS NOT NULL")
        conn.execute("DELETE FROM workflow_nodes WHERE workflow_id='W1'")
        conn.commit()
        body = slices_service.read_model(conn, "W1")
    finally:
        conn.close()

    loop_slices = [s for s in body["slices"] if s["slice_kind"] == "loop_body"]
    assert len(loop_slices) == 4
    assert all(s["loop_item_id"] == "L1" for s in loop_slices)
    assert [s["cycle_key"] for s in loop_slices] == ["C1", "C1", "C2", "C2"]
    loops = {loop["loop_item_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"L1"}
    assert loops["L1"]["cycles"] == ["C1", "C2"]
    assert loops["L1"]["slice_count"] == 4
    by_key = {c["cycle_key"]: c for c in body["cycles"]}
    assert by_key["C1"]["loop_item_id"] == "L1"
    assert by_key["C2"]["loop_item_id"] == "L1"


def test_converted_v5_status_follows_canonical_slice_rows(converted):
    conn = db.connect(str(converted))
    try:
        conn.execute(
            "UPDATE workflow_slices SET status='approved' "
            "WHERE workflow_id='W1' AND slice_id IN "
            "('L1.C1.impl','L1.C1.verify')")
        conn.commit()
        body = slices_service.read_model(conn, "W1")
    finally:
        conn.close()
    assert body["done_count"] == 2
    assert body["total_count"] == len(body["slices"])
    assert body["aggregate_status"] == "pending"
    cycles = {cycle["cycle_key"]: cycle for cycle in body["cycles"]}
    assert cycles["C1"]["status"] == "approved"
    assert cycles["C1"]["done_count"] == 2
    assert cycles["C2"]["status"] == "pending"
