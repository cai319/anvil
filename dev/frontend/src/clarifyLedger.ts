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
}

export interface ClarificationLedger {
  task_id: string;
  summary: ClarificationLedgerSummary;
  rounds: ClarificationLedgerRound[];
  truncated?: boolean;
}

/** 默认关闭：只有显式开启且值为 true 时才展示摘要。 */
export function clarifyLedgerUiEnabled(flags: FlagList): boolean {
  return Boolean(flags?.some(
    (flag) => flag.key === CLARIFY_LEDGER_UI_FLAG && flag.value));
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
