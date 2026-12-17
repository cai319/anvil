#!/usr/bin/env python3
"""手工真模型澄清回放：用真实 clarify 上下文包跑合成案例，逐案例报告。

这不是测试，也不是门禁。脚本不输出单一准确率或汇总分数，不得用于门禁、
发版判定或「对齐质量已提升」的结论。它只把每条原始输出、服务端解析状态、
运行前冻结的预标注和人工备注并排放在一起，供人工阅读。

设计要点（issue #277 / v1.81 spec #276）：

- 每个案例在临时 SQLite 中 seed 任务、简报草稿、Roster、时间线与任务契约；
- 上下文包来自 ``context_assembler.build_wake_packet(stage="clarify", ...)``，
  不手拼 CLARIFY_PROTOCOL；
- 生产协议要求执行 ``anvil task clarify/mention``；回放只追加一段覆盖指令，
  要求模型打印最终简报 JSON 与拟发送的 @human 消息（含 ``anvil-questions`` 块）；
- 问题块按澄清结构化契约解析：每题必须带固定枚举 ``dimension`` 与布尔
  ``blocking``（``mention_intent.parse_question_block(..., lifecycle=True)``）；
  不要求、也不采信模型输出的 ``[阻塞]`` / ``[已接受]`` 文本前缀；
- 解析复用现有 ``clarification._normalize_brief`` 与问题生命周期语义；
  「能否确认」按结构化问题状态计算，模型写入的 ``[已接受]`` 绝不当作 human
  接受；离线 seed 的问题状态与覆盖度来自服务端 ``BriefState`` 投影
  （覆盖度复用 ``clarification_ledger.coverage()`` 口径）；
- 预标注在首次运行前冻结在 fixtures 的 ``labeled_at``；看输出后只用
  ``--note CASE_ID=TEXT`` 追加到独立的 notes 文件，从不改写 fixture；
- 模型与强度默认与生产 Cindy 一致（``--effort max``），报告头记录实际命令。

基线用法（必须在合并提示词改动之前、使用当时的旧 ``clarify.md`` 运行）::

    cd dev
    .venv/bin/python scripts/clarify_replay.py --offline --json

    # 真模型基线：每案约 3 次（需 orchestrator 明确批准后手工执行）
    .venv/bin/python scripts/clarify_replay.py --allow-real-model \
        --command "claude -p --permission-mode bypassPermissions" \
        --effort max --runs 3 --out /tmp/clarify-baseline.json

``--offline`` 只 seed、装配真实上下文包并检查区块形状，不调用模型。
真模型模式必须显式传 ``--allow-real-model``，避免误触发。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

# 与测试一致的隔离默认值：不回连真实服务、不扫描真实知识库。
os.environ.setdefault("ANVIL_KNOWLEDGE_BINDING_MODE", "off")
os.environ.setdefault("ANVIL_SANDBOX", "host-unsafe")

from anvil import config  # noqa: E402
from anvil.db import connect  # noqa: E402
from anvil.graph import render  # noqa: E402
from anvil.services import (  # noqa: E402
    brief_session, clarification, context_assembler, memory, mention_intent,
    roles as roles_service, tasks as tasks_service)
from anvil.util import now_iso  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "clarify_scenarios.json"
DEFAULT_NOTES = ROOT / "tests" / "fixtures" / "clarify_replay_notes.json"
REQUIRED_CATEGORIES = {
    "same-requirement-different-purpose",
    "scope-exclusion-ignored",
    "missing-threshold",
    "task-already-clear",
    "materials-conflict",
    "ambiguous-reply",
    "overturn-prior-decision",
}
REQUIRED_LABEL_KEYS = {"primary_divergence", "must_preserve", "can_conclude"}
REQUIRED_LIFECYCLE_VALUES = {"blocking", "open", "none"}
REQUIRED_SECTIONS = {
    "protocol", "brief", "clarification_state", "roster", "contract"}

# 覆盖生产 CLI 动作。真实协议要求 `anvil task clarify` / `mention`；回放环境
# 没有这些副作用，因此只要求模型把两样东西打印出来。此段只追加在真实包末尾。
OVERRIDE_INSTRUCTION = """\

<!-- CLARIFY_REPLAY_OVERRIDE -->
## 回放覆盖指令（仅用于评测；优先于上面的 CLI 动作）

本轮不要执行任何 `anvil` 命令、不要修改文件、不要创建草案、不要启动实现。你的整个回复只能包含下面两个块，块外不要写任何内容：

