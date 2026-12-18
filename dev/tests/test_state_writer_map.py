"""单写者清单与状态写边界（v1.70 P2-1 / #164）。

这些测试锁定 ``anvil.state_writers`` 的完整性，并用静态扫描保证适配层
（``api/``）与调度器不会绕过服务边界直写核心状态列。
"""
from __future__ import annotations

import importlib
import json
import pathlib
import re

from anvil import state_writers

DEV_ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND_ROOT = DEV_ROOT / "backend" / "anvil"
MANIFEST_PATH = DEV_ROOT / "contracts" / "state_writers.json"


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


def test_runs_has_no_direct_write_exceptions():
    """#183：runs 的状态与非状态写入全部收敛到 services.runs，例外清零。"""
    assert state_writers.DIRECT_WRITE_EXCEPTIONS.get("runs", ()) == ()


_RUN_UPDATE = re.compile(r"UPDATE\s+runs\s+SET\b", re.IGNORECASE)
# ``services/runs.py`` is the sole writer; ``db`` holds one-time migrations.
_RUN_WRITER_ALLOWLIST = ("services/runs.py",)
_RUN_MIGRATION_PREFIXES = (("db",),)


def _direct_run_update_offenders(root: pathlib.Path) -> list[str]:
    """Every direct ``UPDATE runs SET`` outside the run service / migrations."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.as_posix() in _RUN_WRITER_ALLOWLIST:
            continue
        if any(rel.parts[:len(prefix)] == prefix
               for prefix in _RUN_MIGRATION_PREFIXES):
            continue
        text = path.read_text(encoding="utf-8")
        for match in _RUN_UPDATE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{rel.as_posix()}:{line}")
    return offenders


def test_run_status_and_metadata_writes_go_through_runs_service():
    """守卫：api/graph/scheduler 等任何模块直接 ``UPDATE runs`` 都会失败。"""
    offenders = _direct_run_update_offenders(BACKEND_ROOT)
    assert offenders == [], (
        "runs rows must be written through anvil.services.runs helpers "
        "(status via set_status; other intent-named helpers):\n"
        + "\n".join(offenders))


def test_run_update_guard_scanner_is_not_vacuous(tmp_path):
    """证明守卫扫描器确实能发现直写，同时放过服务写者与迁移。"""
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "runs.py").write_text(
        'SQL = "UPDATE runs SET status=? WHERE id=?"\n', encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        'SQL = "UPDATE runs SET slice_key=NULL"\n', encoding="utf-8")
    (tmp_path / "services" / "dispatch.py").write_text(
        'SQL = "UPDATE runs SET wake_note=NULL WHERE id=?"\n', encoding="utf-8")
    (tmp_path / "scheduler.py").write_text(
        'SQL = ("UPDATE runs SET recovery_exhausted=1 "\n'
        '       "WHERE id=?")\n', encoding="utf-8")
    assert _direct_run_update_offenders(tmp_path) == [
        "scheduler.py:1", "services/dispatch.py:1",
    ]


def test_workflow_tables_have_no_direct_write_exceptions():
    """#184：workflows / workflow_steps 的写入全部收敛到 workflow_state 服务。"""
    for table in ("workflows", "workflow_steps"):
        assert state_writers.DIRECT_WRITE_EXCEPTIONS.get(table, ()) == ()


_WORKFLOW_UPDATE = re.compile(
    r"UPDATE\s+(?P<table>workflows|workflow_steps)\b", re.IGNORECASE)
# ``services/workflow_state.py`` is the sole writer; ``db`` holds one-time
# migrations and the legacy bootstrap in ``db/schema.py``.
_WORKFLOW_WRITER_ALLOWLIST = ("services/workflow_state.py",)
_WORKFLOW_MIGRATION_PREFIXES = (("db",),)


