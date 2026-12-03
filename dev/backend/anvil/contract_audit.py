"""Canonical contract audit for v1.8x.

The registry is the single machine-readable source for canonical names and
legacy/synonym names. This module scans the DB schema, OpenAPI/SSE models,
Typer CLI, and frontend sources for legacy names that are not explicitly
allowlisted as migration/read-only compatibility.

The audit is intentionally conservative: it only flags names listed in the
registry, and an occurrence is allowed only when the registry has an explicit
path/name (or surface/name) entry with a reason. New v1.8x fields are checked
separately with :func:`audit_new_fields`.
"""
from __future__ import annotations

import fnmatch
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEV_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = DEV_ROOT / "contracts" / "canonical_registry.json"
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".sql"}


@dataclass(frozen=True)
class Finding:
    surface: str
    name: str
    path: str | None = None
    line: int | None = None
    replacement: str | None = None
    detail: str | None = None
    allowlisted: bool = False

    def __str__(self) -> str:
        where = self.path or self.surface
        if self.line:
            where = f"{where}:{self.line}"
        suffix = f" -> {self.replacement}" if self.replacement else ""
        return f"{where}: {self.name}{suffix}"


def load_registry(path: Path | str | None = None) -> dict:
    target = Path(path) if path else REGISTRY_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    for key in ("version", "canonical", "legacy", "surfaces"):
        if key not in data:
            raise ValueError(f"canonical registry missing key: {key}")
    return data


def _excluded(rel_path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(rel_path, pat) for pat in patterns)


def _iter_text_files(rel_paths: Iterable[str], registry: dict):
    patterns = registry.get("exclude_globs", [])
    seen: set[Path] = set()
    for rel in rel_paths:
        base = DEV_ROOT / rel
        candidates = [base] if base.is_file() else sorted(base.rglob("*"))
        for path in candidates:
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
                continue
            try:
                rel_path = path.relative_to(DEV_ROOT).as_posix()
            except ValueError:
                continue
            if _excluded(rel_path, patterns) or path in seen:
                continue
            seen.add(path)
            yield rel_path, path


def _legacy_pattern(name: str) -> re.Pattern[str]:
    # Identifier boundary: avoid matching inside longer identifiers.
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def _entry_matches(entry: dict, *, surface: str, name: str,
                   path: str | None, registry: dict) -> bool:
    entry_name = entry.get("name")
    if entry_name and entry_name != name:
        return False
    entry_surface = entry.get("surface")
    if entry_surface and entry_surface != surface:
        return False
    entry_path = entry.get("path")
    if entry_path:
        if path is None:
            return False
        if not (path == entry_path or path.startswith(entry_path.rstrip("/") + "/")):
            return False
    return bool(entry_name or entry_surface or entry_path)


def _is_allowlisted(registry: dict, *, surface: str, name: str,
                    path: str | None = None) -> bool:
    for entry in registry["legacy"].get(name, {}).get("allowlist", []):
        if _entry_matches(entry, surface=surface, name=name, path=path,
                          registry=registry):
            return True
    return False


def _is_text_allowlisted(registry: dict, *, surface: str, name: str,
                         path: str) -> bool:
    """Text scans require an explicit path entry; surface-only entries are for
    non-text surfaces (OpenAPI, SQLite, SSE) and must not allow new source."""
    for entry in registry["legacy"].get(name, {}).get("allowlist", []):
        if not entry.get("path"):
            continue
        if _entry_matches(entry, surface=surface, name=name, path=path,
                          registry=registry):
            return True
    return False


