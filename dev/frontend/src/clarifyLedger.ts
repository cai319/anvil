/**
 * 澄清记录（Clarification Ledger）读模型（#348）。
 *
 * 后端是唯一记录源；前端只保留确认前需要的可操作投影（strict 覆盖警告、
 * 假设/风险范围确认），不再展示整份问答记录。
 */

export interface ClarificationBriefDelta {
  field: string;
  change_type: "added" | "removed" | "changed";
  old_value?: unknown;
  new_value?: unknown;
  from_version: number;
  to_version: number;
  created_at?: string | null;
}

/** 前端只消费确认前需要的汇总：strict 覆盖警告。 */
export interface ClarificationLedgerSummary {
  /** strict 任务缺失的必覆盖维度；非 strict 任务为空，仅提示不阻塞。 */
  coverage_warnings?: string[];
}

/** 简报卡展开时只取字段 diff，用于高亮 assumptions/risks。 */
export interface ClarificationLedgerRoundDeltas {
  brief_changes?: ClarificationBriefDelta[];
}

export interface ClarificationLedgerDeltas {
  task_id?: string;
  rounds: ClarificationLedgerRoundDeltas[];
  /** 没有当前轮次可归属的简报变化；只保留版本 diff。 */
  unattached_brief_changes?: ClarificationBriefDelta[];
}

// 维度覆盖（#352）使用紧凑标签；未知值原样返回。
const DIMENSION_LABELS: Record<string, string> = {
  goal: "目标",
  true_intent: "真实意图",
  non_goals: "非目标",
  constraints: "约束",
  acceptance: "验收",
  assumptions: "假设",
  risks: "风险",
  delivery_basis: "交付依据",
  other: "其他",
};

/** 固定维度词表的中文标签；未知值原样返回。 */
export function coverageWarningLabel(dimension: string): string {
  return DIMENSION_LABELS[dimension] ?? dimension;
}

/**
 * strict 任务的未覆盖维度警告：问答记录不在简报卡展示，因此确认前只需要
 * 看到「哪些方面没问」。非 strict 任务后端返回空数组。
 */
export function visibleCoverageWarnings(
  summary: ClarificationLedgerSummary | null | undefined,
): string[] {
  return summary?.coverage_warnings ?? [];
}

/**
 * 每题发送结构化回答时的稳定题号；与后端 `_question_identity` 一致：
 * 缺失题号回退为 `q<ordinal>`，重复题号追加 `-2`、`-3` 后缀。
 */
export function resolveQuestionIds(
  questions: ReadonlyArray<{ id?: string | null }>,
): string[] {
  const used = new Set<string>();
  return questions.map((question, index) => {
    const base = String(question.id ?? "").trim() || `q${index + 1}`;
    let candidate = base;
    let suffix = 2;
    while (used.has(candidate)) {
      candidate = `${base}-${suffix}`;
      suffix += 1;
    }
    used.add(candidate);
    return candidate;
  });
}

