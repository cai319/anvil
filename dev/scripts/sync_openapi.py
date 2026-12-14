#!/usr/bin/env python3
"""Regenerate OpenAPI artifacts and keep the contract digest in sync.

Usage (from the repo root or dev/):
    dev/.venv/bin/python dev/scripts/sync_openapi.py
    dev/.venv/bin/python dev/scripts/sync_openapi.py --check

The script:
1. builds the FastAPI app in a temporary data directory;
2. writes dev/frontend/openapi.json;
3. recomputes the canonical SHA256 used by tests/test_api_models_split.py;
4. updates OPENAPI_SHA256 in place (unless --check);
5. regenerates dev/frontend/src/api/schema.d.ts when node_modules are present.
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
DIGEST_RE = re.compile(r'OPENAPI_SHA256\s*=\s*"([0-9a-f]{64})"')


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
        help="skip frontend type generation")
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
    if current == digest:
        print("OpenAPI contract digest is up to date.")
        return 0
    if args.check:
        print(
            "OpenAPI contract digest is stale. Run: "
            "dev/.venv/bin/python dev/scripts/sync_openapi.py",
            file=sys.stderr)
        return 1

    TEST_FILE.write_text(
        DIGEST_RE.sub(f'OPENAPI_SHA256 = "{digest}"', text, count=1),
        encoding="utf-8")
    OPENAPI_JSON.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(
        f"updated {TEST_FILE.relative_to(ROOT)} and "
        f"{OPENAPI_JSON.relative_to(ROOT)}")

    types_bin = FRONTEND / "node_modules" / ".bin" / "openapi-typescript"
    if args.no_types:
        print("skipped frontend type generation (--no-types)")
    elif types_bin.exists():
        subprocess.run(["npm", "run", "gen:api"], cwd=FRONTEND, check=True)
        print("regenerated dev/frontend/src/api/schema.d.ts")
    else:
        print("node_modules not found; skipped frontend type generation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
