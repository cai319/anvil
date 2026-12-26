import { recoveryNotice } from "../../../../shared/domain/recoveryNotice";
import type { ReactNode } from "react";
import type { BoardDraft, TimelineEvent, WorkflowStep } from "../../../../app/api";
import { parseTaskTab, type TaskTab } from "../../../../shared/domain/taskTab";
import { stripLeadingMention } from "../../model/decisionCard";
import { stripSliceCriteria } from "../../../../shared/domain/internalMarkers";
import { delegationTimelineText } from "../../model/delegationObservability";
import { resolveDecisionAuthority } from "../../../../shared/domain/decisions";
import { MENTION_STATES, type MentionState } from "../../../../generated/statusVocabulary";

export const stepAuthority = (st: WorkflowStep): "ai" | "human" | "joint" =>
  resolveDecisionAuthority(st);

export function draftBlockerText(blockers: BoardDraft["role_suggestion_blockers"]): string {
  if (!blockers?.length) return "";
  return blockers.map((b) => {
    if (b.reason === "pending_role_suggestion") {
      return `先处理角色建议 ${b.draft_id}（${b.requested_assignees.join("、")}）`;
    }
    const missing = b.missing_roles?.length ? `未创建：${b.missing_roles.join("、")}` : "";
    const unbound = b.unbound_roles?.length ? `未绑定：${b.unbound_roles.join("、")}` : "";
    return `角色授权已批准，等待 ${b.planner || "planner"} 创建/绑定`
      + (missing || unbound ? `（${[missing, unbound].filter(Boolean).join("；")}）` : "");
  }).join("；");
}

// 系统伪发送者：workflow 引擎/系统通知不是真实 Agent 角色。
export const SYSTEM_SENDERS: Record<string, string> = {
  workflow: "工作流引擎",
  system: "系统",
};

// 系统通知的结构化视图：让「[标签] 子任务…」这类机器文本按字段排版，
// 而不是把整段 stdout 塞进聊天正文。
export type SystemNotice =
  | {
      kind: "delegation_blocked";
      tag: string;
      childTaskId: string;
      childTitle: string;
      parentStep: string;
      blockedSeconds: number;
      reason: string;
      rawReason: string;
      advice: string;
    }
  | { kind: "tagged"; tag: string; body: string };

const DELEGATION_BLOCKED_RE =
  /^\[([^\]]+)\]\s*子任务\s+(\S+?)\s*《([^》]*)》\s*已阻塞约\s*(\d+)\s*秒[，,]\s*父步骤\s*([^\s，,。]+)\s*正在等待[。.]\s*原因[：:]\s*(.+?)[。.]\s*(请.+)$/s;

const TAGGED_RE = /^\[([^\]]+)\]\s*(.*)$/s;

/** 把治理闸门的英文原因转成可读中文；未知格式原样保留，避免丢失细节。 */
export function humanizeGovernanceReason(raw: string): string {
  const reason = raw.trim();
  // 上游有时会带「角色名: 」前缀；匹配已知格式时去掉冗余前缀。
  const detail = reason.replace(/^\S+:\s*/, "");
  let m = detail.match(/^role\s+(\S+)\s+concurrency limit\s+(\d+)\s+reached$/i);
  if (m) return `角色 ${m[1]} 的并发已达上限（${m[2]}）`;
  m = detail.match(/^runtime\s+(\S+)\s+concurrency limit\s+(\d+)\s+reached$/i);
  if (m) return `运行时 ${m[1]} 的并发已达上限（${m[2]}）`;
  m = detail.match(/^system concurrency limit\s+(\d+)\s+reached$/i);
  if (m) return `系统并发已达上限（${m[1]}）`;
  return reason;
}

export function parseSystemNotice(text: string): SystemNotice | null {
  const body = text.trim();
  const blocked = body.match(DELEGATION_BLOCKED_RE);
  if (blocked) {
    const [, tag, childTaskId, childTitle, seconds, parentStep, rawReason, advice] = blocked;
    return {
      kind: "delegation_blocked",
      tag,
      childTaskId,
      childTitle: childTitle.trim(),
      parentStep,
      blockedSeconds: Number(seconds),
      rawReason: rawReason.trim(),
      reason: humanizeGovernanceReason(rawReason),
      advice: advice.trim(),
    };
  }
  const tagged = body.match(TAGGED_RE);
  if (tagged) return { kind: "tagged", tag: tagged[1], body: tagged[2].trim() };
  return null;
}

