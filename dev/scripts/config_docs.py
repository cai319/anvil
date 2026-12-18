"""Generate CONFIG.md from config.py + features.py with drift checks (#485).

Environment variables are discovered statically from ``dev/backend/anvil/config.py``
(``_env("ANVIL_...")`` and ``os.environ.get("ANVIL_...")`` calls) so defaults
shown in docs are source defaults, independent of the current process env.
Runtime feature flags are discovered from ``FLAGS`` in
``dev/backend/anvil/services/features.py``.

``dev/contracts/config_registry.json`` supplies owner mapping and display
overrides; ``gen_config_docs.py --check`` verifies registry validity and that
``docs/CONFIG.md`` matches source.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
CONFIG_REL = "backend/anvil/config.py"
FEATURES_REL = "backend/anvil/services/features.py"
REGISTRY_REL = "contracts/config_registry.json"
DOC_REL = "docs/CONFIG.md"
GENERATE_HINT = "run: cd dev && .venv/bin/python scripts/gen_config_docs.py"
_HEADER = (
    "<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->\n"
    "<!-- Source: dev/backend/anvil/config.py + "
    "dev/backend/anvil/services/features.py + dev/contracts/config_registry.json -->\n"
    f"<!-- Regenerate: {GENERATE_HINT} -->\n"
)


def _is_env_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name) and func.id == "_env":
        return True
    if isinstance(func, ast.Attribute) and func.attr == "get":
        value = func.value
        if isinstance(value, ast.Attribute) and value.attr == "environ":
            return True
    return False


def _env_literal(call: ast.Call) -> str | None:
    if not call.args:
        return None
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str) \
            and first.value.startswith("ANVIL_"):
        return first.value
    return None


def _call_default(call: ast.Call) -> str:
    if len(call.args) > 1:
        return ast.unparse(call.args[1])
    return ""


def parse_config_source(source: str) -> list[dict[str, Any]]:
    """Return unique env-var entries discovered in a config module source."""
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    raw_entries: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_env_call(node):
            continue
        env = _env_literal(node)
        if not env:
            continue
        # Function-scoped calls are attributed to the helper function; module
        # level calls to the nearest assignment target.
        enclosing_func: str | None = None
        cursor = parents.get(node)
        while cursor is not None:
            if isinstance(cursor, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing_func = cursor.name
                break
            cursor = parents.get(cursor)
        attr = ""
        if enclosing_func:
            attr = f"{enclosing_func}()"
        else:
            cursor = parents.get(node)
            while cursor is not None:
                if isinstance(cursor, (ast.Assign, ast.AnnAssign)):
                    targets = (cursor.targets if isinstance(cursor, ast.Assign)
                               else [cursor.target])
                    for target in targets:
                        if isinstance(target, ast.Name):
                            attr = target.id
                            break
                    if attr:
                        break
                cursor = parents.get(cursor)
        raw_entries.append({
            "env": env,
            "attr": attr,
            "default": _call_default(node),
            "line": getattr(node, "lineno", 0),
        })

    grouped: dict[str, dict[str, Any]] = {}
    for entry in raw_entries:
        env = entry["env"]
        current = grouped.get(env)
        if current is None:
            current = {
                "env": env,
                "attrs": [],
                "default": entry["default"],
                "sources": [],
            }
            grouped[env] = current
        attr = entry["attr"]
        if attr and attr not in current["attrs"]:
            current["attrs"].append(attr)
        current["sources"].append(entry["line"])
        # Prefer defaults from module-level public attributes over helpers.
        def _priority(value: str) -> tuple[int, int, str]:
            return (1 if value.endswith(")") else 0,
                    1 if value.startswith("_") else 0, value)
        if entry["default"]:
            if not current["default"] or (
                    attr and current["attrs"]
                    and _priority(attr) < _priority(current["attrs"][0])):
                current["default"] = entry["default"]

    entries: list[dict[str, Any]] = []
    for env in sorted(grouped):
        item = grouped[env]
        item["attrs"] = sorted(item["attrs"], key=lambda value: (
            1 if value.endswith(")") else 0,
            1 if value.startswith("_") else 0,
            value,
        ))
        entries.append(item)
    return entries


def _keyword_value(keyword: ast.keyword, source: str | None = None) -> str:
    if isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
        return keyword.value.value
    return ast.unparse(keyword.value)


def parse_feature_flags_source(source: str) -> list[dict[str, str]]:
    """Extract ``FeatureFlag(...)`` entries from features.py source."""
    tree = ast.parse(source)
    flags: list[dict[str, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not any(isinstance(t, ast.Name) and t.id == "FLAGS" for t in targets):
                continue
            value = node.value
            if not isinstance(value, (ast.Tuple, ast.List)):
                continue
            for element in value.elts:
                if not isinstance(element, ast.Call):
                    continue
                func = element.func
                name = func.id if isinstance(func, ast.Name) else (
                    func.attr if isinstance(func, ast.Attribute) else "")
                if name != "FeatureFlag":
                    continue
                fields = {
                    keyword.arg: _keyword_value(keyword)
                    for keyword in element.keywords if keyword.arg
                }
                flags.append({
                    "key": fields.get("key", ""),
                    "attr": fields.get("attr", ""),
                    "title": fields.get("title", ""),
                    "summary": fields.get("summary", ""),
                    "description": fields.get("description", ""),
                    "category": fields.get("category", ""),
                })
    return flags


def _load_typed_registry(root: Path | str = ROOT):
    """Load the #471 typed registry module if present under ``root``."""
    path = Path(root) / "dev" / "backend" / "anvil" / "config_registry.py"
    if not path.exists():
        return None
    name = f"_anvil_config_registry_{abs(hash(str(path.resolve())))}"
    if name in sys.modules:
        return sys.modules[name]
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:  # noqa: BLE001 — fall back to static source parsing
        sys.modules.pop(name, None)
        return None


