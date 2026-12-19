#!/usr/bin/env python3
"""#492: deterministic pytest file sharding for CI matrices.

Partitions ``dev/tests/**/test_*.py`` round-robin over sorted paths so the
same file always lands in the same shard on every machine. Each shard runs
through ``dev/scripts/test.sh`` (which resolves the checkout's venv and
PYTHONPATH).

Usage (from repo root or dev/)::

    python dev/scripts/test_shard.py --shards 4 --shard 2 -- -q
    python dev/scripts/test_shard.py --shards 4 --list
    python dev/scripts/test_shard.py --shards 4 --list-json
    python dev/scripts/test_shard.py --shards 4 --check
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]


def discover_test_files(dev_root: Path = DEV_ROOT) -> list[str]:
    tests_root = dev_root / "tests"
    if not tests_root.is_dir():
        return []
    files: list[str] = []
    for path in tests_root.rglob("test_*.py"):
        if "__pycache__" in path.parts or not path.is_file():
            continue
        files.append(path.relative_to(dev_root).as_posix())
    return sorted(files)


def assign_shards(files: list[str], shards: int) -> list[list[str]]:
    if shards < 1:
        raise ValueError("shards must be >= 1")
    bins: list[list[str]] = [[] for _ in range(shards)]
    for index, path in enumerate(sorted(files)):
        bins[index % shards].append(path)
    return bins


def validate_partition(files: list[str], shards: int) -> list[str]:
    errors: list[str] = []
    bins = assign_shards(files, shards)
    flat = [path for bucket in bins for path in bucket]
    if sorted(flat) != sorted(files):
        errors.append("shard partition does not cover every test file exactly once")
    if len(flat) != len(set(flat)):
        errors.append("duplicate file assigned to multiple shards")
    if len(files) >= shards and any(not bucket for bucket in bins):
        errors.append("empty shard in partition")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic pytest file sharding (#492).")
    parser.add_argument("--shards", type=int, default=4)
    parser.add_argument("--shard", type=int, default=0,
                        help="1-based shard index to run/list")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--list-json", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if args.shards < 1:
        print("test_shard: --shards must be >= 1", file=sys.stderr)
        return 2
    files = discover_test_files()
    bins = assign_shards(files, args.shards)

    if args.check:
        errors = validate_partition(files, args.shards)
        if errors:
            for error in errors:
                print(f"test_shard: {error}", file=sys.stderr)
            return 1
        print(
            f"shard partition ok: {len(files)} files across {args.shards} "
            f"shards ({[len(bucket) for bucket in bins]})")
        return 0

    if args.list_json:
        payload = {
            "shards": args.shards,
            "total_files": len(files),
            "files": files,
            "by_shard": {
                str(index + 1): bucket
                for index, bucket in enumerate(bins)
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.list:
        if args.shard:
            if not 1 <= args.shard <= args.shards:
                print("test_shard: --shard must be between 1 and --shards",
                      file=sys.stderr)
                return 2
            print("\n".join(bins[args.shard - 1]))
            return 0
        for index, bucket in enumerate(bins, start=1):
            print(f"shard {index}/{args.shards}: {len(bucket)} files")
            for path in bucket:
                print(f"  {path}")
        return 0

    if not 1 <= args.shard <= args.shards:
        print("test_shard: --shard must be between 1 and --shards",
              file=sys.stderr)
        return 2

    selected = bins[args.shard - 1]
    if not selected:
        print(f"test_shard: shard {args.shard}/{args.shards} has no files",
              file=sys.stderr)
        return 1
    pytest_args = list(args.pytest_args)
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]
    if not pytest_args:
        pytest_args = ["-q"]
    cmd = [str(DEV_ROOT / "scripts" / "test.sh"), *pytest_args, *selected]
    proc = subprocess.run(cmd, cwd=str(DEV_ROOT))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
