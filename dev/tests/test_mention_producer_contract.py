"""Conformance: producers must express mention intent, not hand-write flags.

v1.82 E4 moves system producers off the hand-written ``reply_required`` /
``park_run`` payload flags and onto the non-persisted ``context`` / ``event``
vocabulary (see ``services.mention_intent``).  This AST scan is the incremental
contract: it fails whenever a producer module introduces a literal
``reply_required`` / ``park_run`` dict key or keyword argument.

Allow-list
----------
``ALLOWED`` modules legitimately write/read the persisted flags:

* ``services/mention_intent.py`` -- the single source of truth;
* ``services/tasks/timeline.py`` -- persistence of the resolved flags;
* ``services/inbox.py`` -- display metadata built from the resolved flags.

``PENDING_E4B_FILES`` lists modules that still carry *actionable-event* (
E4b) sites.  E4b migrates those and empties this set; the conformance test then
covers every producer.  ``workflow_common.py`` is pending because its
``_mention`` helper still forwards the legacy ``reply_required`` / ``park_run``
arguments until E4b removes them.
"""
from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "anvil"

FLAG_NAMES = frozenset({"reply_required", "park_run"})

ALLOWED = frozenset({
    "services/mention_intent.py",
    "services/tasks/timeline.py",
    "services/inbox.py",
})

PENDING_E4B_FILES = frozenset({
    "services/board.py",
    "services/run_caps.py",
    "services/clarification.py",
    "services/workflow_review.py",
    "services/tasks/transition.py",
    "services/workflow_common.py",
})


def _flag_violations(source: str) -> list[tuple[int, str]]:
    """Return ``(lineno, name)`` for literal flag dict keys / keyword args."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and key.value in FLAG_NAMES:
                    found.append((node.lineno, str(key.value)))
        elif isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg in FLAG_NAMES:
                    line = getattr(keyword.value, "lineno", node.lineno)
                    found.append((line, keyword.arg))
    return found


def _producer_modules() -> list[tuple[str, Path]]:
    modules = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel in ALLOWED or rel in PENDING_E4B_FILES:
            continue
        modules.append((rel, path))
    return modules


def test_pending_and_allowed_sets_are_disjoint_and_exist():
    assert not (ALLOWED & PENDING_E4B_FILES)
    for rel in ALLOWED | PENDING_E4B_FILES:
        assert (BACKEND / rel).is_file(), f"allow-list references missing {rel}"


def test_producers_do_not_hand_write_mention_flags():
    offenders: dict[str, list[tuple[int, str]]] = {}
    for rel, path in _producer_modules():
        bad = _flag_violations(path.read_text(encoding="utf-8"))
        if bad:
            offenders[rel] = bad

    assert not offenders, (
        "producer modules must pass mention intent via context/event instead of "
        f"hand-written reply_required/park_run flags: {offenders}"
    )
