"""Import dependency lint for the Anvil backend (v1.70 P2-3).

The backend is layered. A module may import only from the same layer or a
lower one, whether the import is eager or lazy (inside a function). Lazy
imports are the usual way to hide a layering violation, so they are checked
with the same rule and reported separately.

Layers (low -> high)::

    0 core        config, util, db, schemas, ... (and graph.render)
    1 infra       platform, sandbox, prompts
    2 services    domain services
    3 graph       LangGraph lifecycle
    4 api         FastAPI routers
    5 compose     main, server, scheduler (may import anything)

Checks
------
``layer-violation``            eager import of a higher layer
``lazy-layer-violation``       function-scope import of a higher layer
``star-import``                ``from x import *``
``package-init-bulk-import``   a package ``__init__`` eagerly imports more
                               than ``MAX_INIT_SUBMODULES`` direct submodules

A small, explicit allowlist records legacy lazy imports that cannot be removed
without a larger refactor (each entry carries a reason). New violations fail
the lint.

Run from ``dev/``::

    python -m scripts.import_lint
    python -m pytest tests/test_import_lint.py -q
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path

MAX_INIT_SUBMODULES = 8

# Longest matching prefix wins. Anything else under ``anvil`` is core (0).
LAYER_NAMES: dict[int, str] = {
    0: "core",
    1: "infra",
    2: "services",
    3: "graph",
    4: "api",
    5: "compose",
}
LAYER_BY_PREFIX: dict[str, int] = {
    "anvil": 0,
    "anvil.prompts": 0,
    "anvil.platform": 1,
    "anvil.sandbox": 1,
    "anvil.runtimes": 1,
    "anvil.services": 2,
    "anvil.graph": 3,
    "anvil.api": 4,
    "anvil.main": 5,
    "anvil.server": 5,
    "anvil.scheduler": 5,
    # Phase-domain mixins of the scheduler tick (#191). They are part of the
    # compose layer, exactly like ``anvil.scheduler``.
    "anvil.scheduler_phases": 5,
}

# Module-specific overrides. graph.render is a pure template/constant module
# (prompts + util only); services may reuse it without depending on the graph.
LAYER_OVERRIDES: dict[str, int] = {
    "anvil.graph.render": 0,
}


@dataclass(frozen=True)
class AllowRule:
    importer_prefix: str
    target_prefix: str
    lazy: bool | None
    reason: str


# Legacy edges: keep the lint green while preventing *new* upward imports.
# Each entry must stay narrow (module prefix, not the whole layer).
LEGACY_IMPORTS: tuple[AllowRule, ...] = (
    AllowRule(
        "anvil.platform.sandbox_manager", "anvil.services.sandbox", True,
        "platform oneshot callbacks record sandbox instances; injected at runtime",
    ),
    AllowRule(
        "anvil.sandbox.canary", "anvil.services.runtime", True,
        "canary reads runtime definitions owned by services",
    ),
    AllowRule(
        "anvil.sandbox.canary", "anvil.services.sandbox", True,
        "canary asks the sandbox service for the active backend",
    ),
    AllowRule(
        "anvil.services.context_assembler", "anvil.graph.nodes", True,
        "single-source run classification and protocol helpers live in graph.nodes",
    ),
    AllowRule(
        "anvil.services.delivery_queue", "anvil.graph.nodes", True,
        "#444 delivery-time plan resolution reuses graph prompt/spec helpers; "
        "main injects on_resolve_delivery in production and tests may override",
    ),
    AllowRule(
        "anvil.workflow_payload", "anvil.services.weights", True,
        "weight normalization is delegated to services without importing the package",
    ),
)


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    rule: str
    message: str
    importer: str
    target: str
    lazy: bool


@dataclass(frozen=True)
class _Import:
    module: str
    line: int
    lazy: bool
    star: bool


def _module_name(path: Path, root: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _package_of(module: str, path: Path) -> str:
    """Package used as the base for relative imports."""
    if path.name == "__init__.py":
        return module
    return module.rsplit(".", 1)[0] if "." in module else ""


def _layer(module: str) -> int:
    for prefix in sorted(LAYER_OVERRIDES, key=len, reverse=True):
        if module == prefix or module.startswith(prefix + "."):
            return LAYER_OVERRIDES[prefix]
    for prefix in sorted(LAYER_BY_PREFIX, key=len, reverse=True):
        if module == prefix or module.startswith(prefix + "."):
            return LAYER_BY_PREFIX[prefix]
    return 0


def _is_inside_anvil(module: str) -> bool:
    return module == "anvil" or module.startswith("anvil.")


def _resolve_from(node: ast.ImportFrom, module: str, path: Path,
                  known: set[str]) -> list[tuple[str, str | None]]:
    """Resolve an ImportFrom to ``(target_module, imported_name_or_None)``."""
    if node.level:
        package = _package_of(module, path)
        parts = package.split(".") if package else []
        up = node.level - 1
        if up:
            parts = parts[:-up] if up <= len(parts) else []
        if node.module:
            parts.extend(node.module.split("."))
        base = ".".join(p for p in parts if p)
    else:
        base = node.module or ""
    resolved: list[tuple[str, str | None]] = []
    for alias in node.names:
        if alias.name == "*":
            resolved.append((base, "*"))
            continue
        candidate = f"{base}.{alias.name}" if base else alias.name
        if candidate in known:
            resolved.append((candidate, alias.name))
        else:
            resolved.append((base, alias.name))
    return resolved


def _iter_imports(tree: ast.AST, module: str, path: Path,
                  known: set[str]) -> list[_Import]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    imports: list[_Import] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        lazy = False
        cursor = parents.get(node)
        while cursor is not None:
            if isinstance(cursor, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lazy = True
                break
            cursor = parents.get(cursor)
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(_Import(alias.name, node.lineno, lazy, False))
            continue
        for target, name in _resolve_from(node, module, path, known):
            imports.append(_Import(target, node.lineno, lazy, name == "*"))
    return imports


def _allowed(importer: str, target: str, lazy: bool) -> bool:
    for rule in LEGACY_IMPORTS:
        if not (importer == rule.importer_prefix
                or importer.startswith(rule.importer_prefix + ".")):
            continue
        if not (target == rule.target_prefix
                or target.startswith(rule.target_prefix + ".")):
            continue
        if rule.lazy is None or rule.lazy == lazy:
            return True
    return False


def _init_bulk_imports(tree: ast.AST, module: str, path: Path,
                       known: set[str]) -> list[int]:
    """Lines of eager direct-submodule imports in a package ``__init__``."""
    if path.name != "__init__.py":
        return []
    package = module
    seen: set[str] = set()
    direct: list[int] = []
    for node in tree.body:  # eager only: top-level body
        if not isinstance(node, ast.ImportFrom):
            continue
        for target, _name in _resolve_from(node, module, path, known):
            if target in seen:
                continue
            if target.startswith(package + ".") and \
                    "." not in target[len(package) + 1:]:
                seen.add(target)
                direct.append(node.lineno)
    return direct


def collect_violations(root: Path | None = None) -> list[Violation]:
    """Return all violations under ``root`` (the directory containing ``anvil``)."""
    backend = Path(root) if root is not None else Path(__file__).resolve().parents[1] / "backend"
    files = sorted(backend.rglob("*.py"))
    known = {_module_name(p, backend) for p in files}

    violations: list[Violation] = []
    for path in files:
        module = _module_name(path, backend)
        if not _is_inside_anvil(module):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:  # pragma: no cover - syntax errors fail pytest first
            violations.append(Violation(
                path, exc.lineno or 1, "syntax-error", str(exc),
                module, "", False))
            continue
        importer_layer = _layer(module)
        for imp in _iter_imports(tree, module, path, known):
            if imp.star:
                violations.append(Violation(
                    path, imp.line, "star-import",
                    f"star import from {imp.module}; import names explicitly",
                    module, imp.module, imp.lazy))
                continue
            if not _is_inside_anvil(imp.module):
                continue
            target_layer = _layer(imp.module)
            if target_layer <= importer_layer:
                continue
            if _allowed(module, imp.module, imp.lazy):
                continue
            rule = "lazy-layer-violation" if imp.lazy else "layer-violation"
            violations.append(Violation(
                path, imp.line, rule,
                f"{module} (layer {importer_layer}) imports {imp.module} "
                f"(layer {target_layer})",
                module, imp.module, imp.lazy))

        bulk = _init_bulk_imports(tree, module, path, known)
        if len(bulk) > MAX_INIT_SUBMODULES:
            violations.append(Violation(
                path, bulk[0] if bulk else 1, "package-init-bulk-import",
                f"{module}/__init__.py eagerly imports {len(bulk)} submodules "
                f"(limit {MAX_INIT_SUBMODULES}); use lazy __getattr__ or direct "
                "submodule imports",
                module, module, False))
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=None,
        help="directory containing the anvil package (default: dev/backend)")
    args = parser.parse_args(argv)
    backend = Path(args.root) if args.root else \
        Path(__file__).resolve().parents[1] / "backend"
    violations = collect_violations(backend)
    for v in violations:
        try:
            shown = v.path.relative_to(backend)
        except ValueError:
            shown = v.path
        print(f"{shown}:{v.line}: {v.rule}: {v.message}")
    if violations:
        print(f"import lint failed: {len(violations)} violation(s)")
        return 1
    print("import lint passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
