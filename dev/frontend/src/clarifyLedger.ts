/**
 * 澄清记录（Clarification Ledger）读模型与开关投影（#348）。
 *
 * 只做纯函数：开关判定与展示文案；不依赖 React，便于 node 环境测试。
 * 后端写入始终开启，`clarify_ledger_ui` 只控制任务详情里的摘要展示。
 */

export const CLARIFY_LEDGER_UI_FLAG = "clarify_ledger_ui";

export type FlagList =
  | ReadonlyArray<{ key: string; value: boolean }>
  | null
  | undefined;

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

/** 默认关闭：只有显式开启且值为 true 时才展示摘要。 */
export function clarifyLedgerUiEnabled(flags: FlagList): boolean {
  return Boolean(flags?.some(
    (flag) => flag.key === CLARIFY_LEDGER_UI_FLAG && flag.value));
}

/**
 * #351：澄清期间 assumptions/risks 有字段变化时，确认前需要显式确认范围影响。
 * flag 关闭时永远不需要，确认流程与 #351 之前一致；与开放问题勾选相互独立。
 */
export function scopeAckRequired(
  flags: FlagList,
  summary: ClarificationLedgerSummary | null | undefined,
): boolean {
  if (!clarifyLedgerUiEnabled(flags)) return false;
  return ((summary?.assumption_changes ?? 0)
    + (summary?.risk_changes ?? 0)) > 0;
}

/** 确认按钮是否应因「范围影响」未勾选而禁用。 */
export function confirmBlockedByScopeAck(
  required: boolean,
  acknowledged: boolean,
): boolean {
  return required && !acknowledged;
}

/** 「推荐：A. 甲」；没有推荐项时返回空串。 */
export function recommendedLabel(
  question: ClarificationLedgerQuestion,
): string {
  const key = question.recommended;
  if (!key) return "";
  const option = (question.options ?? []).find((item) => item.key === key);
  return option ? `${key}. ${option.text}` : key;
}

/** 「B. 乙」：该题已关联的回答选项；未回答或 unlinked 时返回空串。 */
export function chosenLabel(
  question: ClarificationLedgerQuestion,
): string {
  const answer = question.answer;
  if (!answer || answer.unlinked) return "";
  const key = answer.chosen_option;
  if (!key) return "";
  const option = (question.options ?? []).find((item) => item.key === key);
  return option ? `${key}. ${option.text}` : key;
}

/** 推荐采纳结果：已采纳/未采纳；无推荐或无选择时返回空串。 */
export function acceptanceLabel(
  question: ClarificationLedgerQuestion,
): string {
  const accepted = question.answer?.accepted_recommendation;
  if (accepted === null || accepted === undefined) return "";
  return accepted ? "已采纳推荐" : "未采纳推荐";
}

// 维度覆盖（#352）与简报字段（#350）各自使用独立标签：维度警告沿用紧凑
// 的「验收」，简报字段展示保持既有「验收标准」文案。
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
 * strict 任务的未覆盖维度警告独立于 `clarify_ledger_ui`：确认面始终能看到
 * 「哪些方面没问」，开关只控制摘要面板本身。非 strict 任务后端返回空数组。
 */
export function visibleCoverageWarnings(
  summary: ClarificationLedgerSummary | null | undefined,
): string[] {
  return summary?.coverage_warnings ?? [];
}

const BRIEF_FIELD_LABELS: Record<string, string> = {
  goal: "目标",
  true_intent: "真实意图",
  non_goals: "非目标",
  constraints: "约束",
  acceptance: "验收标准",
  assumptions: "假设",
  open_questions: "开放问题",
  risks: "风险",
  weight: "强度",
  plan_shape: "形态",
  weight_rationale: "强度理由",
  plan_shape_rationale: "形态理由",
};

/** 简报字段中文名；未知字段回退为原始字段名。 */
export function briefFieldLabel(field: string): string {
  return BRIEF_FIELD_LABELS[field] ?? field;
}

/** assumptions/risks 需要单独可见（确认前核对影响）。 */
export function isSensitiveBriefField(field: string): boolean {
  return field === "assumptions" || field === "risks";
}

/** 字段变化类型：新增/删除/修改。 */
export function briefChangeTypeLabel(change: ClarificationBriefDelta): string {
  if (change.change_type === "added") return "新增";
  if (change.change_type === "removed") return "删除";
  return "修改";
}

/** 前后值展示：列表用「；」连接，空值显示「（空）」。 */
export function briefValueText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "（空）";
  if (Array.isArray(value)) {
    return value.length ? value.map((item) => String(item)).join("；") : "（空）";
  }
  return String(value);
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

/** 推荐采纳率：0–1 转百分比；没有做出选择时显示「—」。 */
export function formatAcceptanceRate(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return "—";
  return `${Math.round(rate * 100)}%`;
}
