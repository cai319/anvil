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

/** 单个 strict 覆盖缺口（#462）：过程缺口，不代表简报内容缺失。 */
export interface ClarificationCoverageGap {
  dimension: string;
  reason?: string;
}

/** 覆盖度结构化读模型（#462）：只在可度量时给出具体维度结论。 */
export interface ClarificationCoverage {
  measurable: boolean;
  covered: string[];
  gaps: ClarificationCoverageGap[];
  unclassified_questions: number;
}

/** 前端只消费需要展示的汇总：strict 覆盖缺口与可度量性。 */
export interface ClarificationLedgerSummary {
  /** 兼容旧后端的字符串缺口；新后端以 coverage 为准。 */
  coverage_warnings?: string[];
  coverage?: ClarificationCoverage | null;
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

// 维度覆盖（#352/#461）使用紧凑标签；未知值原样返回。
const DIMENSION_LABELS: Record<string, string> = {
  goal: "目标",
  true_intent: "真实意图",
  non_goals: "非目标",
  constraints: "约束",
  acceptance: "验收",
  assumptions: "假设",
  risks: "风险",
  delivery_basis: "交付基础",
  other: "其他",
};

/** 固定维度词表的中文标签；未知值原样返回。 */
export function dimensionLabel(dimension: string): string {
  return DIMENSION_LABELS[dimension] ?? dimension;
}

/** 固定维度词表的中文标签；未知值原样返回。 */
export function coverageWarningLabel(dimension: string): string {
  return dimensionLabel(dimension);
}

export type QuestionStatusLabelKey =
  | "blocking" | "open" | "accepted" | "resolved";

const QUESTION_STATUS_LABELS: Record<QuestionStatusLabelKey, string> = {
  blocking: "阻塞",
  open: "待接受",
  accepted: "已接受",
  resolved: "已收束",
};

/** 问题生命周期状态的中文标签。 */
export function questionStatusLabel(
  status?: string | null,
  blocking?: boolean | null,
): string | null {
  if (status && status in QUESTION_STATUS_LABELS) {
    return QUESTION_STATUS_LABELS[status as QuestionStatusLabelKey];
  }
  if (blocking === true) return QUESTION_STATUS_LABELS.blocking;
  if (blocking === false) return QUESTION_STATUS_LABELS.open;
  return null;
}

export const UNMEASURABLE_COVERAGE_MESSAGE =
  "历史问题未标注维度，无法计算覆盖度";

export type CoverageNotice =
  | { kind: "none" }
  | { kind: "unmeasurable"; message: string }
  | { kind: "gaps"; dimensions: string[] };

/**
 * 覆盖度展示投影（#462）：可度量时才输出过程缺口；历史未分类问题只显示
 * 「无法计算覆盖度」，绝不输出具体维度的否定结论。
 */
export function coverageNotice(
  coverage: ClarificationCoverage | null | undefined,
  warnings?: string[] | null,
): CoverageNotice {
  if (coverage) {
    if (!coverage.measurable) {
      return { kind: "unmeasurable", message: UNMEASURABLE_COVERAGE_MESSAGE };
    }
    const dimensions = (coverage.gaps ?? [])
      .map((gap) => gap.dimension)
      .filter(Boolean);
    return dimensions.length
      ? { kind: "gaps", dimensions }
      : { kind: "none" };
  }
  const legacy = (warnings ?? []).filter(Boolean);
  return legacy.length
    ? { kind: "gaps", dimensions: legacy }
    : { kind: "none" };
}

/** 从完整 BriefState 或 ledger 汇总中取出 coverage 投影。 */
export function resolveCoverage(
  state: {
    coverage?: ClarificationCoverage | null;
    ledger?: ClarificationLedgerSummary | null;
  } | null | undefined,
): ClarificationCoverage | null {
  return state?.coverage ?? state?.ledger?.coverage ?? null;
}

/**
 * strict 任务的可度量缺口维度：不可度量时不返回任何具体维度结论。
 */
export function visibleCoverageWarnings(
  summary: ClarificationLedgerSummary | null | undefined,
): string[] {
  const notice = coverageNotice(summary?.coverage, summary?.coverage_warnings);
  return notice.kind === "gaps" ? notice.dimensions : [];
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

