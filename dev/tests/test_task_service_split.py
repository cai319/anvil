"""#190: task service is split by responsibility behind the old import path.

The split is structural: behaviour and the public ``anvil.services.tasks``
surface must not change. These tests pin the module boundary, the compatibility
re-exports, and the single-writer rule that only ``transition.py`` writes
``tasks.status``.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

import anvil.services.tasks as tasks_service
from anvil.db import connect


PACKAGE_DIR = Path(tasks_service.__file__).resolve().parent

# Responsibility -> names that must be defined by that module.
RESPONSIBILITIES: dict[str, set[str]] = {
    "create": {
        "create",
        "audit_create",
        "assign_roles",
        "add_assignees",
    },
    "transition": {
        "transition_task",
        "claim",
        "unclaim",
        "heartbeat",
        "submit",
        "review",
        "complete_task_side_effects",
        "accept_delegation",
        "accept_covered_delegation",
        "reject_delegation",
        "withdraw_delegation",
        "cancel",
        "reopen",
        "archive",
        "unarchive",
        "archive_completed",
        "process_release_requests",
        "delete",
    },
    "query": {
        "get",
        "list_all",
        "list_delegations",
        "update",
        "task_diff",
        "task_config_snapshot",
        "planning_conflict",
        "is_team_task",
        "is_task_participant",
        "add_dep",
    },
    "timeline": {
        "timeline",
        "timeline_events",
        "list_activities",
        "comment",
        "context_note",
        "mention",
        "notify_downstream",
        "last_mention",
        "last_mention_index",
        "waiting_for_human",
        "has_mention_after",
    },
}


def test_task_service_is_a_package_split_by_responsibility():
    assert PACKAGE_DIR.is_dir(), "services.tasks must be a package, not a single module"
    for module_name, names in RESPONSIBILITIES.items():
        module = importlib.import_module(f"anvil.services.tasks.{module_name}")
        missing = sorted(name for name in names if not callable(getattr(module, name, None)))
        assert missing == [], f"{module_name}.py is missing {missing}"


def test_old_import_path_reexports_each_owner():
    for module_name, names in RESPONSIBILITIES.items():
        module = importlib.import_module(f"anvil.services.tasks.{module_name}")
        for name in names:
            assert getattr(tasks_service, name) is getattr(module, name), (
                f"anvil.services.tasks.{name} must re-export {module_name}.{name}")


def test_old_import_path_keeps_error_and_internal_symbols():
    from anvil.services.tasks import (  # noqa: F401
        ConflictError,
        _audit,
        _is_anvil_managed,
    )

    assert callable(_audit)
    assert callable(_is_anvil_managed)
    assert issubclass(ConflictError, Exception)


def _writes_task_status(text: str) -> bool:
    """True when an ``UPDATE tasks SET`` assigns ``status`` in its SET clause.

    Only text between ``SET`` and the following ``WHERE`` is inspected, so
    guards like ``WHERE ... status='todo'`` are not mistaken for writes.
    """
    for match in re.finditer(
            r"UPDATE\s+tasks\s+SET\s+(?P<set>.*?)(?:\bWHERE\b|$)",
            text, re.IGNORECASE):
        if re.search(r"\bstatus\s*=", match.group("set"), re.IGNORECASE):
            return True
    return False


def test_task_status_sql_lives_only_in_transition_module():
    """Static guard: no task submodule other than transition writes tasks.status."""
    offenders = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if path.name == "transition.py":
            continue
        if _writes_task_status(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert offenders == [], f"tasks.status written outside transition.py: {offenders}"


def test_status_write_guard_scanner_is_not_vacuous(tmp_path):
    assert _writes_task_status('"UPDATE tasks SET status=? WHERE id=?"')
    assert _writes_task_status(
        '"UPDATE tasks SET lease_expires_at=?, status=? WHERE id=?"')
    assert not _writes_task_status(
        '"UPDATE tasks SET assignee=NULL WHERE id=? AND status=\'todo\'"')


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def test_metadata_update_routes_status_through_transition_task(conn, monkeypatch):
    """PATCH status must reach the single writer, not a sibling UPDATE."""
    from anvil.services.tasks import transition as transition_mod

    task = tasks_service.create(conn, title="routed")
    seen: list[tuple[str, str]] = []
    real = transition_mod.transition_task

    def spy(conn_, tid, new_status, **kwargs):
        seen.append((tid, new_status))
        return real(conn_, tid, new_status, **kwargs)

    monkeypatch.setattr(transition_mod, "transition_task", spy)
    tasks_service.update(conn, task["id"], status="in_progress", description="x")

    assert seen == [(task["id"], "in_progress")]
    after = tasks_service.get(conn, task["id"])
    assert after["status"] == "in_progress"
    assert after["description"] == "x"


def test_split_modules_stay_significantly_smaller_than_original():
    sizes = {
        path.name: len(path.read_text(encoding="utf-8").splitlines())
        for path in PACKAGE_DIR.glob("*.py")
    }
    # Original module was ~2,283 lines; no single responsibility file may be
    # anywhere near that. __init__ is a thin re-export surface.
    assert sizes["__init__.py"] <= 150, sizes
    assert max(size for name, size in sizes.items() if name != "__init__.py") <= 1_400, sizes
