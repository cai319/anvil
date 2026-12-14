"""JIT knowledge retrieval and L0-L3 memory tiers (#374).

Pure shaping over the raw context blocks built by
``context_engine._context_blocks``. The same blocks feed the CIC, the Context
Packet and the v1.8x context packet, so tier budgets are enforced once per wake.

Tiers
-----
- **L0** always-on role/contract: capabilities, role principles, current task.
  Never trimmed.
- **L1** per-wake working set: previous summary, unread inbox, workflow
  decisions/blockers and the top-3 notes. Total budget
  ``MEMORY_L1_TOKEN_BUDGET`` (default 2000 tokens).
- **L2** JIT top-k + file/command pointers: channel/task/topic knowledge,
  shared lessons, the task timeline and the knowledge index. Each source keeps
  at most ``MEMORY_L2_MAX_ITEMS`` (default 3) items and each item is truncated
  to ``MEMORY_L2_ITEM_TOKEN_BUDGET`` (default 300) tokens.
- **L3** archival: full logs/actions are replaced by a pointer only and are
  never bulk-injected.

Zero relevant hits therefore leave only the knowledge index and its search
command; heading-only knowledge blocks are dropped instead of injected empty.

The whole behaviour sits behind ``config.JIT_MEMORY_TIERS``. When the flag is
off, :func:`apply_tiers` is the identity function, so callers keep the v1.86
layout and rollback is a flag change with no data repair.
"""
from __future__ import annotations

import math

from .. import config

L0 = "L0"
L1 = "L1"
L2 = "L2"
L3 = "L3"
TIERS = (L0, L1, L2, L3)

# Single source of truth for which memory tier a context block belongs to.
# Blocks absent here fall back to their existing ``layer`` when it is already
# L0-L3, else L2 (retrievable, never always-on).
_TIER_BY_NAME = {
    # L0: always-on contract.
    "identity": L0,
    "capabilities": L0,
    "role_principles": L0,
    "current_task": L0,
    # L1: per-wake working set.
    "unread_inbox": L1,
    "workflow": L1,
    "loop_carry": L1,  # #378 previous-Cycle same-Logical-Step handoff
    "task_snapshot": L1,
    "related_knowledge": L1,  # top-3 notes
    "dispatches": L1,
    # L2: JIT top-k + pointers.
    "channel_knowledge": L2,
    "task_knowledge": L2,
    "topic_knowledge": L2,
    "shared_lessons": L2,
    "role_knowledge": L2,
    "recent_messages": L2,
    "knowledge_index": L2,
    # L3: archival pointers only.
    "recent_actions": L3,
}

# Blocks whose text is a header plus ``- `` item lines. These get the top-k /
# per-item token treatment. ``knowledge_index`` is intentionally excluded: it is
# the zero-hit fallback and must keep its search command line.
_ITEM_SOURCES = frozenset({
    "channel_knowledge", "task_knowledge", "topic_knowledge",
    "shared_lessons", "role_knowledge", "recent_messages",
    "related_knowledge",
})

# Non-card bullets that are a legend/preamble, not content. They must not
# consume one of the top-k card slots (e.g. the channel authority legend).
_PREAMBLE_BULLETS = (
    "- 标记为「约束（必须遵守）」的条目必须执行",
)

# L1 allocation order: actionable state first, then knowledge, summary, dispatch.
_L1_ORDER = {
    "loop_carry": -1,  # previous Cycle's handoff is the first working-set item
    "unread_inbox": 0,
    "workflow": 1,
    "related_knowledge": 2,
    "task_snapshot": 3,
    "dispatches": 4,
}

# Per-source allowances keep one large block from starving the rest of the
# working set. They are caps, not reservations; the shared L1 budget still
# bounds the total.
_L1_CAPS = {
    "loop_carry": 500,  # #378 hard cap: at most 500 tokens
    "unread_inbox": 300,
    "workflow": 600,
    "related_knowledge": 960,  # header + top-3 notes + pointer
    "task_snapshot": 600,
    "dispatches": 200,
}

