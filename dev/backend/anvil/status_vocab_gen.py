"""Render the backend status vocabularies as frontend TypeScript enums.

The generated module is checked in so the frontend can build without a Python
toolchain. ``dev/scripts/gen_status_vocab.py`` writes it; ``tests/test_status_
vocab.py`` fails when the checked-in copy drifts from this renderer.
"""
from __future__ import annotations

import json
from pathlib import Path

from .status_vocab import (
    BACKGROUND_JOB_STATUSES,
    CLAIM_STATUSES,
    CYCLE_STATUSES,
    DISPATCH_STATUSES,
    FINDING_STATUSES,
    INBOX_KIND_META,
    INBOX_KINDS,
    MENTION_STATES,
    ROLE_RUNTIME_STATUSES,
    RUN_STATUSES,
    SANDBOX_JOB_STATUSES,
    SPLIT_PLAN_STATUSES,
    TASK_ROLE_STATES,
    TASK_STATUSES,
    TERMINAL_BACKGROUND_JOB_STATUSES,
    WORKFLOW_STATUSES,
    WORKFLOW_STEP_STATUSES,
)

FRONTEND_PATH = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "generated"
    / "statusVocabulary.ts"
)
AGENTCLI_PATH = (
    Path(__file__).resolve().parents[2]
    / "agentcli"
    / "anvil_cli"
    / "generated_status_vocab.py"
)

# (TS array constant, TS element type, source tuple, aggregate key)
_VOCABULARIES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("TASK_STATUSES", "TaskStatus", TASK_STATUSES, "task"),
    ("RUN_STATUSES", "RunStatus", RUN_STATUSES, "run"),
    ("WORKFLOW_STATUSES", "WorkflowStatus", WORKFLOW_STATUSES, "workflow"),
    ("WORKFLOW_STEP_STATUSES", "WorkflowStepStatus", WORKFLOW_STEP_STATUSES, "step"),
    ("CYCLE_STATUSES", "CycleStatus", CYCLE_STATUSES, "cycle"),
    ("SPLIT_PLAN_STATUSES", "SplitPlanStatus", SPLIT_PLAN_STATUSES, "splitPlan"),
    ("CLAIM_STATUSES", "ClaimStatus", CLAIM_STATUSES, "claim"),
    (
        "ROLE_RUNTIME_STATUSES",
        "RoleRuntimeStatus",
        ROLE_RUNTIME_STATUSES,
        "roleRuntime",
    ),
    ("TASK_ROLE_STATES", "TaskRoleState", TASK_ROLE_STATES, "taskRoleState"),
    (
        "SANDBOX_JOB_STATUSES",
        "SandboxJobStatus",
        SANDBOX_JOB_STATUSES,
        "sandboxJob",
    ),
    (
        "BACKGROUND_JOB_STATUSES",
        "BackgroundJobStatus",
        BACKGROUND_JOB_STATUSES,
        "backgroundJob",
    ),
    ("DISPATCH_STATUSES", "DispatchStatus", DISPATCH_STATUSES, "dispatch"),
    ("FINDING_STATUSES", "FindingStatus", FINDING_STATUSES, "finding"),
    ("MENTION_STATES", "MentionState", MENTION_STATES, "mentionState"),
    ("INBOX_KINDS", "InboxKind", INBOX_KINDS, "inboxKind"),
)


def render_frontend_ts() -> str:
    """Render the complete generated TypeScript module."""
    lines = [
        "// AUTO-GENERATED FILE - DO NOT EDIT BY HAND.",
        "// Source: dev/backend/anvil/status_vocab.py",
        "// Regenerate: cd dev && .venv/bin/python scripts/gen_status_vocab.py",
        "",
    ]
    for array_name, type_name, values, _ in _VOCABULARIES:
        lines.append(f"export const {array_name} = [")
        for value in values:
            lines.append(f"  {json.dumps(value)},")
        lines.append("] as const;")
        lines.append(f"export type {type_name} = (typeof {array_name})[number];")
        lines.append("")
        if array_name == "BACKGROUND_JOB_STATUSES":
            lines.append("export const TERMINAL_BACKGROUND_JOB_STATUSES = [")
            for value in TERMINAL_BACKGROUND_JOB_STATUSES:
                lines.append(f"  {json.dumps(value)},")
            lines.append("] as const;")
            lines.append(
                "export type TerminalBackgroundJobStatus = "
                "(typeof TERMINAL_BACKGROUND_JOB_STATUSES)[number];")
            lines.append("")
    lines.append("export const INBOX_KIND_META = {")
    for kind, meta in INBOX_KIND_META.items():
        label = json.dumps(meta.label, ensure_ascii=False)
        bucket = json.dumps(meta.bucket.value)
        lines.append(
            f"  {json.dumps(kind.value)}: {{ "
            f'"label": {label}, "bucket": {bucket} }},')
    lines.append("} as const;")
    lines.append(
        'export type InboxBucket = '
        '(typeof INBOX_KIND_META)[InboxKind]["bucket"];')
    lines.append("")
    lines.append("export function inboxKindLabel(kind: InboxKind): string {")
    lines.append("  return INBOX_KIND_META[kind].label;")
    lines.append("}")
    lines.append("")
    lines.append("export function bucketOf(kind: InboxKind): InboxBucket {")
    lines.append("  return INBOX_KIND_META[kind].bucket;")
    lines.append("}")
    lines.append("")
    lines.append("export const STATUS_VOCABULARY = {")
    for array_name, _, _, key in _VOCABULARIES:
        lines.append(f"  {key}: {array_name},")
    lines.append("} as const;")
    lines.append("")
    return "\n".join(lines)


def write_frontend_ts(path: Path | None = None) -> Path:
    target = path or FRONTEND_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_frontend_ts(), encoding="utf-8")
    return target


def render_agentcli_py() -> str:
    """Render the CLI's generated status vocabulary (no backend import needed)."""
    lines = [
        '"""AUTO-GENERATED FILE - DO NOT EDIT BY HAND."""',
        '"""Source: dev/backend/anvil/status_vocab.py"""',
        '"""Regenerate: cd dev && .venv/bin/python scripts/gen_status_vocab.py"""',
        "",
        "BACKGROUND_JOB_STATUSES = (",
    ]
    for value in BACKGROUND_JOB_STATUSES:
        lines.append(f"    {value!r},")
    lines.append(")")
    lines.append("TERMINAL_BACKGROUND_JOB_STATUSES = (")
    for value in TERMINAL_BACKGROUND_JOB_STATUSES:
        lines.append(f"    {value!r},")
    lines.append(")")
    lines.append("")
    return "\n".join(lines)


def write_agentcli_py(path: Path | None = None) -> Path:
    target = path or AGENTCLI_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_agentcli_py(), encoding="utf-8")
    return target
