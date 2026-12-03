import type { WorkflowStep } from "./api/client";
import type { WorkflowStepStatus } from "./generated/statusVocabulary";
import { workflowSliceState, workflowStepTone, type StatusTone } from "./roleStatus";

const TONE_COLOR: Record<StatusTone, string> = {
  orange: "var(--orange)",
  yellow: "var(--yellow)",
  red: "var(--red)",
  green: "var(--green)",
  gray: "var(--status-gray)",
};
const TONE_BG: Record<StatusTone, string> = {
  orange: "rgba(251,146,60,.16)",
  yellow: "rgba(250,204,21,.16)",
  red: "rgba(248,113,113,.16)",
  green: "rgba(74,222,128,.14)",
  gray: "rgba(139,132,150,.14)",
};

function stepMeta(label: string, status: WorkflowStepStatus) {
  const tone = workflowStepTone(status);
  return { label, tone, color: TONE_COLOR[tone], bg: TONE_BG[tone] };
}

/** 工作流步骤状态的展示元数据（图谱与列表共用）；tone 由统一状态函数给出。 */
export const STATUS_META: Record<WorkflowStepStatus, {
  label: string; tone: StatusTone; color: string; bg: string;
}> = {
  // 橙=处理中，黄=等人工，红=需关注，绿=完成，灰=未开始/结束
  pending:   stepMeta("待办", "pending"),
  running:   stepMeta("进行中", "running"),
  submitted: stepMeta("待审核", "submitted"),
  approved:  stepMeta("完成", "approved"),
  rejected:  stepMeta("已驳回", "rejected"),
  failed:    stepMeta("失败", "failed"),
  skipped:   stepMeta("跳过", "skipped"),
};

export const WAITING_WAKE_META = {
  label: "等待唤醒", tone: "gray" as StatusTone,
  color: TONE_COLOR.gray, bg: TONE_BG.gray,
};

/** 等待 human 回复的 run 用黄色，避免和“空闲等待唤醒”混为一谈。 */
export const WAITING_HUMAN_META = {
  label: "等待人工", tone: "yellow" as StatusTone,
  color: TONE_COLOR.yellow, bg: TONE_BG.yellow,
};

/** 步骤已派发但 run 处于 suspended：工作流侧也应显示“等待唤醒”。 */
export function stepWaitingWake(
  step: WorkflowStep | null | undefined,
  suspendedStepIds?: Set<string>,
): boolean {
  return Boolean(
    step && suspendedStepIds && step.status === "running"
    && suspendedStepIds.has(step.step_id));
}

/** 步骤的 run 因 @human 问题挂起：显示“等待人工”。 */
export function stepWaitingHuman(
  step: WorkflowStep | null | undefined,
  waitingHumanStepIds?: Set<string>,
): boolean {
  return Boolean(
    step && waitingHumanStepIds && step.status === "running"
    && waitingHumanStepIds.has(step.step_id));
}

export interface HumanWaitEvent {
  kind: string;
  role?: string | null;
  ts: string;
  payload?: Record<string, unknown> | null;
}

/**
 * 每个角色最后一条尚未被人类回复的 @human 提及时间。
 *
 * - 人类 comment 视为对全任务回复；
 * - 人类 mention 只回复其 target 角色（回复 PM 不清 developer 的账）；
 * - 后续角色之间的 mention 不清除等待，避免复核消息把待人工问题掩盖。
 */
export function pendingHumanMentions(
  events: HumanWaitEvent[],
): Map<string, string> {
  const pending = new Map<string, string>();
  for (const event of events) {
    const payload = event.payload ?? {};
    const target = typeof payload.target === "string" ? payload.target : null;
    if (event.kind === "mention" && target === "human"
      && event.role && event.role !== "human") {
      pending.set(event.role, event.ts);
    } else if (event.role === "human") {
      if (event.kind === "comment") pending.clear();
      else if (event.kind === "mention" && target) pending.delete(target);
    }
  }
  return pending;
}

export function displayStepMeta(
  step: WorkflowStep,
  suspendedStepIds?: Set<string>,
) {
  if (stepWaitingWake(step, suspendedStepIds)) {
    return WAITING_WAKE_META;
  }
  return STATUS_META[step.status];
}

function isDoneStatus(status: WorkflowStepStatus): boolean {
  return status === "approved" || status === "skipped";
}

/** loop header 是聚合节点，不是 slice/步骤；展示与计数时应排除。 */
export function isLoopHeader(step: WorkflowStep): boolean {
  return step.slice_kind === "loop_header";
}

/**
 * 属于 loop 展开、应在图谱里折叠成“循环节点”的步骤：
 * - 旧 plan_slices 运行期展开带 source_step_id；
 * - 新 step 级 loop 展开带 slice_kind=loop_body（header 不折叠，也不单独展示）。
 */
export function isDynamicStep(step: WorkflowStep): boolean {
  return Boolean(step.source_step_id) || step.slice_kind === "loop_body";
}

/** loop 聚合键：旧动态切片用 source_step_id，新 loop-mode 用 loop_id。 */
export function loopKeyOf(step: WorkflowStep): string {
  return step.source_step_id || step.loop_item_id || "";
}

