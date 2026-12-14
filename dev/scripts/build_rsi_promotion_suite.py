"""Rebuild the frozen promotion suite artifact from real task families.

The source database is copied to a temp location and read there; production
data is never mutated. The checked-in artifact under
``dev/fixtures/rsi_promotion_suite`` is the reviewable output.

Run from dev/:

    .venv/bin/python scripts/build_rsi_promotion_suite.py \
        --db ../data/anvil-v5.db --force
"""
from __future__ import annotations

import argparse
import json

from anvil.services import promotion_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=None,
        help="source Anvil SQLite path (default: ANVIL_SQLITE_PATH)")
    parser.add_argument(
        "--out", default=str(promotion_suite.ARTIFACT_ROOT),
        help="artifact root (default: dev/fixtures/rsi_promotion_suite)")
    parser.add_argument(
        "--force", action="store_true", help="replace an existing artifact")
    args = parser.parse_args(argv)
    result = promotion_suite.build(
        db_path=args.db, out_root=args.out, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("qualified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
