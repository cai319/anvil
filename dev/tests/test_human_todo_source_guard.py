"""S7 (#318): a catalogue source id may only be named by its own producer.

Before the catalogue, one source was described across derive, item-id,
evidence and close code. The guard makes a hard-coded source id outside the
catalogue a deliberate, reviewed change: only ``human_todo_sources.py``, the
modules that producer-write or business-close that source, and tests may name
it. It inspects the actual source seams (``upsert(source=...)``,
``close(conn, "<id>", ...)``, the ``human_todo_sync:<id>`` provenance and the
legacy ``PROVENANCE = "<id>"`` constant) rather than every string literal, so
object types and inbox kinds that share a word do not trip it.
"""
from __future__ import annotations

import ast
from pathlib import Path

from anvil.services import human_todo_sources as sources

_BACKEND = Path(__file__).resolve().parents[1] / "backend" / "anvil"

# Keep this list short and explicit: each file producer-writes or closes its
# own source through the catalogue seam. A new entry is a reviewed decision.
_ALLOWED = frozenset({
    "db/migrations.py",                # legacy provenance -> source aliases
    "services/actions.py",             # action
    "services/blocker_escalation.py",  # blocker_escalation
    "services/board.py",               # board_draft
    "services/child_handoff.py",       # child_handoff
    "services/hitl_metrics.py",        # sla_overdue
    "services/human_todo_sources.py",  # the catalogue itself
    "services/lesson_consolidation.py",  # lesson_consolidation
    "services/memory.py",              # lesson, proposal
    "services/mentions.py",            # mention_delivery
    "services/proposals.py",           # rsi_candidate
    "services/quality_reviews.py",     # quality_review
    "services/reconcile.py",           # reconcile_self_heal
    "services/rework_closure.py",      # rework_escalation
    "services/rsi.py",                 # rsi_candidate
    "services/runtime_proposals.py",   # runtime_proposal
    "services/sandbox.py",             # poc_job
    "services/slice_decisions.py",     # slice_decision
    "services/task_closeout.py",       # closeout_repair
})

_PROVENANCE_PREFIX = "human_todo_sync:"


def _callee(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _str_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _source_ids_named(module: ast.Module, source_ids: frozenset[str]) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.Call):
            callee = _callee(node)
            if callee == "upsert":
                for keyword in node.keywords:
                    if (keyword.arg == "source"
                            and _str_constant(keyword.value) in source_ids):
                        found.add(_str_constant(keyword.value))  # type: ignore[arg-type]
            elif callee == "close":
                # close(conn, "<source id>", *, object_id=..., action=...)
                source_id = (_str_constant(node.args[1])
                             if len(node.args) >= 2 else None)
                if source_id is None:
                    source_id = next(
                        (_str_constant(keyword.value)
                         for keyword in node.keywords
                         if keyword.arg == "source_id"), None)
                if source_id in source_ids:
                    found.add(source_id)  # type: ignore[arg-type]
        elif isinstance(node, ast.Assign):
            # The pre-column producer style: PROVENANCE = "blocker_escalation".
            value = _str_constant(node.value)
            if value in source_ids and any(
                    isinstance(target, ast.Name) and target.id == "PROVENANCE"
                    for target in node.targets):
                found.add(value)  # type: ignore[arg-type]
        else:
            value = _str_constant(node)
            if value is not None and value.startswith(_PROVENANCE_PREFIX):
                candidate = value[len(_PROVENANCE_PREFIX):]
                if candidate in source_ids:
                    found.add(candidate)
    return found


def test_source_ids_are_named_only_by_the_catalogue_and_their_producers():
    source_ids = frozenset(definition.id for definition in sources.sources())
    offenders: list[str] = []
    for path in sorted(_BACKEND.rglob("*.py")):
        relative = path.relative_to(_BACKEND).as_posix()
        if relative in _ALLOWED:
            continue
        try:
            module = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - package modules parse
            continue
        named = _source_ids_named(module, source_ids)
        if named:
            offenders.append(f"{relative}: {sorted(named)}")

    assert not offenders, (
        "source ids are hard-coded outside the catalogue/producers; declare "
        "the source in human_todo_sources.py or allowlist the producer:\n"
        + "\n".join(offenders))
