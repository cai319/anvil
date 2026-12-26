import type { AutoRemediationMeta, InboxItem } from "../api/inbox";
import {
  INBOX_KIND_META,
  bucketOf,
  inboxKindLabel,
  type InboxBucket,
} from "../../../generated/statusVocabulary";
import { completionLabel } from "../../knowledge/model/knowledgeCard";
import { parseTime } from "../../../shared/ui/time";

export { INBOX_KIND_META, bucketOf, inboxKindLabel };
export type { InboxBucket };

/**
 * 收件箱的筛选桶：全部 / 待决策 / 待回复 / 待跟进 / 问题板确认。
 *
 * v1.87.7：问题板确认是独立桶，不进「全部」主决策列表；L4 通知不再进入
 * 收件箱，因此 UI 不暴露「通知」桶。
 */
export type InboxBucketKey = "all" | Exclude<InboxBucket, "notice">;

export interface InboxBucketDef {
  key: InboxBucketKey;
  label: string;
}

export const INBOX_BUCKETS: InboxBucketDef[] = [
  { key: "all", label: "全部" },
  { key: "decide", label: "待决策" },
  { key: "respond", label: "待回复" },
  { key: "follow", label: "待跟进" },
  { key: "board", label: "问题板确认" },
];

/** 精确类型只作为行首胶囊；导航按上面的 4 个主决策桶 + 独立问题板桶。 */
export function bucketCounts(items: InboxItem[]): Record<InboxBucketKey, number> {
  const counts: Record<InboxBucketKey, number> = {
    all: 0,
    decide: 0,
    respond: 0,
    follow: 0,
    board: 0,
  };
  for (const item of items) {
    const bucket = bucketOf(item.kind);
    if (bucket === "notice") continue;
    counts[bucket] += 1;
  }
  // 主决策列表（全部）不包含独立的问题板确认桶。
  counts.all = counts.decide + counts.respond + counts.follow;
  return counts;
}

export function filterInbox(items: InboxItem[], bucket: InboxBucketKey): InboxItem[] {
  if (bucket === "all") {
    return items.filter((item) => {
      const mapped = bucketOf(item.kind);
      return mapped !== "board" && mapped !== "notice";
    });
  }
  return items.filter((item) => bucketOf(item.kind) === bucket);
}

/** 任务标识：review/draft 等直接有 task_id；lesson 只有 meta.source_task。 */
export function taskKeyOf(item: InboxItem): string | null {
  return item.task_id ?? item.meta?.source_task ?? null;
}

export function taskTitleOf(item: InboxItem): string | null {
  return item.task_title ?? item.meta?.source_task_title ?? null;
}

/**
 * 行内需要展示的任务名。
 * 主标题本身已经就是任务名（review/单条 lesson）时不重复显示；
 * 任务名缺失时退回任务 id，保证“来自哪个任务”始终可回答。
 */
export function taskLabelOf(item: InboxItem): string | null {
  const title = taskTitleOf(item);
  const key = taskKeyOf(item);
  if (title) {
    // 主标题已经是任务名时才不重复（例如 lesson 标题恰好等于来源任务名）。
    if (title === primaryTextOf(item)) return null;
    return title;
  }
  return key;
}

const TITLE_PREFIXES: Record<string, string[]> = {
  draft: ["工作流草案 — ", "工作流修订 — ", "角色建议 — ", "角色追加授权 — "],
  proposal: ["角色自改提案 — "],
  gate: ["步骤审核："],
  decision: ["待决策："],
  slice_decision: ["待决策："],
  action: ["操作申请："],
  delegation_request: ["待创建委派："],
  quality_review: ["决策与复核 · "],
  finding: ["确认 finding："],
  finding_board: ["问题板待确认 — "],
  rsi_candidate: ["角色演化候选 — "],
  runtime_proposal: ["运行时提案 — "],
  poc_job: ["PoC 作业待批准 — "],
};

function stripPrefixes(text: string, prefixes: string[]): string {
  for (const prefix of prefixes) {
    if (text.startsWith(prefix)) return text.slice(prefix.length).trim();
  }
  return text;
}

/**
 * 列表第一行主标题。后端 title 里有大量动作前缀（“待决策：”“操作申请：”等），
 * 这里统一剥掉；类型已经由行首胶囊表达，不需要再读一遍。
 */