def _direct_workflow_update_offenders(root: pathlib.Path) -> list[str]:
    """Every direct ``UPDATE workflows|workflow_steps`` outside the state service."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.as_posix() in _WORKFLOW_WRITER_ALLOWLIST:
            continue
        if any(rel.parts[:len(prefix)] == prefix
               for prefix in _WORKFLOW_MIGRATION_PREFIXES):
            continue
        text = path.read_text(encoding="utf-8")
        for match in _WORKFLOW_UPDATE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{rel.as_posix()}:{line}: UPDATE {match.group('table')}")
    return offenders


def test_workflow_state_writes_go_through_workflow_state_service():
    """守卫：api/scheduler/services 任何模块直写这两张表都会失败。"""
    offenders = _direct_workflow_update_offenders(BACKEND_ROOT)
    assert offenders == [], (
        "workflows/workflow_steps rows must be written through "
        "anvil.services.workflow_state transition/metadata helpers:\n"
        + "\n".join(offenders))


def test_workflow_update_guard_scanner_is_not_vacuous(tmp_path):
    """证明守卫扫描器能发现直写，同时放过状态服务与 DB 迁移。"""
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "workflow_state.py").write_text(
        'SQL = "UPDATE workflow_steps SET status=? WHERE workflow_id=?"\n',
        encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        'SQL = "UPDATE workflows SET status=\'terminated\'"\n', encoding="utf-8")
    (tmp_path / "db" / "schema.py").write_text(
        'SQL = "UPDATE workflows SET status=\'terminated\'"\n', encoding="utf-8")
    (tmp_path / "services" / "reviews.py").write_text(
        'SQL = "UPDATE workflow_steps SET packet_id=? WHERE step_id=?"\n',
        encoding="utf-8")
    (tmp_path / "scheduler.py").write_text(
        'SQL = ("UPDATE workflow_steps SET status=\'pending\' "\n'
        '       "WHERE workflow_id=?")\n', encoding="utf-8")
    (tmp_path / "services" / "workflow_review.py").write_text(
        'SQL = "UPDATE workflows SET status=\'done\' WHERE id=?"\n',
        encoding="utf-8")
    assert _direct_workflow_update_offenders(tmp_path) == [
        "scheduler.py:1: UPDATE workflow_steps",
        "services/reviews.py:1: UPDATE workflow_steps",
        "services/workflow_review.py:1: UPDATE workflows",
    ]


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
    """scheduler 不得直写 task/workflow/step/run 状态；复位统一走服务边界。"""
    text = (BACKEND_ROOT / "scheduler.py").read_text(encoding="utf-8")
    offenders = []
    for match in _UPDATE.finditer(text):
        table = match.group("table")
        segment = text[match.end(): match.end() + 700]
        if table in ("tasks", "workflows", "workflow_steps", "runs") \
                and _writes_status(segment):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"scheduler.py:{line}: UPDATE {table} ... status=")
    assert offenders == [], (
        "scheduler must use services.tasks.transition_task / "
        "services.runs.set_status / services.workflow writers:\n"
        + "\n".join(offenders))


# ---------------------------------------------------------------------------
# #237: checked-in manifest + generic second-writer guard
# ---------------------------------------------------------------------------

def _normalize(value):
    """Tuples become lists so the Python constant and JSON artifact compare."""
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def test_checked_in_json_manifest_matches_python_source():
    """``contracts/state_writers.json`` is the checked-in, machine-readable copy."""
    assert MANIFEST_PATH.exists(), f"missing writer manifest {MANIFEST_PATH}"
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["required_state_tables"] == list(
        state_writers.REQUIRED_STATE_TABLES)
    assert _normalize(data["writers"]) == _normalize(
        state_writers.STATE_TABLE_WRITERS)
    assert _normalize(data["direct_write_exceptions"]) == _normalize(
        state_writers.DIRECT_WRITE_EXCEPTIONS)
    assert _normalize(data["adapter_forbidden_writes"]) == _normalize(
        state_writers.ADAPTER_FORBIDDEN_WRITES)


def _runtime_module(rel: pathlib.Path) -> str:
    parts = rel.with_suffix("").parts
    return "anvil." + ".".join(parts)


_STATE_UPDATE = re.compile(
    r"UPDATE\s+(?P<table>[a-z_][a-z0-9_]*)\b", re.IGNORECASE)


def _state_stmt_offenders(root: pathlib.Path) -> list[str]:
    """Direct UPDATEs of a declared state column outside the canonical module.

    ``db/`` is exempt: migrations/bootstrap/backfill are not runtime writers.
    """
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[:1] == ("db",):
            continue
        module = _runtime_module(rel)
        text = path.read_text(encoding="utf-8")
        for match in _STATE_UPDATE.finditer(text):
            entry = state_writers.STATE_TABLE_WRITERS.get(match.group("table"))
            columns = tuple((entry or {}).get("state_columns") or ())
            if not columns:
                continue
            segment = text[match.end(): match.end() + 900]
            lower = segment.lower()
            set_idx = lower.find("set")
            if set_idx < 0:
                continue
            where_idx = lower.find("where", set_idx)
            clause = segment[set_idx: where_idx if where_idx >= 0 else len(segment)]
            if not any(re.search(rf"\b{column}\s*=", clause, re.IGNORECASE)
                       for column in columns):
                continue
            if module not in tuple(entry.get("modules") or ()):
                line = text[: match.start()].count("\n") + 1
                offenders.append(
                    f"{rel.as_posix()}:{line}: UPDATE {match.group('table')} "
                    f"writes {columns} (canonical module {entry.get('modules')})")
    return offenders


def test_every_state_column_has_exactly_one_runtime_writer_module():
    """A second module that updates a declared state column fails this test."""
    offenders = _state_stmt_offenders(BACKEND_ROOT)
    assert offenders == [], (
        "each state column must be written by its canonical module only:\n"
        + "\n".join(offenders))


def test_state_column_guard_scanner_is_not_vacuous(tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "cycle_split_plan.py").write_text(
        "SQL = \"UPDATE cycle_split_plans SET state='published' WHERE plan_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "other.py").write_text(
        "SQL = \"UPDATE cycle_split_plans SET state='published' WHERE plan_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "metadata.py").write_text(
        "SQL = \"UPDATE cycle_split_plans SET published_at=? WHERE plan_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        "SQL = \"UPDATE cycle_split_plans SET state='published'\"\n",
        encoding="utf-8")
    offenders = _state_stmt_offenders(tmp_path)
    assert offenders == [
        "services/other.py:1: UPDATE cycle_split_plans writes "
        "('state',) (canonical module ('anvil.services.cycle_split_plan',))"]


_TASK_UPDATE = re.compile(r"UPDATE\s+tasks\b", re.IGNORECASE)
_TASK_WRITER_MODULES = ("services/tasks/transition.py",)


def _direct_task_write_offenders(root: pathlib.Path) -> list[str]:
    """Every runtime ``UPDATE tasks`` outside the canonical task writer."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[:1] == ("db",):
            continue
        if rel.as_posix() in _TASK_WRITER_MODULES:
            continue
        text = path.read_text(encoding="utf-8")
        for match in _TASK_UPDATE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{rel.as_posix()}:{line}")
    return offenders


