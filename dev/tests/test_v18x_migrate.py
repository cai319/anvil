"""v1.8x #238: offline v4 -> v5 converter.

Covers: dry-run/report/quarantine, definition/execution split, slice_key
disambiguation with quarantine, loop-item tree (containing_cycle_id /
parent_slice_id), context slot + inbox cursor mapping, source immutability and
idempotent re-runs.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from anvil import db
from anvil.db import v18x_migrate
from anvil_cli.main import app

runner = CliRunner()

NOW = "2026-01-01T00:00:00+00:00"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _step(conn, wid, step_id, *, kind="plain", title=None, role="r1",
          loop_id=None, loop_header_id=None, cycle_key=None,
          body_step_id=None, parent_slice_id=None, slice_index=None,
          slice_key=None, cycle_spec=None, status="pending"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "kind, slice_kind, loop_id, loop_header_id, cycle_key, body_step_id, "
        "parent_slice_id, slice_index, slice_key, cycle_spec_json, status, "
        "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, step_id, title or step_id, role, kind, kind, loop_id,
         loop_header_id, cycle_key, body_step_id, parent_slice_id,
         slice_index, slice_key,
         json.dumps(cycle_spec) if cycle_spec is not None else None,
         status, NOW),
    )


def _seed_v4(path: Path) -> Path:
    conn = db.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1','迁移任务','todo',?,?)", (NOW, NOW))
        for slug in ("r1",):
            conn.execute(
                "INSERT INTO roles (slug, display_name, home_path, created_at, "
                "updated_at) VALUES (?,?,?,?,?)", (slug, slug, "/tmp", NOW, NOW))
        definition = {
            "steps": [
                {"id": "S1", "title": "S1", "role": "r1"},
                {"id": "C1", "title": "C1", "role": "r1"},
                {"id": "L1", "title": "L1", "role": "r1", "loop": {
                    "kind": "delivery",
                    "body": [
                        {"id": "impl", "title": "impl", "role": "r1"},
                        {"id": "verify", "title": "verify", "role": "r1"},
                        {"id": "L2", "title": "L2", "role": "r1", "loop": {
                            "kind": "verification",
                            "body": [{"id": "inner", "title": "inner",
                                      "role": "r1"}],
                        }},
                    ],
                }},
            ],
        }
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at, approved_at) VALUES (?,?,?,?,?,?,?)",
            ("W1", "T1", json.dumps(definition), "running", NOW, NOW, NOW))
        _step(conn, "W1", "S1", slice_key="S1")
        # A plain step whose id collides with the C1 cycle key: this makes
        # slice_key='C1' ambiguous for tables that only carry slice_key.
        _step(conn, "W1", "C1", title="C1")
        _step(conn, "W1", "L1", kind="loop_header", title="L1",
              loop_id="L1", loop_header_id="L1", role="")
        _step(conn, "W1", "L1.C1.impl", kind="loop_body", loop_id="L1",
              loop_header_id="L1", cycle_key="C1", body_step_id="impl",
              slice_index=0, slice_key="C1", cycle_spec={
                  "key": "C1", "title": "Cycle 1", "delivers": ["d1"],
                  "acceptance": ["a1"], "entry": ["e1"], "blocked_by": [],
              })
        _step(conn, "W1", "L1.C1.verify", kind="loop_body", loop_id="L1",
              loop_header_id="L1", cycle_key="C1", body_step_id="verify",
              slice_index=1, slice_key="C1", cycle_spec={
                  "key": "C1", "title": "Cycle 1", "delivers": ["d1"],
                  "acceptance": ["a1"], "entry": ["e1"], "blocked_by": [],
              })
        _step(conn, "W1", "L1.C2.impl", kind="loop_body", loop_id="L1",
              loop_header_id="L1", cycle_key="C2", body_step_id="impl",
              slice_index=0, slice_key="C2", cycle_spec={
                  "key": "C2", "title": "Cycle 2", "delivers": ["d2"],
                  "acceptance": ["a2"], "entry": ["e2"], "blocked_by": ["C1"],
              })
        _step(conn, "W1", "L1.C1.L2", kind="loop_header", title="L2",
              loop_id="L1.C1.L2", loop_header_id="L1.C1.L2",
              parent_slice_id="L1", cycle_key="C1", role="")
        _step(conn, "W1", "L1.C1.L2.N1.inner", kind="loop_body",
              loop_id="L1.C1.L2", loop_header_id="L1.C1.L2",
              cycle_key="N1", body_step_id="inner", slice_index=0,
              parent_slice_id="L1.C1.L2", cycle_spec={
                  "key": "N1", "title": "Nested 1", "delivers": ["nd"],
                  "acceptance": ["na"], "entry": [], "blocked_by": [],
              })

        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, cycle_key, started_at) VALUES "
            "('R1','r1','T1','completed','W1','L1.C1.impl','C1',?)", (NOW,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, started_at) VALUES ('R2','r1','T1','completed','W1','S1',?)",
            (NOW,))
        # Ambiguous: slice_key 'C1' matches both step C1 and cycle C1.
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "slice_key, started_at) VALUES ('R3','r1','T1','completed','W1',"
            "'C1',?)", (NOW,))
        # Task-level run without a slice address: not ambiguous, no address.
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R4','r1','T1','completed',?)", (NOW,))

        for task_key, task_id, slice_id, slice_key, stage in (
            ("T1", "T1", None, None, "planning"),
            ("T1::slice::S1", "T1", "S1", "S1", "work"),
            ("__global__", None, None, None, None),
            ("T1::slice::C1", "T1", None, "C1", None),
            ("T1::slice::L1.C1.impl", "T1", "L1.C1.impl", "C1", "work"),
        ):
            conn.execute(
                "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
                "slice_id, slice_key, cycle_key, stage, session_id, status, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("r1", task_key, task_id, slice_id, slice_key,
                 "C1" if slice_id == "L1.C1.impl" else None, stage,
                 "sess-" + task_key, "idle", NOW, NOW))

        conn.execute(
            "INSERT INTO role_inbox_cursors (role_slug, task_id, cycle_key, "
            "last_activity_id, updated_at) VALUES ('r1','T1','',3,?)", (NOW,))
        conn.execute(
            "INSERT INTO role_inbox_cursors (role_slug, task_id, cycle_key, "
            "last_activity_id, updated_at) VALUES ('r1','T1','C1',7,?)", (NOW,))
        conn.execute(
            "INSERT INTO role_inbox_cursors (role_slug, task_id, slice_key, "
            "cycle_key, last_activity_id, updated_at) "
            "VALUES ('r2','T1','S1','',4,?)", (NOW,))

        conn.execute(
            "INSERT INTO context_manifests (role_slug, task_id, kind, "
            "budget_chars, total_chars, slice_key, created_at) "
            "VALUES ('r1','T1','cic',100,90,'S1',?)", (NOW,))
        conn.execute(
            "INSERT INTO context_manifests (role_slug, task_id, kind, "
            "budget_chars, total_chars, slice_key, created_at) "
            "VALUES ('r1','T1','cic',100,90,'C1',?)", (NOW,))
        conn.commit()
    finally:
        conn.close()
    return path


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _logical_digest(path: Path) -> str:
    tables = (
        "workflow_steps", "workflows", "runs", "loop_items", "cycles",
        "workflow_nodes", "workflow_slices", "workflow_revisions",
        "context_slots", "context_inbox_cursors", "context_manifests",
        "migration_quarantine",
    )
    digest = hashlib.sha256()
    conn = _connect(path)
    try:
        for table in tables:
            rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            digest.update(f"{table}:{len(rows)}\n".encode())
            for row in rows:
                digest.update(
                    json.dumps(dict(row), sort_keys=True, default=str).encode())
    finally:
        conn.close()
    return digest.hexdigest()


def test_dry_run_writes_report_and_quarantine_without_target(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    target = tmp_path / "v5.db"
    report = tmp_path / "report.json"
    quarantine = tmp_path / "quarantine.json"
    before = _sha(source)

    result = runner.invoke(app, [
        "migrate-1.8x", "--from", str(source), "--to", str(target),
        "--dry-run", "--report", str(report),
        "--quarantine", str(quarantine)])
    assert result.exit_code == 0, result.output
    assert not target.exists()
    assert _sha(source) == before

    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["dry_run"] is True
    assert payload["target_version"] == 5
    assert payload["quarantined"] == 3
    assert payload["counts"]["slices"]["planned"] == 6
    entries = json.loads(quarantine.read_text(encoding="utf-8"))
    assert {entry["source_table"] for entry in entries} == {
        "runs", "role_task_sessions", "context_manifests"}
    assert any("ambiguous" in entry["reason"] for entry in entries)


def test_conversion_builds_explicit_v5_tables_and_quarantines(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    target = tmp_path / "v5.db"
    before = _sha(source)

    summary = db.migrate_offline(str(source), str(target))
    assert summary["quarantined"] == 3
    assert _sha(source) == before

    conn = _connect(target)
    try:
        # Definition/execution split.
        # Definition nodes are shared across cycles (one logical node per app).
        assert conn.execute("SELECT COUNT(*) FROM workflow_nodes").fetchone()[0] == 7
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices").fetchone()[0] == 6
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE slice_kind='loop_slice'"
        ).fetchone()[0] == 4
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE is_entry_slice=1"
        ).fetchone()[0] == 3
        flat = conn.execute(
            "SELECT * FROM workflow_slices WHERE slice_id='S1'").fetchone()
        assert flat["slice_kind"] == "flat"
        assert flat["cycle_id"] is None and flat["loop_item_id"] is None

        # Loop tree incl. containing cycle for a nested loop.
        assert conn.execute("SELECT COUNT(*) FROM loop_items").fetchone()[0] == 2
        outer = conn.execute(
            "SELECT * FROM loop_items WHERE path='L1'").fetchone()
        nested = conn.execute(
            "SELECT * FROM loop_items WHERE path='L1.C1.L2'").fetchone()
        assert outer["parent_loop_item_id"] is None
        assert nested["parent_loop_item_id"] == outer["loop_item_id"]
        assert nested["depth"] == 2
        assert nested["loop_kind"] == "verification"
        expected_cycle = v18x_migrate._hid("cyc_", "W1", "L1", "C1")
        assert nested["containing_cycle_id"] == expected_cycle

        # Cycles: one per (workflow, loop item, cycle key).
        cycles = {row["cycle_key"]: row for row in conn.execute(
            "SELECT * FROM cycles")}
        assert set(cycles) == {"C1", "C2", "N1"}
        assert json.loads(cycles["C2"]["blocked_by_json"]) == [
            v18x_migrate._hid("cyc_", "W1", "L1", "C1")]

        # Runs get explicit coordinates; ambiguous R3 is never guessed.
        runs = {row["id"]: row for row in conn.execute("SELECT * FROM runs")}
        assert runs["R1"]["slice_id"] == "L1.C1.impl"
        assert runs["R1"]["cycle_id"] == expected_cycle
        assert runs["R2"]["slice_id"] == "S1"
        assert runs["R3"]["slice_id"] is None
        assert runs["R3"]["cycle_id"] is None
        assert runs["R3"]["loop_item_id"] is None
        assert runs["R4"]["slice_id"] is None

        # Context slots: global/task/slice only; per-cycle/ambiguous quarantined.
        scopes = sorted(row["scope"] for row in conn.execute(
            "SELECT scope FROM context_slots"))
        assert scopes == ["global", "slice", "slice", "task"]
        slice_slot = conn.execute(
            "SELECT * FROM context_slots WHERE slice_id='L1.C1.impl'").fetchone()
        assert slice_slot["stage"] == "work"
        assert slice_slot["cycle_id"] == expected_cycle
        assert len({row["session_id"] for row in conn.execute(
            "SELECT session_id FROM context_slots")}) == 4

        # Inbox cursors.
        cursor_scopes = sorted(row["scope"] for row in conn.execute(
            "SELECT scope FROM context_inbox_cursors"))
        assert cursor_scopes == ["cycle", "slice", "task"]
        cycle_cursor = conn.execute(
            "SELECT * FROM context_inbox_cursors WHERE scope='cycle'").fetchone()
        assert cycle_cursor["cycle_key"] == "C1"
        assert cycle_cursor["cycle_id"] == expected_cycle

        # Revision snapshot.
        revision = conn.execute(
            "SELECT * FROM workflow_revisions").fetchone()
        assert revision["revision_no"] == 1
        assert conn.execute(
            "SELECT approved_revision_id FROM workflows WHERE id='W1'"
        ).fetchone()[0] == revision["revision_id"]

        # Quarantine: reasons + raw rows, never inserted into active tables.
        quarantined = conn.execute(
            "SELECT * FROM migration_quarantine ORDER BY source_table"
        ).fetchall()
        assert len(quarantined) == 3
        by_table = {row["source_table"]: row for row in quarantined}
        assert "ambiguous" in by_table["runs"]["reason"]
        assert "ambiguous" in by_table["role_task_sessions"]["reason"]
        assert "ambiguous" in by_table["context_manifests"]["reason"]
        assert json.loads(by_table["runs"]["raw_json"])["id"] == "R3"

        # Manifests: unambiguous address filled explicitly.
        manifest = conn.execute(
            "SELECT * FROM context_manifests WHERE slice_key='S1'").fetchone()
        assert manifest["slice_id"] == "S1"
        ambiguous_manifest = conn.execute(
            "SELECT * FROM context_manifests WHERE slice_key='C1'").fetchone()
        assert ambiguous_manifest["slice_id"] is None
    finally:
        conn.close()


def test_rerun_is_idempotent(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    target = tmp_path / "v5.db"
    db.migrate_offline(str(source), str(target))
    digest = _logical_digest(target)

    summary = db.migrate_offline(str(source), str(target))
    assert _logical_digest(target) == digest
    assert summary["quarantined"] == 3
    for name in ("loop_items", "cycles", "nodes", "slices", "revisions",
                 "runs", "slots", "cursors", "manifests"):
        assert summary["counts"][name]["written"] == 0, name

    conn = _connect(target)
    try:
        assert conn.execute("SELECT COUNT(*) FROM workflow_slices").fetchone()[0] == 6
        assert conn.execute("SELECT COUNT(*) FROM migration_quarantine").fetchone()[0] == 3
    finally:
        conn.close()


def _seed_ambiguous_v4(path: Path) -> Path:
    """Minimal fixture where slice_key collides with a step and a cycle."""
    conn = db.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1','歧义任务','todo',?,?)", (NOW, NOW))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W1','T1','{}','running',?,?)",
            (NOW, NOW))
        # Plain step 'X1' and a cycle key 'X1' both exist.
        _step(conn, "W1", "X1")
        _step(conn, "W1", "LH", kind="loop_header", loop_id="LH",
              loop_header_id="LH", role="")
        _step(conn, "W1", "LH.X1.body", kind="loop_body", loop_id="LH",
              loop_header_id="LH", cycle_key="X1", body_step_id="body",
              slice_index=0, cycle_spec={"key": "X1", "title": "X1"})
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "slice_key, started_at) VALUES ('R1','r1','T1','completed','W1',"
            "'X1',?)", (NOW,))
        conn.commit()
    finally:
        conn.close()
    return path


def test_ambiguous_fixture_is_quarantined_not_guessed(tmp_path):
    source = _seed_ambiguous_v4(tmp_path / "ambiguous.db")
    target = tmp_path / "v5.db"
    summary = db.migrate_offline(str(source), str(target))
    assert summary["quarantined"] == 1
    entry = summary["quarantine"][0]
    assert entry["source_table"] == "runs"
    assert entry["source_pk"] == "R1"
    assert "ambiguous" in entry["reason"]

    conn = _connect(target)
    try:
        run = conn.execute("SELECT * FROM runs WHERE id='R1'").fetchone()
        assert run["slice_id"] is None
        assert run["cycle_id"] is None
        assert run["loop_item_id"] is None
        assert conn.execute(
            "SELECT COUNT(*) FROM migration_quarantine").fetchone()[0] == 1
    finally:
        conn.close()


def test_source_untouched_by_real_migration(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    before = _sha(source)
    db.migrate_offline(str(source), str(tmp_path / "v5.db"))
    assert _sha(source) == before


def test_rejects_newer_source_and_same_path(tmp_path):
    source = _seed_v4(tmp_path / "v4.db")
    with pytest.raises(db.MigrationError):
        db.migrate_offline(str(source), str(source))

    conn = sqlite3.connect(str(source))
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES "
            "('schema.version','5',?) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value", (NOW,))
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(db.MigrationError):
        db.migrate_offline(str(source), str(tmp_path / "v5.db"))


def test_unicode_paths_and_content(tmp_path):
    folder = tmp_path / "迁移 目录"
    folder.mkdir()
    source = _seed_v4(folder / "v4 源.db")
    target = folder / "v5 目标.db"
    summary = db.migrate_offline(str(source), str(target),
                                 report_path=str(folder / "报告.json"))
    assert summary["ok"] is True
    assert target.exists()
    report = json.loads((folder / "报告.json").read_text(encoding="utf-8"))
    assert report["source_sha256"] == _sha(source)