export function primaryTextOf(item: InboxItem): string {
  const prefixes = TITLE_PREFIXES[item.kind];
  if (prefixes) return stripPrefixes(item.title, prefixes) || item.title;
  switch (item.kind) {
    case "review":
      return "评审待通过";
    case "delegation":
      return "子任务待验收";
    case "governance_block":
      return "委派被阻塞";
    case "mention": {
      const prefix = item.actor ? `${item.actor}：` : "";
      if (prefix && item.title.startsWith(prefix)) {
        return item.title.slice(prefix.length).trim() || item.title;
      }
      const sender = item.meta?.sender;
      if (sender && item.title.startsWith(`${sender}：`)) {
        return item.title.slice(sender.length + 1).trim() || item.title;
      }
      return item.title;
    }
    case "lesson":
      return item.title;
    default:
      return item.title;
  }
}

/** 第二行唯一的有效上下文；模板化废话（“等你通过或驳回”）在这里被过滤。 */
export function secondaryOf(item: InboxItem): string | null {
  const meta = item.meta;
  switch (item.kind) {
    case "delegation": {
      const step = meta?.step_title || meta?.parent_step_id;
      return step ? `父步骤 ${step}` : null;
    }
    case "delegation_request": {
      const step = meta?.step_title || meta?.parent_step_id;
      if (step) return `父步骤 ${step}`;
      return meta?.assignee ? `等待 ${meta.assignee} 创建` : null;
    }
    case "gate":
    case "decision": {
      const question = meta?.question || "";
      const evidence = meta?.evidence_count ?? 0;
      if (question) return question;
      return evidence > 0 ? `证据 ${evidence}` : null;
    }
    case "draft": {
      if (meta?.workflow_revision?.impact?.summary) {
        return meta.workflow_revision.impact.summary;
      }
      const steps = meta?.step_count ?? 0;
      if (steps > 0) return `${steps} 个步骤`;
      const requested = meta?.requested_assignees?.length ?? 0;
      if (requested > 0) return `${requested} 个角色`;
      return null;
    }
    case "action":
      return meta?.reason || null;
    case "finding":
    case "finding_board": {
      const view = findingBoardCardView(item);
      return view ? findingBoardCountsText(view) || null : null;
    }
    case "lesson": {
      const repo = meta?.repo;
      const tags = meta?.tags ?? [];
      if (repo && repo !== "shared") return `repo: ${repo}`;
      return tags.length > 0 ? `#${tags.slice(0, 2).join(" #")}` : null;
    }
    case "poc_job":
      return meta?.profile ? `profile ${meta.profile}` : null;
    case "rsi_candidate":
      return meta?.tier ? `层级 ${meta.tier}` : null;
    case "runtime_proposal": {
      if (meta?.component_type && meta?.component_key) {
        return `${meta.component_type} · ${meta.component_key}`;
      }
      return null;
    }
    case "proposal":
      return meta?.rationale || null;
    case "governance_block":
      return meta?.reason || null;
    case "blocker":
      if (item.id.startsWith("step_failure:") && meta?.step_id) {
        return [meta.step_id, meta.failure_class].filter(Boolean).join(" · ");
      }
      return meta?.reason || meta?.failure_class || null;
    case "slice_decision":
      return meta?.group ? `分组 ${meta.group}` : null;
    default:
      return null;
  }
}

export const RUNTIME_RECOVERY_FAILURE_CLASSES = new Set([
  "quota_exhausted",
  "rate_limited",
  "network_outage",
  "step_stalled",
  "lease_expired",
  "system_restart",
  "restart",
  "runtime_env_error",
  "spawn_error",
  "platform_env",
  "platform_timeout",
  "environment",
]);

const CONTEXT_MISSING_FAILURE_CLASSES = new Set([
  "context_input_missing",
]);

function autoRemediationKindLabel(kind: string | undefined): string {
  if (kind === "context") return "上下文";
  if (kind === "mixed") return "证据与上下文";
  return "证据";
}

/** Primary read-only status line for an automatic remediation card. */
export function autoRemediationLabel(
  auto: AutoRemediationMeta | null | undefined,
): string {
  if (!auto) return "";
  const kind = autoRemediationKindLabel(auto.kind);
  const round = Number(auto.round ?? 0);
  if (auto.scheduled) return "已安排自动重试";
  if (auto.in_progress) {
    return round > 0
      ? `自动补齐${kind}中（第 ${round} 轮）`
      : `自动补齐${kind}中`;
  }
  if (auto.disabled) return `自动补齐${kind}已暂停`;
  if (round > 0) return `等待自动修复（补齐${kind}，第 ${round} 轮）`;
  return `等待自动修复（补齐${kind}）`;
}

