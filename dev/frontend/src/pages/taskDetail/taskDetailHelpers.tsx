import type { ReactNode } from "react";
import type { BoardDraft, TimelineEvent, WorkflowStep } from "../../api/client";
import { parseTaskTab, type TaskTab } from "../../taskTab";
import { stripLeadingMention } from "../../decisionCard";
import { stripSliceCriteria } from "../../internalMarkers";
import { delegationTimelineText } from "../../delegationObservability";
import { runStatusLabel } from "../../statusPresentation";

export const stepAuthority = (st: WorkflowStep): "ai" | "human" | "joint" =>
  st.decision_authority
  || (st.gate ? "human" : st.kind === "decision" ? "ai" : "human");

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

export function describe(
  ev: TimelineEvent,
  nameFor: (slug: string) => string = (slug) => slug,
): { text: string; runStatus?: string; mention?: string; decisionId?: string;
     clarify?: boolean } {
  const p = ev.payload;
  switch (ev.kind) {
    case "comment":
      return { text: stripSliceCriteria(String(p.body ?? "")) };
    case "mention": {
      const target = String(p.target ?? "human");
      // 这里不能提前 stripInternalMarkers：anvil-questions 是澄清/决策卡的
      // 数据来源，必须原样交给 parseClarifyQuestions / parseDecisionCard。
      // 只有最终渲染的普通正文才在 UI 分支里做内部标记清理。
      const raw = String(p.message ?? "");
      // 正文可能以昵称或 slug 开头；优先匹配更长的显示名，并检查边界。
      const body = stripLeadingMention(raw, [nameFor(target), target]);
      const decisionId = typeof p.decision_id === "string" && p.decision_id
        ? p.decision_id : undefined;
      return { text: body, mention: target, decisionId,
               clarify: typeof p.clarify === "boolean" ? p.clarify : undefined };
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
    case "run":
      return { text: `运行状态：${runStatusLabel(String(p.status))}`, runStatus: String(p.status) };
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

export type { TaskTab } from "../../taskTab";

export function readInitialTaskRoute(): { tab: TaskTab; finding: string | null } {
  const params = new URLSearchParams(window.location.search);
  const tab = parseTaskTab(params.get("tab"));
  return { tab, finding: params.get("finding") };
}
