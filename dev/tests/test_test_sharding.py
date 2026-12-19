"""#492: deterministic test sharding for the backend CI matrix."""
from __future__ import annotations

import json
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts import test_shard  # noqa: E402


def test_discovered_test_files_include_top_level_and_nested_suites():
    files = test_shard.discover_test_files()
    assert files
    assert files == sorted(files)
    assert "tests/test_tokens.py" in files
    assert "tests/runtime_model/test_random_interleavings.py" in files
    assert "tests/api/test_inbox.py" in files or any(
        path.startswith("tests/api/") for path in files)
    assert all(not path.startswith("/") for path in files)
    assert all("node_modules" not in path for path in files)


def test_assignment_partitions_every_file_exactly_once():
    files = test_shard.discover_test_files()
    for shard_count in (1, 2, 4, 7):
        bins = test_shard.assign_shards(files, shard_count)
        assert len(bins) == shard_count
        combined = [path for bucket in bins for path in bucket]
        assert sorted(combined) == files
        assert len(combined) == len(set(combined))
        sizes = [len(bucket) for bucket in bins]
        assert max(sizes) - min(sizes) <= 1, sizes


def test_assignment_is_stable_and_ignores_input_order():
    files = test_shard.discover_test_files()
    first = test_shard.assign_shards(files, 4)
    second = test_shard.assign_shards(list(reversed(files)), 4)
    assert first == second
    assert first == test_shard.assign_shards(files, 4)


def test_invalid_shard_arguments_are_rejected(capsys):
    assert test_shard.main(["--shards", "4", "--shard", "0"]) == 2
    assert test_shard.main(["--shards", "4", "--shard", "5"]) == 2
    assert test_shard.main(["--shards", "0", "--shard", "1"]) == 2
    err = capsys.readouterr().err
    assert "shard" in err.lower()


def test_cli_list_json_and_check(capsys):
    assert test_shard.main(["--list-json", "--shards", "4"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["shards"] == 4
    assert set(payload["by_shard"]) == {"1", "2", "3", "4"}
    all_listed = [
        path for bucket in payload["by_shard"].values() for path in bucket]
    assert sorted(all_listed) == test_shard.discover_test_files()

    assert test_shard.main(["--check", "--shards", "4"]) == 0
    out = capsys.readouterr().out
    assert "shard partition ok" in out
