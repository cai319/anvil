"""Install the checked-in qualified promotion suite (idempotent).

Copies the frozen artifact into ``ROLE_EVAL_DIR/suites/real-tasks-v1`` and
verifies its digest/qualification through the same seam the evaluator uses.
An installed suite with a different digest is rejected unless ``--force`` is
passed.

Run from dev/:

    .venv/bin/python scripts/seed_rsi_promotion_suite.py
"""
from __future__ import annotations

import argparse
import json

from anvil.services import promotion_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--eval-dir", default=None,
        help="role-eval directory (default: ANVIL_ROLE_EVAL_DIR)")
    parser.add_argument(
        "--artifact", default=str(promotion_suite.ARTIFACT_ROOT),
        help="frozen artifact root")
    parser.add_argument(
        "--force", action="store_true",
        help="replace an installed suite with a different digest")
    args = parser.parse_args(argv)
    result = promotion_suite.install(
        force=args.force, eval_dir=args.eval_dir,
        artifact_root=args.artifact)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("qualified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
