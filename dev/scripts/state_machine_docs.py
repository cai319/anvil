"""Generate the finalized v1.8x state-machine / readiness reference (#493).

The document is rendered from the single-source Python vocabularies
(``anvil.status_vocab``), the readiness oracle vocabulary
(``anvil.services.readiness``), the canonical state-writer manifest
(``anvil.state_writers``) and ``dev/contracts/api_docs_metadata.json``.

``gen_state_machine_docs.py --check`` fails when ``docs/state-machine.md``
drifts from those sources.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
BACKEND = DEV / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

METADATA_PATH = DEV / "contracts" / "api_docs_metadata.json"
DOC_REL = "docs/state-machine.md"
GENERATE_HINT = "run: cd dev && .venv/bin/python scripts/gen_state_machine_docs.py"
_HEADER = (
    "<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->\n"
    "<!-- Source: dev/backend/anvil/status_vocab.py + "
    "dev/backend/anvil/services/readiness.py + dev/backend/anvil/state_writers.py + "
    "dev/contracts/api_docs_metadata.json -->\n"
    f"<!-- Regenerate: {GENERATE_HINT} -->\n"
)

# Entity -> (table shown, vocab constant, terminal/done states, boundary note).
# Order is the canonical reading order for persisted execution state.
_PERSISTED_ROWS: tuple[tuple[str, str, str, tuple[str, ...], str], ...] = (
    (
        "Workflow",
        "workflows.status",
        "WORKFLOW_STATUSES",
        ("done", "terminated"),
        "草案审批状态保留在 board drafts；workflow 行只持久化 running/done/terminated。",
    ),
    (
        "Slice",
        "workflow_slices.status（同事务投影 workflow_steps.status）",
        "WORKFLOW_STEP_STATUSES",
        ("approved", "skipped"),
        "Slice 是唯一物理执行单元；rejected 仅为历史打回态读兼容；ready/blocked 不落库。",
    ),
    (
        "Cycle",
        "cycles.state",
        "CYCLE_STATUSES",
        (),
        "Split Plan 发布事务原子创建 published Cycle；planned/rejected 为历史或防御读兼容。",
    ),
    (
        "Cycle Split Plan",
        "cycle_split_plans.state",
        "SPLIT_PLAN_STATUSES",
        ("published", "rejected"),
        "发布单事务且按 plan hash 幂等；修订计划 supersede 旧计划为 rejected。",
    ),
    (
        "Run",
        "runs.status",
        "RUN_STATUSES",
        ("completed", "failed", "abandoned"),
        "run_kind=work|reply；Reply Run 无 Attempt、不改 Slice 状态、不参与完成度。",
    ),
    (
        "Task",
        "tasks.status",
        "TASK_STATUSES",
        ("done", "closed"),
        "Task 是人的决策单元；done 为评审通过终态，closed 为人工终止且可 reopen。",
    ),
)

_BLOCKED_DESCRIPTIONS: dict[str, str] = {
    "dependency": "上游依赖尚未 approved/skipped（缺失依赖亦归此类）。",
    "failed_dependency": "直接或传递依赖处于 failed/rejected。",
    "lane_barrier": "同 Lane 前序 Cycle 的 Slice 未完成，或失败后正在恢复/待重试。",
    "cycle_gate": "Cycle 级 blocked_by 约束的上游 Cycle 尚有未完成 Slice。",
    "retry_backoff": "next_retry_at 尚未到期（带退避的重试等待）。",
    "awaiting_human": "等待 human 权威决策/门禁（Wait Catalog 为单一事实源）。",
    "role_busy": "同一角色已有活跃执行；角色容量默认 1。",
    "runtime_busy": "运行时/系统容量或熔断占用。",
    "budget": "运行/步骤/唤醒预算已耗尽。",
}

_TRANSITION_ENTITIES: tuple[str, ...] = (
    "workflow",
    "workflow_step",
    "cycle",
    "cycle_split_plan",
    "run",
    "task",
)


def _state_writer(table: str) -> str:
    from anvil import state_writers

    entry = state_writers.STATE_TABLE_WRITERS.get(table) or {}
    return str(entry.get("writer") or "未登记")


def _vocab_tuple(vocab_module, name: str) -> tuple[str, ...]:
    values = getattr(vocab_module, name, None)
    if not isinstance(values, tuple) or not values:
        raise ValueError(f"status_vocab.{name} is missing or empty")
    return values


def load_metadata(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else METADATA_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def render_document(metadata_path: Path | str | None = None) -> str:
    from anvil import status_vocab
    from anvil.services import readiness

    metadata = load_metadata(metadata_path)
    transitions = {
        str(entry.get("entity")): entry
        for entry in metadata.get("state_transitions") or []
        if isinstance(entry, dict)
    }
    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        "# v1.8x 状态机与就绪模型（定稿）",
        "",
        "> 由 `dev/backend/anvil/status_vocab.py`、`anvil/services/readiness.py`、"
        "`anvil/state_writers.py` 与 `dev/contracts/api_docs_metadata.json` 生成。"
        "请勿手工编辑。",
        "",
        "本文件是 v1.8x 执行模型状态机的单一参考：**持久化状态保持精简**；"
        "`ready` 与 `Blocked(reason)` 从不落库，由唯一 readiness 纯函数实时派生。",
        "模块边界与依赖见 [ARCHITECTURE.md](ARCHITECTURE.md) / "
        "[MODULES.md](MODULES.md)，API 状态转换见 [api-reference.md](api-reference.md)，"
        "配置与开关见 [CONFIG.md](CONFIG.md)。",
        "",
        "## 1. 核心概念（定稿）",
        "",
        "- **Slice 是唯一物理执行单元**：Flat Step 实例化一个无 Cycle 的 Slice；"
        "Loop Step 由任务专属 Split Planner 发布 Cycle Split Plan 后，"
        "每个 Cycle × Logical Step 实例化一个 Slice"
        "（带 `cycle_id` / `logical_step_id` / `loop_item_id`）。",
        "- **Attempt 属于 Slice**：技术重试与原契约内返工创建新 Attempt"
        "（`attempt_id = work run id`）；Reply Run 不计 Attempt、不改 Slice 状态；"
        "职责/验收边界变化属于重规划，产生新工作实例。",
        "- **Cycle 是物料共享边界**：不是会话边界；同一 Logical Step 跨 Cycle 的 "
        "Slice 组成 Lane，较早 Cycle 失败/待重试时本 Lane 后续 Cycle 被 "
        "`lane_barrier` 阻塞。",
        "- **首片准入与 Working Set**：每个 Cycle 的首片 Slice 读取 Cycle Entry "
        "Materials 并提交 Working Set，由引擎发布；后续 Slice 绑定已发布版本"
        "（不自动追随最新）。Cycle 共享的是授权产物集合，不是共享会话。",
        "- **验收证据与返工**：标准/严格流程在人工终审前须经独立 AI verifier 验收；"
        "Acceptance Evidence 由引擎记录并绑定不可变 Candidate Version，交付物变化"
        "使旧证据失效，实现者不能自判放行。终审驳回反馈路由到受影响 Slice 的会话，"
        "返工以新 Attempt 执行（结构化 ReworkPacket 由 #481 跟踪）。",
        "- **单一事实源**：状态列由 `state_writers.json` 声明的唯一模块写入；"
        "读模型、调度与 explain 全部消费同一 readiness 结果。",
        "",
        "## 2. 持久化状态（最小集合）",
        "",
        "| 对象 | 权威列/表 | 持久化状态 | 完成/终态 | 唯一写者 | 边界说明 |",
        "|---|---|---|---|---|---|",
    ]
    table_for_writer = {
        "Workflow": "workflows",
        "Slice": "workflow_slices",
        "Cycle": "cycles",
        "Cycle Split Plan": "cycle_split_plans",
        "Run": "runs",
        "Task": "tasks",
    }
    for label, column, vocab_name, terminal, note in _PERSISTED_ROWS:
        states = _vocab_tuple(status_vocab, vocab_name)
        terminal_text = ", ".join(f"`{state}`" for state in terminal) or "—"
        writer = _state_writer(table_for_writer[label])
        lines.append(
            f"| {label} | `{column}` | "
            + ", ".join(f"`{state}`" for state in states)
            + f" | {terminal_text} | `{writer}` | {note} |"
        )

    lines.extend([
        "",
        "> `ready`、`blocked`、`blocked_reason` 不是持久化状态，"
        "不出现在状态枚举或数据库约束中。",
        "",
        "## 3. 派生 readiness（不落库）",
        "",
        "唯一实现：`anvil.services.readiness`（`readiness()` / `evaluate()`）。"
        "调度计划、读模型、`anvil workflow explain`、`anvil step show`、"
        "`anvil slice list/show` 复用同一派生结果，不在调用点重新推导。",
        "",
        "- `Ready`：`{\"state\": \"ready\", \"reason\": null}`，表示依赖/闸门满足，"
        "可进入调度容量分配。",
        "- `Blocked(reason, object_id, detail, evidence)`：固定枚举如下，"
        "`reason` 只能是词表成员。",
        "",
        "| Blocked reason | 含义 |",
        "|---|---|",
    ])
    reasons = tuple(getattr(readiness, "BLOCKED_REASONS", ()))
    if not reasons:
        raise ValueError("readiness.BLOCKED_REASONS is missing or empty")
    for reason in reasons:
        lines.append(
            f"| `{reason}` | {_BLOCKED_DESCRIPTIONS.get(reason, '—')} |"
        )
    extra = sorted(
        set(reasons) - set(_BLOCKED_DESCRIPTIONS)
    )
    if extra:
        raise ValueError(
            "readiness.BLOCKED_REASONS has undocumented reasons: "
            + ", ".join(extra))

    lines.extend([
        "",
        "## 4. 状态转换（v1.8x 执行实体）",
        "",
        "以下转换与 [api-reference.md](api-reference.md) 同源，"
        "来自 `dev/contracts/api_docs_metadata.json` 并按状态词表校验。",
        "",
    ])
    for entity in _TRANSITION_ENTITIES:
        entry = transitions.get(entity)
        if entry is None:
            raise ValueError(
                f"api_docs_metadata.json missing state_transitions entry {entity!r}")
        vocab_name = str(entry.get("vocab") or "")
        states = _vocab_tuple(status_vocab, vocab_name)
        lines.extend([
            f"### {entity}",
            "",
            str(entry.get("description") or ""),
            "",
            f"- Vocabulary: `{vocab_name}`",
            "- States: " + ", ".join(f"`{state}`" for state in states),
            "",
            "| From | To | Trigger |",
            "|---|---|---|",
        ])
        for step in entry.get("transitions") or []:
            source = str(step.get("from") or "")
            target = str(step.get("to") or "")
            if source not in states or target not in states:
                raise ValueError(
                    f"{entity}: transition {source!r}->{target!r} "
                    f"not in {vocab_name}")
            trigger = str(step.get("trigger") or "").replace("|", "\\|")
            lines.append(f"| `{source}` | `{target}` | {trigger} |")
        lines.append("")

    lines.extend([
        "## 5. 不变量与校验",
        "",
        "- `ready` / `blocked` / `blocked_reason` 仅派生，不得持久化或作为状态枚举值。",
        "- `approved` / `skipped` 为 Slice 完成终态；Workflow 仅在全部 Slice 为完成终态"
        "且无未决等待时为 `done`/`terminated`。",
        "- 同一 Slice 同时最多一个活跃 work run/lease；旧 lease/fence/attempt 迟到提交被拒。",
        "- 同一角色容量默认 1；独立 Lane/Cycle 在依赖、`blocked_by` 与容量允许时可并行。",
        "- 状态列单写者清单：`dev/contracts/state_writers.json`；"
        "生成物漂移由 `scripts/check_drift.py`（docs 类别）阻断。",
        "",
        "## Generated build checks",
        "",
        "```bash",
        "cd dev",
        ".venv/bin/python scripts/gen_state_machine_docs.py --check",
        ".venv/bin/python scripts/check_docs_drift.py",
        "```",
        "",
    ])
    return "\n".join(lines)


def render_documents(root: Path | str = ROOT) -> dict[str, str]:
    metadata = Path(root) / "dev" / "contracts" / "api_docs_metadata.json"
    return {DOC_REL: render_document(metadata)}


def write_documents(documents: dict[str, str],
                    root: Path | str = ROOT) -> list[Path]:
    base = Path(root)
    written: list[Path] = []
    for rel, content in sorted(documents.items()):
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.rstrip("\n") + "\n", encoding="utf-8")
        written.append(target)
    return written


def check_documents(documents: dict[str, str],
                    root: Path | str = ROOT) -> list[str]:
    base = Path(root)
    problems: list[str] = []
    for rel, content in sorted(documents.items()):
        target = base / rel
        if not target.exists():
            problems.append(f"missing generated doc: {rel}")
            continue
        if target.read_text(encoding="utf-8") != content.rstrip("\n") + "\n":
            problems.append(
                f"generated doc drift: {rel} (stale; {GENERATE_HINT})")
    return problems


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Generate or drift-check the v1.8x state-machine docs.")
    parser.add_argument("--check", action="store_true",
                        help="verify checked-in docs without writing")
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="repository root")
    args = parser.parse_args(argv)

    documents = render_documents(args.root)
    if args.check:
        drift = check_documents(documents, args.root)
        if drift:
            for problem in drift:
                print(problem, file=sys.stderr)
            return 1
        print(f"state-machine docs in sync ({len(documents)} files)")
        return 0
    written = write_documents(documents, args.root)
    for path in written:
        print(f"wrote {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