// @ 提及的边界字符：空白、开括号、常见中英文标点都可结束上一个词。
export const MENTION_BOUNDARY = /[\s([{,，。；;:：.!?！？、）)]/;

/** 把文本里命中角色的 @slug/@显示名（昵称）标黄；未命中角色的 @ 保持原样。 */
export function renderMentionText(text: string, tokens: Map<string, string>): ReactNode {
  if (!text || tokens.size === 0) return text;
  const keys = [...tokens.keys()].sort((a, b) => b.length - a.length);
  const boundary = (ch: string | undefined) => !ch || /[\s，。；;:：,.!?！？、）)]/.test(ch);
  const out: ReactNode[] = [];
  let i = 0;
  let last = 0;
  let idx = 0;
  while (i < text.length) {
    if (text[i] !== "@") { i += 1; continue; }
    const rest = text.slice(i + 1).toLowerCase();
    const hit = keys.find((k) => {
      if (!rest.startsWith(k)) return false;
      return boundary(text[i + 1 + k.length]);
    });
    if (!hit) { i += 1; continue; }
    const original = text.slice(i + 1, i + 1 + hit.length);
    out.push(text.slice(last, i));
    out.push(<span className="mention-tag" key={`mention-${idx++}`}>@{original}</span>);
    i += 1 + hit.length;
    last = i;
  }
  out.push(text.slice(last));
  return out;
}

export interface MentionChipView {
  slug: string;
  label: string;
  undelivered: boolean;
}

/**
 * 一条 mention 的收件人标签：新消息读 ``payload.recipients``，旧消息回退
 * ``payload.target``。未送达标记只来自读模型给出的投递状态，前端不自行推断。
 */
export function mentionChips(
  view: { mention?: string; recipients?: string[];
          deliveryStates?: Record<string, string> },
  nameFor: (slug: string) => string = (slug) => slug,
): MentionChipView[] {
  const slugs = view.recipients?.length
    ? view.recipients
    : (view.mention ? [view.mention] : []);
  return slugs.map((slug) => ({
    slug,
    label: nameFor(slug),
    undelivered: view.deliveryStates?.[slug] === "undeliverable",
  }));
}

export function describe(
  ev: TimelineEvent,
  nameFor: (slug: string) => string = (slug) => slug,
): { text: string; runStatus?: string; mention?: string; recipients?: string[];
     deliveryStates?: Record<string, string>; decisionId?: string;
     clarify?: boolean; replyRequired?: boolean; parkRun?: boolean;
     invalidQuestion?: string; requestId?: string; mentionState?: MentionState;
     mentionReason?: string | null; threadId?: string; replyTo?: string } {
  const p = ev.payload;
  switch (ev.kind) {
    case "comment":
      return { text: stripSliceCriteria(String(p.body ?? "")) };
    case "mention": {
      const target = String(p.target ?? "human");
      // 新消息的收件人列表由服务端写入并已剥离正文开头 @ 列表；旧消息只有
      // 单值 target，继续按原样回退，保证历史卡片渲染不变。
      const rawRecipients = p.recipients;
      const recipients = Array.isArray(rawRecipients)
        ? rawRecipients.filter((slug): slug is string =>
            typeof slug === "string" && slug.length > 0)
        : [];
      const addresses = recipients.length ? recipients : [target];
      // 这里不能提前 stripInternalMarkers：anvil-questions 是澄清/决策卡的
      // 数据来源，必须原样交给 parseClarifyQuestions / parseDecisionCard。
      // 只有最终渲染的普通正文才在 UI 分支里做内部标记清理。
      const raw = String(p.message ?? "");
      // 正文可能以昵称或 slug 开头；优先匹配更长的显示名，并检查边界。
      // 旧数据只会命中单 target，行为与改造前一致。
      const body = stripLeadingMention(
        raw, addresses.flatMap((slug) => [nameFor(slug), slug]));
      // 读模型的每收件人投递状态；缺失时不推断，旧消息保持无标记。
      const deliveryStates: Record<string, string> = {};
      const rawStates = p.delivery_states;
      if (rawStates && typeof rawStates === "object" && !Array.isArray(rawStates)) {
        for (const [slug, state] of Object.entries(rawStates)) {
          if (typeof state === "string") deliveryStates[slug] = state;
        }
      }
      const decisionId = typeof p.decision_id === "string" && p.decision_id
        ? p.decision_id : undefined;
      // Only trust a lifecycle state that is in the generated vocabulary;
      // decision mentions and older/cached payloads omit it entirely.
      const mentionState = typeof p.mention_state === "string"
        && (MENTION_STATES as readonly string[]).includes(p.mention_state)
        ? (p.mention_state as MentionState) : undefined;
      // Thread link (ticket 05): new rows carry thread_id; legacy rows only
      // carry a numeric reply_to pointing at the parent activity.  A decision
      // answer reuses reply_to for its (non-numeric) decision id, so it is not
      // rendered as a thread reply.
      const threadId = typeof p.thread_id === "string" && p.thread_id
        ? p.thread_id : undefined;
      const rawReplyTo = p.reply_to;
      const replyTo = typeof rawReplyTo === "string" && rawReplyTo
        && (threadId !== undefined || /^\d+$/.test(rawReplyTo))
        ? rawReplyTo : undefined;
      return { text: body, mention: target, recipients: addresses,
               deliveryStates: Object.keys(deliveryStates).length
                 ? deliveryStates : undefined,
               decisionId,
               clarify: typeof p.clarify === "boolean" ? p.clarify : undefined,
               replyRequired: typeof p.reply_required === "boolean"
                 ? p.reply_required : undefined,
               parkRun: typeof p.park_run === "boolean" ? p.park_run : undefined,
               invalidQuestion: typeof p.invalid_question === "string"
                 && p.invalid_question ? p.invalid_question : undefined,
               mentionState,
               mentionReason: typeof p.mention_reason === "string"
                 ? p.mention_reason
                 : p.mention_reason === null ? null : undefined,
               requestId: typeof p.request_id === "string" && p.request_id
                 ? p.request_id : undefined,
               threadId, replyTo };
    }
    case "submit":
      return { text: "提交了评审" + (p.summary ? `：${p.summary}` : "") };
    case "review":
      return { text: p.approve ? "评审通过" : "评审驳回" };
    case "claim":
      return { text: "认领了任务" };
    case "unclaim":
      return { text: "放弃了任务" };
    case "heartbeat":
      return { text: "续租心跳" };
    case "wake":
      return { text: "被唤醒处理任务" };
    case "starvation":
      return { text: "饥饿升级（无角色可认领）" };
    case "run": {
      const notice = recoveryNotice(p);
      if (notice) return { text: notice };
      return { text: "运行状态更新", runStatus: p.status ? String(p.status) : undefined };
    }
    case "step": {
      const status = String(p.status ?? "");
      const label: Record<string, string> = {
        running: "开始执行",
        submitted: "已提交（等待人工审核）",
        planned: "循环计划已提交",
        approved: "已通过",
        rework: "决策打回，返工中",
        rework_exhausted: "重做次数耗尽，需人工介入",
        escalated: "升级人工决策",
        rejected: "人工驳回，返工中",
        failed: "执行失败",
      };
      const summary = p.summary ? `：${String(p.summary)}` : "";
      return {
        text: `工作流步骤 ${String(p.step ?? "")}「${String(p.title ?? "")}」`
          + `${label[status] ?? status}${summary}`,
      };
    }
    case "delegation":
      return {
        text: delegationTimelineText(p as Parameters<typeof delegationTimelineText>[0]),
      };
    case "decision": {
      const decision = String(p.decision ?? "");
      const label: Record<string, string> = {
        approve: "通过",
        reject: "打回",
        escalate: "升级人工",
        recommend_approve: "建议通过",
        recommend_reject: "建议打回",
      };
      const targetList = p.rework_targets;
      const targets = Array.isArray(targetList) && targetList.length
        ? ` · 返工：${targetList.join("、")}` : "";
      const feedback = p.feedback ? `：${String(p.feedback)}` : "";
      return { text: `决策${label[decision] ?? decision}${feedback}${targets}` };
    }
    default:
      return { text: ev.kind };
  }
}

export const TL_FILTERS = [
  { key: "all", label: "全部" },
  { key: "dialog", label: "对话" },
  { key: "mention", label: "@提及" },
  { key: "step", label: "工作流" },
  { key: "decision", label: "决策" },
  { key: "run", label: "运行" },
  { key: "review", label: "评审" },
] as const;

export type TimelineFilter = (typeof TL_FILTERS)[number]["key"];
export const DEFAULT_TL_KIND: TimelineFilter = "dialog";

export type { TaskTab } from "../../../../shared/domain/taskTab";

export function readInitialTaskRoute(): { tab: TaskTab; finding: string | null; review: string | null } {
  const params = new URLSearchParams(window.location.search);
  const tab = parseTaskTab(params.get("tab"));
  return { tab, finding: params.get("finding"), review: params.get("review") };
}