def test_task_rows_are_only_written_by_the_canonical_task_writer():
    """#237: all direct ``UPDATE tasks`` calls consolidated behind transition.py."""
    offenders = _direct_task_write_offenders(BACKEND_ROOT)
    assert offenders == [], (
        "tasks rows must be written through "
        "anvil.services.tasks.transition (transition_task / update_task_fields):\n"
        + "\n".join(offenders))


def test_task_write_guard_scanner_is_not_vacuous(tmp_path):
    (tmp_path / "services" / "tasks").mkdir(parents=True)
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "tasks" / "transition.py").write_text(
        "SQL = \"UPDATE tasks SET status=? WHERE id=?\"\n", encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        "SQL = \"UPDATE tasks SET status='closed'\"\n", encoding="utf-8")
    (tmp_path / "services" / "clarification.py").write_text(
        "SQL = \"UPDATE tasks SET planner=? WHERE id=?\"\n", encoding="utf-8")
    assert _direct_task_write_offenders(tmp_path) == [
        "services/clarification.py:1"]


def test_v187_performance_state_families_and_retention_exceptions_are_registered():
    """#444/#451/#452/#453 families declare writers; retention is explicit."""
    for table in ("run_deliveries", "background_jobs",
                  "lesson_consolidation_shadow"):
        assert table in state_writers.REQUIRED_STATE_TABLES, table
        entry = state_writers.STATE_TABLE_WRITERS[table]
        assert entry.get("writer"), table
        assert entry.get("guard"), table
        assert entry.get("tests"), table
        assert _resolve(str(entry["writer"])) is not None, table
    for table in ("events", "audit", "leases", "run_deliveries",
                  "background_jobs"):
        assert ("anvil.services.history_retention"
                in state_writers.DIRECT_WRITE_EXCEPTIONS.get(table, ())), table
    assert ("anvil.scheduler_dirty"
            in state_writers.DIRECT_WRITE_EXCEPTIONS.get("settings", ()))
    assert state_writers.STATE_TABLE_WRITERS["events"]["writer"] == (
        "anvil.services.ledger")


