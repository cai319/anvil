"""Five-line progress recitation injected at every wake (#377).

The recitation is a tiny, deterministic working-memory note:

    ## 进度便签
    - 当前目标：...
    - 已完成：...
    - 下一步：...
    - 阻塞：...
    - 涉及文件：...

It is rebuilt from durable workflow/task state on every wake (so a rotated or
reset Native Session cannot lose it) and the rendered note is persisted through
the existing notes store (``memory.write_note``, kind ``note``, task scope).
Persisting it keeps the note recoverable outside the run/session that produced
it, without adding a second storage mechanism.

Everything is behind ``config.RECITATION_ENABLED`` (env ``ANVIL_RECITATION``,
default off) so the wake layout can be rolled back to v1.86 with a flag.
"""
from __future__ import annotations

import re
import sqlite3

from .. import config
from ..util import jloads

NOTE_KIND = "recitation"
NOTE_TAG = "recitation"
# Five lines plus a short heading; keep the whole block under 500 estimated
# tokens (CJK counts as 1 token/char) even when titles/summaries are huge.
MAX_GOAL_CHARS = 90
MAX_DONE_CHARS = 90
MAX_NEXT_CHARS = 80
MAX_BLOCKER_CHARS = 80
MAX_FILES_CHARS = 100
MAX_NOTE_CHARS = 600
MAX_FILES = 6

_FINISHED_STATUSES = ("approved", "skipped", "done")
_ACTIVE_STATUSES = ("running", "pending", "todo")


def enabled() -> bool:
    """Read the flag at call time so tests/rollback can toggle it live."""
    return bool(getattr(config, "RECITATION_ENABLED", False))


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _note_path(task_id: str, slice_key: str | None) -> str:
    from . import knowledge as knowledge_service

    safe_task = knowledge_service.task_path_segment(task_id)
    safe_slice = re.sub(r"[^A-Za-z0-9_-]", "_", str(slice_key or ""))[:48]
    suffix = f"-{safe_slice}" if safe_slice else ""
    return f"knowledge/{safe_task}/recitation{suffix}.md"


def _first_line(text: object) -> str:
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _load_steps(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    wf = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
        (task_id,)).fetchone()
    if wf is None:
        return []
    rows = conn.execute(
        "SELECT step_id, title, role_slug, status, summary, feedback, "
        "failure_reason, failure_note, instructions, scope_paths_json, "
        "artifact_json, diff_stats_json, cycle_key, slice_index "
        "FROM workflow_steps WHERE workflow_id=? "
        "ORDER BY COALESCE(slice_index, 0), rowid",
        (wf["id"],)).fetchall()
    return [dict(row) for row in rows]


def _focus_step(steps: list[dict], run: dict | None,
                slice_key: str | None) -> dict | None:
    step_id = str((run or {}).get("step_id") or "").strip()
    if step_id:
        for step in steps:
            if str(step.get("step_id") or "") == step_id:
                return step
    if slice_key:
        for step in steps:
            if str(step.get("cycle_key") or "") == str(slice_key):
                return step
    for step in steps:
        if str(step.get("status") or "") == "running":
            return step
    for step in steps:
        if str(step.get("status") or "") in ("pending", "todo"):
            return step
    return steps[-1] if steps else None


def _next_step(steps: list[dict], focus: dict | None) -> dict | None:
    if not steps:
        return None
    start = 0
    if focus is not None:
        start = steps.index(focus) + 1
    candidates = steps[start:] + steps[:start]
    for step in candidates:
        if step is focus:
            continue
        if str(step.get("status") or "") in _ACTIVE_STATUSES:
            return step
    return None


def _files_for_step(step: dict | None) -> list[str]:
    if not step:
        return []
    paths: list[str] = []

    def add(value: object) -> None:
        text = str(value or "").strip()
        if text and text not in paths:
            paths.append(text)

    for value in jloads(step.get("scope_paths_json") or "[]", []):
        add(value)
    artifact = jloads(step.get("artifact_json") or "{}", {})
    if isinstance(artifact, dict):
        for entry in artifact.get("files") or artifact.get("required_files") or []:
            add(entry.get("path") if isinstance(entry, dict) else entry)
    diff = jloads(step.get("diff_stats_json") or "{}", {})
    if isinstance(diff, dict):
        for path in diff:
            add(path)
    return paths


def _blockers_for(step: dict | None, steps: list[dict]) -> str:
    parts: list[str] = []
    candidates = [step] if step is not None else []
    candidates.extend(s for s in steps if str(s.get("status") or "") == "failed")
    for candidate in candidates:
        if candidate is None:
            continue
        for key in ("failure_note", "failure_reason", "feedback"):
            value = str(candidate.get(key) or "").strip()
            if value and value not in parts:
                parts.append(value)
        if parts:
            break
    return _clip("；".join(parts), MAX_BLOCKER_CHARS) if parts else "无"