def audit_text_surfaces(registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    findings: list[Finding] = []
    for surface, rel_paths in registry["surfaces"].items():
        for rel_path, path in _iter_text_files(rel_paths, registry):
            text = path.read_text(encoding="utf-8", errors="replace")
            for name, spec in registry["legacy"].items():
                pattern = _legacy_pattern(name)
                for match in pattern.finditer(text):
                    line = text.count("\n", 0, match.start()) + 1
                    findings.append(Finding(
                        surface=surface,
                        name=name,
                        path=rel_path,
                        line=line,
                        replacement=spec.get("replacement"),
                        allowlisted=_is_text_allowlisted(
                            registry, surface=surface, name=name, path=rel_path),
                    ))
    return findings


def _walk_openapi(value, names: set[str]) -> None:
    if isinstance(value, dict):
        props = value.get("properties")
        if isinstance(props, dict):
            names.update(str(key) for key in props)
        # OpenAPI component schema names can also leak legacy names.
        for key, item in value.items():
            if key == "properties" and isinstance(item, dict):
                continue
            _walk_openapi(item, names)
    elif isinstance(value, list):
        for item in value:
            _walk_openapi(item, names)


def audit_openapi(spec: dict, registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    names: set[str] = set()
    _walk_openapi(spec, names)
    findings: list[Finding] = []
    for name in sorted(names):
        if name not in registry["legacy"]:
            continue
        findings.append(Finding(
            surface="openapi",
            name=name,
            replacement=registry["legacy"][name].get("replacement"),
            allowlisted=_is_allowlisted(registry, surface="openapi", name=name),
        ))
    return findings


def audit_db(conn: sqlite3.Connection, registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    tables = [
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")
    ]
    names: set[str] = set(tables)
    for table in tables:
        try:
            names.update(row[1] for row in conn.execute(f"PRAGMA table_info({table!r})"))
        except sqlite3.Error:
            continue
    findings: list[Finding] = []
    for name in sorted(names):
        if name not in registry["legacy"]:
            continue
        findings.append(Finding(
            surface="db",
            name=name,
            replacement=registry["legacy"][name].get("replacement"),
            allowlisted=_is_allowlisted(registry, surface="db", name=name),
        ))
    return findings


def audit_sse(registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    from . import sse_events

    names: set[str] = set()
    for model in (
        sse_events.ConnectedPayload,
        sse_events.TickPayload,
        sse_events.TaskEventPayload,
        sse_events.ProposalEventPayload,
    ):
        names.update(model.model_fields)
    findings: list[Finding] = []
    for name in sorted(names):
        if name not in registry["legacy"]:
            continue
        findings.append(Finding(
            surface="sse",
            name=name,
            replacement=registry["legacy"][name].get("replacement"),
            allowlisted=_is_allowlisted(registry, surface="sse", name=name),
        ))
    return findings


def audit_event_catalog(registry: dict | None = None) -> list[Finding]:
    """Flag legacy names in the published event catalog.

    The catalog is a public contract: payload property names and coordinate
    names must be canonical. Legacy names are only tolerated when the registry
    explicitly allowlists the ``events`` surface for that name.
    """
    registry = registry or load_registry()
    from . import event_catalog

    names: set[str] = set()
    for spec in event_catalog.catalog_document()["events"]:
        names.update(spec["payload_schema"].get("properties", {}))
        names.update(spec.get("required_coordinates", []))
        names.update(spec.get("optional_coordinates", []))
    for spec in event_catalog.catalog_document()["families"]:
        names.update(spec["payload_schema"].get("properties", {}))
        names.update(spec.get("required_coordinates", []))
        names.update(spec.get("optional_coordinates", []))
    findings: list[Finding] = []
    for name in sorted(names):
        if name not in registry["legacy"]:
            continue
        findings.append(Finding(
            surface="events",
            name=name,
            replacement=registry["legacy"][name].get("replacement"),
            allowlisted=_is_allowlisted(
                registry, surface="events", name=name,
                path="backend/anvil/event_catalog.py"),
        ))
    return findings


def _walk_click(command, options: set[str], commands: set[str]) -> None:
    commands.add(getattr(command, "name", "") or "")
    for param in getattr(command, "params", []):
        for opt in getattr(param, "opts", []) or []:
            options.add(str(opt))
    for sub in (getattr(command, "commands", {}) or {}).values():
        _walk_click(sub, options, commands)


def audit_cli(registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    import typer.main

    from anvil_cli.main import app as cli_app

    command = typer.main.get_command(cli_app)
    options: set[str] = set()
    commands: set[str] = set()
    _walk_click(command, options, commands)

    findings: list[Finding] = []
    legacy_options = registry.get("legacy_cli_options", {})
    for opt, spec in legacy_options.items():
        if opt not in options:
            continue
        findings.append(Finding(
            surface="cli",
            name=opt,
            replacement=spec.get("replacement"),
            allowlisted=any(
                _entry_matches(entry, surface="cli", name=opt, path=None,
                               registry=registry)
                for entry in spec.get("allowlist", [])
            ),
        ))
    return findings


def audit_new_fields(names: Iterable[str], *, surface: str = "v1.8x",
                     registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    known = set(registry["canonical"]) | set(registry["legacy"])
    findings: list[Finding] = []
    for name in names:
        if name not in known:
            findings.append(Finding(
                surface=surface,
                name=name,
                detail="not present in canonical registry",
            ))
    return findings


def audit_all(*, app=None, conn: sqlite3.Connection | None = None,
              registry: dict | None = None) -> list[Finding]:
    registry = registry or load_registry()
    findings = audit_text_surfaces(registry)
    findings.extend(audit_sse(registry))
    findings.extend(audit_event_catalog(registry))
    findings.extend(audit_cli(registry))
    if app is not None:
        findings.extend(audit_openapi(app.openapi(), registry))
    if conn is not None:
        findings.extend(audit_db(conn, registry))
    return findings


def unallowlisted(findings: Iterable[Finding]) -> list[Finding]:
    return [finding for finding in findings if not finding.allowlisted]


def format_findings(findings: Iterable[Finding]) -> str:
    return "\n".join(str(finding) for finding in findings)
