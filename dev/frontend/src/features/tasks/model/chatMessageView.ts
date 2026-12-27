import type { TimelineEvent } from "../../../app/api";
import { stripSliceCriteria } from "../../../shared/domain/internalMarkers";
import {
  parseClarifyQuestions,
} from "../components/ClarifyQuestions";
import { parseDecisionCard } from "./decisionCard";
import {
  SYSTEM_SENDERS, describe, parseSystemNotice,
  type SystemNotice,
} from "../components/taskDetail/taskDetailHelpers";

export interface ChatMessageContext {
  clarificationStatus?: string | null;
  taskTerminal: boolean;
  nameFor: (slug: string) => string;
}

export interface ChatMessageView {
  described: ReturnType<typeof describe>;
  clarifyParsed: ReturnType<typeof parseClarifyQuestions> | null;
  decisionCard: ReturnType<typeof parseDecisionCard> | null;
  payload: Record<string, unknown>;
  isSystemNote: boolean;
  noteAuthor: string | null;
  noteStep: string | null;
  role: string;
  isClarifyMessage: boolean;
  hasQuestions: boolean;
  questionCard: boolean;
  showClarify: boolean;
  showQuestions: boolean;
  replyRequired: boolean;
  questionTerminal: boolean;
  isHuman: boolean;
  systemLabel: string | undefined;
  displayRole: string;
  noteScope: string;
  metaTitle: string;
  noteText: string;
  systemNotice: SystemNotice | null;
  systemAlert: Extract<SystemNotice, { kind: "delegation_blocked" }> | null;
}

/** An incremental page may contain the settlement before the original row is refreshed. */
export function hasHumanReplyAfter(
  timeline: readonly TimelineEvent[],
  key: string,
  sender: string,
): boolean {
  const index = timeline.findIndex((ev) => ev.key === key);
  if (index === -1) return false;
  const original = timeline[index].payload;
  const requestId = original.request_id;
  const legacy = !requestId && !original.mention_state;
  for (let i = index + 1; i < timeline.length; i++) {
    const ev = timeline[i];
    if (ev.role !== "human") continue;
    if (legacy && ev.kind === "comment") return true;
    if (ev.kind !== "mention") continue;
    const { target, request_id, reply_to } = ev.payload;
    if (requestId) {
      // A thread parent or common sender alone does not settle a delivery.
      if (request_id === requestId && target === sender) return true;
      continue;
    }
    const parent = ev.reply_to ?? reply_to;
    if (parent != null && parent !== "") {
      if ("activity-" + parent === key) return true;
    } else if (legacy && target === sender) return true;
  }
  return false;
}

/**
 * Pure per-event projection for the chat timeline: system notes, clarify /
 * decision cards, reply-required and terminal-state rules. The chat panel
 * renders these flags instead of deriving them inline.
 */
export function buildChatMessageView(
  ev: TimelineEvent,
  context: ChatMessageContext,
): ChatMessageView {
  const d = describe(ev, context.nameFor);
  const clarifyParsed = d.mention ? parseClarifyQuestions(d.text) : null;
  const decisionCard = d.decisionId
    ? parseDecisionCard(d.text, d.decisionId) : null;
  const p = ev.payload as Record<string, unknown>;
  const noteBody = ev.kind === "comment"
    ? stripSliceCriteria(String(p.body ?? "")) : "";
  const noteAuthor = typeof p.author === "string" && p.author ? p.author : null;
  // 系统备注（context note）以 role_slug=NULL 存储，不能 fallback 成自然人。
  const isSystemNote = !ev.role && ev.kind === "comment"
    && (noteAuthor !== null || noteBody.startsWith("系统备注"));
  const noteStep = typeof p.for_step === "string" ? p.for_step : null;
  const role = ev.role ?? (isSystemNote ? "system" : "human");
  const systemLabel = SYSTEM_SENDERS[role];
  // 新消息带 clarify 标记；旧数据没有标记时，只要澄清仍在进行中
  // 就按澄清问题处理（发送者不再限定为 planner/Cindy）。
  const isClarifyMessage = d.clarify === true
    || (d.clarify === undefined
      && context.clarificationStatus === "in_progress");
  const hasQuestions = Boolean(clarifyParsed && clarifyParsed.questions.length > 0);
  const questionCard = Boolean(
    hasQuestions && !decisionCard && d.mention === "human"
    && role !== "human" && !systemLabel);
  const showClarify = Boolean(questionCard && isClarifyMessage);
  const showQuestions = Boolean(questionCard && !showClarify);
  // backend resolved flag is the single source of truth (v1.82);
  // the UI never infers reply semantics from payload shape.  System
  // pseudo-senders (workflow/system) are notification-only because human
  // cannot reply to a non-existent role.
  const replyRequired = d.replyRequired === true && !systemLabel;
  const questionTerminal = context.taskTerminal;
  const isHuman = role === "human";
  const displayRole = isSystemNote
    ? "系统"
    : isHuman
      ? "你（自然人）"
      : (systemLabel ?? context.nameFor(role));
  const noteScope = noteStep ?? "全任务";
  const metaTitle = isSystemNote
    ? `系统备注 · 作者 ${noteAuthor ?? "系统"} · 作用范围 ${noteScope}`
    : isHuman ? "human" : `${displayRole}（${role}）`;
  const noteText = isSystemNote
    ? d.text.replace(/^系统备注(?:（给 [^）]+）)?：\s*/, "")
    : d.text;
  const systemNotice = systemLabel && !isSystemNote
    ? parseSystemNotice(d.text) : null;
  return {
    described: d,
    clarifyParsed,
    decisionCard,
    payload: p,
    isSystemNote,
    noteAuthor,
    noteStep,
    role,
    isClarifyMessage,
    hasQuestions,
    questionCard,
    showClarify,
    showQuestions,
    replyRequired,
    questionTerminal,
    isHuman,
    systemLabel,
    displayRole,
    noteScope,
    metaTitle,
    noteText,
    systemNotice,
    systemAlert: systemNotice?.kind === "delegation_blocked"
      ? systemNotice : null,
  };
}
