#!/usr/bin/env python3
"""Regenerate OpenAPI artifacts and keep the contract digest in sync.

Usage (from the repo root or dev/):
    dev/.venv/bin/python dev/scripts/sync_openapi.py
    dev/.venv/bin/python dev/scripts/sync_openapi.py --check

The script:
1. builds the FastAPI app in a temporary data directory;
2. classifies changes vs the committed baseline (additive passes; unapproved
   breaking fails unless recorded in dev/contracts/openapi_breaking_approvals.json);
3. writes dev/frontend/openapi.json;
4. recomputes the canonical SHA256 used by tests/test_api_models_split.py;
5. updates OPENAPI_SHA256 in place (unless --check);
6. updates dev/contracts/openapi_baseline.json;
7. regenerates dev/frontend/src/api/apiClient.generated.ts (#485);
8. regenerates dev/frontend/src/api/schema.d.ts when node_modules are present.

Generated API reference/module/config docs are refreshed by their own scripts
(gen_api_docs.py, gen_module_docs.py, gen_config_docs.py); see
dev/scripts/check-contracts.sh.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
BACKEND = DEV / "backend"
TEST_FILE = DEV / "tests" / "test_api_models_split.py"
OPENAPI_JSON = DEV / "frontend" / "openapi.json"
FRONTEND = DEV / "frontend"
SCHEMA_TS = FRONTEND / "src" / "api" / "schema.d.ts"
DIGEST_RE = re.compile(r'OPENAPI_SHA256\s*=\s*"([0-9a-f]{64})"')

try:  # pragma: no cover - import style depends on how tests load the script
    from . import gen_api_client, openapi_compat
except ImportError:  # direct script execution
    SCRIPT_DIR = Path(__file__).resolve().parent
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    import gen_api_client  # type: ignore[no-redef]
    import openapi_compat  # type: ignore[no-redef]


def build_spec() -> dict:
    with tempfile.TemporaryDirectory(prefix="anvil-openapi-sync-") as tmp:
        os.environ["ANVIL_DATA_DIR"] = tmp
        os.environ.pop("ANVIL_SQLITE_PATH", None)
        if str(BACKEND) not in sys.path:
            sys.path.insert(0, str(BACKEND))
        from anvil.main import create_app

        app = create_app({
            "db_url": f"sqlite+aiosqlite:///{tmp}/openapi.db",
            "test_auth": True,
        })
        return app.openapi()


def canonical_digest(spec: dict) -> str:
    payload = json.dumps(
        spec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync OpenAPI JSON, contract digest and frontend types.")
    parser.add_argument(
        "--check", action="store_true",
        help="verify the digest without writing files (CI mode)")
    parser.add_argument(
        "--no-types", action="store_true",
        help="skip frontend type/client generation")
    args = parser.parse_args(argv)

    spec = build_spec()
    digest = canonical_digest(spec)
    text = TEST_FILE.read_text(encoding="utf-8")
    match = DIGEST_RE.search(text)
    if match is None:
        print(f"OPENAPI_SHA256 not found in {TEST_FILE}", file=sys.stderr)
        return 2
    current = match.group(1)
    paths = len(spec.get("paths", {}))
    schemas = len(spec.get("components", {}).get("schemas", {}))
    print(f"paths={paths} schemas={schemas}")
    print(f"digest current={current}")
    print(f"digest actual ={digest}")
    if args.check:
        if current != digest:
            print(
                "OpenAPI contract digest is stale. Run: "
                "dev/.venv/bin/python dev/scripts/sync_openapi.py",
                file=sys.stderr)
            return 1
        print("OpenAPI contract digest is up to date.")
        return 0

    # Additive/breaking gate: compare against the committed baseline (or HEAD
    # baseline on a fresh checkout) before updating any artifacts.
    base_spec, base_source = openapi_compat.resolve_base_spec()
    if base_spec is not None:
        changes = openapi_compat.classify_spec_changes(base_spec, spec)
        report = openapi_compat.evaluate_changes(
            changes, openapi_compat.load_approvals())
        print(
            f"openapi compatibility vs {base_source}: "
            f"classification={report['classification']} "
            f"additive={report['additive_count']} "
            f"breaking={report['breaking_count']} "
            f"approved_breaking={report['approved_breaking_count']} "
            f"unapproved_breaking={report['unapproved_breaking_count']}")
        if not report["ok"]:
            for change in report["unapproved_breaking"]:
                print(
                    f"unapproved breaking change [{change.code}] "
                    f"{change.location}: {change.detail} "
                    f"(fingerprint {change.fingerprint})",
                    file=sys.stderr)
            print(
                "Refusing to update OpenAPI artifacts: approve breaking "
                "changes in dev/contracts/openapi_breaking_approvals.json "
                "or make the change additive.",
                file=sys.stderr)
            return 1

    changed = current != digest
    if changed:
        TEST_FILE.write_text(
            DIGEST_RE.sub(f'OPENAPI_SHA256 = "{digest}"', text, count=1),
            encoding="utf-8")
        print(
            f"updated {TEST_FILE.relative_to(ROOT)} and "
            f"{OPENAPI_JSON.relative_to(ROOT)}")
    else:
        print("OpenAPI contract digest is up to date.")
    OPENAPI_JSON.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    baseline_target = openapi_compat.write_baseline(spec)
    print(f"updated {baseline_target.relative_to(ROOT)}")

    if args.no_types:
        print("skipped frontend type/client generation (--no-types)")
    else:
        client_target = gen_api_client.write_generated_client(spec)
        print(f"wrote {client_target.relative_to(ROOT)}")
        types_bin = FRONTEND / "node_modules" / ".bin" / "openapi-typescript"
        if types_bin.exists():
            if changed or not SCHEMA_TS.exists():
                subprocess.run(["npm", "run", "gen:api"], cwd=FRONTEND, check=True)
                print("regenerated dev/frontend/src/api/schema.d.ts")
            else:
                print("dev/frontend/src/api/schema.d.ts unchanged")
        else:
            print("node_modules not found; skipped frontend type generation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