def build(conn: sqlite3.Connection, *, role: str, task_id: str,
          run_id: str | None = None, slice_key: str | None = None,
          slice_id: str | None = None) -> dict:
    """Derive the five-line note from durable state. Pure read, no writes."""
    task = conn.execute(
        "SELECT id, title, status, scope_paths_json FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if task is None:
        return {"text": "", "objective": "", "done": "", "next": "",
                "blockers": "", "files": "", "persisted": False}
    run = None
    if run_id:
        row = conn.execute("SELECT step_id FROM runs WHERE id=?", (run_id,)).fetchone()
        run = dict(row) if row is not None else None

    steps = _load_steps(conn, task_id)
    focus = _focus_step(steps, run, slice_key)

    if focus is not None:
        objective = f"{focus['step_id']} {focus['title']}"
        instructions = _first_line(focus.get("instructions"))
        if instructions and instructions not in objective:
            objective += f"：{instructions}"
    else:
        objective = str(task["title"] or task_id)

    finished = [s for s in steps if str(s.get("status") or "") in _FINISHED_STATUSES]
    if finished:
        last = finished[-1]
        done = (f"{len(finished)}/{len(steps)} 步已完成；"
                f"最近 {last['step_id']} {last['title']}")
        if last.get("summary"):
            done += f"（{_clip(last['summary'], 80)}）"
    elif str(task["status"] or "") == "done":
        done = "任务已完成"
    else:
        done = "尚未完成步骤"

    upcoming = _next_step(steps, focus)
    if upcoming is not None:
        next_text = (f"{upcoming['step_id']} {upcoming['title']}"
                     f"（{upcoming.get('role_slug') or '-'}，"
                     f"{upcoming.get('status')}）")
    else:
        next_text = "无（等待人工评审或收尾）"

    blockers = _blockers_for(focus, steps)

    files: list[str] = []
    if focus is not None:
        files.extend(_files_for_step(focus))
    if not files and finished:
        files.extend(_files_for_step(finished[-1]))
    if not files:
        files.extend(str(x) for x in jloads(task["scope_paths_json"] or "[]", []))
    files = [f for f in dict.fromkeys(files) if f][:MAX_FILES]
    files_text = _clip("、".join(files), MAX_FILES_CHARS) if files else "（暂无记录）"

    lines = [
        "## 进度便签（每次唤醒重述，避免重复探索与目标漂移）",
        f"- 当前目标：{_clip(objective, MAX_GOAL_CHARS)}",
        f"- 已完成：{_clip(done, MAX_DONE_CHARS)}",
        f"- 下一步：{_clip(next_text, MAX_NEXT_CHARS)}",
        f"- 阻塞：{blockers}",
        f"- 涉及文件：{files_text}",
    ]
    text = "\n".join(lines)[:MAX_NOTE_CHARS]
    return {
        "text": text,
        "objective": objective, "done": done, "next": next_text,
        "blockers": blockers, "files": files_text, "persisted": False,
    }


def persist(conn: sqlite3.Connection, *, role: str, task_id: str,
            slice_key: str | None, text: str, commit: bool = True) -> dict:
    """Persist the rendered note through the existing notes store."""
    from . import memory as memory_service

    return memory_service.write_note(
        conn, role, _note_path(task_id, slice_key), text,
        kind=NOTE_KIND, scope="task", task_id=task_id, slice_key=slice_key,
        tags=[NOTE_TAG], source="recitation", mode="replace", commit=commit)


def load(conn: sqlite3.Connection, role: str, task_id: str,
         slice_key: str | None = None) -> dict | None:
    """Read the persisted recitation, e.g. after rotation/session reset."""
    row = conn.execute(
        "SELECT id, role_slug, path, content, kind, scope, task_id, cycle_key, "
        "updated_at FROM notes WHERE role_slug=? AND path=? LIMIT 1",
        (role, _note_path(task_id, slice_key))).fetchone()
    return dict(row) if row is not None else None


def render_for_wake(conn: sqlite3.Connection, *, role: str, task_id: str | None,
                    run_id: str | None = None, slice_key: str | None = None,
                    slice_id: str | None = None) -> str:
    """Build + persist the note and return the text to inject (empty if off)."""
    if not enabled() or not task_id:
        return ""
    result = build(
        conn, role=role, task_id=task_id, run_id=run_id,
        slice_key=slice_key, slice_id=slice_id)
    text = result.get("text") or ""
    if not text:
        return ""
    try:
        persist(conn, role=role, task_id=task_id, slice_key=slice_key, text=text)
    except Exception:  # noqa: BLE001 —— 便签落盘失败不阻断唤醒
        pass
    return text


__all__ = ["build", "enabled", "load", "persist", "render_for_wake"]
