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


# --- #494 removal ticket expiry, legacy paths and env registry guards -----


def _removal_registry(**override) -> dict:
    registry = {
        "version": 1,
        "canonical": {"slice_id": {"layer": "E", "kind": "id"}},
        "legacy": {
            "slice_key": {
                "replacement": "slice_id",
                "allowlist": [
                    {
                        "surface": "db",
                        "name": "slice_key",
                        "reason": "retired ticket",
                        "remove_in": "#242",
                    },
                    {
                        "surface": "db",
                        "name": "slice_key",
                        "reason": "not yet due",
                        "remove_in": "#467",
                    },
                    {
                        "surface": "db",
                        "name": "slice_key",
                        "reason": "unknown ticket",
                        "remove_in": "#999",
                    },
                ],
            },
        },
        "surfaces": {},
        "removal_policy": {
            "tickets": {
                "#467": {
                    "state": "open",
                    "due_version": "1.89.0",
                    "description": "v1.8x residual cleanup",
                },
            },
            "retired_tickets": ["#242"],
            "permanent_prefixes": ["n/a ("],
        },
    }
    registry.update(override)
    return registry


def test_real_registry_removal_tickets_are_open_and_not_expired():
    findings = contract_audit.audit_removal_policy()
    assert findings == [], contract_audit.format_findings(findings)


def test_removal_policy_rejects_retired_unknown_and_expired_tickets():
    registry = _removal_registry()
    before_due = contract_audit.audit_removal_policy(
        registry, current_version="1.88.0")
    text = "\n".join(f.detail or "" for f in before_due)
    assert "#242" in text and "retired" in text
    assert "#999" in text and "unknown" in text
    assert "#467" not in text

    on_due = contract_audit.audit_removal_policy(
        registry, current_version="1.89.0")
    due_text = "\n".join(f.detail or "" for f in on_due)
    assert "#467" in due_text and "expired" in due_text


def test_removal_policy_requires_metadata_and_allows_permanent_exemptions():
    registry = _removal_registry()
    registry["legacy"]["slice_key"]["allowlist"].append({
        "surface": "api",
        "path": "backend/anvil/api/cycle_input.py",
        "reason": "non-emitting boundary guard",
        "remove_in": "n/a (boundary guard)",
    })
    registry["legacy"]["slice_key"]["allowlist"].append({
        "surface": "api",
        "path": "backend/anvil/api/other.py",
        "reason": "missing ticket",
    })
    findings = contract_audit.audit_removal_policy(
        registry, current_version="1.88.0")
    missing = [f for f in findings if "missing" in (f.detail or "")]
    assert len(missing) == 1
    assert "backend/anvil/api/other.py" in (missing[0].path or "")


def test_forbidden_legacy_paths_do_not_reappear():
    assert contract_audit.audit_forbidden_paths() == []


def test_forbidden_legacy_path_guard_is_not_vacuous(tmp_path):
    target = tmp_path / "backend" / "anvil" / "db.py"
    target.parent.mkdir(parents=True)
    target.write_text("# legacy module\n", encoding="utf-8")
    findings = contract_audit.audit_forbidden_paths(dev_root=tmp_path)
    assert len(findings) == 1
    assert "backend/anvil/db.py" in (findings[0].path or "")


def test_no_unregistered_env_keys_in_source():
    findings = contract_audit.audit_unregistered_env_keys()
    assert findings == [], contract_audit.format_findings(findings)


def test_unregistered_env_key_guard_is_not_vacuous(tmp_path):
    target = tmp_path / "backend" / "anvil" / "probe.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        '_env("ANVIL_NEW_UNREGISTERED_FLAG", "1")\n', encoding="utf-8")
    findings = contract_audit.audit_unregistered_env_keys(dev_root=tmp_path)
    assert [(f.name, f.path) for f in findings] == [
        ("ANVIL_NEW_UNREGISTERED_FLAG", "backend/anvil/probe.py"),
    ]


def test_release_requires_signoff_even_after_last_legacy_entry_is_removed():
    registry = _removal_registry()
    registry["legacy"]["slice_key"]["allowlist"] = []
    registry["removal_policy"]["tickets"]["#467"]["blocks_release"] = True
    assert not contract_audit.audit_removal_policy(registry)
    findings = contract_audit.audit_removal_policy(registry, for_release=True)
    assert [f.name for f in findings] == ["#467"]
    registry["removal_policy"]["tickets"].clear()
    assert not contract_audit.audit_removal_policy(registry, for_release=True)


def test_v189_compatibility_is_bounded_and_blocks_promotion():
    registry = contract_audit.load_registry()
    entries = [entry for group in ("legacy", "legacy_cli_options")
               for spec in registry[group].values() for entry in spec["allowlist"]
               if entry["remove_in"] == "#513"]
    assert len(entries) <= 38
    assert not {entry.get("path") for entry in registry["legacy"]["slice_key"]["allowlist"]} & {
        "backend/anvil/api/memory.py", "backend/anvil/api/runs.py",
    }
    assert "#467" in registry["removal_policy"]["retired_tickets"]
    assert not contract_audit.audit_removal_policy(registry, current_version="1.89.1")
    assert any(f.name == "#513" for f in contract_audit.audit_removal_policy(
        registry, current_version="1.89.1", for_release=True))
    expired = contract_audit.audit_removal_policy(registry, current_version="1.89.2")
    assert sum("#513 expired" in f.detail for f in expired) == len(entries)