/** Target Slice ids carried by an automatic remediation state. */
export function autoRemediationTargets(
  auto: AutoRemediationMeta | null | undefined,
): string[] {
  if (!auto) return [];
  const ids = (auto.target_slice_ids ?? []).filter(Boolean);
  if (ids.length > 0) return ids;
  return auto.target_slice ? [auto.target_slice] : [];
}

export interface BlockerCardView {
  readOnlyAutoRemediation: boolean;
  autoRemediation: AutoRemediationMeta | null;
  autoRemediationText: string;
  autoRemediationTargets: string[];
  autoRemediationNextAt: string | null;
  autoRemediationRound: number;
  canResumeAndRetry: boolean;
  canResume: boolean;
  resumeRuntimeId: string;
  retryWorkflowId: string;
  retryStepId: string;
  canDismiss: boolean;
}

/**
 * #509 blocker card policy: deterministic context-missing cards become
 * read-only auto-remediation progress; resume-and-retry stays only for
 * runtime/quota/transient failures with an active runtime circuit/incident.
 */
export function blockerCardView(item: InboxItem): BlockerCardView | null {
  if (item.kind !== "blocker") return null;
  const meta = item.meta ?? {};
  const incident = meta.runtime_quota_incident;
  const failureClass = String(
    meta.failure_class || incident?.failure_class || "",
  ).trim();
  const isContextMissing = CONTEXT_MISSING_FAILURE_CLASSES.has(failureClass);
  const explicitAuto = meta.auto_remediation;
  const auto: AutoRemediationMeta | null = explicitAuto
    ?? (isContextMissing
      ? {
        read_only: true,
        status: "pending",
        in_progress: false,
        scheduled: false,
        round: 0,
        target_slice_ids: [],
        kind: "evidence",
      }
      : null);
  const readOnly = Boolean(
    meta.read_only || auto?.read_only || isContextMissing,
  );
  const runtime = meta.runtime_recovery;
  const runtimeClassOk = RUNTIME_RECOVERY_FAILURE_CLASSES.has(failureClass);
  const hasCircuit = runtime
    ? Boolean(runtime.available)
    : Boolean(incident?.runtime_id);
  const runtimeId = String(
    runtime?.runtime_id || incident?.runtime_id || "",
  );
  const retryWid = String(
    runtime?.workflow_id || incident?.workflow_id || meta.workflow_id || "",
  );
  const retrySid = String(
    runtime?.step_id || incident?.step_id || meta.step_id || "",
  );
  const resumeBase = Boolean(
    !readOnly && runtimeClassOk && hasCircuit && runtimeId,
  );
  const canResumeAndRetry = Boolean(resumeBase && retryWid && retrySid);
  const canResume = Boolean(resumeBase && !canResumeAndRetry);
  const targets = autoRemediationTargets(auto);
  return {
    readOnlyAutoRemediation: readOnly,
    autoRemediation: auto,
    autoRemediationText: readOnly ? autoRemediationLabel(auto) : "",
    autoRemediationTargets: readOnly ? targets : [],
    autoRemediationNextAt: readOnly ? (auto?.next_at ?? null) : null,
    autoRemediationRound: readOnly ? Number(auto?.round ?? 0) : 0,
    canResumeAndRetry,
    canResume,
    resumeRuntimeId: resumeBase ? runtimeId : "",
    retryWorkflowId: canResumeAndRetry ? retryWid : "",
    retryStepId: canResumeAndRetry ? retrySid : "",
    canDismiss: Boolean(!readOnly && meta.todo_id && meta.can_dismiss),
  };
}

export interface FindingBoardCardView {
  total: number;
  pending: number;
  gatingPending: number;
  confirmed: number;
  falsePositive: number;
  reviewers: string[];
  /** Reviewer-written final summary (falls back to the server's synthesized summary). */
  summary: string;
  finalSummary: string;
  humanCanComplete: boolean;
  legacy: boolean;
  autoPassed: boolean;
  empty: boolean;
}