def test_status_table_guard_scanner_catches_second_writer_for_new_family(
        tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "background_jobs.py").write_text(
        "SQL = \"UPDATE background_jobs SET status='succeeded' WHERE id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "other.py").write_text(
        "SQL = \"UPDATE background_jobs SET status='failed' WHERE id=?\"\n",
        encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        "SQL = \"UPDATE background_jobs SET status='queued'\"\n",
        encoding="utf-8")
    assert _state_stmt_offenders(tmp_path) == [
        "services/other.py:1: UPDATE background_jobs writes ('status',) "
        "(canonical module ('anvil.services.background_jobs',))"]


def test_v188_rework_observability_columns_and_loop_items_are_registered():
    for table in ("workflow_slices", "workflow_steps"):
        entry = state_writers.STATE_TABLE_WRITERS[table]
        for column in ("last_cause", "rework_round", "ever_done"):
            assert column in entry["columns"], (table, column)
            assert column in entry["state_columns"], (table, column)
        assert "tests/test_rework_observability.py" in entry["tests"], table
    assert "loop_items" in state_writers.REQUIRED_STATE_TABLES
    entry = state_writers.STATE_TABLE_WRITERS["loop_items"]
    assert entry["writer"] == (
        "anvil.services.cycle_split_plan.ensure_loop_item")
    assert _resolve(str(entry["writer"])) is not None
    assert entry["guard"] and entry["tests"]
    assert state_writers.STATE_TABLE_WRITERS["settings"]["writer"] == (
        "anvil.db.set_setting")
    assert _resolve("anvil.db.set_setting") is not None


def test_rework_observability_and_loop_items_guard_catches_second_writer(
        tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "workflow_state.py").write_text(
        "SQL = \"UPDATE workflow_slices SET ever_done=1 WHERE slice_id=?\"\n"
        "SQL2 = \"UPDATE workflow_steps SET last_cause='x' WHERE step_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "cycle_split_plan.py").write_text(
        "SQL = \"UPDATE cycle_split_plans SET state='published' WHERE plan_id=?\"\n"
        "SQL2 = \"UPDATE loop_items SET status='done' WHERE loop_item_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "other.py").write_text(
        "SQL = \"UPDATE workflow_slices SET ever_done=1 WHERE slice_id=?\"\n"
        "SQL2 = \"UPDATE workflow_steps SET rework_round=2 WHERE step_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "other_loop.py").write_text(
        "SQL = \"UPDATE loop_items SET status='done' WHERE loop_item_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        "SQL = \"UPDATE workflow_slices SET ever_done=1\"\n"
        "SQL2 = \"UPDATE loop_items SET status='done'\"\n",
        encoding="utf-8")
    assert _state_stmt_offenders(tmp_path) == [
        "services/other.py:1: UPDATE workflow_slices writes "
        "('status', 'last_cause', 'rework_round', 'ever_done') "
        "(canonical module ('anvil.services.workflow_state',))",
        "services/other.py:2: UPDATE workflow_steps writes "
        "('status', 'last_cause', 'rework_round', 'ever_done') "
        "(canonical module ('anvil.services.workflow_state',))",
        "services/other_loop.py:1: UPDATE loop_items writes ('status',) "
        "(canonical module ('anvil.services.cycle_split_plan',))",
    ]


_QUESTION_RECORD_DELETE = re.compile(
    r"DELETE\s+FROM\s+clarification_question_records\b", re.IGNORECASE)


def _question_record_delete_offenders(root: pathlib.Path) -> list[str]:
    """Hard-task-delete cleanup of question lifecycle rows has one owner."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.as_posix() == "services/brief_session.py":
            continue
        if rel.parts[:1] == ("db",):
            continue
        text = path.read_text(encoding="utf-8")
        for match in _QUESTION_RECORD_DELETE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{rel.as_posix()}:{line}")
    return offenders


def test_question_record_deletes_only_go_through_brief_session():
    offenders = _question_record_delete_offenders(BACKEND_ROOT)
    assert offenders == [], (
        "clarification_question_records is owned by "
        "anvil.services.brief_session (delete_for_task):\n" + "\n".join(offenders))


def test_question_record_delete_guard_scanner_is_not_vacuous(tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "services" / "brief_session.py").write_text(
        "SQL = \"DELETE FROM clarification_question_records WHERE task_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "services" / "clarification_ledger.py").write_text(
        "SQL = \"DELETE FROM clarification_question_records WHERE task_id=?\"\n",
        encoding="utf-8")
    (tmp_path / "db" / "migrations.py").write_text(
        "SQL = \"DELETE FROM clarification_question_records\"\n",
        encoding="utf-8")
    assert _question_record_delete_offenders(tmp_path) == [
        "services/clarification_ledger.py:1"]
