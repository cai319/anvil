"""#492: flaky-test quarantine governance and pytest application."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts import flaky_governance as gov  # noqa: E402

MANIFEST_PATH = DEV_ROOT / "contracts" / "flaky_tests.json"


def _valid_entry(nodeid: str = "tests/test_tokens.py::test_token_summary",
                 **overrides) -> dict:
    entry = {
        "nodeid": nodeid,
        "reason": "intermittent timing on shared runners",
        "owner": "platform-team",
        "issue": "#492",
        "quarantined_at": "2026-12-01",
        "fix_by": "2026-12-31",
        "repro_command": (
            "dev/scripts/test.sh tests/test_tokens.py::test_token_summary -q"),
        "runs_observed": 3,
    }
    entry.update(overrides)
    return entry


def _manifest_with(entries: list[dict]) -> dict:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest["quarantined"] = entries
    return manifest


def test_committed_manifest_validates_and_has_governance_policy():
    assert MANIFEST_PATH.is_file()
    manifest = gov.load_manifest()
    assert manifest["version"] == 1
    assert manifest["ticket"] == 492
    for key in ("max_active", "max_age_days", "require_issue", "require_owner",
                "require_fix_by", "require_repro_command"):
        assert key in manifest["policy"], key
    assert gov.validate_manifest(manifest, today="2026-12-18") == []
    assert gov.main(["--check", "--today", "2026-12-18"]) == 0


def test_valid_quarantine_entry_passes():
    manifest = _manifest_with([_valid_entry()])
    assert gov.validate_manifest(manifest, today="2026-12-18") == []


def test_missing_owner_issue_and_repro_command_are_rejected():
    manifest = _manifest_with([
        _valid_entry(owner="", issue="", repro_command="")])
    errors = "\n".join(gov.validate_manifest(manifest, today="2026-12-18"))
    assert "owner" in errors
    assert "issue" in errors
    assert "repro_command" in errors


def test_expired_and_stale_quarantine_entries_are_rejected():
    expired = _manifest_with([_valid_entry(fix_by="2026-12-10")])
    assert "expired" in "\n".join(
        gov.validate_manifest(expired, today="2026-12-18"))
    stale = _manifest_with([_valid_entry(
        quarantined_at="2026-10-01", fix_by="2027-01-01")])
    assert "older than" in "\n".join(
        gov.validate_manifest(stale, today="2026-12-18"))
    inverted = _manifest_with([_valid_entry(
        quarantined_at="2026-12-20", fix_by="2026-12-10")])
    assert "fix_by" in "\n".join(
        gov.validate_manifest(inverted, today="2026-12-18"))


def test_missing_target_duplicates_and_budget_are_rejected():
    missing = _manifest_with([_valid_entry(
        nodeid="tests/test_tokens.py::test_does_not_exist")])
    errors = "\n".join(gov.validate_manifest(missing, today="2026-12-18"))
    assert "missing test function" in errors

    duplicate = _manifest_with([_valid_entry(), _valid_entry()])
    assert "duplicate" in "\n".join(
        gov.validate_manifest(duplicate, today="2026-12-18"))

    budget = _manifest_with([
        _valid_entry(
            nodeid=f"tests/test_tokens.py::test_{i}", issue=f"#{500 + i}")
        for i in range(3)
    ])
    budget["policy"]["max_active"] = 2
    assert "max_active" in "\n".join(
        gov.validate_manifest(budget, today="2026-12-18"))


def test_apply_quarantine_marks_only_listed_nodeids_as_non_strict_xfail():
    class Item:
        def __init__(self, nodeid):
            self.nodeid = nodeid
            self.markers = []

        def add_marker(self, marker):
            self.markers.append(marker)

    items = [Item("tests/a.py::test_one"), Item("tests/a.py::test_two")]
    entries = [_valid_entry(nodeid="tests/a.py::test_one",
                            reason="flaky race")]
    marked = gov.apply_quarantine(items, entries)
    assert marked == 1
    assert len(items[0].markers) == 1
    marker = items[0].markers[0]
    assert marker.name == "xfail"
    assert "flaky race" in marker.kwargs["reason"]
    assert marker.kwargs.get("strict") is False
    assert items[1].markers == []


def test_load_entries_for_pytest_honors_env_override(tmp_path, monkeypatch):
    manifest = _manifest_with([_valid_entry()])
    path = tmp_path / "flaky.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("ANVIL_FLAKY_MANIFEST", str(path))
    entries = gov.load_entries_for_pytest()
    assert [entry["nodeid"] for entry in entries] == [
        "tests/test_tokens.py::test_token_summary"]


def test_cli_json_reports_violations(tmp_path, capsys):
    manifest = _manifest_with([_valid_entry(fix_by="2026-01-01")])
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    code = gov.main(["--manifest", str(path), "--today", "2026-12-18",
                     "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"]
