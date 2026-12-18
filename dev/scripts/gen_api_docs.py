#!/usr/bin/env python3
"""Generate or drift-check the tag-grouped API reference docs (#485).

Usage (from dev/):
    .venv/bin/python scripts/gen_api_docs.py
    .venv/bin/python scripts/gen_api_docs.py --check
    .venv/bin/python scripts/gen_api_docs.py --spec openapi.json --check
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import api_docs  # noqa: E402
import openapi_compat  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate tag-grouped API reference docs from OpenAPI.")
    parser.add_argument("--check", action="store_true",
                        help="verify checked-in docs without writing")
    parser.add_argument("--spec", type=Path, default=None,
                        help="OpenAPI JSON file (default: build live spec)")
    parser.add_argument("--root", type=Path, default=api_docs.ROOT,
                        help="repository root containing docs/")
    parser.add_argument("--metadata", type=Path, default=api_docs.METADATA_PATH,
                        help="API docs metadata registry")
    args = parser.parse_args(argv)

    spec = (json.loads(args.spec.read_text(encoding="utf-8"))
            if args.spec is not None else openapi_compat.build_current_spec())
    metadata = api_docs.load_metadata(args.metadata)
    problems = api_docs.validate_metadata(spec, metadata)
    if problems:
        for problem in problems:
            print(f"api docs metadata error: {problem}", file=sys.stderr)
        return 2

    documents = api_docs.render_documents(spec, metadata)
    if args.check:
        drift = api_docs.check_documents(documents, args.root)
        if drift:
            for problem in drift:
                print(problem, file=sys.stderr)
            return 1
        print(f"API docs in sync ({len(documents)} files)")
        return 0

    written = api_docs.write_documents(documents, args.root)
    for path in written:
        print(f"wrote {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