def _typed_flag_rows(registry_mod) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for entry in registry_mod.feature_entries():
        meta = entry.feature
        if meta is None:
            continue
        rows.append({
            "key": meta.key,
            "attr": entry.attr,
            "title": meta.title,
            "summary": meta.summary,
            "description": meta.description,
            "category": meta.category,
        })
    return rows


def load_sources(root: Path | str = ROOT) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    base = Path(root)
    config_source = (base / "dev" / CONFIG_REL).read_text(encoding="utf-8")
    features_source = (base / "dev" / FEATURES_REL).read_text(encoding="utf-8")
    env_entries = parse_config_source(config_source)
    flags = parse_feature_flags_source(features_source)
    if not flags:
        # #471: features derive from the typed registry instead of a literal
        # FeatureFlag tuple in features.py.
        typed = _load_typed_registry(root)
        if typed is not None and hasattr(typed, "feature_entries"):
            flags = _typed_flag_rows(typed)
    return env_entries, flags


def load_registry(root: Path | str = ROOT,
                  path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else Path(root) / "dev" / REGISTRY_REL
    return json.loads(target.read_text(encoding="utf-8"))


def validate_registry(registry: dict[str, Any],
                      env_entries: list[dict[str, Any]],
                      flags: list[dict[str, str]]) -> list[str]:
    problems: list[str] = []
    if not isinstance(registry, dict):
        return ["config registry must be a JSON object"]
    if registry.get("version") != 1:
        problems.append("config registry must declare version=1")
    if not isinstance(registry.get("default_owner"), str) or not registry["default_owner"].strip():
        problems.append("config registry missing default_owner")
    owner_prefixes = registry.get("owner_prefixes")
    if not isinstance(owner_prefixes, dict) or not owner_prefixes:
        problems.append("config registry must define owner_prefixes")
        owner_prefixes = {}
    for prefix, owner in owner_prefixes.items():
        if not isinstance(prefix, str) or not prefix:
            problems.append("owner_prefixes has an empty prefix")
        if not isinstance(owner, str) or not owner.strip():
            problems.append(f"owner prefix {prefix!r} missing owner")
    env_overrides = registry.get("env_overrides", {})
    if not isinstance(env_overrides, dict):
        problems.append("config registry env_overrides must be an object")
        env_overrides = {}
    display_attrs = registry.get("display_attrs", {})
    if not isinstance(display_attrs, dict):
        problems.append("config registry display_attrs must be an object")
        display_attrs = {}

    env_names = {entry["env"] for entry in env_entries}
    if not env_entries:
        problems.append("no environment variables discovered in config.py")
    for env in sorted(env_overrides):
        if env not in env_names:
            problems.append(f"stale env_overrides entry for unknown env var {env!r}")
        if not isinstance(env_overrides[env], str) or not env_overrides[env].strip():
            problems.append(f"env_overrides[{env!r}] missing owner")
    for env in sorted(display_attrs):
        if env not in env_names:
            problems.append(f"stale display_attrs entry for unknown env var {env!r}")
        if not isinstance(display_attrs[env], str) or not display_attrs[env].strip():
            problems.append(f"display_attrs[{env!r}] missing attr name")

    attrs: set[str] = set()
    for entry in env_entries:
        if not entry.get("attrs"):
            problems.append(f"env var {entry.get('env')!r} has no config attribute")
        attrs.update(entry.get("attrs") or [])

    if not flags:
        problems.append("no feature flags discovered in features.py")
    seen_keys: set[str] = set()
    seen_attrs: set[str] = set()
    for index, flag in enumerate(flags):
        where = f"feature flags[{index}]"
        for key in ("key", "attr", "title", "summary", "description", "category"):
            if not isinstance(flag.get(key), str) or not flag[key].strip():
                problems.append(f"{where} ({flag.get('key')!r}) missing {key}")
        key = flag.get("key", "")
        if key in seen_keys:
            problems.append(f"duplicate feature flag key {key!r}")
        seen_keys.add(key)
        attr = flag.get("attr", "")
        if attr in seen_attrs:
            problems.append(f"duplicate feature flag config attr {attr!r}")
        seen_attrs.add(attr)
        if attr and attr not in attrs:
            problems.append(
                f"feature flag {key!r} attr {attr!r} is not backed by an env-driven "
                "config attribute in config.py")
    return problems


def owner_for(env: str, registry: dict[str, Any]) -> str:
    overrides = registry.get("env_overrides") or {}
    if env in overrides:
        return str(overrides[env])
    prefixes = registry.get("owner_prefixes") or {}
    for prefix in sorted(prefixes, key=len, reverse=True):
        if env.startswith(prefix):
            return str(prefixes[prefix])
    return str(registry.get("default_owner") or "platform")


def _cell(value: Any) -> str:
    text = str(value if value is not None else "")
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    return text or "-"


def _code(value: str) -> str:
    return f"`{value}`" if value else "-"


def _display_attr(env: str, attrs: list[str], registry: dict[str, Any]) -> str:
    override = (registry.get("display_attrs") or {}).get(env)
    if override:
        return str(override)
    return ", ".join(attrs) if attrs else ""


def render_document(env_entries: list[dict[str, Any]],
                    flags: list[dict[str, str]],
                    registry: dict[str, Any]) -> str:
    attr_to_env: dict[str, str] = {}
    for entry in env_entries:
        for attr in entry.get("attrs") or []:
            attr_to_env.setdefault(attr, entry["env"])
        override = (registry.get("display_attrs") or {}).get(entry["env"])
        if override:
            attr_to_env.setdefault(str(override), entry["env"])
    flag_by_attr = {flag["attr"]: flag for flag in flags}

    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        "# Anvil Configuration Reference",
        "",
        "> Generated from `dev/backend/anvil/config.py`, "
        "`dev/backend/anvil/services/features.py` and "
        "`dev/contracts/config_registry.json`. Do not edit by hand.",
        "",
        "Related generated docs: [Architecture](ARCHITECTURE.md) · "
        "[Modules](MODULES.md) · [API reference](api-reference.md)",
        "",
        "## Overview",
        "",
        f"- Environment variables documented: **{len(env_entries)}** "
        "(read from `config.py`).",
        f"- Runtime feature flags registered: **{len(flags)}** "
        "(defined in `services/features.py`).",
        "- Environment defaults below are the source defaults from `config.py`, "
        "not values from the current shell.",
        "- Changing environment variables requires a backend restart. Runtime "
        "feature flags can be toggled through `/api/v1/features`; overrides are "
        "persisted in SQLite `settings` under `feature.<key>` and re-applied at "
        "startup.",
        "- Unknown keys are not part of this registry; a new `_env(\"ANVIL_*\")` "
        "call or feature flag changes this document and fails the drift check "
        "until regenerated.",
        "",
        "## Runtime feature flags",
        "",
        "| Key | Config attr | Env var | Env default | Category | Summary |",
        "|---|---|---|---|---|---|",
    ]
    for flag in flags:
        attr = flag["attr"]
        env = attr_to_env.get(attr, "")
        default = next((entry["default"] for entry in env_entries
                        if entry["env"] == env), "")
        lines.append(
            f"| `{_cell(flag['key'])}` | `{_cell(attr)}` "
            f"| {_code(env)} | {_code(default)} "
            f"| {_cell(flag['category'])} | {_cell(flag['summary'])} |"
        )
    lines.extend(["", "### Feature flag details", ""])
    for flag in flags:
        attr = flag["attr"]
        env = attr_to_env.get(attr, "")
        default = next((entry["default"] for entry in env_entries
                        if entry["env"] == env), "")
        lines.extend([
            f"#### `{flag['key']}` — {flag['title']}",
            "",
            f"- **Config attr**: `{attr}`",
            f"- **Environment variable**: {_code(env)} (default `{default}`)",
            f"- **Category**: {flag['category']}",
            f"- **Summary**: {flag['summary']}",
            f"- **Description**: {flag['description']}",
            "",
        ])

    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in env_entries:
        owner = owner_for(entry["env"], registry)
        grouped.setdefault(owner, []).append(entry)
    lines.extend([
        "## Environment configuration",
        "",
        "| Owner | Variables |",
        "|---|---:|",
    ])
    for owner in sorted(grouped):
        lines.append(f"| `{owner}` | {len(grouped[owner])} |")
    lines.append("")
    for owner in sorted(grouped):
        lines.extend([
            f"### {owner}",
            "",
            "| Env var | Config attr | Env default | Runtime flag |",
            "|---|---|---|---|",
        ])
        for entry in sorted(grouped[owner], key=lambda item: item["env"]):
            env = entry["env"]
            attrs = _display_attr(env, entry.get("attrs") or [], registry)
            default = entry.get("default") or ""
            flag = None
            for attr in entry.get("attrs") or []:
                flag = flag_by_attr.get(attr)
                if flag:
                    break
            flag_text = f"`{flag['key']}`" if flag else "-"
            lines.append(
                f"| `{_cell(env)}` | {_code(_cell(attrs))} "
                f"| {_code(_cell(default))} | {flag_text} |"
            )
        lines.append("")
    lines.extend([
        "## Generated build checks",
        "",
        "```bash",
        "cd dev",
        ".venv/bin/python scripts/gen_config_docs.py --check",
        ".venv/bin/python scripts/gen_module_docs.py --check",
        ".venv/bin/python scripts/gen_api_docs.py --check",
        "```",
        "",
    ])
    return "\n".join(lines)


