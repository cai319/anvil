"""Restore rehearsals use only disposable copies, including uncheckpointed WAL."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from scripts import rehearse_v189_restore as drill


@pytest.fixture
def sources(tmp_path):
    root = tmp_path.resolve()
    source, graph = root / "private ?#.db", root / "graph.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            CREATE TABLE settings (key TEXT, value TEXT);
            INSERT INTO settings VALUES ('schema.version', '5');
            CREATE TABLE tasks(id TEXT PRIMARY KEY);
            CREATE TABLE workflows(task TEXT REFERENCES tasks(id));
        """)
    with closing(sqlite3.connect(graph)) as db:
        db.executescript("CREATE TABLE checkpoints(id); CREATE TABLE writes(payload BLOB);")
    return source, graph


def test_restore_wal_and_trees_without_publishing(sources, tmp_path, capsys):
    source, graph = sources
    work, sessions = source.parent / "work", source.parent / "sessions"
    (work / "empty").mkdir(parents=True)
    sessions.mkdir()
    (work / "private").write_text("sensitive")
    (sessions / "native").write_bytes(bytes(range(256)))
    with closing(sqlite3.connect(source)) as db, closing(sqlite3.connect(graph)) as g:
        for conn, sql in [(db, "INSERT INTO tasks VALUES ('private')"),
                          (g, "INSERT INTO writes VALUES (x'00FF')")]:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(sql)
            conn.commit()
        before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        args = ["--main", str(source), "--graph", str(graph)]
        assert drill.main(args) == 2
        part = json.loads(capsys.readouterr().out)
        assert part["main"]["rows"] == 2 and part["graph"]["rows"] == 1
        assert not part["release_signoff"] and part["missing_scopes"] == 2
        assert drill.main([*args, "--workspace", str(work), "--sessions", str(sessions)]) == 0
        out = capsys.readouterr()
        assert "private" not in out.out and "sensitive" not in out.out and not out.err
        summary = json.loads(out.out)
        assert not summary["release_signoff"] and summary["missing_scopes"] == 0
        assert summary["workspace"]["files"] == summary["sessions"]["files"] == 1
        assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_reject_same_inputs_nested_paths_and_linked_sources(sources):
    source, graph = sources
    tree = source.parent / "tree"
    tree.mkdir()
    link = tree / "link"
    link.symlink_to(source)
    for inputs in [(source, source), (link, graph), (source, graph, source.parent),
                   (source, graph, tree), (source, graph, tree, tree)]:
        with pytest.raises(ValueError):
            drill.rehearse(*inputs)
    link.unlink()
    Path(str(source) + "-wal").symlink_to(graph)
    with pytest.raises(ValueError):
        drill.rehearse(source, graph)


def test_no_private_details_on_corrupt_sources(sources, capsys):
    source, graph = sources
    with closing(sqlite3.connect(source)) as db:
        db.execute("INSERT INTO workflows VALUES ('sensitive')")
        db.commit()
    assert drill.main(["--main", str(source), "--graph", str(graph)]) == 1
    failure = capsys.readouterr()
    assert not failure.out and "private" not in failure.err and "sensitive" not in failure.err


def test_wrong_scope_and_empty_directory_do_not_complete_rehearsal(sources):
    source, graph = sources
    with pytest.raises((ValueError, sqlite3.Error)):
        drill.rehearse(graph, source)
    work, sessions = source.parent / "work", source.parent / "empty"
    work.mkdir()
    sessions.mkdir()
    (work / "input").write_bytes(b"work")
    assert drill.rehearse(source, graph, work, sessions)["missing_scopes"] == 1


def test_same_row_count_is_not_proof_of_recovery(sources, monkeypatch):
    source, graph = sources
    with closing(sqlite3.connect(graph)) as db:
        db.execute("INSERT INTO writes VALUES(x'0011')")
        db.commit()
    copy = drill._copy

    def damage(src, dst):
        copy(src, dst)
        if dst.name == "restored":
            with closing(sqlite3.connect(dst)) as db:
                if db.execute("SELECT 1 FROM sqlite_schema WHERE name='writes'").fetchone():
                    db.execute("UPDATE writes SET payload=x'0022'")
                    db.commit()

    monkeypatch.setattr(drill, "_copy", damage)
    with pytest.raises(ValueError, match="Row mismatch"):
        drill.rehearse(source, graph)


def test_detect_changed_files_and_clean_up(sources, monkeypatch):
    source, graph = sources
    work = source.parent / "work"
    work.mkdir()
    original = work / "item"
    original.write_text("before")
    copy = drill.shutil.copyfile
    copies = []

    def race(src, dst, **kwargs):
        copy(src, dst, **kwargs)
        copies.append(dst)
        if src == original:
            original.write_text("edited")

    monkeypatch.setattr(drill.shutil, "copyfile", race)
    with pytest.raises(ValueError):
        drill.rehearse(source, graph, work)
    assert copies and all(not p.exists() for p in copies)
    assert original.read_text() == "edited"


@pytest.mark.parametrize("name", [".credentials.json", "auth.json", ".env.local", "settings.json",
                                  ".mcp.json", "auth-token", "config.toml", "secrets"])
def test_reject_credential_sources_before_copying(sources, name, monkeypatch):
    source, graph = sources
    work = source.parent / "work"
    work.mkdir()
    (work / name).write_text("sensitive")
    monkeypatch.setattr(drill, "_copy", lambda *_: pytest.fail("copied before checking inputs"))
    with pytest.raises(ValueError, match="credential"):
        drill.rehearse(source, graph, workspace=work)
