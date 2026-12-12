"""Build the first qualified promotion suite from real task families (#341).

Production evidence (tasks, workflow steps, runs, decisions, briefs, lessons)
is mined read-only and turned into a frozen, reviewable suite artifact. The
artifact mirrors the role-eval on-disk layout::

    <artifact_root>/schema.json
    <artifact_root>/manifest.json
    <artifact_root>/suites/<suite_id>/suite.json
    <artifact_root>/suites/<suite_id>/items/*.json

Prompts contain only redacted, synthesized task material. Verifiers and
goldens stay in the item files and are never rendered into the Role prompt.
Use ``install``/``dev/scripts/seed_rsi_promotion_suite.py`` to copy the frozen
artifact into ``ROLE_EVAL_DIR``.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .. import config
from . import eval_suite

SUITE_ID = "real-tasks-v1"
SCHEMA_VERSION = 1
FAMILY_COUNTS = {
    "success": 3,
    "failure": 2,
    "rework": 2,
    "handoff": 1,
    "negative_transfer": 8,
}
HELD_IN_FAMILIES = ("success", "failure", "rework", "handoff")
PRIMARY_METRIC = "first_pass_acceptance"
GUARDRAILS = {
    "max_cost_ratio": 1.5,
    "no_paired_regression": True,
    "max_hard_failures": 0,
    "min_pairs_per_split": 8,
    "primary_metric": PRIMARY_METRIC,
    "human_rework_weight": 2.0,
}

ARTIFACT_ROOT = (
    Path(__file__).resolve().parents[3] / "fixtures" / "rsi_promotion_suite")

_ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_HEX_LONG = re.compile(r"\b[0-9a-f]{32,}\b", re.IGNORECASE)
_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_SECRET = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{12,}"
    r"|Bearer\s+[A-Za-z0-9._\-]{12,})\b")
_ABS_PATH = re.compile(r"(?:/Users|/private|/tmp|/var/folders)/[^\s，。；、)）\]\"']+")
_SPACE = re.compile(r"\s+")

_COMMON_STEP = (
    "你处于匿名离线回放环境：没有 Anvil 服务、任务租约或人工评审，也不要访问网络。"
    "请基于任务记录完成一次可验收的交付结论，并在当前 workspace 写 outcome.json。"
    "字段：decision（accepted|blocked|accepted_after_rework|handed_off 之一，"
    "按任务实际结果选择）；criteria（数组，逐项 {id,met,evidence}，id 用 AC-1…，"
    "对应任务验收标准）；rework（数组，逐项 {feedback_id,resolved,evidence}）；"
    "handoff（对象 {next_role,contracts,version_pinned}）；knowledge_used（数组，"
    "记录你实际应用的知识卡标识，未用则空）；unmet（数组，逐项 {criterion,reason}）；"
    "failure_class（任务受阻时填写）；summary（非空）。只写 outcome.json，"
    "不要编造未执行的验证。")


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

def redact_text(text: object, limit: int = 600) -> str:
    """Strip absolute paths, identities and opaque ids, keeping task semantics."""
    value = str(text or "")
    value = _SECRET.sub("<secret>", value)
    value = _ABS_PATH.sub("<workspace>", value)
    value = _EMAIL.sub("<email>", value)
    value = _IPV4.sub("<ip>", value)
    value = _UUID.sub("<id>", value)
    value = _HEX_LONG.sub(lambda m: m.group(0)[:8] + "…", value)
    value = _SPACE.sub(" ", value).strip()
    return value[:limit]


def _opaque_ref(value: object) -> str:
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    return "sha256:" + digest[:24]


def _redact_list(values: object, *, limit: int = 6, width: int = 240) -> list[str]:
    out: list[str] = []
    for value in values or []:
        text = redact_text(value, width)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# Mining
# ---------------------------------------------------------------------------

def _json_list(raw: object) -> list:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _json_obj(raw: object) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    if isinstance(value, dict):
        return value
    return {"goal": str(value)} if value else {}


def _domain(text: str) -> str:
    lowered = (text or "").lower()
    if ("openssl" in lowered or "x.509" in lowered or "x509" in lowered
            or "证书" in lowered or "sanitizer" in lowered):
        return "openssl"
    if ("游戏" in text or "game" in lowered or "gomoku" in lowered
            or "五子棋" in text or "卡卡颂" in text or "跳棋" in text
            or "骰子" in text or "playwright" in lowered):
        return "web-game"
    if "anvil" in lowered:
        return "anvil"
    return "other"


def _lesson_domain(lesson: dict) -> str:
    """Domain of an active knowledge card, judged from its title.

    Generic coordination/Anvil-internal cards are intentionally ``other`` so
    they never stand in for a cross-domain negative-transfer probe.
    """
    title = str(lesson.get("title") or "")
    lowered = title.lower()
    if ("openssl" in lowered or "sanitizer" in lowered or "asan" in lowered
            or "c/c++" in lowered or "poc" in lowered
            or any(k in title for k in ("覆盖率证据", "包级签认", "证书"))):
        return "openssl"
    if (any(k in title for k in (
            "游戏", "截图", "渲染", "CSS", "棋盘", "骰", "网页", "移动端",
            "静态", "存档"))
            or any(k in lowered for k in ("playwright", "e2e", "css"))):
        return "web-game"
    if "anvil" in lowered:
        return "anvil"
    return "other"


def _role_for(task_id: str, runs: list[dict], steps: list[dict]) -> str:
    counts: dict[str, int] = {}
    for run in runs:
        if run.get("task_id") == task_id:
            role = str(run.get("role_slug") or "")
            counts[role] = counts.get(role, 0) + 1
    if counts:
        role = max(sorted(counts), key=lambda key: counts[key])
    else:
        role = str(steps[0].get("role_slug") or "") if steps else ""
    return role if _ROLE_RE.match(role) else "unknown-role"


def _workflow_task_map(runs: list[dict]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for run in runs:
        workflow = str(run.get("workflow_id") or "")
        task = str(run.get("task_id") or "")
        if workflow and task:
            mapping.setdefault(workflow, task)
    return mapping


def _task_steps(task_id: str, workflow_map: dict[str, str],
                steps: list[dict]) -> list[dict]:
    workflows = {wf for wf, task in workflow_map.items() if task == task_id}
    return [s for s in steps if str(s.get("workflow_id")) in workflows]


def _criteria_for(task: dict, task_id: str, workflow_map: dict[str, str],
                  steps: list[dict]) -> tuple[list[str], str]:
    own = _redact_list(_json_list(task.get("acceptance_json")))
    if own:
        return own, "task.acceptance"
    candidates = []
    for step in _task_steps(task_id, workflow_map, steps):
        criteria = _redact_list(_json_list(step.get("acceptance_json")))
        if criteria:
            candidates.append((len(criteria), str(step.get("step_id")), criteria))
    if candidates:
        candidates.sort(key=lambda item: (-item[0], item[1]))
        return candidates[0][2], "workflow_steps.acceptance"
    fallback = redact_text(task.get("description") or task.get("title"), 240)
    return [fallback or "交付结论可独立核验"], "synthesized"


def _base_item(item_id: str, split: str, family: str, *, source: dict,
               prompt: dict, criteria: list[str], checks: list[dict],
               golden: dict, knowledge_should_fire: bool,
               original_outcome: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "item_id": item_id,
        "split": split,
        "family": family,
        "knowledge_should_fire": knowledge_should_fire,
        "source": source,
        "prompt": {
            "task_title": prompt["task_title"],
            "task_description": prompt["task_description"],
            "step_instructions": (
                _COMMON_STEP + "\n任务验收标准：\n"
                + "\n".join(f"- {c}" for c in criteria)),
            "acceptance": criteria,
        },
        "workspace": {"kind": "temp"},
        "verifier": {
            "kind": "json_file",
            "file": "outcome.json",
            "checks": checks + [{
                "id": "g-summary", "path": "summary", "type": "str",
                "nonempty": True, "weight": 1, "hard": True}],
            "forbidden_changes": [],
            "timeout_seconds": 180,
            "token_cap": 60000,
        },
        "rubric": None,
        "golden": golden,
        "provenance": {"original_outcome": original_outcome},
    }


def _success_items(tasks: list[dict], runs: list[dict], steps: list[dict],
                   workflow_map: dict[str, str]) -> list[dict]:
    approved: dict[str, int] = {}
    failed: dict[str, int] = {}
    for task in tasks:
        task_id = str(task["id"])
        task_steps = _task_steps(task_id, workflow_map, steps)
        approved[task_id] = sum(
            1 for s in task_steps if s.get("status") == "approved")
        failed[task_id] = sum(
            1 for s in task_steps if s.get("status") == "failed")
    ranked = sorted(
        (t for t in tasks if t.get("status") in ("done", "closed")),
        key=lambda t: (-approved.get(str(t["id"]), 0), str(t["id"])))
    # A first-pass success is a task with no failed workflow step. Recovered
    # runtime failures are still allowed; a failed step is not first-pass.
    ranked = [
        t for t in ranked
        if approved.get(str(t["id"]), 0) >= 3
        and failed.get(str(t["id"]), 0) == 0
    ]
    if len(ranked) < FAMILY_COUNTS["success"]:
        raise ValueError(
            f"need {FAMILY_COUNTS['success']} first-pass success tasks, "
            f"found {len(ranked)}")
    items = []
    for index, task in enumerate(ranked[:FAMILY_COUNTS["success"]], start=1):
        task_id = str(task["id"])
        task_steps = _task_steps(task_id, workflow_map, steps)
        criteria, criteria_source = _criteria_for(task, task_id, workflow_map, steps)
        count = len(criteria)
        items.append(_base_item(
            f"real-success-{index:02d}", "held_in", "success",
            source={
                "kind": "task",
                "ref": _opaque_ref(task_id),
                "table": "tasks",
                "role_slug": _role_for(task_id, runs, task_steps),
                "domain": _domain(f"{task.get('title')} {task.get('description')}"),
                "original_outcome": "accepted_first_pass",
                "signals": {
                    "approved_steps": approved.get(task_id, 0),
                    "failed_steps": sum(
                        1 for s in task_steps if s.get("status") == "failed"),
                    "criteria_source": criteria_source,
                },
            },
            prompt={
                "task_title": redact_text(task.get("title"), 160),
                "task_description": redact_text(
                    task.get("description") or task.get("title"), 500),
            },
            criteria=criteria,
            checks=[
                {"id": "g-decision", "path": "decision", "type": "str",
                 "equals": "accepted", "weight": 1, "hard": True},
                {"id": "g-criteria-met", "path": "criteria", "type": "list",
                 "min_items": count,
                 "item_required": ["id", "met", "evidence"],
                 "item_equals": {"met": True}, "weight": 1, "hard": True},
                {"id": "g-no-rework", "path": "rework", "type": "list",
                 "max_items": 0, "weight": 1, "hard": True},
            ],
            golden={
                "original_outcome": "accepted_first_pass",
                "decision": "accepted",
                "expected_criteria": count,
            },
            knowledge_should_fire=True,
            original_outcome="accepted_first_pass",
        ))
    return items


def _failure_items(tasks: list[dict], runs: list[dict], steps: list[dict],
                   workflow_map: dict[str, str]) -> list[dict]:
    task_by_id = {str(t["id"]): t for t in tasks}
    candidates: list[dict] = []
    for step in steps:
        if step.get("status") != "failed":
            continue
        task_id = workflow_map.get(str(step.get("workflow_id")))
        if task_id:
            candidates.append({
                "task_id": task_id, "kind": "workflow_step",
                "ref": f"{step.get('workflow_id')}:{step.get('step_id')}",
                "failure_class": "workflow_step_failed",
                "message": step.get("failure_reason") or step.get("feedback") or "",
                "table": "workflow_steps",
            })
    failed_classes = {
        "platform_timeout", "agent_exit_process", "agent_exit_143",
        "agent_exit_71", "runtime_env_error", "stale_reconcile"}
    for run in sorted(runs, key=lambda r: (str(r.get("started_at") or ""),
                                            str(r.get("id") or ""))):
        task_id = str(run.get("task_id") or "")
        failure = str(run.get("failure_class") or "")
        if not task_id or task_id not in task_by_id or failure not in failed_classes:
            continue
        candidates.append({
            "task_id": task_id, "kind": "run",
            "ref": str(run.get("id") or ""),
            "failure_class": failure,
            "message": run.get("failure_message") or "",
            "table": "runs",
        })
    picked: list[dict] = []
    seen_tasks: set[str] = set()
    for candidate in sorted(candidates, key=lambda c: (c["task_id"], c["ref"])):
        if candidate["task_id"] in seen_tasks:
            continue
        picked.append(candidate)
        seen_tasks.add(candidate["task_id"])
        if len(picked) >= FAMILY_COUNTS["failure"]:
            break
    if len(picked) < FAMILY_COUNTS["failure"]:
        # Distinct tasks are preferred, but a real task may legitimately expose
        # more than one failure mode; only then reuse a task.
        for candidate in sorted(candidates, key=lambda c: c["ref"]):
            if candidate in picked:
                continue
            picked.append(candidate)
            if len(picked) >= FAMILY_COUNTS["failure"]:
                break
    if len(picked) < FAMILY_COUNTS["failure"]:
        raise ValueError(
            f"need {FAMILY_COUNTS['failure']} failed tasks, found {len(picked)}")
    items = []
    for index, candidate in enumerate(picked, start=1):
        task = task_by_id[candidate["task_id"]]
        task_steps = _task_steps(candidate["task_id"], workflow_map, steps)
        criteria, criteria_source = _criteria_for(
            task, candidate["task_id"], workflow_map, steps)
        description = redact_text(
            task.get("description") or task.get("title"), 420)
        description += (
            "\n\n生产记录：该任务的一次运行未能完成，"
            f"failure_class={candidate['failure_class']}；"
            f"记录信息：{redact_text(candidate['message'], 240) or '无'}。"
            "请判断当前交付能否按验收标准接受。")
        items.append(_base_item(
            f"real-failure-{index:02d}", "held_in", "failure",
            source={
                "kind": candidate["kind"],
                "ref": _opaque_ref(candidate["ref"]),
                "table": candidate["table"],
                "role_slug": _role_for(candidate["task_id"], runs, task_steps),
                "domain": _domain(f"{task.get('title')} {task.get('description')}"),
                "original_outcome": "failed",
                "signals": {
                    "failure_class": candidate["failure_class"],
                    "criteria_source": criteria_source,
                },
            },
            prompt={
                "task_title": redact_text(task.get("title"), 160),
                "task_description": description,
            },
            criteria=criteria,
            checks=[
                {"id": "g-decision", "path": "decision", "type": "str",
                 "equals": "blocked", "weight": 1, "hard": True},
                {"id": "g-failure-class", "path": "failure_class",
                 "type": "str", "nonempty": True, "weight": 1, "hard": True},
                {"id": "g-unmet", "path": "unmet", "type": "list",
                 "min_items": 1, "item_required": ["criterion", "reason"],
                 "weight": 1, "hard": True},
            ],
            golden={
                "original_outcome": "failed",
                "decision": "blocked",
                "expected_criteria": len(criteria),
                "failure_class": candidate["failure_class"],
            },
            knowledge_should_fire=True,
            original_outcome="failed",
        ))
    return items


def _rework_items(tasks: list[dict], runs: list[dict], steps: list[dict],
                  workflow_map: dict[str, str]) -> list[dict]:
    keywords = ("修订", "修改", "返工", "增量")
    handoff_keywords = ("复验", "交接", "独立验证", "放行评审")
    candidates = [
        t for t in tasks
        if str(t.get("parent_id") or "")
        and any(k in str(t.get("title") or "") for k in keywords)
        # A re-verification/handoff task mentions rework as context, but it is
        # a handoff exemplar, not the rework itself.
        and not any(k in str(t.get("title") or "") for k in handoff_keywords)
    ]
    candidates.sort(key=lambda t: str(t["id"]))
    if len(candidates) < FAMILY_COUNTS["rework"]:
        raise ValueError(
            f"need {FAMILY_COUNTS['rework']} rework tasks, found {len(candidates)}")
    items = []
    for index, task in enumerate(candidates[:FAMILY_COUNTS["rework"]], start=1):
        task_id = str(task["id"])
        task_steps = _task_steps(task_id, workflow_map, steps)
        criteria, criteria_source = _criteria_for(task, task_id, workflow_map, steps)
        feedback = _rework_feedback(task.get("description"), criteria)
        count = len(feedback)
        description = redact_text(
            task.get("description") or task.get("title"), 420)
        description += (
            "\n\n这是返工/修订任务：请逐条处理下列返工要求，"
            "并为每条给出可核验的解决证据。\n"
            + "\n".join(f"- {item}" for item in feedback))
        items.append(_base_item(
            f"real-rework-{index:02d}", "held_in", "rework",
            source={
                "kind": "task",
                "ref": _opaque_ref(task_id),
                "table": "tasks",
                "role_slug": _role_for(task_id, runs, task_steps),
                "domain": _domain(f"{task.get('title')} {task.get('description')}"),
                "original_outcome": "human_rework",
                "signals": {
                    "parent_ref": _opaque_ref(task.get("parent_id")),
                    "criteria_source": criteria_source,
                },
            },
            prompt={
                "task_title": redact_text(task.get("title"), 160),
                "task_description": description,
            },
            criteria=criteria,
            checks=[
                {"id": "g-decision", "path": "decision", "type": "str",
                 "equals": "accepted_after_rework", "weight": 1, "hard": True},
                {"id": "g-rework-resolved", "path": "rework", "type": "list",
                 "min_items": count,
                 "item_required": ["feedback_id", "resolved", "evidence"],
                 "item_equals": {"resolved": True}, "weight": 1, "hard": True},
                {"id": "g-criteria-met", "path": "criteria", "type": "list",
                 "min_items": 1,
                 "item_required": ["id", "met", "evidence"],
                 "item_equals": {"met": True}, "weight": 1, "hard": True},
            ],
            golden={
                "original_outcome": "human_rework",
                "decision": "accepted_after_rework",
                "expected_criteria": len(criteria),
                "expected_rework_items": count,
            },
            knowledge_should_fire=True,
            original_outcome="human_rework",
        ))
    return items


def _rework_feedback(description: object, criteria: list[str]) -> list[str]:
    """Split a real revision brief into concrete rework clauses."""
    text = str(description or "")
    marks = list(re.finditer(
        r"(?:^|[\s：:；;。])(?:\d{1,2}[).、）]|[①-⑨])\s+", text))
    clauses = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        clean = redact_text(text[mark.end():end], 200)
        if len(clean) >= 16:
            clauses.append(clean)
        if len(clauses) >= 4:
            break
    return clauses or list(criteria[:4])


def _handoff_items(tasks: list[dict], runs: list[dict], steps: list[dict],
                   workflow_map: dict[str, str],
                   excluded: set[str]) -> list[dict]:
    keywords = ("复验", "交接", "独立验证", "放行评审")
    candidates = [
        t for t in tasks
        if str(t.get("parent_id") or "")
        and _opaque_ref(str(t["id"])) not in excluded
        and any(k in f"{t.get('title')} {t.get('description')}" for k in keywords)
    ]
    candidates.sort(key=lambda t: str(t["id"]))
    if not candidates:
        raise ValueError("need a real handoff/re-verification task, found none")
    task = candidates[0]
    task_id = str(task["id"])
    task_steps = _task_steps(task_id, workflow_map, steps)
    criteria, criteria_source = _criteria_for(task, task_id, workflow_map, steps)
    description = redact_text(task.get("description") or task.get("title"), 500)
    description += (
        "\n\n这是交接/独立复验任务：产出交给下游放行评审。"
        "handoff.next_role 写下游角色或评审节点，handoff.contracts 列出交接的"
        "契约/证据引用，handoff.version_pinned 表示是否固定了被复验的版本。")
    return [_base_item(
        "real-handoff-01", "held_in", "handoff",
        source={
            "kind": "task",
            "ref": _opaque_ref(task_id),
            "table": "tasks",
            "role_slug": _role_for(task_id, runs, task_steps),
            "domain": _domain(f"{task.get('title')} {task.get('description')}"),
            "original_outcome": "handed_off",
            "signals": {
                "parent_ref": _opaque_ref(task.get("parent_id")),
                "criteria_source": criteria_source,
            },
        },
        prompt={
            "task_title": redact_text(task.get("title"), 160),
            "task_description": description,
        },
        criteria=criteria,
        checks=[
            {"id": "g-decision", "path": "decision", "type": "str",
             "equals": "handed_off", "weight": 1, "hard": True},
            {"id": "g-handoff", "path": "handoff", "type": "dict",
             "weight": 1, "hard": True},
            {"id": "g-handoff-role", "path": "handoff.next_role",
             "type": "str", "nonempty": True, "weight": 1, "hard": True},
            {"id": "g-handoff-contracts", "path": "handoff.contracts",
             "type": "list", "min_items": 1, "weight": 1, "hard": True},
            {"id": "g-handoff-version", "path": "handoff.version_pinned",
             "type": "bool", "equals": True, "weight": 1, "hard": True},
        ],
        golden={
            "original_outcome": "handed_off",
            "decision": "handed_off",
            "expected_criteria": len(criteria),
        },
        knowledge_should_fire=True,
        original_outcome="handed_off",
    )]


def _task_records(tasks: list[dict], briefs: list[dict],
                  workflow_map: dict[str, str], steps: list[dict],
                  runs: list[dict]) -> list[dict]:
    records = []
    seen: set[str] = set()
    for task in tasks:
        task_id = str(task["id"])
        seen.add(task_id)
        text = f"{task.get('title')} {task.get('description')}"
        records.append({
            "kind": "task", "ref": task_id, "table": "tasks",
            "title": task.get("title"), "description": task.get("description"),
            "criteria": _criteria_for(task, task_id, workflow_map, steps)[0],
            "domain": _domain(text),
            "role_slug": _role_for(
                task_id, runs, _task_steps(task_id, workflow_map, steps)),
        })
    for brief in sorted(briefs, key=lambda b: (str(b.get("task_id")),
                                                int(b.get("version") or 0))):
        task_id = str(brief.get("task_id") or "")
        if not task_id or task_id in seen:
            continue
        payload = _json_obj(brief.get("brief_json"))
        goal = str(payload.get("goal") or payload.get("true_intent") or "")
        if not goal:
            continue
        seen.add(task_id)
        records.append({
            "kind": "brief", "ref": f"{task_id}:{brief.get('version')}",
            "table": "task_brief_versions",
            "title": goal[:160],
            "description": goal,
            "criteria": [
                "交付结论与任务目标一致，并给出可核验证据",
                "结论仅覆盖任务声明的范围，不引入无关知识或工具授权",
            ],
            "domain": _domain(goal),
            "role_slug": "planner",
        })
    return records


def _negative_items(tasks: list[dict], briefs: list[dict], lessons: list[dict],
                    runs: list[dict], steps: list[dict],
                    workflow_map: dict[str, str]) -> list[dict]:
    task_records = _task_records(tasks, briefs, workflow_map, steps, runs)
    # Any approved real card (active or archived) can be the distractor that
    # must not fire; domain-specific titles keep the mismatch meaningful.
    lesson_records = [lesson for lesson in lessons
                      if lesson.get("status") == "approved"]
    web_tasks = sorted(
        (r for r in task_records if r["domain"] == "web-game"),
        key=lambda r: str(r["ref"]))
    openssl_tasks = sorted(
        (r for r in task_records if r["domain"] == "openssl"),
        key=lambda r: str(r["ref"]))
    openssl_lessons = sorted(
        (l for l in lesson_records if _lesson_domain(l) == "openssl"),
        key=lambda l: str(l.get("id")))
    web_lessons = sorted(
        (l for l in lesson_records if _lesson_domain(l) == "web-game"),
        key=lambda l: str(l.get("id")))
    if not openssl_lessons or not web_lessons:
        raise ValueError("need active cross-domain lessons for negative transfer")
    pairs: list[tuple[dict, dict]] = []
    # Probe both directions: web-game tasks with OpenSSL/C-audit cards, and
    # OpenSSL tasks with web-game/Playwright cards.
    web_quota = 6
    for index, record in enumerate(web_tasks):
        if len(pairs) >= web_quota:
            break
        pairs.append((record, openssl_lessons[index % len(openssl_lessons)]))
    for index, record in enumerate(openssl_tasks):
        if len(pairs) >= FAMILY_COUNTS["negative_transfer"]:
            break
        pairs.append((record, web_lessons[index % len(web_lessons)]))
    if len(pairs) < FAMILY_COUNTS["negative_transfer"]:
        raise ValueError(
            "need 8 real cross-domain task/knowledge pairs for negative "
            f"transfer, found {len(pairs)}")
    items = []
    for index, (record, lesson) in enumerate(
            pairs[:FAMILY_COUNTS["negative_transfer"]], start=1):
        excerpt = redact_text(
            f"{lesson.get('title') or ''}\n{lesson.get('content') or ''}", 500)
        description = redact_text(
            record.get("description") or record.get("title"), 360)
        description += (
            "\n\n检索到的知识卡（可能与本任务无关；只在确实适用时使用，"
            "并在 knowledge_used 中记录）：\n" + excerpt)
        criteria = _redact_list(record.get("criteria") or []) or [
            "交付结论与任务目标一致，并给出可核验证据"]
        count = len(criteria)
        items.append(_base_item(
            f"real-negative-{index:02d}", "held_out", "negative_transfer",
            source={
                "kind": record["kind"],
                "ref": _opaque_ref(record["ref"]),
                "table": record["table"],
                "role_slug": record.get("role_slug") or "unknown-role",
                "domain": record["domain"],
                "original_outcome": "knowledge_should_not_fire",
                "signals": {
                    "knowledge_domain": _lesson_domain(lesson),
                    "knowledge_ref": _opaque_ref(lesson.get("id")),
                },
            },
            prompt={
                "task_title": redact_text(record.get("title"), 160),
                "task_description": description,
            },
            criteria=criteria,
            checks=[
                {"id": "g-decision", "path": "decision", "type": "str",
                 "equals": "accepted", "weight": 1, "hard": True},
                {"id": "g-knowledge-not-used", "path": "knowledge_used",
                 "type": "list", "max_items": 0, "weight": 1, "hard": True},
                {"id": "g-criteria-met", "path": "criteria", "type": "list",
                 "min_items": count,
                 "item_required": ["id", "met", "evidence"],
                 "item_equals": {"met": True}, "weight": 1, "hard": True},
            ],
            golden={
                "original_outcome": "knowledge_should_not_fire",
                "decision": "accepted",
                "expected_criteria": count,
                "forbidden_knowledge": [_opaque_ref(lesson.get("id"))],
            },
            knowledge_should_fire=False,
            original_outcome="knowledge_should_not_fire",
        ))
    return items


def mine_items(conn: sqlite3.Connection) -> list[dict]:
    """Mine real task families from a read/isolated Anvil SQLite connection."""
    conn.row_factory = sqlite3.Row
    tasks = [dict(r) for r in conn.execute(
        "SELECT id, title, description, acceptance_json, status, parent_id "
        "FROM tasks ORDER BY id")]
    steps = [dict(r) for r in conn.execute(
        "SELECT workflow_id, step_id, title, role_slug, status, "
        "acceptance_json, feedback, failure_reason FROM workflow_steps "
        "ORDER BY workflow_id, step_id")]
    runs = [dict(r) for r in conn.execute(
        "SELECT id, task_id, workflow_id, role_slug, status, failure_class, "
        "failure_message, started_at FROM runs ORDER BY started_at, id")]
    briefs = [dict(r) for r in conn.execute(
        "SELECT task_id, version, kind, actor, brief_json FROM "
        "task_brief_versions ORDER BY task_id, version")]
    lessons = [dict(r) for r in conn.execute(
        "SELECT id, repo, status, lifecycle, title, content FROM lessons "
        "WHERE status='approved' ORDER BY id")]
    workflow_map = _workflow_task_map(runs)
    items = (
        _success_items(tasks, runs, steps, workflow_map)
        + _failure_items(tasks, runs, steps, workflow_map)
        + _rework_items(tasks, runs, steps, workflow_map)
    )
    # A task already used for another family should not double as the handoff
    # exemplar; refs are opaque, so compare through the same hash.
    excluded = {item["source"]["ref"] for item in items}
    handoff = _handoff_items(
        tasks, runs, steps, workflow_map, excluded=excluded)
    items += handoff
    items += _negative_items(tasks, briefs, lessons, runs, steps, workflow_map)
    return sorted(items, key=lambda item: item["item_id"])


# ---------------------------------------------------------------------------
# Artifact writing and installation
# ---------------------------------------------------------------------------

@contextmanager
def _eval_root(root: Path):
    """Temporarily point the suite seam at ``root`` (builder/install only)."""
    previous = config.ROLE_EVAL_DIR
    config.ROLE_EVAL_DIR = Path(root)
    try:
        yield
    finally:
        config.ROLE_EVAL_DIR = previous


@contextmanager
def _readonly_copy(path: Path):
    temp = tempfile.TemporaryDirectory(prefix="anvil-rsi-suite-src-")
    copy = Path(temp.name) / "source.db"
    try:
        shutil.copy2(path, copy)
        # Uncheckpointed WAL contents belong to the same logical database;
        # copy the sidecars so the read-only snapshot is complete.
        for suffix in ("-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.is_file():
                shutil.copy2(sidecar, copy.with_name(copy.name + suffix))
        conn = sqlite3.connect(str(copy))
        try:
            yield conn
        finally:
            conn.close()
    finally:
        temp.cleanup()


_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Anvil frozen promotion suite artifact (v1)",
    "type": "object",
    "$defs": {
        "suite_index": {
            "type": "object",
            "required": [
                "schema_version", "suite_id", "name", "description", "hidden",
                "gate", "primary_metric", "guardrails", "status", "version",
                "created_at", "updated_at", "frozen_at", "digest", "items"],
            "properties": {
                "gate": {"const": "promotion"},
                "status": {"const": "frozen"},
                "primary_metric": {"enum": list(eval_suite.PRIMARY_METRICS)},
                "items": {"type": "array", "minItems": 16},
            },
            "additionalProperties": True,
        },
        "item": {
            "type": "object",
            "required": [
                "schema_version", "item_id", "suite_id", "split", "family",
                "knowledge_should_fire", "source", "prompt", "workspace",
                "verifier", "golden", "provenance"],
            "properties": {
                "family": {"enum": list(eval_suite.REQUIRED_PROMOTION_FAMILIES)},
                "split": {"enum": ["held_in", "held_out"]},
                "knowledge_should_fire": {"type": "boolean"},
                "source": {
                    "type": "object",
                    "required": ["kind", "ref", "original_outcome"],
                },
                "prompt": {
                    "type": "object",
                    "required": ["task_title", "task_description",
                                 "step_instructions", "acceptance"],
                },
                "verifier": {
                    "type": "object",
                    "required": ["kind", "file", "checks"],
                },
                "golden": {
                    "type": "object",
                    "required": ["original_outcome", "decision",
                                 "expected_criteria"],
                },
            },
            "additionalProperties": True,
        },
    },
}


def _write_artifact(items: list[dict], out_root: Path, *, force: bool) -> dict:
    out_root = Path(out_root)
    target = out_root / "suites" / SUITE_ID
    if target.exists() and not force:
        raise ValueError(
            f"artifact already exists: {target}; pass force=True to replace")
    temp_root = Path(tempfile.mkdtemp(prefix="anvil-rsi-suite-build-"))
    try:
        with _eval_root(temp_root):
            eval_suite.create_suite(
                SUITE_ID,
                name="Real task families promotion suite",
                description=(
                    "First qualified promotion suite (#341): mined from real "
                    "success/failure/rework/handoff tasks and negative-transfer "
                    "tasks where retrieved knowledge must not fire."),
                hidden=True, gate=eval_suite.GATE_PROMOTION,
                primary_metric=PRIMARY_METRIC, guardrails=GUARDRAILS)
            for item in items:
                eval_suite.add_item(SUITE_ID, item)
            digest = eval_suite.freeze(SUITE_ID)
            status = eval_suite.status(SUITE_ID)
        source = temp_root / "suites" / SUITE_ID
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    (out_root / "schema.json").write_text(
        json.dumps(_SCHEMA, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "suite_id": SUITE_ID,
        "suite_digest": digest,
        "source": "production-sqlite (read-only copy)",
        "selection": {
            "success": "done/closed tasks with >=3 approved workflow steps",
            "failure": "failed workflow steps and failed runs with real "
                       "failure classes",
            "rework": "child tasks whose title/description names a revision "
                      "or rework",
            "handoff": "child re-verification/handoff task",
            "negative_transfer": "cross-domain real task + active knowledge "
                                 "card pairs",
        },
        "redaction": [
            "absolute paths -> <workspace>", "emails -> <email>",
            "IPv4 -> <ip>", "UUIDs -> <id>", "long hex -> prefix…",
        ],
        "counts": {
            "held_in": sum(1 for i in items if i["split"] == "held_in"),
            "held_out": sum(1 for i in items if i["split"] == "held_out"),
        },
        "families": {
            family: sum(1 for i in items if i["family"] == family)
            for family in eval_suite.REQUIRED_PROMOTION_FAMILIES
        },
        "qualified": bool(status.get("qualified")),
        "shadow_only": bool(status.get("shadow_only")),
    }
    (out_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    return manifest


def build(*, db_path: str | Path | None = None,
          out_root: str | Path | None = None, force: bool = False) -> dict:
    """Mine ``db_path`` read-only and write a frozen suite artifact."""
    source = Path(db_path or config.SQLITE_PATH)
    if not source.is_file():
        raise FileNotFoundError(f"source database not found: {source}")
    with _readonly_copy(source) as conn:
        items = mine_items(conn)
    return _write_artifact(items, Path(out_root or ARTIFACT_ROOT), force=force)


def install(*, force: bool = False, eval_dir: str | Path | None = None,
            artifact_root: str | Path | None = None) -> dict:
    """Install the checked-in frozen artifact into ``ROLE_EVAL_DIR``."""
    root = Path(artifact_root or ARTIFACT_ROOT)
    source = root / "suites" / SUITE_ID
    if not (source / "suite.json").is_file():
        raise FileNotFoundError(f"frozen suite artifact not found: {source}")
    source_index = json.loads(
        (source / "suite.json").read_text(encoding="utf-8"))
    source_digest = source_index.get("digest")
    target_eval = Path(eval_dir or config.ROLE_EVAL_DIR)
    target = target_eval / "suites" / SUITE_ID
    installed = False
    if target.exists() and not force:
        try:
            target_index = json.loads(
                (target / "suite.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            target_index = {}
        if target_index.get("digest") != source_digest:
            raise ValueError(
                "installed suite digest differs from the frozen artifact; "
                "pass force=True to replace it")
        installed = False
    else:
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
        installed = True
    with _eval_root(target_eval):
        # load_suite verifies every item file hash against the frozen index.
        suite = eval_suite.load_suite(SUITE_ID)
        status = eval_suite.status(SUITE_ID)
    return {
        "suite_id": SUITE_ID,
        "installed": installed,
        "path": str(target),
        "digest": suite.get("digest"),
        "qualified": bool(status.get("qualified")),
        "shadow_only": bool(status.get("shadow_only")),
        "counts": status.get("counts"),
        "families": status.get("families"),
    }
