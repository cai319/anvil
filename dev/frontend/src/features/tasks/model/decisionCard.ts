/**
 * Slice 级人工决策卡与 @提及正文剥离（issue #27）。
 *
 * 纯函数，不依赖 React：便于 Vitest 直接验证解析/剥离边界。
 * 问题卡数据来自 mention 消息里的 `anvil-questions` 块；`decision_id` 来自
 * 时间线 payload。没有合法问题块时返回通用卡。
 */

import { stripInternalMarkers } from "../../../shared/domain/internalMarkers";
export {
  canAnswerDecision,
  decisionStateLabel,
} from "../../../shared/domain/decisions";

interface DecisionOption {
  key: string;
  text: string;
}

interface DecisionQuestion {
  id?: string;
  text: string;
  options: DecisionOption[];
  recommend?: string;
  why?: string;
}

export interface DecisionCardView {
  /** 去掉 anvil-questions 块后的可见正文。 */
  text: string;
  questions: DecisionQuestion[];
  decisionId: string;
  /** 无合法问题块时为通用回复卡。 */
  generic: boolean;
}

const BLOCK_RE = /```anvil-questions\s*\n?([\s\S]*?)```/i;
const MIN_QUESTIONS = 1;
const MAX_QUESTIONS = 3;
const MIN_OPTIONS = 2;
const MAX_OPTIONS = 4;

function normalizeQuestion(raw: unknown): DecisionQuestion | null {
  if (!raw || typeof raw !== "object") return null;
  const item = raw as Record<string, unknown>;
  const text = String(item.text || "").trim();
  if (!text || !Array.isArray(item.options)) return null;
  const options: DecisionOption[] = [];
  const seen = new Set<string>();
  for (const option of item.options) {
    if (!option || typeof option !== "object") continue;
    const opt = option as Record<string, unknown>;
    const key = String(opt.key || "").trim();
    const label = String(opt.text || "").trim();
    if (!key || !label || seen.has(key)) continue;
    seen.add(key);
    options.push({ key, text: label });
  }
  if (options.length < MIN_OPTIONS || options.length > MAX_OPTIONS) return null;
  const recommend = String(item.recommend || "").trim();
  return {
    id: item.id == null ? undefined : String(item.id),
    text,
    options,
    recommend: recommend && seen.has(recommend) ? recommend : undefined,
    why: item.why == null ? undefined : String(item.why).trim() || undefined,
  };
}

/** 解析 mention 正文：合法块 -> 问题卡；无块/非法块 -> 通用卡。 */
export function parseDecisionCard(message: string, decisionId: string): DecisionCardView {
  const raw = message || "";
  const match = raw.match(BLOCK_RE);
  if (!match) {
    return { text: stripInternalMarkers(raw), questions: [], decisionId, generic: true };
  }
  const text = stripInternalMarkers(raw.slice(0, match.index ?? 0)
    + raw.slice((match.index ?? 0) + match[0].length));
  let payload: unknown;
  try {
    payload = JSON.parse(match[1].trim());
  } catch {
    return { text, questions: [], decisionId, generic: true };
  }
  const list = (payload as { questions?: unknown })?.questions;
  if (!Array.isArray(list)) {
    return { text, questions: [], decisionId, generic: true };
  }
  const questions = list.map(normalizeQuestion)
    .filter((q): q is DecisionQuestion => q !== null);
  if (questions.length < MIN_QUESTIONS || questions.length > MAX_QUESTIONS) {
    return { text, questions: [], decisionId, generic: true };
  }
  return { text, questions, decisionId, generic: false };
}

const BOUNDARY = /[\s，,。；;：:、!！?？）)\]】]/;

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * 去掉消息开头的 `@显示名` / `@slug`。
 *
 * 显示名通常比 slug 长；必须先匹配更长的候选（如 slug=qa1、显示名=QA1 审核角色），
 * 否则 slug 会截断显示名。名字后必须是边界，避免 `@human` 误吃 `@humanity`。
 */
export function stripLeadingMention(
  message: string,
  names: Array<string | null | undefined>,
): string {
  const ordered = [...new Set(names.filter((n): n is string => Boolean(n)))]
    .sort((a, b) => b.length - a.length);
  for (const name of ordered) {
    const match = new RegExp(`^@\\s*${escapeRegExp(name)}`, "i").exec(message);
    if (!match) continue;
    const end = match[0].length;
    // 名字后必须是边界，避免 @human 吞掉 @humanity 的前缀。
    if (end < message.length && !BOUNDARY.test(message[end])) continue;
    const rest = message.slice(end)
      .replace(/^\s*[，,。；;：:、!！?？]\s*/, "")
      .replace(/^\s+/, "");
    return rest;
  }
  return message;
}
