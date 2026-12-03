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


def test_unknown_new_field_fails():
    findings = contract_audit.audit_new_fields(["made_up_v18x_field"])
    assert len(findings) == 1
    assert findings[0].name == "made_up_v18x_field"
    assert findings[0].detail == "not present in canonical registry"


def test_known_new_field_passes():
    assert contract_audit.audit_new_fields(["slice_id", "cycle_id"]) == []
