"""#493: local-only docs versioning and digest validation."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import local_docs

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _local_tree(tmp_path: Path) -> Path:
    _write(tmp_path, "GLOSSARY.md", "# GLOSSARY\n\nfinal terms\n")
    _write(tmp_path, "docs/adr/0001-example.md", "# ADR 1\n")
    _write(tmp_path, "docs/design/spec.md", "# Spec\n")
    _write(tmp_path, "docs/superpowers/specs/plan.md", "# Plan\n")
    # Not local-only: ignored by the discovery patterns.
    _write(tmp_path, "docs/operations.md", "# Operations\n")
    return tmp_path


def test_discover_docs_matches_only_local_only_paths(tmp_path):
    root = _local_tree(tmp_path)
    found = local_docs.discover_docs(root)
    assert sorted(found) == [
        "GLOSSARY.md",
        "docs/adr/0001-example.md",
        "docs/design/spec.md",
        "docs/superpowers/specs/plan.md",
    ]


def test_write_and_check_manifest_roundtrip(tmp_path):
    root = _local_tree(tmp_path)
    target, manifest = local_docs.write_manifest(root, version="v1.8x-final")
    assert target == root / "dev/contracts/local_docs_digest.json"
    assert manifest["version"] == "v1.8x-final"
    assert len(manifest["docs"]) == 4
    entry = manifest["docs"]["GLOSSARY.md"]
    assert len(entry["sha256"]) == 64
    assert entry["bytes"] > 0
    assert local_docs.validate_manifest(manifest) == []
    report = local_docs.check(root)
    assert report["ok"] is True
    assert report["skipped"] is False
    assert report["checked"] == 4


def test_check_detects_changed_missing_and_extra_docs(tmp_path):
    root = _local_tree(tmp_path)
    local_docs.write_manifest(root)
    _write(root, "GLOSSARY.md", "# GLOSSARY\n\nedited local content\n")
    report = local_docs.check(root)
    assert report["ok"] is False
    assert any("digest drift: GLOSSARY.md" in error
               for error in report["errors"])

    (root / "docs/design/spec.md").unlink()
    report = local_docs.check(root)
    assert any("lists missing file: docs/design/spec.md" in error
               for error in report["errors"])

    _write(root, "docs/adr/0002-new.md", "# ADR 2\n")
    report = local_docs.check(root)
    assert any("missing from manifest: docs/adr/0002-new.md" in error
               for error in report["errors"])


def test_absent_local_docs_skip_digest_check_but_validate_manifest(tmp_path):
    manifest = {
        "schema_version": 1,
        "version": "v1.8x-final",
        "docs": {
            "GLOSSARY.md": {"sha256": "0" * 64, "bytes": 1},
        },
    }
    target = tmp_path / "dev/contracts/local_docs_digest.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(manifest), encoding="utf-8")
    report = local_docs.check(tmp_path)
    assert report["ok"] is True
    assert report["skipped"] is True
    assert report["checked"] == 0

    manifest["schema_version"] = 99
    target.write_text(json.dumps(manifest), encoding="utf-8")
    report = local_docs.check(tmp_path)
    assert report["ok"] is False
    assert any("schema_version" in error for error in report["errors"])


def test_present_local_docs_require_a_manifest(tmp_path):
    root = _local_tree(tmp_path)
    report = local_docs.check(root)
    assert report["ok"] is False
    assert any("manifest missing" in error for error in report["errors"])
    # Even without local docs, a missing tracked manifest is an error.
    empty = tmp_path / "empty"
    empty.mkdir()
    report = local_docs.check(empty)
    assert report["ok"] is False
    assert report["skipped"] is True


def test_draft_markers_reports_undecided_local_docs(tmp_path):
    root = _local_tree(tmp_path)
    _write(root, "GLOSSARY.md", "# GLOSSARY\n\n## 逻辑层与工作层（v1.8x 提案，待定稿）\n")
    findings = local_docs.draft_markers(root)
    assert len(findings) == 1
    assert findings[0].startswith("GLOSSARY.md:")
    _write(root, "GLOSSARY.md", "# GLOSSARY\n\nfinalized\n")
    assert local_docs.draft_markers(root) == []


def test_cli_write_and_check_json(tmp_path, capsys):
    root = _local_tree(tmp_path)
    manifest = root / "dev/contracts/local_docs_digest.json"
    assert local_docs.main([
        "--docs-root", str(root), "--manifest", str(manifest),
        "--version", "v1.8x-final", "--write", "--json",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["docs"] == 4
    assert local_docs.main([
        "--docs-root", str(root), "--manifest", str(manifest),
        "--check", "--json",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True


def test_committed_local_docs_manifest_is_well_formed():
    target = ROOT / "dev/contracts/local_docs_digest.json"
    assert target.is_file(), "missing local docs digest manifest"
    manifest = local_docs.load_manifest(target)
    assert local_docs.validate_manifest(manifest) == []
    # The tracked manifest covers the current repository local docs; when
    # local docs are absent (CI clone/worktree) digest comparison is skipped.
    present = local_docs.discover_docs(ROOT)
    if not present:
        report = local_docs.check(ROOT)
        assert report["ok"] is True and report["skipped"] is True
    assert manifest["version"] == "v1.8x-final"
