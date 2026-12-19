#!/usr/bin/env python3
"""Local-only docs versioning and digest validation (#493).

Repository policy keeps ``GLOSSARY.md``, ``docs/adr/``, ``docs/design/`` and
``docs/superpowers/`` local-only (gitignored, never published). This tool
records a tracked digest manifest for those files so local edits are explicitly
versioned and drift-checked when the local docs are present on disk.

Usage (from repo root or dev/)::

    python dev/scripts/local_docs.py --write
    python dev/scripts/local_docs.py --check
    python dev/scripts/local_docs.py --check --docs-root /path/to/checkout

In clean CI checkouts (no local docs) ``--check`` validates the manifest
schema/version and reports a skip; when local docs exist it requires an exact
path/digest match. A local checkout can regenerate the tracked manifest with
``--write`` after intentionally updating local docs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
DEFAULT_MANIFEST_REL = "dev/contracts/local_docs_digest.json"
DEFAULT_PATTERNS: tuple[str, ...] = (
    "GLOSSARY.md",
    "docs/adr/**/*.md",
    "docs/design/**/*.md",
    "docs/superpowers/**/*.md",
)
DEFAULT_VERSION = "v1.8x-final"
MANIFEST_SCHEMA_VERSION = 1


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_docs(root: Path | str = ROOT,
                  patterns: tuple[str, ...] | list[str] | None = None
                  ) -> dict[str, Path]:
    """Return ``{posix_relative_path: path}`` for local-only markdown docs."""
    base = Path(root)
    found: dict[str, Path] = {}
    for pattern in patterns or DEFAULT_PATTERNS:
        for path in base.glob(pattern):
            if not path.is_file():
                continue
            rel = path.relative_to(base).as_posix()
            found[rel] = path
    return dict(sorted(found.items()))


def build_manifest(root: Path | str = ROOT,
                   *, version: str = DEFAULT_VERSION,
                   patterns: tuple[str, ...] | list[str] | None = None
                   ) -> dict[str, Any]:
    base = Path(root)
    docs = discover_docs(base, patterns)
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "version": version,
        "description": (
            "Digest manifest for local-only docs (GLOSSARY.md, docs/adr, "
            "docs/design, docs/superpowers). Docs stay untracked by policy; "
            "refresh this manifest with dev/scripts/local_docs.py --write "
            "after an intentional local edit."
        ),
        "roots": list(patterns or DEFAULT_PATTERNS),
        "docs": {
            rel: {"sha256": _sha256(path), "bytes": path.stat().st_size}
            for rel, path in docs.items()
        },
    }


def load_manifest(path: Path | str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_manifest(root: Path | str = ROOT,
                   *, version: str = DEFAULT_VERSION,
                   manifest_path: Path | str | None = None,
                   patterns: tuple[str, ...] | list[str] | None = None
                   ) -> tuple[Path, dict[str, Any]]:
    base = Path(root)
    target = (Path(manifest_path) if manifest_path
              else base / DEFAULT_MANIFEST_REL)
    manifest = build_manifest(base, version=version, patterns=patterns)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target, manifest


def validate_manifest(manifest: Any) -> list[str]:
    problems: list[str] = []
    if not isinstance(manifest, dict):
        return ["local docs manifest must be a JSON object"]
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        problems.append(
            f"local docs manifest schema_version must be {MANIFEST_SCHEMA_VERSION}")
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip():
        problems.append("local docs manifest version must be non-empty")
    docs = manifest.get("docs")
    if not isinstance(docs, dict) or not docs:
        problems.append("local docs manifest docs must be a non-empty object")
        return problems
    for rel, entry in docs.items():
        if not isinstance(entry, dict):
            problems.append(f"local docs entry {rel!r} must be an object")
            continue
        digest = entry.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64 or any(
                ch not in "0123456789abcdef" for ch in digest):
            problems.append(f"local docs entry {rel!r} has invalid sha256")
        size = entry.get("bytes")
        if not isinstance(size, int) or size < 0:
            problems.append(f"local docs entry {rel!r} has invalid bytes")
    return problems


def check(root: Path | str = ROOT,
          *, manifest_path: Path | str | None = None,
          patterns: tuple[str, ...] | list[str] | None = None) -> dict[str, Any]:
    """Validate local docs against the tracked digest manifest.

    Returns ``{"ok", "skipped", "errors", "detail", "checked"}``. When no local
    docs exist (CI/clean checkout) digest comparison is skipped, but manifest
    structure is still validated if present.
    """
    base = Path(root)
    target = (Path(manifest_path) if manifest_path
              else base / DEFAULT_MANIFEST_REL)
    if not target.is_absolute():
        target = base / target
    errors: list[str] = []
    manifest: dict[str, Any] | None = None
    if target.is_file():
        try:
            manifest = load_manifest(target)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"cannot read local docs manifest {target}: {exc}")
        if manifest is not None:
            errors.extend(validate_manifest(manifest))
    else:
        errors.append(
            f"local docs manifest missing: {target} "
            "(run dev/scripts/local_docs.py --write)")

    present = discover_docs(
        base,
        patterns or ((manifest or {}).get("roots")
                     if isinstance((manifest or {}).get("roots"), list)
                     else None))
    if not present:
        return {
            "ok": not errors,
            "skipped": True,
            "errors": errors,
            "detail": "no local-only docs present (digest check skipped)",
            "checked": 0,
        }
    if manifest is None:
        return {
            "ok": False,
            "skipped": False,
            "errors": errors,
            "detail": "local docs present without digest manifest",
            "checked": 0,
        }
    entries = manifest.get("docs") if isinstance(manifest.get("docs"), dict) else {}
    for rel in sorted(set(entries) - set(present)):
        errors.append(f"local docs manifest lists missing file: {rel}")
    for rel in sorted(set(present) - set(entries)):
        errors.append(
            f"local docs file missing from manifest: {rel} "
            "(run dev/scripts/local_docs.py --write)")
    for rel in sorted(set(present) & set(entries)):
        entry = entries.get(rel) or {}
        path = present[rel]
        try:
            digest = _sha256(path)
            size = path.stat().st_size
        except OSError as exc:
            errors.append(f"cannot hash local doc {rel}: {exc}")
            continue
        if entry.get("sha256") != digest or entry.get("bytes") != size:
            errors.append(
                f"local doc digest drift: {rel} (expected {entry.get('sha256')} "
                f"/ {entry.get('bytes')}B, actual {digest} / {size}B; "
                "run dev/scripts/local_docs.py --write after an intentional edit)")
    return {
        "ok": not errors,
        "skipped": False,
        "errors": errors,
        "detail": (
            f"local docs digest match ({len(present)} files)"
            if not errors else f"{len(errors)} local docs drift problem(s)"),
        "checked": len(present),
    }


def draft_markers(root: Path | str = ROOT, *,
                  markers: tuple[str, ...] | list[str] | None = None
                  ) -> list[str]:
    """Report remaining draft/undecided markers in local docs (advisory audit)."""
    needles = tuple(markers or (
        "v1.8x 提案，待定稿",
        "v1.8x 提案，未定稿",
        "未定稿",
        "待定稿",
        "Draft for review",
        "待审核，未实施",
        "Status**：待审核",
    ))
    findings: list[str] = []
    for rel, path in discover_docs(root).items():
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            for needle in needles:
                if needle in line:
                    findings.append(f"{rel}:{lineno}: {needle}")
                    break
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Version and digest-check local-only docs (#493).")
    parser.add_argument("--docs-root", type=Path, default=ROOT,
                        help="root whose local docs are hashed/checked")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="manifest path (default <docs-root>/dev/contracts/local_docs_digest.json)")
    parser.add_argument("--version", default=DEFAULT_VERSION,
                        help="manifest version label written by --write")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true",
                        help="write/refresh the digest manifest")
    action.add_argument("--check", action="store_true",
                        help="validate local docs against the manifest")
    action.add_argument("--draft-markers", action="store_true",
                        help="list remaining draft/undecided markers in local docs")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.write:
        target, manifest = write_manifest(
            args.docs_root, version=args.version, manifest_path=args.manifest)
        payload = {"ok": True, "manifest": str(target),
                   "docs": len(manifest["docs"])}
    elif args.draft_markers:
        findings = draft_markers(args.docs_root)
        payload = {"ok": not findings, "findings": findings}
        if not args.json:
            for item in findings:
                print(item)
            print(f"local docs draft markers: {len(findings)}")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not findings else 1
    else:
        payload = check(args.docs_root, manifest_path=args.manifest)
        if not args.json:
            print(payload["detail"])
            for error in payload["errors"]:
                print(f"error: {error}", file=sys.stderr)
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["ok"] else 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"wrote {payload['manifest']} ({payload['docs']} local docs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
