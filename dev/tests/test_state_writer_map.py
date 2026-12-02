"""单写者清单与状态写边界（v1.70 P2-1 / #164）。

这些测试锁定 ``anvil.state_writers`` 的完整性，并用静态扫描保证适配层
（``api/``）与调度器不会绕过服务边界直写核心状态列。
"""
from __future__ import annotations

import importlib
import pathlib
import re

from anvil import state_writers

DEV_ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND_ROOT = DEV_ROOT / "backend" / "anvil"


def _resolve(dotted: str):
    """Import ``module.attr``; fall back to the longest importable module."""
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        mod_name = ".".join(parts[:end])
        try:
            module = importlib.import_module(mod_name)
        except ImportError:
            continue
        obj = module
        for attr in parts[end:]:
            obj = getattr(obj, attr)
        return obj
    raise AssertionError(f"cannot import writer target {dotted!r}")


def test_every_required_state_table_declares_a_writer():
    assert state_writers.missing_tables() == [], (
        "state tables without a declared writer: "
        f"{state_writers.missing_tables()}")


def test_writer_entries_are_complete_and_targets_importable():
    for table, entry in state_writers.STATE_TABLE_WRITERS.items():
        assert entry.get("writer"), f"{table}: missing writer"
        assert entry.get("fact"), f"{table}: missing fact"
        assert entry.get("guard"), f"{table}: missing guard"
        tests = entry.get("tests") or ()
        assert tests, f"{table}: missing invariant test reference"
        for ref in tests:
            assert (DEV_ROOT / ref).exists(), f"{table}: missing test file {ref}"
        # Writer target must resolve (module or module.attr).
        assert _resolve(str(entry["writer"])) is not None


def test_direct_write_exceptions_reference_existing_modules():
    for table, modules in state_writers.DIRECT_WRITE_EXCEPTIONS.items():
        assert table in state_writers.STATE_TABLE_WRITERS, table
        for dotted in modules:
            assert _resolve(dotted) is not None, f"{table}: bad module {dotted}"


_UPDATE = re.compile(
    r"UPDATE\s+(?P<table>tasks|workflows|workflow_steps|runs)\b",
    re.IGNORECASE,
)


def _writes_status(segment: str) -> bool:
    """True when ``segment`` assigns ``status`` inside its SET clause.

    ``segment`` starts right after the table name. We only inspect text between
    ``SET`` and the following ``WHERE`` so that ``WHERE ... status='suspended'``
    guards are not mistaken for status writes.
    """
    lower = segment.lower()
    set_idx = lower.find("set")
    if set_idx < 0:
        return False
    where_idx = lower.find("where", set_idx)
    set_clause = segment[set_idx: where_idx if where_idx >= 0 else len(segment)]
    return re.search(r"\bstatus\s*=", set_clause, re.IGNORECASE) is not None


def _status_update_offenders(root: pathlib.Path) -> list[str]:
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in _UPDATE.finditer(text):
            segment = text[match.end(): match.end() + 700]
            if not _writes_status(segment):
                continue
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{path.relative_to(BACKEND_ROOT)}:{line}: "
                             f"UPDATE {match.group('table')} ... status=")
    return offenders


def test_api_adapters_never_write_lifecycle_status_directly():
    """API 适配层只经服务边界；不能在路由里直接 UPDATE 核心状态列。"""
    offenders = _status_update_offenders(BACKEND_ROOT / "api")
    assert offenders == [], (
        "API adapters must call owning services (services.tasks/runs/workflow) "
        "instead of writing lifecycle status directly:\n" + "\n".join(offenders))


def test_scheduler_does_not_write_task_workflow_or_run_status_directly():
    """scheduler 可重置 workflow_steps（已登记例外），但不得直写 task/workflow/run 状态。"""
    text = (BACKEND_ROOT / "scheduler.py").read_text(encoding="utf-8")
    offenders = []
    for match in _UPDATE.finditer(text):
        table = match.group("table")
        segment = text[match.end(): match.end() + 700]
        if table in ("tasks", "workflows", "runs") and _writes_status(segment):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"scheduler.py:{line}: UPDATE {table} ... status=")
    assert offenders == [], (
        "scheduler must use services.tasks.transition_task / "
        "services.runs.set_status / services.workflow writers:\n"
        + "\n".join(offenders))
