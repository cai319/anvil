"""Generate module architecture docs and validate the module registry (#485).

``dev/contracts/module_registry.json`` declares each architectural module:

- ``owner`` / ``interface`` / ``invariants`` / ``paths`` / ``description``

Dependencies are *computed from actual Python imports* (eager and lazy) so the
rendered ``docs/ARCHITECTURE.md`` and ``docs/MODULES.md`` cannot silently drift
from the code. ``gen_module_docs.py --check`` verifies both the registry
(including complete source coverage) and the checked-in markdown.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any

try:  # imported as scripts.module_docs (tests) or as a top-level script module
    from . import import_lint
except ImportError:  # pragma: no cover - direct script import
    import import_lint  # type: ignore[no-redef]

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
REGISTRY_PATH = DEV / "contracts" / "module_registry.json"
GENERATE_HINT = "run: cd dev && .venv/bin/python scripts/gen_module_docs.py"
ARCHITECTURE_REL = "docs/ARCHITECTURE.md"
MODULES_REL = "docs/MODULES.md"
_HEADER = (
    "<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->\n"
    "<!-- Source: dev/contracts/module_registry.json + actual Python imports -->\n"
    f"<!-- Regenerate: {GENERATE_HINT} -->\n"
)
_REQUIRED_TEXT_FIELDS = ("id", "title", "owner", "interface", "description")


def load_registry(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else REGISTRY_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _source_roots(root: Path) -> list[tuple[Path, str]]:
    dev = root / "dev"
    roots: list[tuple[Path, str]] = []
    for rel in ("backend", "agentcli"):
        base = dev / rel
        if base.is_dir():
            roots.append((base, rel))
    return roots


def _all_source_files(root: Path) -> list[tuple[Path, Path]]:
    """Return ``(source_root, path)`` for all backend/agentcli Python files."""
    out: list[tuple[Path, Path]] = []
    for base, _ in _source_roots(root):
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            out.append((base, path))
    return out


def _module_name(path: Path, source_root: Path) -> str:
    rel = path.relative_to(source_root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _module_files(registry: dict[str, Any],
                  root: Path) -> tuple[dict[str, list[Path]], list[str]]:
    dev = root / "dev"
    files: dict[str, list[Path]] = {}
    problems: list[str] = []
    for module in registry.get("modules") or []:
        module_id = str(module.get("id") or "")
        collected: list[Path] = []
        for rel in module.get("paths") or []:
            target = dev / rel
            if target.is_file():
                if target.suffix == ".py":
                    collected.append(target)
            elif target.is_dir():
                collected.extend(sorted(target.rglob("*.py")))
            else:
                problems.append(
                    f"module {module_id!r} path does not exist: dev/{rel}")
        files[module_id] = collected
    return files, problems


def validate_registry(registry: dict[str, Any],
                      root: Path | str = ROOT) -> list[str]:
    base = Path(root)
    problems: list[str] = []
    if not isinstance(registry, dict):
        return ["module registry must be a JSON object"]
    if registry.get("version") != 1:
        problems.append("module registry must declare version=1")
    modules = registry.get("modules")
    if not isinstance(modules, list) or not modules:
        return problems + ["module registry must contain a non-empty modules list"]

    seen_ids: set[str] = set()
    for index, module in enumerate(modules):
        where = f"modules[{index}]"
        if not isinstance(module, dict):
            problems.append(f"{where} must be an object")
            continue
        for key in _REQUIRED_TEXT_FIELDS:
            value = module.get(key)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{where} missing {key}")
        module_id = module.get("id")
        if isinstance(module_id, str) and module_id:
            if module_id in seen_ids:
                problems.append(f"{where} duplicate id {module_id!r}")
            seen_ids.add(module_id)
        invariants = module.get("invariants")
        if not isinstance(invariants, list) or not invariants or not all(
                isinstance(item, str) and item.strip() for item in invariants):
            problems.append(f"{where} must list non-empty invariants")
        paths = module.get("paths")
        if not isinstance(paths, list) or not paths or not all(
                isinstance(item, str) and item.strip() for item in paths):
            problems.append(f"{where} must list non-empty paths")

    files, path_problems = _module_files(registry, base)
    problems.extend(path_problems)

    owners: dict[Path, list[str]] = {}
    for module_id, module_paths in files.items():
        if not module_paths:
            problems.append(f"module {module_id!r} owns no Python source files")
        for path in module_paths:
            owners.setdefault(path.resolve(), []).append(module_id)
    for path, module_ids in sorted(owners.items()):
        if len(module_ids) > 1:
            try:
                shown = path.relative_to(base.resolve())
            except ValueError:
                shown = path
            problems.append(
                f"source file assigned to multiple modules ({', '.join(module_ids)}): {shown}")

    for _source_root, path in _all_source_files(base):
        if path.resolve() not in owners:
            try:
                shown = path.relative_to(base.resolve())
            except ValueError:
                shown = path
            problems.append(f"unassigned source file (add it to module_registry.json): {shown}")
    return problems


def compute_dependencies(registry: dict[str, Any],
                         root: Path | str = ROOT) -> dict[str, list[str]]:
    base = Path(root)
    files, _ = _module_files(registry, base)
    file_to_id: dict[Path, str] = {}
    for module_id, module_paths in files.items():
        for path in module_paths:
            file_to_id[path.resolve()] = module_id
    module_ids = [str(module.get("id")) for module in registry.get("modules") or []
                  if module.get("id")]

    source_entries: list[tuple[Path, Path, str]] = []
    known: set[str] = set()
    module_to_id: dict[str, str] = {}
    for base_dir, _rel in _source_roots(base):
        for path in sorted(base_dir.rglob("*.py")):
            resolved = path.resolve()
            module_name = _module_name(path, base_dir)
            known.add(module_name)
            source_entries.append((base_dir, path, module_name))
            module_id = file_to_id.get(resolved)
            if module_id and module_name:
                module_to_id[module_name] = module_id
                # Package prefixes point at their __init__ owner.
                if path.name == "__init__.py":
                    parts = module_name.split(".")
                    for depth in range(1, len(parts) + 1):
                        module_to_id.setdefault(".".join(parts[:depth]), module_id)

    # Ensure parent package names are known so relative imports resolve.
    for module_name in list(module_to_id):
        known.add(module_name)

    deps: dict[str, set[str]] = {module_id: set() for module_id in module_ids}
    for base_dir, path, module_name in source_entries:
        importer_id = file_to_id.get(path.resolve())
        if importer_id is None:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for imp in import_lint._iter_imports(tree, module_name, path, known):
            target = imp.module
            if not (target == "anvil" or target.startswith("anvil.")
                    or target == "anvil_cli" or target.startswith("anvil_cli.")):
                continue
            target_id = module_to_id.get(target)
            if target_id is None:
                candidate = target
                while "." in candidate:
                    candidate = candidate.rsplit(".", 1)[0]
                    target_id = module_to_id.get(candidate)
                    if target_id is not None:
                        break
            if target_id and target_id != importer_id and target_id in deps:
                deps[importer_id].add(target_id)
    return {module_id: sorted(deps[module_id]) for module_id in module_ids}


def _render_summary_table(registry: dict[str, Any], files: dict[str, list[Path]],
                          deps: dict[str, list[str]]) -> list[str]:
    lines = [
        "| Module | Title | Owner | Files | Dependencies |",
        "|---|---|---|---:|---|",
    ]
    for module in registry.get("modules") or []:
        module_id = str(module.get("id") or "")
        dep_text = ", ".join(f"`{dep}`" for dep in deps.get(module_id, [])) or "none"
        lines.append(
            f"| [`{module_id}`](MODULES.md#{module_id}) "
            f"| {module.get('title')} | {module.get('owner')} "
            f"| {len(files.get(module_id, []))} | {dep_text} |"
        )
    return lines


def _render_layering() -> list[str]:
    """Document the import_lint layer boundaries and sanctioned legacy edges."""
    layer_prefixes: dict[int, list[str]] = {}
    for prefix, layer in import_lint.LAYER_BY_PREFIX.items():
        layer_prefixes.setdefault(layer, []).append(prefix)
    lines = [
        "## Layering and import boundaries",
        "",
        "Layers low → high are enforced by `dev/scripts/import_lint.py`: a module may",
        "import only from the same or a lower layer, whether eager or lazy. Unlisted",
        "upward/lazy imports, star imports and bulk package `__init__` imports fail",
        "the drift check.",
        "",
        "| Layer | Name | Module prefixes |",
        "|---:|---|---|",
    ]
    for layer in sorted(layer_prefixes):
        prefixes = " · ".join(
            f"`{prefix}`" for prefix in sorted(layer_prefixes[layer]))
        name = import_lint.LAYER_NAMES.get(layer, f"layer-{layer}")
        lines.append(f"| {layer} | {name} | {prefixes} |")
    overrides = import_lint.LAYER_OVERRIDES
    if overrides:
        override_text = ", ".join(
            f"`{name}` → layer {layer}"
            for name, layer in sorted(overrides.items()))
        lines.extend(["", f"Module overrides: {override_text}."])
    lines.extend([
        "",
        "Sanctioned legacy lazy imports (each must stay narrow; new entries need a",
        "removal plan):",
        "",
    ])
    legacy = import_lint.LEGACY_IMPORTS
    if legacy:
        lines.extend([
            "| Importer | Target | Lazy | Reason |",
            "|---|---|---|---|",
        ])
        for rule in legacy:
            lazy = "yes" if rule.lazy else ("no" if rule.lazy is False else "any")
            lines.append(
                f"| `{rule.importer_prefix}` | `{rule.target_prefix}` | {lazy} "
                f"| {rule.reason} |")
    else:
        lines.append("None.")
    lines.append("")
    return lines


def _render_architecture(registry: dict[str, Any], files: dict[str, list[Path]],
                         deps: dict[str, list[str]]) -> str:
    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        "# Anvil Architecture",
        "",
        "> Generated from `dev/contracts/module_registry.json` and actual Python "
        "imports. Do not edit by hand.",
        "",
        "Related generated docs: [Modules](MODULES.md) · "
        "[Configuration](CONFIG.md) · [API reference](api-reference.md) · "
        "[State machine](state-machine.md)",
        "",
        "## Module map",
        "",
    ]
    lines.extend(_render_summary_table(registry, files, deps))
    lines.append("")
    lines.extend(_render_layering())
    lines.extend([
        "",
        "## Dependency edges",
        "",
        "Dependencies below are direct imports observed in source (eager and lazy),",
        "including the sanctioned legacy lazy imports listed above.",
        "",
        "| Module | Depends on | Depended on by |",
        "|---|---|---|",
    ])
    reverse: dict[str, set[str]] = {module_id: set() for module_id in deps}
    for module_id, targets in deps.items():
        for target in targets:
            reverse.setdefault(target, set()).add(module_id)
    for module in registry.get("modules") or []:
        module_id = str(module.get("id") or "")
        outgoing = ", ".join(f"`{dep}`" for dep in deps.get(module_id, [])) or "none"
        incoming = ", ".join(f"`{dep}`" for dep in sorted(reverse.get(module_id, set()))) or "none"
        lines.append(f"| `{module_id}` | {outgoing} | {incoming} |")
    lines.extend([
        "",
        "## Interfaces and invariants",
        "",
    ])
    for module in registry.get("modules") or []:
        module_id = str(module.get("id") or "")
        lines.extend([
            f"### `{module_id}` — {module.get('title')}",
            "",
            f"- **Owner**: {module.get('owner')}",
            f"- **Interface**: {module.get('interface')}",
            "- **Invariants**:",
        ])
        for invariant in module.get("invariants") or []:
            lines.append(f"  - {invariant}")
        lines.extend([
            f"- **Dependencies**: "
            + (", ".join(f"`{dep}`" for dep in deps.get(module_id, [])) or "none"),
            f"- **Description**: {module.get('description')}",
            "",
        ])
    return "\n".join(lines)


def _render_modules(registry: dict[str, Any], files: dict[str, list[Path]],
                    deps: dict[str, list[str]]) -> str:
    reverse: dict[str, set[str]] = {module_id: set() for module_id in deps}
    for module_id, targets in deps.items():
        for target in targets:
            reverse.setdefault(target, set()).add(module_id)
    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        "# Anvil Module Registry",
        "",
        "> Generated from `dev/contracts/module_registry.json` and actual Python "
        "imports. Do not edit by hand.",
        "",
        "Related generated docs: [Architecture](ARCHITECTURE.md) · "
        "[Configuration](CONFIG.md) · [API reference](api-reference.md) · "
        "[State machine](state-machine.md)",
        "",
        "## Summary",
        "",
    ]
    lines.extend(_render_summary_table(registry, files, deps))
    lines.append("")
    for module in registry.get("modules") or []:
        module_id = str(module.get("id") or "")
        module_paths = [str(rel) for rel in (module.get("paths") or [])]
        lines.extend([
            f"## `{module_id}` — {module.get('title')}",
            "",
            f"- **Owner**: {module.get('owner')}",
            f"- **Interface**: {module.get('interface')}",
            "- **Invariants**:",
        ])
        for invariant in module.get("invariants") or []:
            lines.append(f"  - {invariant}")
        lines.extend([
            "- **Dependencies**: "
            + (", ".join(f"`{dep}`" for dep in deps.get(module_id, [])) or "none"),
            "- **Dependents**: "
            + (", ".join(f"`{dep}`" for dep in sorted(reverse.get(module_id, set()))) or "none"),
            f"- **Source files**: {', '.join(f'`{rel}`' for rel in module_paths)} "
            f"({len(files.get(module_id, []))} Python files)",
            f"- **Description**: {module.get('description')}",
            "",
        ])
    return "\n".join(lines)


def render_documents(registry: dict[str, Any],
                     root: Path | str = ROOT) -> dict[str, str]:
    base = Path(root)
    files, _ = _module_files(registry, base)
    deps = compute_dependencies(registry, base)
    return {
        ARCHITECTURE_REL: _render_architecture(registry, files, deps),
        MODULES_REL: _render_modules(registry, files, deps),
    }


def write_documents(documents: dict[str, str],
                    root: Path | str = ROOT) -> list[Path]:
    base = Path(root)
    written: list[Path] = []
    for rel, content in sorted(documents.items()):
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.rstrip("\n") + "\n", encoding="utf-8")
        written.append(target)
    return written


def check_documents(documents: dict[str, str],
                    root: Path | str = ROOT) -> list[str]:
    base = Path(root)
    problems: list[str] = []
    for rel, content in sorted(documents.items()):
        target = base / rel
        if not target.exists():
            problems.append(f"missing generated doc: {rel}")
            continue
        if target.read_text(encoding="utf-8") != content.rstrip("\n") + "\n":
            problems.append(f"generated doc drift: {rel} (stale; {GENERATE_HINT})")
    return problems


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Generate or drift-check module architecture docs.")
    parser.add_argument("--check", action="store_true",
                        help="verify registry and checked-in docs without writing")
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="repository root")
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH,
                        help="module registry JSON path")
    args = parser.parse_args(argv)

    registry = load_registry(args.registry)
    problems = validate_registry(registry, args.root)
    if problems:
        for problem in problems:
            print(f"module registry error: {problem}", file=sys.stderr)
        return 2
    documents = render_documents(registry, args.root)
    if args.check:
        drift = check_documents(documents, args.root)
        if drift:
            for problem in drift:
                print(problem, file=sys.stderr)
            return 1
        print(f"module docs in sync ({len(documents)} files)")
        return 0
    written = write_documents(documents, args.root)
    for path in written:
        print(f"wrote {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
