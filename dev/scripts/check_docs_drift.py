#!/usr/bin/env python3
"""Tracked + local documentation drift checks (#493).

Validates the documentation contract that grew out of the v1.8x architecture
work:

* Linked guide defaults and feature-flag count/tables match the typed config registry;
* environment references in tracked docs resolve to registered/removed keys and
  removed switches are only mentioned with an explicit removal notice;
* known stale claims (old defaults / pre-readiness blocked reasons) are gone;
* CLI reference covers every command in the Typer tree and drops legacy flags;
* release/acceptance notes are frozen historical snapshots (marker + digest);
* deprecated design docs carry a historical marker;
* local-only docs (GLOSSARY/ADR/design/superpowers) match the tracked digest
  manifest when present on disk (skipped in clean CI checkouts).

Usage (from repo root or dev/)::

    python dev/scripts/check_docs_drift.py
    python dev/scripts/check_docs_drift.py --json
    python dev/scripts/check_docs_drift.py --freeze

``--freeze`` inserts the frozen marker/banner into new release/acceptance docs
and rebuilds ``dev/contracts/frozen_docs.json``; never run it to edit history
silently — only when a new release note is added.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import config_docs  # noqa: E402
import local_docs  # noqa: E402

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
POLICY_PATH = DEV_ROOT / "contracts" / "docs_policy.json"
FROZEN_SCHEMA_VERSION = 1
_ENV_RE = re.compile(r"\bANVIL_[A-Z0-9_]+\b")


def load_policy(root: Path | str = ROOT,
                path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else Path(root) / "dev" / "contracts" / "docs_policy.json"
    return json.loads(target.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- config registry -------------------------------------------------------


def load_registry(root: Path | str = ROOT) -> dict[str, Any]:
    """Load the typed config registry from ``root`` (fallback: static parse)."""
    base = Path(root)
    typed = config_docs._load_typed_registry(base)
    if typed is not None and hasattr(typed, "ENTRIES"):
        env_entries: dict[str, dict[str, Any]] = {}
        for entry in typed.ENTRIES:
            env = getattr(entry, "env", None)
            if not env:
                continue
            env_entries[env] = {
                "default": entry.default,
                "kind": entry.kind,
                "attr": entry.attr,
            }
        flags: dict[str, dict[str, Any]] = {}
        for entry in typed.feature_entries():
            meta = entry.feature
            if meta is None:
                continue
            flags[meta.key] = {
                "title": meta.title,
                "default": entry.default,
                "env": entry.env,
            }
        removed = {
            item.env: item.migration
            for item in getattr(typed, "REMOVED_ENTRIES", ())
        }
        return {
            "env": env_entries,
            "flags": flags,
            "removed": removed,
            "source": "typed_registry",
        }
    env_entries, flag_rows = config_docs.load_sources(base)
    return {
        "env": {
            row["env"]: {
                "default": row.get("default"),
                "kind": "str",
                "attr": (row.get("attrs") or [""])[0],
            }
            for row in env_entries
        },
        "flags": {
            row["key"]: {
                "title": row["title"],
                "default": None,
                "env": "",
            }
            for row in flag_rows
        },
        "removed": {},
        "source": "static",
    }


# ---- README ----------------------------------------------------------------


def parse_readme_config(text: str, policy: dict[str, Any]) -> list[dict[str, str]]:
    """Parse ``| `ENV`[/`ENV2`] | `default` | ...`` rows from section 4."""
    cfg = policy.get("readme") or {}
    heading = cfg.get("config_heading", "## 4. 配置")
    end_heading = cfg.get("config_end_heading", "### 4.1")
    in_section = False
    rows: list[dict[str, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.startswith(heading):
            in_section = True
            continue
        if in_section and line.startswith(end_heading):
            break
        if not in_section:
            continue
        match = re.match(
            r"^\|\s*`([^`]+)`(?:\s*/\s*`([^`]+)`)?\s*\|\s*`([^`]*)`\s*\|",
            line)
        if not match:
            continue
        envs = [match.group(1)] + ([match.group(2)] if match.group(2) else [])
        rows.append({
            "line": str(lineno),
            "envs": envs,
            "default": match.group(3),
        })
    return rows


def _normalize_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "开", "是"}:
        return True
    if text in {"0", "false", "no", "off", "关", "否"}:
        return False
    return None


def defaults_match(kind: str, readme_value: str, registry_value: Any,
                   aliases: dict[str, Any] | None = None) -> bool:
    if aliases and readme_value in aliases:
        expected = aliases[readme_value]
        if isinstance(expected, (bool, int, float)) or expected is None:
            return expected == registry_value
        return str(expected) == str(registry_value)
    raw = str(readme_value).strip()
    if kind == "bool" or isinstance(registry_value, bool):
        return _normalize_bool(raw) is _normalize_bool(registry_value)
    if kind in {"int", "float"}:
        try:
            return float(raw) == float(registry_value)
        except (TypeError, ValueError):
            return False
    if isinstance(registry_value, (dict, list)):
        try:
            return json.loads(raw) == registry_value
        except (TypeError, json.JSONDecodeError):
            return False
    if registry_value is None:
        return raw in {"", "null", "None", "—", "-"}
    return raw == str(registry_value).strip()


def check_readme_config(root: Path, policy: dict[str, Any],
                        registry: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    readme_path = root / "README.md"
    if not readme_path.is_file():
        return ["README.md missing"]
    reference = (policy.get("readme") or {}).get("reference", "README.md")
    if not (root / reference).is_file():
        return [f"{reference} missing"]
    if reference != "README.md" and f"]({reference})" not in readme_path.read_text(encoding="utf-8"):
        problems.append(f"README.md must link to {reference}")
    text = (root / reference).read_text(encoding="utf-8")
    aliases = policy.get("default_aliases") or {}
    env_entries = registry.get("env") or {}
    for row in parse_readme_config(text, policy):
        for env in row["envs"]:
            entry = env_entries.get(env)
            if entry is None:
                if any(env.startswith(prefix)
                       for prefix in policy.get("env_prefix_allowlist") or ()):
                    continue
                problems.append(
                    f"{reference}:{row['line']} documents unregistered env {env}")
                continue
            if not defaults_match(
                    str(entry.get("kind") or "str"), row["default"],
                    entry.get("default"), aliases.get(env)):
                problems.append(
                    f"{reference}:{row['line']} {env} default "
                    f"{row['default']!r} != registry {entry.get('default')!r}")

    # Feature flag count + table.
    cfg = policy.get("readme") or {}
    count_pattern = cfg.get(
        "feature_count_pattern", r"功能开关共 \*\*(\d+)\s*项\*\*")
    match = re.search(count_pattern, text)
    flags = registry.get("flags") or {}
    if not match:
        problems.append(f"{reference} missing feature-flag count statement")
    elif int(match.group(1)) != len(flags):
        problems.append(
            f"{reference} feature flag count {match.group(1)} != registry {len(flags)}")
    heading = cfg.get("feature_heading", "### 4.1")
    section_start = text.find(heading)
    section_end = text.find("API：`GET /api/v1/features`", section_start)
    section = text[section_start:section_end if section_end >= 0 else None]
    labels = cfg.get("flag_default_labels") or {"开": True, "关": False}
    by_title = {meta["title"]: (key, meta) for key, meta in flags.items()}
    seen_titles: set[str] = set()
    for line in section.splitlines():
        row = re.match(r"^\|\s*([^|`]+?)\s*\|\s*(开|关|true|false|True|False)\s*\|", line)
        if not row:
            continue
        title, label = row.group(1).strip(), row.group(2)
        seen_titles.add(title)
        known = by_title.get(title)
        if known is None:
            problems.append(f"{reference} feature table title not in registry: {title!r}")
            continue
        key, meta = known
        expected = meta.get("default")
        actual = labels.get(label, _normalize_bool(label))
        if _normalize_bool(actual) is not _normalize_bool(expected):
            problems.append(
                f"{reference} feature table {key} ({title}) default {label} "
                f"!= registry {expected}")
    return problems


# ---- env references / removed switches / stale claims ----------------------


def _match_glob_docs(root: Path, patterns: Iterable[str]) -> list[Path]:
    found: dict[str, Path] = {}
    for pattern in patterns:
        for path in root.glob(pattern):
            if path.is_file():
                found[path.relative_to(root).as_posix()] = path
    return [found[key] for key in sorted(found)]


def frozen_doc_paths(root: Path, policy: dict[str, Any]) -> set[str]:
    cfg = policy.get("frozen_docs") or {}
    patterns = cfg.get("patterns") or []
    return {path.relative_to(root).as_posix()
            for path in _match_glob_docs(root, patterns)}


def tracked_doc_files(root: Path, policy: dict[str, Any]) -> list[Path]:
    frozen = frozen_doc_paths(root, policy)
    files: list[Path] = []
    readme = root / "README.md"
    if readme.is_file():
        files.append(readme)
    for path in sorted((root / "docs").glob("*.md")):
        rel = path.relative_to(root).as_posix()
        if rel in frozen:
            continue
        files.append(path)
    return files


def _paragraphs(text: str) -> list[str]:
    return re.split(r"\n\s*\n", text)


def check_env_references(root: Path, policy: dict[str, Any],
                         registry: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    known = set(registry.get("env") or {})
    removed = set(registry.get("removed") or {})
    allow = set(policy.get("env_allowlist") or {})
    prefix_allow = tuple(policy.get("env_prefix_allowlist") or ())
    markers = [str(m).lower()
               for m in policy.get("removed_env_paragraph_markers") or ()]
    for path in tracked_doc_files(root, policy):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        for token in sorted(set(_ENV_RE.findall(text))):
            if token in known or token in allow:
                continue
            if prefix_allow and token.startswith(prefix_allow):
                continue
            if token in removed:
                continue
            problems.append(f"{rel}: unknown env reference {token}")
        for paragraph in _paragraphs(text):
            hits = sorted(
                token for token in set(_ENV_RE.findall(paragraph))
                if token in removed
            )
            if not hits:
                continue
            lower = paragraph.lower()
            if any(marker in lower for marker in markers):
                continue
            lines = text[:text.find(paragraph)].count("\n") + 1
            problems.append(
                f"{rel}:{lines}: removed env described without removal notice: "
                + ", ".join(hits))
    return problems


def check_stale_claims(root: Path, policy: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for claim in policy.get("stale_claims") or []:
        rel = str(claim.get("path") or "")
        pattern = str(claim.get("pattern") or "")
        path = root / rel
        if not pattern or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(pattern, text):
            problems.append(
                f"{rel}: stale claim matched {pattern!r} ({claim.get('reason')})")
    return problems


# ---- CLI docs --------------------------------------------------------------


def cli_command_paths(root: Path) -> list[str]:
    """Return every Typer command path (e.g. ``workflow split-plan``)."""
    backend = root / "dev" / "backend"
    agentcli = root / "dev" / "agentcli"
    for entry in (str(agentcli), str(backend)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    # Drop cached modules from another root so tests can point at fixtures.
    for name in list(sys.modules):
        if name == "anvil_cli" or name.startswith("anvil_cli."):
            sys.modules.pop(name, None)
    import typer.main  # type: ignore
    from anvil_cli.main import app as cli_app  # type: ignore

    command = typer.main.get_command(cli_app)
    paths: list[str] = []

    def walk(node, prefix: str = "") -> None:
        for name, sub in (getattr(node, "commands", {}) or {}).items():
            path = f"{prefix} {name}".strip()
            paths.append(path)
            walk(sub, path)

    walk(command)
    return sorted(paths)


def check_cli_docs(root: Path, policy: dict[str, Any]) -> list[str]:
    cfg = policy.get("cli_docs") or {}
    rel = str(cfg.get("path") or "docs/cli-reference.md")
    path = root / rel
    if not path.is_file():
        return [f"{rel} missing"]
    text = path.read_text(encoding="utf-8")
    problems: list[str] = []
    try:
        paths = cli_command_paths(root)
    except Exception as exc:  # pragma: no cover - environment failure
        return [f"cannot inspect CLI command tree: {exc}"]
    for command_path in paths:
        if command_path in text or f"`{command_path}`" in text:
            continue
        # Top-level commands must be shown as `anvil <name>` (or backticked).
        if " " not in command_path:
            if re.search(rf"\banvil\s+{re.escape(command_path)}\b", text):
                continue
            if f"`{command_path}" in text or f"`anvil {command_path}" in text:
                continue
        problems.append(
            f"{rel}: missing CLI command coverage: anvil {command_path}")
    for pattern in cfg.get("removed_option_patterns") or []:
        for match in re.finditer(pattern, text):
            paragraph_start = text.rfind("\n\n", 0, match.start()) + 2
            paragraph_end = text.find("\n\n", match.end())
            paragraph = text[paragraph_start:paragraph_end if paragraph_end >= 0 else None]
            lower = paragraph.lower()
            if any(marker in lower for marker in (
                    "移除", "removed", "legacy", "删除", "deprecated")):
                continue
            line = text[:match.start()].count("\n") + 1
            problems.append(
                f"{rel}:{line}: legacy CLI option still documented: "
                f"{match.group(0)!r}")
    for option in cfg.get("canonical_options") or []:
        if option not in text:
            problems.append(f"{rel}: canonical CLI option missing: {option}")
    return problems


# ---- frozen / deprecated / local docs --------------------------------------


def frozen_manifest_path(root: Path, policy: dict[str, Any]) -> Path:
    rel = (policy.get("frozen_docs") or {}).get(
        "manifest", "dev/contracts/frozen_docs.json")
    return Path(root) / rel


def _insert_frozen_banner(text: str, marker: str, banner: str) -> str:
    if marker in text[:4000]:
        return text
    lines = text.splitlines()
    block = [f"<!-- {marker} -->", banner, ""]
    if lines and lines[0].startswith("# "):
        return "\n".join([lines[0], "", *block, *lines[1:]]) + (
            "" if text.endswith("\n") else "\n")
    return "\n".join([*block, *lines]) + ("" if text.endswith("\n") else "\n")


def freeze_release_docs(root: Path = ROOT, policy: dict[str, Any] | None = None,
                        *, manifest_path: Path | str | None = None) -> dict[str, Any]:
    """Insert frozen markers/banners and rebuild the frozen digest manifest."""
    base = Path(root)
    policy = policy or load_policy(base)
    cfg = policy.get("frozen_docs") or {}
    marker = str(cfg.get("marker") or "FROZEN-HISTORICAL")
    banner = str(cfg.get("banner") or "")
    docs: dict[str, dict[str, Any]] = {}
    for path in sorted(_match_glob_docs(base, cfg.get("patterns") or [])):
        rel = path.relative_to(base).as_posix()
        text = path.read_text(encoding="utf-8")
        updated = _insert_frozen_banner(text, marker, banner)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
        docs[rel] = {"sha256": _sha256(path), "bytes": path.stat().st_size}
    manifest = {
        "schema_version": FROZEN_SCHEMA_VERSION,
        "ticket": 493,
        "marker": marker,
        "description": (
            "Frozen historical release/acceptance snapshots. Digests must not "
            "change; add new release notes via dev/scripts/check_docs_drift.py --freeze."
        ),
        "docs": docs,
    }
    target = (Path(manifest_path) if manifest_path
              else frozen_manifest_path(base, policy))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return manifest


def check_frozen_docs(root: Path, policy: dict[str, Any]) -> list[str]:
    cfg = policy.get("frozen_docs") or {}
    marker = str(cfg.get("marker") or "FROZEN-HISTORICAL")
    target = frozen_manifest_path(root, policy)
    problems: list[str] = []
    if not target.is_file():
        return [f"missing frozen docs manifest: {target}"]
    try:
        manifest = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"cannot read frozen docs manifest: {exc}"]
    if manifest.get("schema_version") != FROZEN_SCHEMA_VERSION:
        problems.append("frozen docs manifest schema_version mismatch")
    if manifest.get("marker") != marker:
        problems.append(
            f"frozen docs manifest marker {manifest.get('marker')!r} != {marker!r}")
    entries = manifest.get("docs")
    if not isinstance(entries, dict) or not entries:
        return problems + ["frozen docs manifest docs must be a non-empty object"]
    present = {
        path.relative_to(root).as_posix(): path
        for path in _match_glob_docs(root, cfg.get("patterns") or [])
    }
    for rel in sorted(set(entries) - set(present)):
        problems.append(f"frozen docs manifest lists missing file: {rel}")
    for rel in sorted(set(present) - set(entries)):
        problems.append(
            f"release/acceptance doc missing from frozen manifest: {rel} "
            "(run dev/scripts/check_docs_drift.py --freeze)")
    for rel in sorted(set(present) & set(entries)):
        path = present[rel]
        text = path.read_text(encoding="utf-8")
        if marker not in text[:4000]:
            problems.append(f"{rel}: missing frozen marker {marker}")
        entry = entries.get(rel) or {}
        if _sha256(path) != entry.get("sha256") or path.stat().st_size != entry.get("bytes"):
            problems.append(
                f"{rel}: frozen digest drift (historical snapshot was edited)")
    return problems


def check_deprecated_docs(root: Path, policy: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for entry in policy.get("deprecated_docs") or []:
        rel = str(entry.get("path") or "")
        marker = str(entry.get("marker") or "历史")
        path = root / rel
        if not path.is_file():
            problems.append(f"deprecated doc missing: {rel}")
            continue
        text = path.read_text(encoding="utf-8")
        if marker not in text[:2000]:
            problems.append(
                f"{rel}: deprecated doc must be marked historical ({marker!r})")
    return problems


def check_local_docs(root: Path, policy: dict[str, Any]) -> list[str]:
    cfg = policy.get("local_docs") or {}
    manifest = cfg.get("manifest", "dev/contracts/local_docs_digest.json")
    target = root / manifest
    report = local_docs.check(
        root,
        manifest_path=target,
        patterns=cfg.get("patterns") or None)
    if report.get("ok"):
        return []
    # When manifest is tracked but docs are absent, check() still validates
    # schema; path errors are only reported when files exist.
    return list(report.get("errors") or [])


# ---- aggregate -------------------------------------------------------------


def check(root: Path | str = ROOT, *, policy: dict[str, Any] | None = None) -> dict[str, Any]:
    base = Path(root)
    policy = policy or load_policy(base)
    registry = load_registry(base)
    problems: list[str] = []
    problems.extend(check_readme_config(base, policy, registry))
    problems.extend(check_env_references(base, policy, registry))
    problems.extend(check_stale_claims(base, policy))
    problems.extend(check_cli_docs(base, policy))
    problems.extend(check_frozen_docs(base, policy))
    problems.extend(check_deprecated_docs(base, policy))
    problems.extend(check_local_docs(base, policy))
    return {
        "ok": not problems,
        "checked": [
            "readme_defaults", "readme_flags", "env_references",
            "removed_switches", "stale_claims", "cli_docs", "frozen_docs",
            "deprecated_docs", "local_docs_digest",
        ],
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check tracked/local documentation drift (#493).")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--freeze", action="store_true",
                        help="insert frozen banner/marker and rebuild frozen digest manifest")
    args = parser.parse_args(argv)

    if args.freeze:
        manifest = freeze_release_docs(args.root)
        print(
            f"froze {len(manifest['docs'])} release/acceptance docs -> "
            f"{frozen_manifest_path(args.root, load_policy(args.root))}")
        return 0
    report = check(args.root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        if report["ok"]:
            print(
                f"docs drift checks passed ({len(report['checked'])} groups)")
        else:
            for problem in report["problems"]:
                print(f"docs drift: {problem}", file=sys.stderr)
            print(
                f"docs drift failed: {len(report['problems'])} problem(s)",
                file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
