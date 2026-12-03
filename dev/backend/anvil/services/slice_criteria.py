"""Slice 结构化准则记录（issue #73 / T16）。

slice 在所属 cycle 的迭代要求基础上，首轮结合自己的阶段细化 entry/acceptance，
并用一条结构化 comment 记录：

```markdown
```anvil-slice-criteria
{"entry":["..."],"acceptance":["..."]}
```
```

本模块负责解析该块并派生 slice 自己的入口准则/验收标准。解析失败或缺失只
产出非阻断提醒（``warning``），不改变 ``step submit`` 的任何门禁。
"""
from __future__ import annotations

import json
import re
import sqlite3

from ..util import jloads

# 只匹配带标记的围栏代码块；大小写与换行宽容，内容在 parse 时严格校验。
_BLOCK_RE = re.compile(
    r"```anvil-slice-criteria[ \t]*\r?\n?(.*?)```", re.IGNORECASE | re.DOTALL)

BLOCK_MARKER = "anvil-slice-criteria"
MISSING_WARNING = (
    "尚未记录本 slice 细化后的入口/验收准则（anvil-slice-criteria）；"
    "请在首轮用一条结构化 comment 记录。该提醒不阻断提交。")
INVALID_WARNING = (
    "anvil-slice-criteria 块格式无效：需要 JSON 对象，entry/acceptance 为"
    "非空字符串数组且至少一项。该提醒不阻断提交。")

# 非工作评论作者：不算作 slice 自己的准则记录。
_NON_WORK_ROLES = {"human", "system", "workflow"}


def _result(*, present: bool, entry: list[str] | None = None,
            acceptance: list[str] | None = None, invalid: bool = False,
            warning: str | None = None) -> dict:
    return {
        "present": present,
        "entry": list(entry or []),
        "acceptance": list(acceptance or []),
        "invalid": invalid,
        "warning": warning,
    }


def missing() -> dict:
    return _result(present=False, warning=MISSING_WARNING)


def _invalid() -> dict:
    return _result(present=False, invalid=True, warning=INVALID_WARNING)


def extract_block(text: object) -> str | None:
    """返回第一个 ``anvil-slice-criteria`` 块的正文；没有则 None。"""
    if not isinstance(text, str):
        return None
    match = _BLOCK_RE.search(text)
    return match.group(1).strip() if match else None


def _criteria_list(value: object) -> list[str] | None:
    """严格解析：必须是字符串数组；非字符串/空白项视为格式错误。"""
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return None
        stripped = item.strip()
        if stripped:
            out.append(stripped)
    return out


def parse_data(data: object) -> dict:
    """Parse the structured criteria object itself."""
    if not isinstance(data, dict):
        return _invalid()
    if "entry" not in data and "acceptance" not in data:
        return _invalid()
    entry = _criteria_list(data.get("entry", []))
    acceptance = _criteria_list(data.get("acceptance", []))
    if entry is None or acceptance is None:
        return _invalid()
    if not entry and not acceptance:
        return _invalid()
    return _result(present=True, entry=entry, acceptance=acceptance)


def parse(text: object) -> dict:
    """解析消息里的准则块；返回 present/entry/acceptance/invalid/warning。"""
    raw = extract_block(text)
    if raw is None:
        return missing()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return _invalid()
    return parse_data(data)


def for_slices(conn: sqlite3.Connection, task_id: str,
               roles_by_step: dict[str, str]) -> dict[str, dict]:
    """按 workflow_steps 行解析每个 slice 的首个准则 comment。

    只认 ``step_id`` 与该 slice 自身角色匹配的 comment；同一 slice 有多条时以
    最早出现的准则块为准。没有记录的 slice 返回 ``missing()``。
    """
    stages = {str(step): str(role or "") for step, role in roles_by_step.items()}
    if not stages:
        return {}
    rows = conn.execute(
        "SELECT step_id, role_slug, payload_json FROM activities "
        "WHERE task_id=? AND kind='comment' AND step_id IS NOT NULL "
        "ORDER BY id", (task_id,)).fetchall()
    first_block: dict[str, str] = {}
    first_data: dict[str, dict] = {}
    for row in rows:
        step = str(row["step_id"])
        expected = stages.get(step)
        if expected is None:
            continue
        role = str(row["role_slug"] or "")
        if expected and role and role != expected:
            continue
        if role in _NON_WORK_ROLES:
            continue
        payload = jloads(row["payload_json"] or "{}", {})
        criteria = payload.get("criteria")
        if isinstance(criteria, dict):
            first_data.setdefault(step, criteria)
            continue
        body = payload.get("body")
        if not isinstance(body, str) or BLOCK_MARKER not in body:
            continue
        first_block.setdefault(step, body)
    return {
        step: (parse_data(first_data[step]) if step in first_data
               else parse(first_block[step]) if step in first_block
               else missing())
        for step in stages
    }


_ANY_INTERNAL_FENCE = re.compile(
    r"```[ \t]*anvil-[a-z0-9-]+[^\n]*\r?\n?(.*?)```", re.IGNORECASE | re.DOTALL)
_PAIRED_HTML_BLOCK = re.compile(
    r"<!--\s*ANVIL:([A-Z0-9_]+)_START\s*-->.*?"
    r"<!--\s*ANVIL:\1_END\s*-->", re.IGNORECASE | re.DOTALL)
_HTML_MARKER = re.compile(r"<!--\s*/?ANVIL:[^>]*-->", re.IGNORECASE)
_NAMED_HTML_BLOCK = re.compile(
    r"<!--\s*ANVIL:([A-Z0-9_:]+):BEGIN\s*-->.*?"
    r"<!--\s*ANVIL:\1:END\s*-->", re.IGNORECASE | re.DOTALL)
_PLAN_MARKER = re.compile(r"^\s*\[anvil:[a-z-]+\]\s*", re.IGNORECASE)


def strip_block(text: object) -> str:
    """Remove internal engine markers/fences from user-visible text."""
    if not isinstance(text, str):
        return ""
    out = _PAIRED_HTML_BLOCK.sub("", text)
    out = _NAMED_HTML_BLOCK.sub("", out)
    out = _ANY_INTERNAL_FENCE.sub("", out)
    out = _HTML_MARKER.sub("", out)
    out = _PLAN_MARKER.sub("", out)
    return out.strip()