_POINTERS = {
    "related_knowledge": (
        '- 更多笔记：`anvil knowledge search "<关键词>" --task '
        "$ANVIL_TASK_ID --limit 5`"),
    "role_knowledge": (
        '- 更多角色知识：`anvil knowledge search "<关键词>" --limit 5`'),
    "channel_knowledge": (
        '- 更多频道知识：`anvil knowledge search "<关键词>" --task '
        "$ANVIL_TASK_ID --limit 5`"),
    "task_knowledge": (
        '- 更多任务知识：`anvil knowledge search "<关键词>" --task '
        "$ANVIL_TASK_ID --limit 5`"),
    "topic_knowledge": (
        '- 更多主题知识：`anvil knowledge search "<关键词>" --task '
        "$ANVIL_TASK_ID --limit 5`"),
    "shared_lessons": (
        '- 更多共享经验：`anvil knowledge search "<关键词>" --limit 5`'),
    "recent_messages": (
        '- 完整时间线：`anvil inbox check --task $ANVIL_TASK_ID --limit 30`'),
    "recent_actions": (
        "- 完整执行日志已归档：按需读取任务工作区 run 日志"
        "（来源见 context manifest 的 source_ids）。"),
}
_DEFAULT_POINTER = (
    '- 更多内容按需检索：`anvil knowledge search "<关键词>" --task '
    "$ANVIL_TASK_ID --limit 5`")


def estimate_tokens(text: str) -> int:
    """Deterministic token estimate: 1 per CJK char, ~4 ASCII chars/token.

    Mirrors ``planning_eval.estimate_tokens`` so offline budget tests are
    reproducible without a model tokenizer.
    """
    cjk = 0
    other = 0
    for char in str(text or ""):
        if ord(char) >= 0x2E80:
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 4) if other else cjk


def truncate_tokens(text: str, max_tokens: int) -> str:
    """Truncate ``text`` so :func:`estimate_tokens` is <= ``max_tokens``."""
    text = str(text or "")
    limit = max(0, int(max_tokens))
    if limit <= 0:
        return ""
    if estimate_tokens(text) <= limit:
        return text
    # Work in quarter-token units: ASCII costs 1, CJK costs 4.
    budget = limit * 4
    used = 0
    for index, char in enumerate(text):
        cost = 4 if ord(char) >= 0x2E80 else 1
        if used + cost > budget:
            return text[:index]
        used += cost
    return text


def tier_for_block(block: dict) -> str:
    """Return the memory tier for one raw context block."""
    name = str(block.get("name") or "").strip()
    if name in _TIER_BY_NAME:
        return _TIER_BY_NAME[name]
    layer = str(block.get("layer") or "").strip().upper()
    return layer if layer in TIERS else L2


def _pointer_for(name: str) -> str:
    return _POINTERS.get(str(name or ""), _DEFAULT_POINTER)


def _split_items(text: str) -> tuple[str, list[str], list[str]]:
    """Split ``header`` + ``- `` items, keeping multi-line item bodies intact."""
    lines = str(text or "").split("\n")
    header = ""
    start = 0
    if lines and lines[0].lstrip().startswith("#"):
        header = lines[0]
        start = 1
    items: list[str] = []
    preamble: list[str] = []
    current: list[str] | None = None
    for line in lines[start:]:
        if current is None and any(
                line.startswith(prefix) for prefix in _PREAMBLE_BULLETS):
            preamble.append(line)
        elif line.startswith("- "):
            if current is not None:
                items.append("\n".join(current))
            current = [line]
        elif current is not None:
            current.append(line)
        else:
            preamble.append(line)
    if current is not None:
        items.append("\n".join(current))
    return header, preamble, items


def _shape_items(text: str, *, max_items: int, item_tokens: int,
                 pointer: str, keep_tail: bool = False,
                 skip_oversized: bool = False) -> str:
    """Keep ``max_items`` items, truncate each to ``item_tokens``.

    ``keep_tail`` honours a block's ``truncate: "tail"`` marker: the source is
    ordered oldest-to-newest, so the *last* items (the newest messages) are the
    ones worth keeping. ``skip_oversized`` matches ``fit_cards``: a card that
    exceeds the item budget is skipped whole and the next candidate is tried,
    never clipped mid-text (lesson counterexamples must reach the model intact).
    A heading-only block (no items) collapses to ``""`` so zero-hit sources do
    not produce empty headings. A pointer line is appended when items were
    dropped or truncated.
    """
    header, preamble, items = _split_items(text)
    if not items:
        return ""
    max_items = max(0, int(max_items))
    if max_items == 0:
        candidates: list[str] = []
    elif keep_tail:
        candidates = items[-max_items:]
    elif skip_oversized:
        candidates = items  # scan all; keep the first max_items that fit
    else:
        candidates = items[:max_items]
    kept: list[str] = []
    truncated = False
    for item in candidates:
        if len(kept) >= max_items:
            break
        if skip_oversized and estimate_tokens(item) > item_tokens:
            continue
        # Reserve one token for the ellipsis so the clipped item still fits the
        # per-item budget after the marker is appended.
        clipped = truncate_tokens(item, max(1, item_tokens - 1))
        if len(clipped) < len(item):
            truncated = True
            clipped = clipped.rstrip() + "…"
        kept.append(clipped)
    dropped = len(items) > len(kept)
    lines: list[str] = []
    if header:
        lines.append(header)
    body = [line for line in preamble if line.strip()]
    lines.extend(body)
    lines.extend(kept)
    if pointer and (dropped or truncated):
        lines.append(pointer)
    return "\n".join(lines).strip()