/** 该步骤所属 cycle。 */
function cycleKeyOf(step: WorkflowStep): string {
  return step.cycle_key || "";
}

/** 该步骤是否允许角色使用运行时只读子代理（subagent_hint）。 */
function hasSubagentHint(step: WorkflowStep): boolean {
  return Boolean(step.subagent_hint);
}

/** 把步骤 id 后缀映射成闭环阶段名：scope/execute/verify/fix/verify2/decide。 */
function phaseLabel(step: WorkflowStep): string {
  const suffix = step.step_id.split(".").pop() || "";
  switch (suffix) {
    case "scope": return "范围确认";
    case "verify": return "验证";
    case "fix": return "修复";
    case "verify2": return "复验";
    case "decide": return "决策";
    default: return "执行";
  }
}

function groupStatus(steps: WorkflowStep[]): WorkflowStepStatus {
  // 统一走 roleStatus.workflowSliceState，避免图谱与角色卡片各自维护聚合优先级。
  switch (workflowSliceState(steps).key) {
    case "failed": return "failed";
    case "rejected": return "rejected";
    case "running": return "running";
    case "submitted": return "submitted";
    case "done": return "approved";
    default: return "pending";
  }
}

interface LoopGroup {
  key: string;
  sourceStepId: string;
  sliceKey: string;
  title: string;
  steps: WorkflowStep[];
  total: number;
  done: number;
  status: WorkflowStepStatus;
  /** 本片带 subagent_hint 的步骤数。 */
  subagentCount: number;
  /** 真正处于 running/submitted/rejected/failed 的步骤（无则 null）。 */
  active: WorkflowStep | null;
  /** 当前活动步骤；若没有，则取第一个 pending 作为“下一步”。 */
  current: WorkflowStep | null;
  phase: string;
  roleSlug: string;
}

/** 按 loop + cycle 把动态步骤聚合成“一片”。 */
export function groupSliceLoops(steps: WorkflowStep[]): LoopGroup[] {
  const groups = new Map<string, WorkflowStep[]>();
  for (const step of steps) {
    if (!isDynamicStep(step)) continue;
    const key = `${loopKeyOf(step)}::${cycleKeyOf(step)}`;
    const list = groups.get(key);
    if (list) list.push(step);
    else groups.set(key, [step]);
  }
  return [...groups.entries()].map(([key, groupSteps]) => {
    const first = groupSteps[0];
    const titleParts = (first.title || "").split(" · ");
    // loop-mode 标题形如「loop · cycle · body」，cycle 名在中间；旧动态切片取前缀。
    const title = (first.slice_kind === "loop_body"
      ? (titleParts[1] || cycleKeyOf(first))
      : titleParts[0]) || cycleKeyOf(first) || first.step_id;
    const active =
      groupSteps.find((s) =>
        s.status === "running" || s.status === "submitted"
        || s.status === "rejected" || s.status === "failed")
      ?? null;
    const current = active
      ?? groupSteps.find((s) => s.status === "pending")
      ?? null;
    return {
      key,
      sourceStepId: loopKeyOf(first),
      sliceKey: cycleKeyOf(first),
      title,
      steps: groupSteps,
      total: groupSteps.length,
      done: groupSteps.filter((s) => isDoneStatus(s.status)).length,
      status: groupStatus(groupSteps),
      subagentCount: groupSteps.filter((s) => hasSubagentHint(s)).length,
      active,
      current,
      phase: current ? phaseLabel(current) : "完成",
      roleSlug: current?.role_slug || "",
    };
  });
}

type SlicePhaseKey = string;

const KNOWN_PHASES = new Set([
  "scope", "execute", "verify", "fix", "verify2", "decide",
]);

interface SlicePhase {
  key: SlicePhaseKey;
  label: string;
  steps: WorkflowStep[];
  status: WorkflowStepStatus;
  done: number;
  total: number;
  /** 该阶段内带 subagent_hint 的步骤数。 */
  subagentCount: number;
  roleSlug: string;
}

const PHASE_ORDER: { key: SlicePhaseKey; label: string }[] = [
  { key: "scope", label: "范围确认" },
  { key: "execute", label: "执行" },
  { key: "verify", label: "验证" },
  { key: "fix", label: "修复" },
  { key: "verify2", label: "复验" },
  { key: "decide", label: "决策" },
];

function phaseKeyOf(step: WorkflowStep): SlicePhaseKey {
  const suffix = step.step_id.split(".").pop() || "";
  if (KNOWN_PHASES.has(suffix)) return suffix;
  // v2 loop 的 body id 由 planner 自定义（audit/reproduce/...）。这些不是
  // “execute”的别名：不同 Slice 可能由不同角色执行，必须分开显示。
  return `custom:${step.logical_step_id || suffix || step.step_id}`;
}

/** 把一片的具体步骤折叠成已知阶段 + 自定义 body 阶段。
 *
 * 已知的 scope/execute/verify/fix/verify2/decide 保持旧顺序与聚合；
 * 其他 body id 各占一个阶段，避免 audit/reproduce 被合并成同一个“执行”
 * 且只显示第一个角色。
 */
