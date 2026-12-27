"""Rehearse a v1.89 restore on stopped, offline inputs. Never signs off release.

Use credential-free, absolute paths without links. All copies are temporary. No server,
workflow or native session is started. Files are checked for content only.
Exit 0 for all four scopes checked, 2 for partial coverage, 1 for failure.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile


def _stamp(path: Path) -> tuple:
    s = path.lstat()
    if (not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode))
            or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Unsupported file or link")
    return s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _check_name(path: Path) -> None:
    # Reject known credential stores instead of silently skipping files.
    # The operator must still supply credential-free, offline inputs.
    name = path.name.casefold()
    if (name in {".credentials.json", "auth.json", "config.toml", ".mcp.json",
                 "secrets", "auth-token", ".ssh", ".aws", ".netrc"}
            or name.startswith(".env")
            or (name.startswith("settings") and name.endswith(".json"))):
        raise ValueError("Possible credential store in input")


def _inventory(path: Path, database: bool) -> dict:
    _check_name(path)
    if path.resolve(strict=True) != path or path.is_dir() == database:
        raise ValueError("Expected a canonical, unlinked input of the correct type")
    result = {path: _stamp(path)}
    if database:
        for suffix in ("-journal", "-shm", "-wal"):
            sidecar = Path(str(path) + suffix)
            try:
                info = _stamp(sidecar)
            except FileNotFoundError:
                continue
            if not sidecar.is_file() or (suffix == "-journal" and sidecar.stat().st_size):
                raise ValueError("Unexpected sidecar or pending rollback")
            result[sidecar] = info
    else:
        for child in path.iterdir():
            info = _stamp(child)
            if stat.S_ISDIR(info[2]):
                result.update(_inventory(child, False))
            else:
                _check_name(child)
                result[child] = info
    return result


def _copy(source: Path, target: Path) -> None:
    shutil.copyfile(source, target, follow_symlinks=False)
    _stamp(target)
    with source.open("rb") as a, target.open("rb") as b:
        if (hashlib.file_digest(a, "sha256").digest()
                != hashlib.file_digest(b, "sha256").digest()):
            raise ValueError("Copy mismatch")


def _database(path: Path, inventory: dict, root: Path, *, main: bool) -> dict:
    # Never open the original with SQLite. Even mode=ro can create sidecars.
    # A new WAL index must be built on the private copy, never copy the SHM.
    source, backup, restored = (root / k for k in ("image", "backup", "restored"))
    _copy(path, source)
    wal = Path(str(path) + "-wal")
    if wal in inventory:
        _copy(wal, root / "image-wal")
    with closing(sqlite3.connect(source)) as src:
        src.execute("PRAGMA query_only=ON")
        with closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        _copy(backup, restored)
        with closing(sqlite3.connect(restored.as_uri() + "?mode=ro", uri=True)) as db:
            if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or db.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError("Restored database failed integrity checks")
            schema = "SELECT * FROM sqlite_schema ORDER BY rowid"
            if list(src.execute(schema)) != list(db.execute(schema)):
                raise ValueError("Schema mismatch")
            tables = [name for name, in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'")]
            if main:
                version = db.execute("SELECT value FROM settings WHERE key='schema.version'").fetchone()
                if (not version or str(version[0]) != "5"
                        or not {"tasks", "workflows"} <= set(tables)):
                    raise ValueError("Expected v5 main database")
            elif not {"checkpoints", "writes"} <= set(tables):
                raise ValueError("Expected graph database")
            rows = 0
            for name in tables:
                # Both sides are copies of the same pages. Force table-order scans.
                sql = 'SELECT * FROM "' + name.replace('"', '""') + '" NOT INDEXED'
                for left, right in zip_longest(src.execute(sql), db.execute(sql)):
                    if left != right:
                        raise ValueError("Row mismatch")
                    rows += 1
            return {"tables": len(tables), "rows": rows}


def _tree(path: Path, inventory: dict, root: Path) -> dict:
    files = size = 0
    for item, info in inventory.items():
        relative = item.relative_to(path)
        backup, restored = root / "backup" / relative, root / "restored" / relative
        if stat.S_ISDIR(info[2]):
            backup.mkdir(mode=0o700)
            restored.mkdir(mode=0o700)
        else:
            _copy(item, backup)
            _copy(backup, restored)
            files += 1
            size += info[3]
    return {"files": files, "bytes": size, "directories": len(inventory) - files}


def rehearse(main: Path, graph: Path, workspace: Path | None = None,
             sessions: Path | None = None) -> dict:
    paths = {"main": main, "graph": graph}
    if workspace is not None:
        paths["workspace"] = workspace
    if sessions is not None:
        paths["sessions"] = sessions
    scratch = Path(tempfile.gettempdir()).resolve(strict=True)
    before = {}
    for key, path in paths.items():
        if (scratch.is_relative_to(path) or any(
                path.samefile(p) or path.is_relative_to(p) or p.is_relative_to(path)
                for other, p in paths.items() if other != key)):
            raise ValueError("Overlapping inputs or scratch path")
        before[key] = _inventory(path, key in ("main", "graph"))
    result = {"release_signoff": False, "missing_scopes": 4 - len(paths)}
    for key, path in paths.items():
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            if key in ("main", "graph"):
                result[key] = _database(path, before[key], Path(tmp), main=key == "main")
            else:
                result[key] = _tree(path, before[key], Path(tmp))
                if not result[key]["files"]:
                    result["missing_scopes"] += 1
    for key, path in paths.items():
        if _inventory(path, key in ("main", "graph")) != before[key]:
            raise ValueError("Source changed during rehearsal")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("main", "graph", "workspace", "sessions"):
        parser.add_argument("--" + name, type=Path, required=name in ("main", "graph"))
    args = parser.parse_args(argv)
    try:
        report = rehearse(**vars(args))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Restore rehearsal failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 2 if report["missing_scopes"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
