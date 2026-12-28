"""An operator rehearsal must never affect the running application."""
from contextlib import closing
import json
import sqlite3

import pytest

from anvil.db import connect
from scripts import prepare_v189 as upgrade


def test_rehearsal_includes_wal_keeps_source_and_refuses_reuse(tmp_path):
    source = tmp_path / "old ?# DB.db"
    stage = tmp_path / "stage"
    with closing(connect(str(source))) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE canary (secret TEXT)")
        live.execute("INSERT INTO canary VALUES ('private-canary')")
        live.commit()
        before = list(live.iterdump())
        assert upgrade.prepare(source)["mode"] == "read-only"
        report = upgrade.prepare(source, stage)
        assert report["mode"] == "staged"
        assert "private-canary" not in json.dumps(report)
        assert json.loads((stage / "report.json").read_text()) == report
        with closing(sqlite3.connect(stage / "candidate.db")) as candidate:
            assert candidate.execute("SELECT secret FROM canary").fetchone()[0] == "private-canary"
        with pytest.raises(FileExistsError):
            upgrade.prepare(source, stage)
        assert list(live.iterdump()) == before


def test_rehearsal_rejects_wrong_schema(tmp_path):
    source = tmp_path / "v4.db"
    with closing(connect(str(source))) as live:
        live.execute("UPDATE settings SET value='4' WHERE key='schema.version'")
        live.commit()
    with pytest.raises(upgrade.PreparationError, match="schema 5"):
        upgrade.prepare(source)


def test_rehearsal_fails_closed_on_partial_write(tmp_path, monkeypatch):
    source = tmp_path / "live.db"
    stage = tmp_path / "stage"
    connect(str(source)).close()

    def fail(conn, *, apply):
        conn.execute("UPDATE settings SET value='broken' WHERE key='schema.version'")
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(upgrade, "prepare_templates", fail)
    with pytest.raises(RuntimeError, match="interruption"):
        upgrade.prepare(source, stage)
    assert not (stage / "candidate.db").exists()
    for db in (source, stage / "incomplete.db"):
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT value FROM settings WHERE key='schema.version'").fetchone()[0] == "5"


def test_cli_review_is_a_distinct_nonzero_exit(tmp_path, monkeypatch, capsys):
    import sys

    source = tmp_path / "review.db"
    with closing(connect(str(source))) as live:
        live.execute("INSERT INTO events(ts,event_type,slice_key) VALUES('now','custom','private')")
        live.commit()
    monkeypatch.setattr(sys, "argv", ["prepare", "--source", str(source)])
    assert upgrade.main() == 2
    output = capsys.readouterr().out
    assert "private" not in output
    assert json.loads(output)["review_groups"] == 1


def test_summary_excludes_private_identifiers_and_keeps_review_exit(tmp_path, monkeypatch, capsys):
    import sys

    source = tmp_path / "private.db"
    stage = tmp_path / "private-stage"
    with closing(connect(str(source))) as live:
        live.execute("INSERT INTO events(ts,event_type,task_id,workflow_id,slice_key) "
                     "VALUES('now','custom','private-task','private-workflow','private-key')")
        live.commit()
    monkeypatch.setattr(sys, "argv", ["prepare", "--source", str(source),
                                    "--stage", str(stage), "--summary-only"])
    assert upgrade.main() == 2
    output = capsys.readouterr().out
    assert "private" not in output
    summary = json.loads(output)
    assert summary["missing_tasks"] == 1
    assert summary["detached_tables"] == 1
    assert summary["review_groups"] == 2
    assert summary["tables"]["events"] == {"events_legacy_coordinate": 1}
    full = json.loads((stage / "report.json").read_text())
    assert full["tasks"]["missing_task_ids"] == ["private-task"]


def test_cli_v2_draft_does_not_clear_published_v1_review(tmp_path, monkeypatch, capsys):
    import sys
    from anvil.services import templates

    source, stage = tmp_path / "old.db", tmp_path / "stage"
    with closing(connect(str(source))) as db:
        tid = templates.create_template(db, "private-name", definition={
            "schema_version": 1, "role_slots": [{"key": "owner", "label": "private-role"}],
            "steps": [{"id": "A", "title": "work", "role_slot": "owner",
                       "kind": "task", "depends_on": []}],
        })["id"]
        templates.publish(db, tid)
    first = upgrade.prepare(source, stage)
    candidate = stage / "candidate.db"
    assert first["templates"][0]["status"] == "staged"
    monkeypatch.setattr(sys, "argv", ["prepare", "--source", str(candidate), "--summary-only"])
    assert upgrade.main() == 2
    result = capsys.readouterr().out
    assert "private-" not in result and tid not in result
    summary = json.loads(result)
    assert first["review_groups"] == summary["review_groups"] == 1
    assert summary["published_template_risks"] == {"published_v1": 1}
    with closing(connect(str(candidate))) as db:
        assert templates._published_version(db, tid)[1]["definition"]["schema_version"] == 1
        templates.publish(db, tid)
    # Explicitly selecting the old publication still launches v1.
    assert upgrade.main() == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["review_groups"] == 1
    assert summary["published_template_risks"] == {}
    assert summary["historical_template_risks"] == {"historical_v1": 1}
    with closing(connect(str(source))) as db:
        assert templates.get_version(db, tid, 2) is None


def test_summary_blocks_unresolved_active_pin_without_leaking_ids(tmp_path, monkeypatch, capsys):
    import sys

    source = tmp_path / "pin.db"
    with closing(connect(str(source))) as db:
        db.execute("INSERT INTO tasks(id,title,status,created_at,updated_at,plan_seed_json) "
                   "VALUES ('private-task','sample','todo','now','now',?)",
                   (json.dumps({"template_id": "private-template", "version": 1}),))
        db.commit()
    monkeypatch.setattr(sys, "argv", ["prepare", "--source", str(source), "--summary-only"])
    assert upgrade.main() == 2
    output = capsys.readouterr().out
    assert "private-" not in output
    summary = json.loads(output)
    assert summary["template_pin_risks"] == {"task_unresolved": 1}
    assert summary["review_groups"] == 1
    assert summary["reconciliation"] == {}
