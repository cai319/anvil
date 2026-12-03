"""v1.8x canonical contract harness (#207).

The registry is the single machine-readable source for canonical names and
legacy/synonym names. These tests fail when a legacy name appears outside an
explicit migration/read-only allowlist, or when a new v1.8x field is not
registered.
"""
from __future__ import annotations

from anvil import contract_audit
from anvil.db import connect


def test_registry_is_machine_readable():
    registry = contract_audit.load_registry()
    assert registry["version"] == 1
    assert registry["canonical"]
    assert registry["legacy"]
    assert registry["surfaces"]


def test_every_legacy_allowlist_entry_has_a_removal_ticket():
    registry = contract_audit.load_registry()
    missing: list[str] = []
    for name, spec in registry["legacy"].items():
        for entry in spec.get("allowlist", []):
            if not entry.get("remove_in"):
                missing.append(f"{name}:{entry.get('surface')}:{entry.get('path')}")
    for opt, spec in registry.get("legacy_cli_options", {}).items():
        for entry in spec.get("allowlist", []):
            if not entry.get("remove_in"):
                missing.append(f"{opt}:cli")
    assert missing == [], f"legacy allowlists missing remove_in: {missing}"


def test_required_v18x_fields_are_registered():
    registry = contract_audit.load_registry()
    missing = [
        name for name in registry["required_canonical"]
        if name not in registry["canonical"]
    ]
    assert missing == [], f"required v1.8x fields missing from registry: {missing}"


def test_no_unallowlisted_legacy_names_in_text_surfaces():
    findings = contract_audit.audit_text_surfaces()
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy names outside explicit allowlist:\n"
        + contract_audit.format_findings(bad)
    )


def test_no_unallowlisted_legacy_names_in_openapi(app):
    findings = contract_audit.audit_openapi(app.openapi())
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy names in OpenAPI outside explicit allowlist:\n"
        + contract_audit.format_findings(bad)
    )


def test_no_unallowlisted_legacy_columns_in_sqlite(tmp_path):
    conn = connect(str(tmp_path / "contract.db"))
    try:
        findings = contract_audit.audit_db(conn)
    finally:
        conn.close()
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy names in SQLite schema outside explicit allowlist:\n"
        + contract_audit.format_findings(bad)
    )


def test_no_unallowlisted_legacy_names_in_sse():
    findings = contract_audit.audit_sse()
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy names in SSE outside explicit allowlist:\n"
        + contract_audit.format_findings(bad)
    )


def test_no_unallowlisted_legacy_names_in_event_catalog():
    findings = contract_audit.audit_event_catalog()
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy names in the published event catalog outside explicit "
        "allowlist:\n" + contract_audit.format_findings(bad)
    )


def test_no_unallowlisted_legacy_options_in_cli():
    findings = contract_audit.audit_cli()
    bad = contract_audit.unallowlisted(findings)
    assert bad == [], (
        "legacy CLI options outside explicit allowlist:\n"
        + contract_audit.format_findings(bad)
    )


def test_canonical_cli_flags_are_registered():
    """v1.8x #227: public execution flags use canonical names."""
    import typer.main

    from anvil_cli.main import app as cli_app

    options: set[str] = set()

    def walk(command):
        options.update(str(opt) for param in getattr(command, "params", [])
                       for opt in (getattr(param, "opts", None) or []))
        for sub in (getattr(command, "commands", {}) or {}).values():
            walk(sub)

    walk(typer.main.get_command(cli_app))
    assert {"--slice-id", "--cycle-id", "--loop-item-id",
            "--logical-step-id"} <= options


def test_openapi_public_surface_has_no_legacy_execution_names(app):
    spec = app.openapi()

    def walk(value, names):
        if isinstance(value, dict):
            props = value.get("properties")
            if isinstance(props, dict):
                names.update(str(key) for key in props)
            for key, item in value.items():
                if key == "properties" and isinstance(item, dict):
                    continue
                walk(item, names)
        elif isinstance(value, list):
            for item in value:
                walk(item, names)

    names: set[str] = set()
    walk(spec, names)
    legacy = {"slice_key", "body_step_id", "loop_id", "loop_header_id",
              "role_mapping"}
    assert names & legacy == set()


def test_unknown_new_field_fails():
    findings = contract_audit.audit_new_fields(["made_up_v18x_field"])
    assert len(findings) == 1
    assert findings[0].name == "made_up_v18x_field"
    assert findings[0].detail == "not present in canonical registry"


def test_known_new_field_passes():
    assert contract_audit.audit_new_fields(["slice_id", "cycle_id"]) == []


# --- #240 docs drift / normative spec -------------------------------------


def test_tracked_docs_point_to_the_normative_v18x_spec():
    """Tracked release docs that describe v1.8x decisions cite the spec."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = "docs/design/2026-12-03-v1.8x-spec.md"
    for rel in ("docs/cli-reference.md", "docs/migration-v1.8x.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert spec in text, f"{rel} must cite the normative spec {spec}"


def test_legacy_cli_options_are_removed_from_registry():
    """#240: legacy --slice/--cycle are gone, so no allowlist may remain."""
    registry = contract_audit.load_registry()
    assert registry.get("legacy_cli_options", {}) == {}


def test_registry_allowlist_paths_exist_and_are_live():
    """Every path-scoped allowlist entry points at a file that still uses it."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]  # registry paths are dev-relative
    registry = contract_audit.load_registry()
    stale: list[str] = []
    for name, spec in registry["legacy"].items():
        for entry in spec.get("allowlist", []):
            rel = entry.get("path")
            if not rel:
                continue
            path = root / rel
            if not path.exists():
                stale.append(f"{name}:{rel} (missing file)")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if not re.search(
                    rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])",
                    text):
                stale.append(f"{name}:{rel} (no occurrence)")
    assert stale == [], f"stale legacy allowlist entries: {stale}"