export function slicePhases(group: LoopGroup): SlicePhase[] {
  const buckets = new Map<SlicePhaseKey, WorkflowStep[]>();
  const customOrder: SlicePhaseKey[] = [];
  for (const step of group.steps) {
    const key = phaseKeyOf(step);
    const list = buckets.get(key);
    if (list) list.push(step);
    else {
      buckets.set(key, [step]);
      if (key.startsWith("custom:")) customOrder.push(key);
    }
  }
  const labelOf = new Map<string, string>(
    PHASE_ORDER.map(({ key, label }) => [key, label]));
  for (const key of customOrder) {
    labelOf.set(key, key.slice("custom:".length));
  }
  // v2 loop 的 body 是任务自定义顺序：有自定义阶段时按步骤出现顺序展示，
  // 避免 decide 这类已知阶段被提到 audit/reproduce 前面；旧形状仍用
  // scope → execute → verify → fix → verify2 → decide。
  const keys: { key: SlicePhaseKey; label: string }[] = customOrder.length > 0
    ? [...new Set(group.steps.map(phaseKeyOf))].map((key) => ({
        key,
        label: labelOf.get(key) ?? key,
      }))
    : PHASE_ORDER;
  return keys.flatMap(({ key, label }) => {
    const steps = buckets.get(key);
    if (!steps || steps.length === 0) return [];
    return [{
      key,
      label,
      steps,
      status: groupStatus(steps),
      done: steps.filter((s) => isDoneStatus(s.status)).length,
      total: steps.length,
      subagentCount: steps.filter((s) => hasSubagentHint(s)).length,
      roleSlug: steps[0].role_slug || "",
    }];
  });
}

export interface LoopSummary {
  sourceStepId: string;
  /** 嵌套 loop 的父 loop；顶层为 null。 */
  parentSourceStepId: string | null;
  /** 嵌套层级：顶层 loop 为 0。 */
  depth: number;
  groups: LoopGroup[];
  totalSlices: number;
  doneSlices: number;
  totalSteps: number;
  doneSteps: number;
  /** 循环内带 subagent_hint 的步骤数。 */
  subagentCount: number;
  status: WorkflowStepStatus;
  currentGroup: LoopGroup | null;
  currentStep: WorkflowStep | null;
  currentPhase: string;
  currentProgress: string;
}

/** 每个 loop（旧 plan_slices 或新 loop-mode）对应一个循环节点。 */
export function summarizeLoops(steps: WorkflowStep[]): LoopSummary[] {
  const bySource = new Map<string, WorkflowStep[]>();
  for (const step of steps) {
    if (!isDynamicStep(step)) continue;
    const source = loopKeyOf(step);
    const list = bySource.get(source);
    if (list) list.push(step);
    else bySource.set(source, [step]);
  }
  const headerById = new Map<string, WorkflowStep>();
  for (const step of steps) {
    if (step.slice_kind === "loop_header") headerById.set(step.step_id, step);
  }
  const summaries = [...bySource.entries()].map(([sourceStepId, sourceSteps]) => {
    const groups = groupSliceLoops(sourceSteps);
    const currentGroup =
      groups.find((g) => g.status === "running" || g.status === "rejected")
      ?? groups.find((g) => g.status !== "approved")
      ?? groups[groups.length - 1]
      ?? null;
    const currentStep = currentGroup?.current ?? null;
    return {
      sourceStepId,
      parentSourceStepId: null as string | null,
      depth: 0,
      groups,
      totalSlices: groups.length,
      doneSlices: groups.filter((g) => g.status === "approved").length,
      totalSteps: sourceSteps.length,
      doneSteps: sourceSteps.filter((s) => isDoneStatus(s.status)).length,
      subagentCount: sourceSteps.filter((s) => hasSubagentHint(s)).length,
      status: groupStatus(sourceSteps),
      currentGroup,
      currentStep,
      currentPhase: currentGroup?.phase ?? "完成",
      currentProgress: currentGroup ? `${currentGroup.done}/${currentGroup.total}` : "0/0",
    };
  });
  // 嵌套 loop：header 的 parent_slice_id 指向外层 loop header。
  const known = new Set(summaries.map((s) => s.sourceStepId));
  const parentOf = new Map<string, string | null>();
  for (const summary of summaries) {
    const parent = headerById.get(summary.sourceStepId)?.parent_slice_id ?? null;
    parentOf.set(summary.sourceStepId, parent && known.has(parent) ? parent : null);
  }
  const depthOf = (source: string): number => {
    let depth = 0;
    let cur = parentOf.get(source) ?? null;
    const seen = new Set<string>();
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      depth += 1;
      cur = parentOf.get(cur) ?? null;
    }
    return depth;
  };
  return summaries
    .map((summary) => ({
      ...summary,
      parentSourceStepId: parentOf.get(summary.sourceStepId) ?? null,
      depth: depthOf(summary.sourceStepId),
    }))
    .sort((a, b) => a.depth - b.depth);
}
