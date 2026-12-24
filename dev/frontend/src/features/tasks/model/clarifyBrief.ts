import type {
  ClarificationGateReason,
  ClarificationQuestionRecord,
  ClarificationQuestions,
  ClarificationState,
} from "../../../app/api";

export { briefContentOnly } from "./briefContent";

/**
 * 简报卡只消费后端 BriefState 投影（#459）：
 * - 状态文案读 status_label；
 * - 确认禁用只看 gate.can_confirm；
 * - 禁用原因由 gate.reasons 转成可见文案，不在前端解析任何文本前缀。
 */

const STATUS_FALLBACK: Record<string, string> = {
  none: "待澄清",
  in_progress: "澄清中",
  confirmed: "简报已确认",
  skipped: "已直接规划",
  stale: "简报已过期",
};

const FIELD_LABELS: Record<string, string> = {
  goal: "目标",
  true_intent: "真实意图",
  acceptance: "验收标准",
  constraints: "约束",
  risks: "风险",
  weight: "流程强度",
};

export function clarificationStatusLabel(state: ClarificationState): string {
  return state.status_label || STATUS_FALLBACK[state.status] || state.status;
}

/** Normalize a projected state entry (not a raw message block). */
function normalizeProjectedQuestion(
  item: ClarificationQuestionRecord | string,
  status: ClarificationQuestionRecord["status"],
  index: number,
): ClarificationQuestionRecord {
  if (typeof item === "string") {
    return {
      id: `${status}-${index}`,
      text: item,
      status,
      blocking: status === "blocking",
    };
  }
  return { ...item, status: item.status ?? status };
}

function normalizeGroup(
  items: ReadonlyArray<ClarificationQuestionRecord | string> | undefined,
  status: ClarificationQuestionRecord["status"],
): ClarificationQuestionRecord[] {
  return (items ?? []).map((item, index) => normalizeProjectedQuestion(item, status, index));
}

export function briefQuestions(state: ClarificationState): ClarificationQuestions {
  const questions = state.questions;
  if (!questions) {
    return {
      blocking: normalizeGroup(state.blocking_open_questions, "blocking"),
      open: normalizeGroup([
        ...(state.accepted_open_questions ?? []),
        ...(state.legacy_open_questions ?? []),
      ], "open"),
      accepted: [],
      resolved: [],
    };
  }
  return {
    blocking: normalizeGroup(questions.blocking, "blocking"),
    open: normalizeGroup(questions.open, "open"),
    accepted: normalizeGroup(questions.accepted, "accepted"),
    resolved: normalizeGroup(questions.resolved, "resolved"),
  };
}

export function gateCanConfirm(state: ClarificationState): boolean {
  if (state.gate) return Boolean(state.gate.can_confirm);
  return Boolean(state.can_confirm);
}

export function visibleGateReasons(state: ClarificationState): string[] {
  const reasons = state.gate?.reasons ?? [];
  const questions = briefQuestions(state);
  const textById = new Map<string, string>();
  for (const question of [
    ...questions.blocking,
    ...questions.open,
    ...questions.accepted,
    ...questions.resolved,
  ]) {
    textById.set(question.id, question.text);
  }
  return reasons.map((reason) => gateReasonText(reason, textById));
}

export function gateReasonText(
  reason: ClarificationGateReason,
  questionText: Map<string, string> = new Map(),
): string {
  if (reason.code === "strict_answers_required") {
    const labels = (reason.fields ?? []).map((key) => FIELD_LABELS[key] ?? key);
    return `严格任务待人工答复：${labels.join("、")}。请让 Cindy 补问，并将答复写入简报。`;
  }
  if (reason.code === "brief_missing_fields") {
    const fields = (reason.fields ?? []).map(
      (field) => FIELD_LABELS[field] ?? field);
    return fields.length
      ? `简报缺少必填字段：${fields.join("、")}`
      : "简报信息尚不完整";
  }
  if (reason.code === "blocking_questions") {
    return describeQuestions("存在阻塞性开放问题，需先解决", reason, questionText);
  }
  if (reason.code === "unaccepted_questions") {
    return describeQuestions("还有待接受的开放问题", reason, questionText);
  }
  return reason.code;
}

function describeQuestions(
  prefix: string,
  reason: ClarificationGateReason,
  questionText: Map<string, string>,
): string {
  const ids = reason.question_ids ?? [];
  if (ids.length === 0) return prefix;
  const labels = ids.map((id) => questionText.get(id) ?? id);
  return `${prefix}：${labels.join("；")}`;
}

const ACTION_HINT_LABELS: Record<string, string> = {
  start_clarification: "可以开始澄清",
  ask_structured_questions: "请逐项回答 Cindy 的结构化问题",
  resolve_blocking: "请先解决阻塞性开放问题",
  accept_open: "请接受待处理的开放问题",
  confirm: "简报已就绪，可以确认规划",
  complete_brief: "请补全必填简报内容",
  wait_human: "等待补充信息或 Cindy 继续澄清",
  confirmed: "简报已确认",
  skipped: "已选择直接规划",
};

export function actionHintText(state: ClarificationState): string | null {
  const kind = state.action_hint?.kind;
  if (!kind) return null;
  return ACTION_HINT_LABELS[kind] ?? kind;
}

export function isJsonObject(raw: string): boolean {
  try {
    const parsed = JSON.parse(raw);
    return Boolean(parsed) && typeof parsed === "object" && !Array.isArray(parsed);
  } catch {
    return false;
  }
}

export function openQuestions(
  state: ClarificationState,
): ClarificationQuestionRecord[] {
  return briefQuestions(state).open;
}

/**
 * While editing, the backend-validated projection is the authoritative gate;
 * outside editing (or before validation returns) use the server state.
 */
export function effectiveBriefState(
  state: ClarificationState,
  editing: boolean,
  validated: ClarificationState | null,
): ClarificationState {
  return editing && validated ? validated : state;
}

/**
 * Confirm carries explicit accept intent when only non-blocking open questions
 * remain; the backend accepts them and confirms in one transaction. When the
 * gate is disabled (blocking/missing fields) no accept intent is sent.
 */
export function confirmAcceptIntent(state: ClarificationState): boolean {
  if (!gateCanConfirm(state)) return false;
  const reasons = state.gate?.reasons ?? [];
  if (reasons.some((reason) => reason.code !== "unaccepted_questions")) {
    return false;
  }
  return reasons.some((reason) => reason.code === "unaccepted_questions")
    || briefQuestions(state).open.length > 0;
}

/** Version token sent with commands so concurrent changes return 409. */
export function expectedVersionOf(
  state: ClarificationState,
): number | undefined {
  const version = state.version ?? state.brief_version;
  return typeof version === "number" ? version : undefined;
}