def _shape_l2(block: dict) -> dict:
    name = str(block.get("name") or "")
    max_items = int(getattr(config, "MEMORY_L2_MAX_ITEMS", 3) or 3)
    item_tokens = int(getattr(config, "MEMORY_L2_ITEM_TOKEN_BUDGET", 300) or 300)
    if name in _ITEM_SOURCES:
        block["text"] = _shape_items(
            block.get("text") or "", max_items=max_items,
            item_tokens=item_tokens, pointer=_pointer_for(name),
            keep_tail=str(block.get("truncate") or "") == "tail",
            skip_oversized=name == "shared_lessons")
    elif name != "knowledge_index":
        block["text"] = truncate_tokens(
            block.get("text") or "", max_items * item_tokens)
    return block


def _pointer_only(block: dict) -> dict:
    text = str(block.get("text") or "")
    header = text.split("\n", 1)[0] if text.lstrip().startswith("#") else ""
    pointer = _pointer_for(str(block.get("name") or ""))
    block["text"] = f"{header}\n{pointer}".strip() if header else pointer
    return block


def _budget_l1(items: list[tuple[int, dict]]) -> None:
    budget = int(getattr(config, "MEMORY_L1_TOKEN_BUDGET", 2000) or 2000)
    used = 0
    ordered = sorted(
        enumerate(items),
        key=lambda pair: (
            _L1_ORDER.get(str(pair[1][1].get("name") or ""), 99), pair[0]))
    max_items = int(getattr(config, "MEMORY_L2_MAX_ITEMS", 3) or 3)
    item_tokens = int(getattr(config, "MEMORY_L2_ITEM_TOKEN_BUDGET", 300) or 300)
    for _pos, (_index, block) in ordered:
        name = str(block.get("name") or "")
        text = str(block.get("text") or "")
        if name == "related_knowledge":
            text = _shape_items(
                text, max_items=max_items, item_tokens=item_tokens,
                pointer=_pointer_for(name))
        remaining = budget - used
        allowance = min(_L1_CAPS.get(name, budget), remaining)
        text = truncate_tokens(text, allowance) if allowance > 0 else ""
        block["text"] = text
        if text:
            used += estimate_tokens(text)


def apply_tiers(blocks, *, enabled: bool | None = None) -> list[dict]:
    """Apply L0-L3 tier classification and budgets to raw context blocks.

    ``enabled=None`` reads ``config.JIT_MEMORY_TIERS`` at call time so the
    feature flag / env can roll the behaviour back without a restart. When
    disabled the input list is returned unchanged (same dict objects).
    """
    items = list(blocks or [])
    if enabled is None:
        enabled = bool(getattr(config, "JIT_MEMORY_TIERS", False))
    if not enabled:
        return items

    shaped: list[dict | None] = []
    l1_slots: list[tuple[int, dict]] = []
    for index, raw in enumerate(items):
        block = dict(raw)
        tier = tier_for_block(block)
        block["tier"] = tier
        block["layer"] = tier
        if tier == L0:
            shaped.append(block)
        elif tier == L1:
            l1_slots.append((index, block))
            shaped.append(None)  # filled after the shared L1 budget pass
        elif tier == L2:
            shaped.append(_shape_l2(block))
        else:
            shaped.append(_pointer_only(block))

    _budget_l1(l1_slots)
    for index, block in l1_slots:
        shaped[index] = block

    return [
        block for block in shaped
        if block is not None and str(block.get("text") or "").strip()
    ]


__all__ = [
    "L0", "L1", "L2", "L3", "TIERS",
    "apply_tiers", "estimate_tokens", "tier_for_block", "truncate_tokens",
]