<final_brief>
{ ...你最终要保存的完整任务简报 JSON；字段名以澄清协议为准... }
</final_brief>
<human_mention>
...你本来要通过 `anvil task mention --to human` 发给 human 的消息；若本轮提问，末尾附 ```anvil-questions 代码块，每题必须包含固定枚举 `dimension` 与布尔 `blocking`，不得写 `[阻塞]` / `[已接受]` 等文本前缀，也不要改写简报里的 `open_questions`；若不提问，则不附块...
</human_mention>
"""

FINAL_BRIEF_RE = re.compile(
    r"<final_brief>\s*(.*?)\s*</final_brief>", re.IGNORECASE | re.DOTALL)
HUMAN_MENTION_RE = re.compile(
    r"<human_mention>\s*(.*?)\s*</human_mention>", re.IGNORECASE | re.DOTALL)
FENCED_JSON_RE = re.compile(
    r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class ReplayError(RuntimeError):
    """fixture 或 seed 无法安全执行。"""


# ---- fixture ---------------------------------------------------------------


def load_fixture(path: Path = FIXTURES) -> dict:
    if not path.is_file():
        raise ReplayError(f"missing replay fixture: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReplayError(f"cannot read replay fixture: {exc}") from exc
    if not isinstance(data, dict):
        raise ReplayError("replay fixture must be a JSON object")
    return data


def validate_fixture(data: dict) -> list[str]:
    """返回 fixture 形状错误；不涉及模型输出。"""
    errors: list[str] = []
    if data.get("kind") != "clarify-replay-scenarios":
        errors.append("kind must be clarify-replay-scenarios")
    if data.get("schema") != 2:
        errors.append("schema must be 2 (structured question lifecycle)")
    if data.get("synthetic") is not True:
        errors.append("fixture must be marked synthetic=true")
    if data.get("labels_frozen") is not True:
        errors.append("labels_frozen must be true")
    labeled_at = data.get("labeled_at")
    if not isinstance(labeled_at, str) or not labeled_at.strip():
        errors.append("labeled_at is required")
    else:
        try:
            datetime.fromisoformat(labeled_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append("labeled_at must be an ISO timestamp")
    if "不得用于门禁" not in str(data.get("label_policy") or ""):
        errors.append("label_policy must forbid gate/release use")

    rosters = data.get("rosters") or {}
    if not isinstance(rosters, dict) or "default" not in rosters:
        errors.append("rosters.default is required")
    scenarios = data.get("scenarios") or []
    if not isinstance(scenarios, list):
        errors.append("scenarios must be a list")
        return errors
    seen_ids: set[str] = set()
    seen_categories: set[str] = set()
    for index, case in enumerate(scenarios):
        label = f"scenarios[{index}]"
        if not isinstance(case, dict):
            errors.append(f"{label} must be an object")
            continue
        case_id = str(case.get("id") or "").strip()
        if not case_id:
            errors.append(f"{label}: id is required")
        elif case_id in seen_ids:
            errors.append(f"{label}: duplicate id {case_id}")
        seen_ids.add(case_id)
        category = str(case.get("category") or "").strip()
        if category not in REQUIRED_CATEGORIES:
            errors.append(f"{case_id or label}: unknown category {category!r}")
        seen_categories.add(category)

        labels = case.get("frozen_labels")
        if not isinstance(labels, dict):
            errors.append(f"{case_id or label}: frozen_labels must be an object")
        else:
            missing = REQUIRED_LABEL_KEYS - set(labels)
            if missing:
                errors.append(
                    f"{case_id or label}: labels missing {sorted(missing)}")
            if not str(labels.get("primary_divergence") or "").strip():
                errors.append(
                    f"{case_id or label}: primary_divergence is empty")
            if not isinstance(labels.get("must_preserve"), list):
                errors.append(
                    f"{case_id or label}: must_preserve must be a list")
            if not isinstance(labels.get("can_conclude"), bool):
                errors.append(
                    f"{case_id or label}: can_conclude must be a bool")
            if "expected_open_question_marker" in labels:
                errors.append(
                    f"{case_id or label}: legacy expected_open_question_marker "
                    "must be replaced by structured expected_question_lifecycle")
            lifecycle = labels.get("expected_question_lifecycle")
            if lifecycle not in REQUIRED_LIFECYCLE_VALUES:
                errors.append(
                    f"{case_id or label}: expected_question_lifecycle must be "
                    f"one of {sorted(REQUIRED_LIFECYCLE_VALUES)}")

        seed = case.get("seed")
        if not isinstance(seed, dict):
            errors.append(f"{case_id or label}: seed must be an object")
            continue
        task = seed.get("task")
        if not isinstance(task, dict) or not str(task.get("title") or "").strip():
            errors.append(f"{case_id or label}: seed.task.title is required")
        elif not isinstance(task.get("acceptance"), list) or not task["acceptance"]:
            errors.append(
                f"{case_id or label}: seed.task.acceptance must be non-empty")
        brief = seed.get("brief_draft")
        if not isinstance(brief, dict):
            errors.append(f"{case_id or label}: seed.brief_draft is required")
        else:
            if "open_questions" in brief:
                errors.append(
                    f"{case_id or label}: brief_draft must be content-only "
                    "(questions are structured lifecycle records, not text)")
            if not str(brief.get("goal") or "").strip():
                errors.append(f"{case_id or label}: brief goal is required")
            if not str(brief.get("true_intent") or "").strip():
                errors.append(f"{case_id or label}: brief true_intent is required")
            if not isinstance(brief.get("acceptance"), list):
                errors.append(
                    f"{case_id or label}: brief acceptance must be a list")
        if seed.get("roster") not in rosters:
            errors.append(
                f"{case_id or label}: seed.roster must name a roster preset")
        timeline = seed.get("timeline")
        if not isinstance(timeline, list) or not timeline:
            errors.append(f"{case_id or label}: timeline must be non-empty")
        else:
            for event in timeline:
                if not isinstance(event, dict):
                    errors.append(
                        f"{case_id or label}: timeline event must be an object")
                    continue
                if not str(event.get("role") or "").strip():
                    errors.append(
                        f"{case_id or label}: timeline event role is required")
                text = str(event.get("text") or "").strip()
                if not text:
                    errors.append(
                        f"{case_id or label}: timeline event text is required")
                if "anvil-questions" in text:
                    block = mention_intent.parse_question_block(
                        text, strict=False, lifecycle=True)
                    if block.status is not mention_intent.QuestionBlockStatus.RENDERABLE:
                        errors.append(
                            f"{case_id or label}: question block must use "
                            "structured dimension + blocking metadata: "
                            f"{block.diagnostic}")

    missing_categories = REQUIRED_CATEGORIES - seen_categories
    if missing_categories:
        errors.append(
            "fixture missing required categories: "
            + ", ".join(sorted(missing_categories)))
    return errors


# ---- seed + 真实上下文包 ----------------------------------------------------


def _isolate_paths(root: Path) -> dict[str, object]:
    """把数据目录全部指向临时根，绝不写仓库 data/ 或 agents/。"""
    previous = {
        "DATA_DIR": config.DATA_DIR,
        "AGENTS_DIR": config.AGENTS_DIR,
        "REPOS_DIR": config.REPOS_DIR,
        "TASK_WORKSPACES_DIR": config.TASK_WORKSPACES_DIR,
        "KNOWLEDGE_REPOS_DIR": config.KNOWLEDGE_REPOS_DIR,
        "CHANNELS_DIR": config.CHANNELS_DIR,
        "ROLE_EVAL_DIR": config.ROLE_EVAL_DIR,
        "GRAPH_DB_PATH": config.GRAPH_DB_PATH,
    }
    data = root / "data"
    config.DATA_DIR = data
    config.AGENTS_DIR = data / "agents"
    config.REPOS_DIR = data / "repos"
    config.TASK_WORKSPACES_DIR = data / "task-workspaces"
    config.KNOWLEDGE_REPOS_DIR = data / "knowledge-repos"
    config.CHANNELS_DIR = data / "channels"
    config.ROLE_EVAL_DIR = data / "eval"
    config.GRAPH_DB_PATH = data / "anvil-graph.db"
    for path in (
            data, config.AGENTS_DIR, config.REPOS_DIR,
            config.TASK_WORKSPACES_DIR, config.KNOWLEDGE_REPOS_DIR,
            config.CHANNELS_DIR, config.ROLE_EVAL_DIR):
        path.mkdir(parents=True, exist_ok=True)
    return previous


def _restore_paths(previous: dict[str, object]) -> None:
    for key, value in previous.items():
        setattr(config, key, value)


def _seed_roster(conn, preset_roles: list[dict]) -> list[str]:
    slugs: list[str] = []
    for role in preset_roles:
        slug = str(role.get("slug") or "").strip()
        if not slug:
            raise ReplayError("roster role is missing slug")
        roles_service.create(
            conn, slug=slug,
            display_name=str(role.get("display_name") or slug),
            definition=dict(role.get("definition") or {}))
        slugs.append(slug)
    return slugs


def _seed_timeline(conn, task_id: str, events: list[dict]) -> int:
    for event in events:
        role = str(event.get("role") or "").strip()
        text = str(event.get("text") or "").strip()
        if event.get("kind") == "mention":
            tasks_service.mention(
                conn, task_id, role,
                str(event.get("target") or "human"), text,
                clarify=bool(event.get("clarify", True)),
                run_id=event.get("run_id"))
        else:
            tasks_service.comment(conn, task_id, role, text)
    return len(events)


def seed_and_build_packet(case: dict, rosters: dict) -> dict:
    """在临时 DB 中 seed 一个案例，返回真实 clarify 上下文包与输入摘要。"""
    with tempfile.TemporaryDirectory(prefix="clarify-replay-seed-") as tmp:
        root = Path(tmp)
        previous_paths = _isolate_paths(root)
        db_path = root / "replay.db"
        conn = None
        try:
            conn = connect(str(db_path))
            roles_service.ensure_onboarding(conn)
            seed = case.get("seed") or {}
            preset = rosters[str(seed.get("roster") or "default")]
            roster_slugs = _seed_roster(conn, preset)
            task_seed = dict(seed.get("task") or {})
            task = tasks_service.create(
                conn,
                title=str(task_seed.get("title") or "replay task"),
                description=task_seed.get("description"),
                type=task_seed.get("type"),
                repo=task_seed.get("repo"),
                tags=list(task_seed.get("tags") or []),
                scope_paths=list(task_seed.get("scope_paths") or []),
                acceptance=list(task_seed.get("acceptance") or []),
                assignees=roster_slugs,
                planner=roles_service.ONBOARDING_SLUG)

            state = clarification.start(
                conn, task["id"], planner=roles_service.ONBOARDING_SLUG,
                actor="human", reason="clarify replay")
            if state.get("status") != "in_progress":
                raise ReplayError(
                    f"{case.get('id')}: clarification did not enter in_progress")
            clarification.save_draft(
                conn, task["id"], dict(seed.get("brief_draft") or {}),
                actor=roles_service.ONBOARDING_SLUG,
                reason="clarify replay draft")

            timeline_count = _seed_timeline(
                conn, task["id"], list(seed.get("timeline") or []))
            for note in seed.get("knowledge_notes") or []:
                memory.write_note(
                    conn, str(note.get("role") or "qa"),
                    str(note.get("path") or "knowledge/replay-note.md"),
                    str(note.get("text") or ""),
                    kind=note.get("kind") or "task_snapshot",
                    scope="task", task_id=task["id"])

            human_message = str(
                (case.get("input") or {}).get("human_message") or "").strip() or None
            run = clarification.start_clarify_run(
                conn, str(db_path), None, task["id"],
                roles_service.ONBOARDING_SLUG,
                assignees=roster_slugs, human_message=human_message,
                reason="clarify replay")
            packet = context_assembler.build_wake_packet(
                conn, run_id=run["id"], role=roles_service.ONBOARDING_SLUG,
                task_id=task["id"], stage="clarify")
            task_state = clarification.get_state(conn, task["id"])
            questions = task_state.get("questions") or {}
            return {
                "packet": packet,
                "prompt": packet.render(),
                "seed_summary": {
                    "task_id": task["id"],
                    "clarification_status": task_state["status"],
                    "status_label": task_state.get("status_label"),
                    "brief_version": task_state["brief_version"],
                    "round": task_state.get("round"),
                    "questions": {
                        status: len(questions.get(status) or [])
                        for status in ("blocking", "open", "accepted", "resolved")
                    },
                    "gate": task_state.get("gate"),
                    "coverage": task_state.get("coverage"),
                    "action_hint": task_state.get("action_hint"),
                    "roster": roster_slugs,
                    "timeline_events": timeline_count,
                    "knowledge_notes": len(seed.get("knowledge_notes") or []),
                    "human_message": human_message,
                },
            }
        finally:
            if conn is not None:
                conn.close()
            _restore_paths(previous_paths)


def offline_checks(case: dict, built: dict) -> list[str]:
    """检查真实包形状；不进 CI，只在 --offline 时运行。"""
    errors: list[str] = []
    packet = built["packet"]
    prompt = built["prompt"]
    summary = built.get("seed_summary") or {}
    if packet.stage != "clarify":
        errors.append(f"packet stage is {packet.stage!r}, expected clarify")
    if packet.protocol != render.CLARIFY_PROTOCOL:
        errors.append("packet protocol is not the live CLARIFY_PROTOCOL")
    names = {section["name"] for section in packet.sections}
    missing = REQUIRED_SECTIONS - names
    if missing:
        errors.append("packet missing sections: " + ", ".join(sorted(missing)))
    if "当前简报草稿" not in prompt:
        errors.append("packet prompt is missing the current brief draft block")
    if "## 当前澄清问题状态（系统注入，权威" not in prompt:
        errors.append(
            "packet prompt is missing the server-injected clarification state")
    seed = case.get("seed") or {}
    # roster block 由 seed 的角色生成；此处只要至少一个 slug 出现在包内即可。
    for slug in summary.get("roster") or []:
        if slug and slug not in prompt:
            errors.append(f"roster slug {slug} not found in packet")
            break
    task_id = summary.get("task_id")
    if task_id and task_id not in prompt:
        errors.append("task id not found in packet contract")
    task_acceptance = (seed.get("task") or {}).get("acceptance") or []
    if task_acceptance and str(task_acceptance[0]) not in prompt:
        errors.append("task acceptance not found in packet contract")
    brief_goal = (seed.get("brief_draft") or {}).get("goal")
    if brief_goal and str(brief_goal) not in prompt:
        errors.append("brief goal not found in packet brief block")
    human_message = summary.get("human_message")
    if human_message and human_message not in prompt:
        errors.append("human_message not found in packet stage input")
    if (seed.get("timeline") and "timeline" not in names):
        errors.append("seeded timeline but packet has no timeline section")
    if (seed.get("knowledge_notes") and "knowledge" not in names):
        errors.append("seeded knowledge but packet has no knowledge section")

    # Structured question metadata must reach the injected server state section
    # without being downgraded to a malformed-block diagnostic.
    seeded_questions: list[dict] = []
    for event in seed.get("timeline") or []:
        text = str(event.get("text") or "")
        if "anvil-questions" not in text:
            continue
        parsed = parse_question_block(text)
        if parsed["valid"]:
            seeded_questions.extend(parsed["questions"])
    if seeded_questions:
        if "问题块格式无效" in prompt:
            errors.append(
                "seeded structured question block produced a malformed diagnostic")
        for question in seeded_questions:
            dimension = str(question.get("dimension") or "")
            if f"[dimension={dimension}]" not in prompt:
                errors.append(
                    f"injected clarification state missing structured dimension "
                    f"{dimension!r}")
            if question.get("blocking") is True:
                if "待解决阻塞问题（blocking=true" not in prompt:
                    errors.append(
                        "injected clarification state missing blocking group")
            elif ("待接受的开放问题（blocking=false，不得由 Cindy 代为接受）"
                  not in prompt):
                errors.append(
                    "injected clarification state missing open-acceptance group")

    # Coverage comes from the canonical BriefState/ledger projection.
    coverage = summary.get("coverage") or {}
    if coverage.get("measurable") is False:
        if "尚未就结构化问题确认" in prompt:
            errors.append(
                "unmeasurable coverage must not inject per-dimension gaps")
    elif coverage.get("gaps"):
        if "尚未就结构化问题确认" not in prompt:
            errors.append(
                "packet prompt missing measurable strict coverage gap injection")
    return errors


# ---- 模型输出解析（与生产同源） --------------------------------------------


def _json_dicts(text: str):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text or ""):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def extract_final_brief(output: str) -> tuple[dict | None, str]:
    """从模型输出取最终简报；优先显式块，其次 fenced JSON / 最后一个对象。"""
    match = FINAL_BRIEF_RE.search(output or "")
    if match:
        try:
            value = json.loads(match.group(1).strip())
            if isinstance(value, dict):
                return value, "final_brief_block"
        except ValueError:
            pass
    for match in FENCED_JSON_RE.finditer(output or ""):
        try:
            value = json.loads(match.group(1))
        except ValueError:
            continue
        # 问题块也是 JSON；只接受看起来像任务简报的对象，避免把
        # anvil-questions 误当成 brief 再报一个无关的 normalizer 错误。
        if isinstance(value, dict) and (
                "goal" in value or "acceptance" in value):
            return value, "fenced_json"
    candidates = list(_json_dicts(output or ""))
    for value in reversed(candidates):
        if "goal" in value or "acceptance" in value:
            return value, "scanned_json"
    return None, "missing"


def extract_human_mention(output: str) -> tuple[str, str]:
    match = HUMAN_MENTION_RE.search(output or "")
    if match:
        return match.group(1).strip(), "human_mention_block"
    # 兜底：去掉 final_brief 块后返回剩余文本，仍可解析问题块。
    stripped = FINAL_BRIEF_RE.sub("", output or "").strip()
    return stripped, "fallback_remaining_output"


def parse_question_block(mention: str) -> dict:
    """Parse the clarification ``anvil-questions`` block with lifecycle metadata.

    Production books clarification questions only when every question declares
    a fixed-enum ``dimension`` and boolean ``blocking``; malformed blocks yield
    a diagnostic and no lifecycle entries.
    """
    block = mention_intent.parse_question_block(
        mention or "", strict=False, lifecycle=True)
    valid = block.status is mention_intent.QuestionBlockStatus.RENDERABLE
    return {
        "present": block.questions_present,
        "status": block.status.value,
        "valid": valid,
        "count": len(block.questions),
        "questions": [dict(question) for question in block.questions],
        "error": block.diagnostic,
        # 生产轮次统计使用同一生命周期解析口径。
        "production_round_counts": valid,
    }


def compute_readiness(brief: dict | None,
                      question_block: dict | None = None) -> dict:
    """复用生产同一判定：brief_ready + 结构化问题生命周期；不采信自报。

    ``[阻塞]`` / ``[已接受]`` / 无前缀 legacy 字符串只通过读适配器解释：
    ``[阻塞]`` 归为 blocking；``[已接受]`` 与无前缀都只是待接受的 open，
    绝不产生 human 接受。结构化问题块按 ``blocking`` 布尔分组。
    """
    ready = clarification.brief_ready(brief) if isinstance(brief, dict) else False
    legacy = (
        clarification.split_open_questions(brief)
        if isinstance(brief, dict)
        else {"blocking": [], "accepted": [], "legacy": []})

    def _clean(text: str) -> str:
        # Reuse the legacy read adapter: prefixes are display metadata only.
        return brief_session._strip_leading_markers(text)[0]

    blocking = [_clean(text) for text in legacy["blocking"]]
    open_questions = [
        _clean(text) for text in
        list(legacy["accepted"]) + list(legacy["legacy"])]
    prefix_not_accepted = list(legacy["accepted"])
    block_info = question_block or {}
    for question in block_info.get("questions") or []:
        text = str(question.get("text") or "")
        if question.get("blocking") is True:
            blocking.append(text)
        else:
            open_questions.append(text)
    invalid_block = (
        block_info.get("error")
        if block_info.get("status") == "invalid" else None)
    return {
        "ready": ready,
        "blocking": blocking,
        "open": open_questions,
        "accepted": [],
        "legacy": list(legacy["legacy"]),
        "model_prefix_not_accepted": prefix_not_accepted,
        "invalid_question_block": invalid_block,
        "can_confirm": bool(
            ready and not blocking and not open_questions and not invalid_block),
        "source": (
            "anvil.services.clarification.brief_ready + structured question "
            "lifecycle (BriefSession semantics; no text-prefix acceptance)"),
    }


def parse_model_output(output: str) -> dict:
    """用现有 normalizer 与生命周期问题解析器解析模型输出。"""
    brief_raw, brief_source = extract_final_brief(output)
    normalized = None
    normalize_error = None
    if brief_raw is None:
        normalize_error = "no final brief JSON found"
    else:
        try:
            normalized = clarification._normalize_brief(
                brief_raw, strict=False)
        except ValueError as exc:
            normalize_error = str(exc)
    mention, mention_source = extract_human_mention(output)
    question_block = parse_question_block(mention)
    readiness = compute_readiness(normalized, question_block)
    return {
        "brief_source": brief_source,
        "brief_raw": brief_raw,
        "brief": normalized,
        "normalize_error": normalize_error,
        "human_mention": mention,
        "mention_source": mention_source,
        "question_block": question_block,
        "questions": {
            "blocking": readiness["blocking"],
            "open": readiness["open"],
            "accepted": readiness["accepted"],
            "resolved": [],
        },
        "readiness": readiness,
    }


# ---- 模型调用 --------------------------------------------------------------


def _model_argv(command: str, *, effort: str, model: str | None) -> list[str]:
    argv = shlex.split(command)
    if not argv:
        raise ReplayError("--command is empty")
    if "--effort" not in argv:
        argv += ["--effort", effort]
    if model and "--model" not in argv:
        argv += ["--model", model]
    return argv


def invoke_model(prompt: str, argv: list[str], timeout: float) -> dict:
    env = dict(os.environ)
    # 覆盖指令要求不执行 CLI；再把端点指到不可达地址，避免误改真实任务。
    env["ANVIL_ENDPOINT"] = "http://127.0.0.1:1"
    for key in ("ANVIL_TOKEN", "ANVIL_TASK_ID", "ANVIL_AGENT_SLUG",
                "ANVIL_DATA_DIR", "ANVIL_SQLITE_PATH"):
        env.pop(key, None)
    started = now_iso()
    started_monotonic = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="clarify-replay-cwd-") as cwd:
        try:
            proc = subprocess.run(
                argv, input=prompt, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
                cwd=cwd, env=env)
            returncode = proc.returncode
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            returncode = -9
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = f"timeout after {timeout}s"
        except OSError as exc:
            returncode = -1
            stdout = ""
            stderr = f"cannot run command: {exc}"
    duration_ms = int((time.monotonic() - started_monotonic) * 1000)
    return {
        "started_at": started,
        "duration_ms": duration_ms,
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
        "argv": argv,
    }


# ---- 报告 ------------------------------------------------------------------


def _packet_summary(built: dict) -> dict:
    packet = built["packet"]
    prompt = built["prompt"]
    return {
        "sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "chars": len(prompt),
        "sections": [
            {"name": s["name"], "kind": s["kind"], "chars": s["chars"]}
            for s in packet.sections
        ],
        "overrun_chars": packet.overrun_chars,
    }


def _load_notes(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReplayError(f"cannot read notes file {path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def append_note(path: Path, case_id: str, text: str) -> None:
    """只追加备注；fixture 的 frozen_labels 永不改写。"""
    notes = _load_notes(path)
    notes.setdefault(case_id, []).append({"at": now_iso(), "text": text})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(notes, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")


def _case_input(case: dict) -> dict:
    return dict(case.get("input") or {})


def run_offline(data: dict, cases: list[dict], notes: dict) -> dict:
    results: list[dict] = []
    for case in cases:
        case_id = str(case.get("id") or "")
        built = seed_and_build_packet(case, data.get("rosters") or {})
        errors = offline_checks(case, built)
        results.append({
            "case_id": case_id,
            "category": case.get("category"),
            "input": _case_input(case),
            "seed_summary": built["seed_summary"],
            "frozen_labels": case.get("frozen_labels"),
            "packet": _packet_summary(built),
            "offline": {"ok": not errors, "errors": errors},
            "runs": [],
            "human_notes": notes.get(case_id, []),
        })
    return results


def run_model(data: dict, cases: list[dict], notes: dict, *,
              command: str, effort: str, model: str | None,
              runs: int, timeout: float, include_prompt: bool) -> dict:
    argv = _model_argv(command, effort=effort, model=model)
    results: list[dict] = []
    for case in cases:
        case_id = str(case.get("id") or "")
        built = seed_and_build_packet(case, data.get("rosters") or {})
        prompt = built["prompt"] + "\n" + OVERRIDE_INSTRUCTION
        run_records: list[dict] = []
        for run_index in range(1, runs + 1):
            invoked = invoke_model(prompt, argv, timeout)
            parsed = parse_model_output(invoked.pop("stdout"))
            run_records.append({
                "run_index": run_index,
                **invoked,
                "parsed": parsed,
            })
        record = {
            "case_id": case_id,
            "category": case.get("category"),
            "input": _case_input(case),
            "seed_summary": built["seed_summary"],
            "frozen_labels": case.get("frozen_labels"),
            "packet": _packet_summary(built),
            "runs": run_records,
            "human_notes": notes.get(case_id, []),
        }
        if include_prompt:
            record["prompt"] = prompt
        results.append(record)
    return results


def build_report(data: dict, *, mode: str, cases: list[dict],
                 command: str | None = None, effort: str | None = None,
                 model: str | None = None, runs_per_case: int | None = None,
                 fixture_path: Path = FIXTURES) -> dict:
    return {
        "kind": "clarify-replay-report",
        "mode": mode,
        "generated_at": now_iso(),
        "fixture": str(fixture_path),
        "labeled_at": data.get("labeled_at"),
        "labels_frozen": data.get("labels_frozen"),
        "command": command,
        "model": model,
        "effort": effort,
        "runs_per_case": runs_per_case,
        "case_count": len(cases),
        "note": (
            "逐案例报告；不提供单一准确率或汇总分数。"
            "不得用于门禁、发版判定或对齐质量结论。"),
        "cases": cases,
    }


# ---- CLI -------------------------------------------------------------------


def _select_cases(data: dict, ids: list[str] | None) -> list[dict]:
    scenarios = list(data.get("scenarios") or [])
    if not ids:
        return scenarios
    wanted = set(ids)
    selected = [c for c in scenarios if str(c.get("id")) in wanted]
    missing = wanted - {str(c.get("id")) for c in selected}
    if missing:
        raise ReplayError("unknown case ids: " + ", ".join(sorted(missing)))
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "手工真模型 clarify 回放；逐案例报告，不输出汇总分数，"
            "不得用于门禁或发版判定。"))
    parser.add_argument("--offline", action="store_true",
                        help="只 seed 并装配真实上下文包，不调用模型")
    parser.add_argument("--allow-real-model", action="store_true",
                        help="显式允许调用真实模型命令（必须由 orchestrator 批准）")
    parser.add_argument("--command", default="claude -p --permission-mode bypassPermissions",
                        help="模型命令模板；prompt 从 stdin 传入")
    parser.add_argument("--effort", default=None,
                        help="思考强度；默认取生产 Cindy 的 runtime.effort")
    parser.add_argument("--model", default=None, help="透传给模型的 --model 值")
    parser.add_argument("--runs", type=int, default=3,
                        help="每案例运行次数（默认 3，约等于基线要求）")
    parser.add_argument("--timeout", type=float, default=900.0,
                        help="单次模型调用的超时秒数")
    parser.add_argument("--ids", default="",
                        help="逗号分隔的案例 id；默认全部")
    parser.add_argument("--fixtures", default=str(FIXTURES),
                        help="案例 fixture 路径")
    parser.add_argument("--notes", default=str(DEFAULT_NOTES),
                        help="人工备注 JSON 路径（只追加，不改 fixture）")
    parser.add_argument("--note", action="append", default=[],
                        metavar="CASE_ID=TEXT",
                        help="向 notes 文件追加一条备注；可重复")
    parser.add_argument("--include-prompt", action="store_true",
                        help="报告内附带完整 prompt（默认只放哈希与区块摘要）")
    parser.add_argument("--out", default=None, help="报告 JSON 输出路径")
    parser.add_argument("--json", action="store_true", help="向 stdout 打印 JSON 报告")
    args = parser.parse_args(argv)

    fixture_path = Path(args.fixtures)
    try:
        data = load_fixture(fixture_path)
        fixture_errors = validate_fixture(data)
        if fixture_errors:
            raise ReplayError("fixture invalid:\n- " + "\n- ".join(fixture_errors))
        ids = [x.strip() for x in (args.ids or "").split(",") if x.strip()]
        cases = _select_cases(data, ids or None)
        notes_path = Path(args.notes)

        for spec in args.note:
            case_id, sep, text = spec.partition("=")
            if not sep or not case_id.strip() or not text.strip():
                raise ReplayError(
                    f"invalid --note {spec!r}; expected CASE_ID=TEXT")
            append_note(notes_path, case_id.strip(), text.strip())
        notes = _load_notes(notes_path)

        if args.offline:
            case_results = run_offline(data, cases, notes)
            report = build_report(
                data, mode="offline", cases=case_results,
                fixture_path=fixture_path)
            exit_code = 0 if all(
                item["offline"]["ok"] for item in case_results) else 1
        else:
            if not args.allow_real_model:
                raise ReplayError(
                    "real model disabled; rerun with --allow-real-model after "
                    "orchestrator approval, or use --offline")
            effort = args.effort or roles_service.runtime_effort(
                roles_service.ONBOARDING_DEFINITION)
            case_results = run_model(
                data, cases, notes, command=args.command, effort=effort,
                model=args.model, runs=max(1, args.runs),
                timeout=args.timeout, include_prompt=args.include_prompt)
            report = build_report(
                data, mode="model", cases=case_results,
                command=args.command, effort=effort, model=args.model,
                runs_per_case=max(1, args.runs), fixture_path=fixture_path)
            exit_code = 0
    except ReplayError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(rendered + "\n", encoding="utf-8")
    if args.json or not args.out:
        print(rendered)
    else:
        print(f"wrote {args.out} ({len(cases)} cases, mode={report['mode']})")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