/** Final-summary card projection for a `finding_board`/`finding` inbox item. */
export function findingBoardCardView(item: InboxItem): FindingBoardCardView | null {
  if (item.kind !== "finding_board" && item.kind !== "finding") return null;
  const meta = item.meta ?? {};
  const pending = meta.finding_pending ?? meta.pending ?? 0;
  const total = meta.finding_total ?? meta.total ?? 0;
  const finalSummary = (meta.final_summary ?? "").trim();
  return {
    total,
    pending,
    gatingPending: meta.gating_pending ?? meta.pending_gating ?? 0,
    confirmed: meta.finding_confirmed ?? meta.confirmed ?? 0,
    falsePositive: meta.finding_false_positive ?? meta.false_positive ?? 0,
    reviewers: meta.reviewers ?? [],
    summary: finalSummary || (meta.finding_summary ?? "").trim(),
    finalSummary,
    humanCanComplete: Boolean(meta.human_can_complete),
    legacy: Boolean(meta.legacy),
    autoPassed: Boolean(meta.auto_passed),
    empty: Boolean(meta.empty),
  };
}

/** One-line counts/summary for the board's final confirmation inbox card. */
export function findingBoardCountsText(view: FindingBoardCardView): string {
  const parts: string[] = [];
  if (view.total > 0) parts.push(`共 ${view.total} 条`);
  if (view.pending > 0) {
    parts.push(view.gatingPending > 0
      ? `${view.pending} 条待确认（${view.gatingPending} 条阻断）`
      : `${view.pending} 条待确认`);
  }
  if (view.humanCanComplete) parts.push("可由人工完成结单");
  if (view.confirmed > 0 || view.falsePositive > 0) {
    parts.push(`已确认 ${view.confirmed} · 误报 ${view.falsePositive}`);
  }
  if (view.reviewers.length > 0) {
    parts.push(`审查者 ${view.reviewers.join("、")}`);
  }
  return parts.join(" · ");
}

export type InboxSignalTone = "red" | "amber" | "blue" | "green" | "gray";

export interface InboxSignal {
  label: string;
  tone: InboxSignalTone;
  /** 悬停说明：例如经验未达入库标准的具体字段错误。 */
  title?: string;
}

/** 展开区是否还有列表行之外的上下文；没有就不显示「展开」。 */
export function hasExtraDetail(item: InboxItem): boolean {
  const meta = item.meta;
  if ((meta?.role_suggestion_blockers?.length ?? 0) > 0) return true;
  switch (item.kind) {
    case "gate":
    case "decision":
      return true;
    case "lesson":
      return Boolean(
        item.detail
        || (meta?.tags?.length ?? 0) > 0
        || (meta?.repo && meta.repo !== "shared")
        || meta?.source_role
        || (meta?.lesson?.submission_errors?.length ?? 0) > 0,
      );
    case "draft":
      return Boolean(
        (meta?.draft_kind === "role_suggestion"
          && (meta?.suggested_roles?.length ?? 0) > 0)
        || meta?.workflow_revision?.impact
        || (meta?.knowledge_repos?.length ?? 0) > 0
        || (meta?.tags?.length ?? 0) > 0
        || meta?.binding_locked,
      );
    case "delegation_request":
      return true;
    case "blocker":
      return Boolean(
        (item.history?.length ?? 0) > 0
        || (item.evidence_refs?.length ?? 0) > 0
        || meta?.reason
        || meta?.failure_class,
      );
    case "delegation":
      return Boolean(meta?.reason);
    case "runtime_proposal":
      return Boolean(meta?.summary || meta?.proposed_change_md);
    case "poc_job":
      return Boolean(meta?.network || meta?.profile || meta?.finding_id);
    case "governance_block":
      return Boolean(meta?.parent_step_id || meta?.reason);
    case "finding":
    case "finding_board": {
      const view = findingBoardCardView(item);
      return Boolean(view && (
        view.summary
        || view.reviewers.length > 0
        || view.humanCanComplete
        || view.legacy
      ));
    }
    default:
      return false;
  }
}

/**
 * 无任务条目的范围标签。不要一律写“全局”：运行时/角色/知识库级提案
 * 本来就不属于某个任务，把范围说清楚比留空更有用。
 */
export function scopeLabelOf(item: InboxItem): string {
  if (taskKeyOf(item)) return "任务";
  switch (item.kind) {
    case "runtime_proposal":
      return "运行时级";
    case "rsi_candidate":
    case "proposal":
      return "角色级";
    case "lesson":
      return "知识库";
    default:
      return "未关联任务";
  }
}

