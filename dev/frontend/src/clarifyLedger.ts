/**
 * 澄清记录（Clarification Ledger）读模型（#348）。
 *
 * 后端是唯一记录源；前端只保留确认前需要的可操作投影（strict 覆盖警告、
 * 假设/风险范围确认），不再展示整份问答记录。
 */

export interface ClarificationLedgerOption {
  key: string;
  text: string;
}

export interface ClarificationLedgerAnswer {
  question_id?: string | null;
  chosen_option?: string | null;
  free_text?: string | null;
  accepted_recommendation?: boolean | null;
  unlinked?: boolean;
  source_activity_id?: number | null;
  created_at?: string | null;
}

export interface ClarificationLedgerQuestion {
  question_id: string;
  ordinal: number;
  text: string;
  dimension?: string | null;
  options: ClarificationLedgerOption[];
  recommended?: string | null;
  why?: string | null;
  /** 已关联回答；未回答时为 null/undefined（绝不默认接受推荐）。 */
  answer?: ClarificationLedgerAnswer | null;
}

export interface ClarificationBriefDelta {
  field: string;
  change_type: "added" | "removed" | "changed";
  old_value?: unknown;
  new_value?: unknown;
  from_version: number;
  to_version: number;
  created_at?: string | null;
}

export interface ClarificationLedgerRound {
  round: number;
  run_id?: string | null;
  source_activity_id?: number | null;
  format_valid: boolean;
  diagnostic?: string | null;
  created_at?: string | null;
  questions: ClarificationLedgerQuestion[];
  /** 无法逐题归因的补充/自由文本回答（unlinked）。 */
  unlinked_answers?: ClarificationLedgerAnswer[];
  /** 本轮的简报字段变化（#350）。 */
  brief_changes?: ClarificationBriefDelta[];
}

/** 推荐采纳指标：只统计做出选择的题，不做总分。 */
export interface ClarificationRecommendedMetrics {
  questions: number;
  answered: number;
  accepted: number;
  declined: number;
  /** 0–1；没有做出选择的题时为 null。 */
  acceptance_rate: number | null;
}

/** 每轮变化的「不同简报字段」；同一字段多次变化只算一次。 */
export interface ClarificationBriefRoundChanges {
  round: number;
  fields: string[];
  count: number;
}

/** 任务级澄清指标（#354）：可解释计数，无总分/排行榜。 */
export interface ClarificationMetrics {
  task_id?: string;
  rounds: number;
  recorded_rounds?: number;
  questions_by_dimension: Record<string, number>;
  answered: number;
  unanswered: number;
  unlinked: number;
  recommended: ClarificationRecommendedMetrics;
  brief_changes_by_round: ClarificationBriefRoundChanges[];
  unattached_brief_fields?: string[];
  assumptions_at_confirmation: number | null;
  risks_at_confirmation: number | null;
}

export interface ClarificationLedgerSummary {
  rounds: number;
  recorded_rounds?: number;
  questions: number;
  has_records: boolean;
  max_rounds?: number | null;
  answered?: number;
  unanswered?: number;
  unlinked?: number;
  recommended_questions?: number;
  recommendations_answered?: number;
  recommendations_accepted?: number;
  /** 已回答问题覆盖的维度（固定词表，不含 other）。 */
  covered_dimensions?: string[];
  /** strict 任务缺失的必覆盖维度；非 strict 任务为空，仅提示不阻塞。 */
  coverage_warnings?: string[];
  recommendations_declined?: number;
  /** 简报字段变化计数（#350），assumptions/risks 单独统计。 */
  brief_changes?: number;
  assumption_changes?: number;
  risk_changes?: number;
  /** 任务级指标（#354）。 */
  metrics?: ClarificationMetrics | null;
}

export interface ClarificationLedger {
  task_id: string;
  summary: ClarificationLedgerSummary;
  /** 与 summary.metrics 相同；读接口顶层另给一份便于消费。 */
  metrics?: ClarificationMetrics | null;
  rounds: ClarificationLedgerRound[];
  /** 没有当前轮次可归属的简报变化；只保留版本 diff。 */
  unattached_brief_changes?: ClarificationBriefDelta[];
  truncated?: boolean;
}

/** 确认按钮是否应因「范围影响」未勾选而禁用。 */
export function confirmBlockedByScopeAck(
  required: boolean,
  acknowledged: boolean,
): boolean {
  return required && !acknowledged;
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