def render_documents(root: Path | str = ROOT,
                     registry: dict[str, Any] | None = None) -> dict[str, str]:
    # #471: when the typed registry is present it is the single source for
    # CONFIG.md (owner/scope/default/consumer/test, profiles, removed keys).
    typed = _load_typed_registry(root)
    if typed is not None and hasattr(typed, "render_config_doc"):
        return {DOC_REL: typed.render_config_doc()}
    env_entries, flags = load_sources(root)
    registry = registry if registry is not None else load_registry(root)
    return {DOC_REL: render_document(env_entries, flags, registry)}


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
        description="Generate or drift-check CONFIG.md.")
    parser.add_argument("--check", action="store_true",
                        help="verify registry and checked-in docs without writing")
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="repository root")
    parser.add_argument("--registry", type=Path, default=None,
                        help="config registry JSON path")
    args = parser.parse_args(argv)

    env_entries, flags = load_sources(args.root)
    registry = load_registry(args.root, args.registry)
    problems = validate_registry(registry, env_entries, flags)
    if problems:
        for problem in problems:
            print(f"config registry error: {problem}", file=sys.stderr)
        return 2
    documents = render_documents(args.root, registry)
    if args.check:
        drift = check_documents(documents, args.root)
        if drift:
            for problem in drift:
                print(problem, file=sys.stderr)
            return 1
        print(f"CONFIG docs in sync ({len(env_entries)} env vars, {len(flags)} flags)")
        return 0
    written = write_documents(documents, args.root)
    for path in written:
        print(f"wrote {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