/**
 * 运行时提案通过证据指向的任务。它不是条目的 task_id（提案仍属运行时级），
 * 但显示出来能回答“这条消息和哪个任务有关”。
 */
export function relatedTaskLabelOf(item: InboxItem): string | null {
  const id = item.meta?.related_task_id;
  if (!id) return null;
  return item.meta?.related_task_title || id;
}

/** 把提案 summary 的轻量 Markdown 压成可读纯文本（展开区使用）。 */
export function plainMarkdown(markdown: string | null | undefined): string {
  if (!markdown) return "";
  return markdown
    .replace(/^#{1,6}\s*/gm, "")
    .replace(/\*\*(.*?)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

const WAITING_KINDS = new Set<InboxItem["kind"]>([
  "review",
  "delegation",
  "delegation_request",
  "gate",
  "decision",
  "action",
  "poc_job",
]);

function secondsSince(iso: string | null | undefined, now: number): number {
  const time = parseTime(iso);
  return time ? Math.max(0, Math.round((now - time.getTime()) / 1000)) : 0;
}

function waitingLabel(seconds: number): string {
  if (seconds < 60) return "刚刚";
  if (seconds < 3_600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3_600)} 小时`;
  return `${Math.floor(seconds / 86_400)} 天`;
}

/**
 * 行内信号胶囊，最多两个。优先级：
 * 阻塞 > 失败 > 结论/建议 > 可用/待确认/状态 > 等待。
 */
export function signalsOf(item: InboxItem, now: number): InboxSignal[] {
  const out: InboxSignal[] = [];
  const meta = item.meta;

  const blocked = item.kind === "governance_block"
    || (meta?.role_suggestion_blockers?.length ?? 0) > 0
    || (meta?.workflow_revision?.impact?.blocked_by?.length ?? 0) > 0
    || (item.kind === "lesson" && meta?.lesson?.ready === false);
  if (blocked) {
    const errors = item.kind === "lesson" ? (meta?.lesson?.submission_errors ?? []) : [];
    out.push({
      label: item.kind === "lesson" ? "未达入库标准" : "被阻塞",
      tone: "red",
      ...(errors.length > 0 ? { title: errors.join("；") } : {}),
    });
  }

  if (item.kind === "draft" && meta?.quality_review_plan?.length) {
    const plan = meta.quality_review_plan;
    const parts = Object.entries({
      delegated: "管理决策", specialist: "专业核实", independent: "独立复核",
    }).flatMap(([mode, name]) => {
      const count = plan.filter(entry => entry.mode === mode).length;
      return count ? [name + " " + count] : [];
    });
    out.push({ label: parts.join(" · "), tone: "blue" });
  }
  const failed = meta?.lesson?.completion?.state === "failed"
    || (item.kind === "mention"
      && (meta?.event === "step_failed" || item.title.includes("执行失败")));
  if (failed) out.push({ label: "执行失败", tone: "red" });

  const recommendation = meta?.recommendation?.decision;
  if (recommendation) {
    out.push({
      label: recommendation === "approve" ? "AI 建议通过" : `AI 建议 ${recommendation}`,
      tone: "blue",
    });
  }

  if (item.kind === "lesson" && meta?.lesson?.ready && !meta.lesson.completion) {
    out.push({ label: "可入库", tone: "green" });
  }
  if (item.kind === "lesson" && meta?.lesson?.completion) {
    const completion = meta.lesson.completion;
    const label = completionLabel(completion);
    if (label && completion.state !== "failed") {
      out.push({
        label,
        tone: completion.state === "completed" ? "green" : "blue",
      });
    }
  }
  if (item.kind === "finding" || item.kind === "finding_board") {
    const view = findingBoardCardView(item);
    if (view) {
      if (view.gatingPending > 0) {
        out.push({ label: `${view.gatingPending} 条阻断待确认`, tone: "amber" });
      } else if (view.pending > 0) {
        out.push({ label: `${view.pending} 条待确认`, tone: "amber" });
      } else if (view.humanCanComplete) {
        out.push({ label: "待人工结单", tone: "amber" });
      }
    }
  }
  if (item.kind === "mention") out.push({ label: "等你回复", tone: "blue" });
  if (item.kind === "poc_job") out.push({ label: "待批准", tone: "amber" });
  if (item.kind === "rsi_candidate" && meta?.status === "evaluating") {
    out.push({ label: "评估中", tone: "gray" });
  }
  if (item.kind === "runtime_proposal" && meta?.severity) {
    out.push({
      label: `${meta.severity}${meta.status ? ` · ${meta.status}` : ""}`,
      tone: meta.severity === "high" ? "red" : "gray",
    });
  }
  if ((item.kind === "gate" || item.kind === "decision") && (meta?.evidence_count ?? 0) > 0) {
    out.push({ label: `证据 ${meta?.evidence_count}`, tone: "gray" });
  }

  if (WAITING_KINDS.has(item.kind)) {
    const seconds = meta?.waiting_seconds ?? secondsSince(item.created_at, now);
    if (seconds >= 1_800) {
      out.push({ label: `等了 ${waitingLabel(seconds)}`, tone: "amber" });
    }
  }

  return out.slice(0, 2);
}

export type InboxSectionKey = "today" | "yesterday" | "earlier";

const SECTION_DEFS: { key: InboxSectionKey; label: string }[] = [
  { key: "today", label: "今天" },
  { key: "yesterday", label: "昨天" },
  { key: "earlier", label: "更早" },
];

export interface InboxRowEntry {
  type: "row";
  item: InboxItem;
  sortAt: number;
}

export interface InboxTaskGroup {
  type: "group";
  taskKey: string;
  title: string;
  items: InboxItem[];
  sortAt: number;
}

export type InboxEntry = InboxRowEntry | InboxTaskGroup;

export interface InboxSection {
  key: InboxSectionKey;
  label: string;
  count: number;
  entries: InboxEntry[];
}

function timestampOf(item: InboxItem): number {
  return parseTime(item.created_at)?.getTime() ?? 0;
}

function sectionFor(timestamp: number, now: number): InboxSectionKey {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  const todayStart = start.getTime();
  const yesterdayStart = todayStart - 86_400_000;
  if (timestamp >= todayStart) return "today";
  if (timestamp >= yesterdayStart) return "yesterday";
  return "earlier";
}

/**
 * 时间优先 + 任务二级分组：
 * - 先按“今天/昨天/更早”分区，区头可吸顶；
 * - 区内按任务聚簇，只有 ≥2 条才成组（单条不套组头，行内挂任务 chip）；
 * - 组按组内最新时间排序，组内倒序；无任务条目按自身时间穿插。
 * 同一任务跨天会分别在两个日期区出现（时间准确性优先）。
 */
export function groupInbox(items: InboxItem[], now: number): InboxSection[] {
  const sorted = items.slice().sort((a, b) => {
    const diff = timestampOf(b) - timestampOf(a);
    return diff !== 0 ? diff : a.id.localeCompare(b.id);
  });

  const bySection = new Map<InboxSectionKey, InboxItem[]>(
    SECTION_DEFS.map((section) => [section.key, []]),
  );
  for (const item of sorted) {
    bySection.get(sectionFor(timestampOf(item), now))!.push(item);
  }

  const sections: InboxSection[] = [];
  for (const def of SECTION_DEFS) {
    const sectionItems = bySection.get(def.key) ?? [];
    if (sectionItems.length === 0) continue;

    const taskItems = new Map<string, InboxItem[]>();
    const rows: InboxItem[] = [];
    for (const item of sectionItems) {
      const key = taskKeyOf(item);
      if (!key) {
        rows.push(item);
        continue;
      }
      if (!taskItems.has(key)) taskItems.set(key, []);
      taskItems.get(key)!.push(item);
    }

    const entries: InboxEntry[] = [];
    taskItems.forEach((groupItems, taskKey) => {
      if (groupItems.length >= 2) {
        entries.push({
          type: "group",
          taskKey,
          title: taskTitleOf(groupItems[0]) ?? taskKey,
          items: groupItems,
          sortAt: Math.max(...groupItems.map(timestampOf)),
        });
      } else {
        rows.push(groupItems[0]);
      }
    });
    for (const item of rows) {
      entries.push({ type: "row", item, sortAt: timestampOf(item) });
    }
    entries.sort((a, b) => b.sortAt - a.sortAt);

    sections.push({
      key: def.key,
      label: def.label,
      count: sectionItems.length,
      entries,
    });
  }
  return sections;
}
