/**
 * WorkflowViewModel — 工作流前端唯一视图模型（issue #426 / #436）。
 *
 * 主数据源是 ``GET /workflows/{wid}/slices`` 只读模型（loops / cycles /
 * slices + WaitFacts 等待字段）；只有在 slices 不可用或为空时，才在模块
 * 内部回退到 legacy ``workflow.steps`` 分组。展示层不各自做 fallback。
 *
 * 状态聚合只在这里发生：slice / cycle / loop / workflow 状态都经过同一个
 * ``aggregateWorkflowStatus``，并附带统一的 ``status_meta`` 展示元数据。
 * 纯函数，不依赖 React，也不修改入参。
 */
import type { Workflow, WorkflowStep } from "./api/client";
import type {
  ExecutionCycle,
  ExecutionCyclesResponse,
  ExecutionSlice,
  ExecutionSlicesResponse,
  ExecutionSummary,
  WorkflowSlices,
} from "./api/workflows";
import type { WorkflowStepStatus } from "./generated/statusVocabulary";
import {
  TONE_BG, TONE_COLOR, workflowStepTone, type StatusTone,
} from "./roleStatus";
import { isDoneStatus } from "./stepProgress";

export type WorkflowViewModelSource = "slices" | "steps";

export type LoopKind =
  | "delivery"
  | "verification"
  | "integration"
  | "refactor";

export type CyclePhase = "expand" | "migrate" | "contract";

export type LoopConcurrency = "serial" | "parallel";

export type WorkflowSliceKind = "plain" | "loop_body" | "loop_header";

export interface WorkflowStatusMeta {
  label: string;
  tone: StatusTone;
}

export interface WorkflowDisplayStatusMeta extends WorkflowStatusMeta {
  color: string;
  bg: string;
}

export interface WorkflowViewModelWait {
  waiting_for_human: boolean;
  waiting_reason: string | null;
  waiting_since: string | null;
}

/** slice 首轮结构化 comment 里细化出的准则（缺失/非法带非阻断 warning）。 */
export interface SliceCriteriaView {
  present: boolean;
  entry: string[];
  acceptance: string[];
  invalid: boolean;
  warning: string | null;
}

export interface WorkflowViewModelSlice extends WorkflowViewModelWait {
  slice_id: string;
  step_id: string;
  title: string | null;
  role_slug: string | null;
  cycle_key: string;
  loop_id: string | null;
  body_step_id: string | null;
  slice_kind: WorkflowSliceKind;
  slice_index: number;
  status: string;
  status_meta: WorkflowStatusMeta;
  pending_decision_id: string | null;
  criteria: SliceCriteriaView | null;
  run_id: string | null;
  subagent_hint: boolean;
  /** 原始渲染字段（详情卡/动作回调）；业务聚合只用归一化字段。 */
  step: WorkflowStep | null;
}

export interface WorkflowViewModelPhase {
  key: string;
  label: string;
  slices: WorkflowViewModelSlice[];
  status: string;
  status_meta: WorkflowStatusMeta;
  done: number;
  total: number;
  subagent_count: number;
  role_slug: string;
}

export interface WorkflowViewModelCycle extends WorkflowViewModelWait {
  cycle_key: string;
  title: string | null;
  loop_id: string | null;
  status: string;
  status_meta: WorkflowStatusMeta;
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  phase: CyclePhase | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blocked_by: string[];
  slices: WorkflowViewModelSlice[];
  active_slice: WorkflowViewModelSlice | null;
  current_slice: WorkflowViewModelSlice | null;
  phase_label: string;
  role_slug: string;
  subagent_count: number;
  phases: WorkflowViewModelPhase[];
}

export interface WorkflowViewModelLoop extends WorkflowViewModelWait {
  loop_id: string;
  kind: LoopKind | null;
  kind_label: string;
  parent_loop_id: string | null;
  depth: number;
  status: string;
  status_meta: WorkflowStatusMeta;
  body: string[];
  concurrency: LoopConcurrency;
  concurrency_label: string;
  parallel: boolean;
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  cycles: WorkflowViewModelCycle[];
  slices: WorkflowViewModelSlice[];
  current_cycle: WorkflowViewModelCycle | null;
  current_slice: WorkflowViewModelSlice | null;
  current_phase: string;
  current_progress: string;
  total_cycles: number;
  done_cycles: number;
  total_steps: number;
  done_steps: number;
  subagent_count: number;
  /** 图谱循环节点的上游 visual id（由 legacy header/依赖换算）。 */
  graph_deps: string[];
}

export type WorkflowViewModelListEntry =
  | { kind: "step"; slice: WorkflowViewModelSlice }
  | { kind: "loop"; loop: WorkflowViewModelLoop };

export interface WorkflowViewModel extends WorkflowViewModelWait {
  workflow_id: string;
  task_id: string;
  source: WorkflowViewModelSource;
  status: string;
  status_meta: WorkflowStatusMeta;
  done_count: number;
  total_count: number;
  pending_decision_count: number;
  loops: WorkflowViewModelLoop[];
  cycles: WorkflowViewModelCycle[];
  standalone: WorkflowViewModelSlice[];
  /** 归一化后的 slice 全集（与 loops/cycles/standalone 共享对象）。 */
  slices: WorkflowViewModelSlice[];
  /** 各状态的可执行 slice 计数（排除 loop_header）。 */
  status_counts: Record<string, number>;
  /** 列表视图的渲染顺序（静态步骤 + 循环锚点）。 */
  list_entries: WorkflowViewModelListEntry[];
  /** 执行看板（canonical cycle_id/slice_id + 共享 slices 字段）。 */
  execution: ExecutionBoard;
}

const LOOP_KINDS = new Set<LoopKind>([
  "delivery", "verification", "integration", "refactor",
]);

const LOOP_KIND_LABELS: Record<LoopKind, string> = {
  delivery: "交付",
  verification: "验证",
  integration: "集成",
  refactor: "重构",
};

const CYCLE_PHASES = new Set<CyclePhase>(["expand", "migrate", "contract"]);

export function loopKindOf(value: unknown): LoopKind | null {
  const kind = text(value);
  return LOOP_KINDS.has(kind as LoopKind) ? (kind as LoopKind) : null;
}

export function loopKindLabel(kind: unknown): string {
  const value = loopKindOf(kind);
  return value ? LOOP_KIND_LABELS[value] : "";
}

export function cyclePhaseOf(value: unknown): CyclePhase | null {
  const phase = text(value);
  return CYCLE_PHASES.has(phase as CyclePhase) ? (phase as CyclePhase) : null;
}

export function concurrencyLabel(value: LoopConcurrency): string {
  return value === "parallel" ? "并行" : "串行";
}

/** loop header 是聚合节点，不是 slice/步骤；展示与计数时应排除。 */
export function isLoopHeader(
  step: { slice_kind?: string | null } | null | undefined,
): boolean {
  return step?.slice_kind === "loop_header";
}

const AGGREGATE_PRIORITY = [
  "failed",
  "rejected",
  "running",
  "submitted",
] as const;

/**
 * 唯一状态聚合器：failed > rejected > running > submitted > 全部完成 > pending。
 * 与后端 ``slice_state.aggregate_status`` 及 ``stepProgress`` 保持一致。
 */
export function aggregateWorkflowStatus(statuses: ReadonlyArray<unknown>): string {
  const values = statuses.map((status) => text(status) || "pending");
  for (const wanted of AGGREGATE_PRIORITY) {
    if (values.includes(wanted)) return wanted;
  }
  if (values.length > 0 && values.every((status) => isDoneStatus(status))) {
    return "approved";
  }
  return "pending";
}

export const WORKFLOW_STATUS_META: Record<string, WorkflowStatusMeta> = {
  pending: { label: "待办", tone: "gray" },
  ready: { label: "就绪", tone: "yellow" },
  running: { label: "进行中", tone: "orange" },
  submitted: { label: "待审核", tone: "yellow" },
  approved: { label: "完成", tone: "green" },
  done: { label: "完成", tone: "green" },
  skipped: { label: "跳过", tone: "gray" },
  rejected: { label: "已驳回", tone: "red" },
  failed: { label: "失败", tone: "red" },
  blocked: { label: "阻塞", tone: "red" },
};

/** 统一状态展示元数据；未知状态原样展示为灰色。 */
export function workflowStatusMeta(status: unknown): WorkflowStatusMeta {
  const key = text(status);
  return WORKFLOW_STATUS_META[key] ?? { label: key || "未知", tone: "gray" };
}

/** Execution 视图沿用既有文案与 tone，其余复用统一状态元数据。 */
const EXECUTION_STATUS_OVERRIDES: Record<string, WorkflowStatusMeta> = {
  running: { label: "进行中", tone: "yellow" },
  approved: { label: "已通过", tone: "green" },
};

export function executionStatusBadge(status: unknown): WorkflowStatusMeta {
  return EXECUTION_STATUS_OVERRIDES[text(status)] ?? workflowStatusMeta(status);
}

function withDisplayColors(meta: WorkflowStatusMeta): WorkflowDisplayStatusMeta {
  return {
    ...meta,
    color: TONE_COLOR[meta.tone],
    bg: TONE_BG[meta.tone],
  };
}

export function workflowStatusDisplayMeta(
  status: unknown,
): WorkflowDisplayStatusMeta {
  return withDisplayColors(workflowStatusMeta(status));
}

function stepDisplayMeta(status: WorkflowStepStatus): WorkflowDisplayStatusMeta {
  const tone = workflowStepTone(status);
  const label = workflowStatusMeta(status).label;
  return { label, tone, color: TONE_COLOR[tone], bg: TONE_BG[tone] };
}

/** 工作流步骤状态的展示元数据（图谱与列表共用）；tone 由统一状态函数给出。 */
export const STATUS_META: Record<WorkflowStepStatus, WorkflowDisplayStatusMeta> = {
  // 橙=处理中，黄=等人工，红=需关注，绿=完成，灰=未开始/结束
  pending: stepDisplayMeta("pending"),
  running: stepDisplayMeta("running"),
  submitted: stepDisplayMeta("submitted"),
  approved: stepDisplayMeta("approved"),
  rejected: stepDisplayMeta("rejected"),
  failed: stepDisplayMeta("failed"),
  skipped: stepDisplayMeta("skipped"),
};

export const WAITING_WAKE_META: WorkflowDisplayStatusMeta = {
  label: "等待唤醒",
  tone: "gray",
  color: TONE_COLOR.gray,
  bg: TONE_BG.gray,
};

/** 等待 human 回复的 run 用黄色，避免和“空闲等待唤醒”混为一谈。 */
export const WAITING_HUMAN_META: WorkflowDisplayStatusMeta = {
  label: "等待人工",
  tone: "yellow",
  color: TONE_COLOR.yellow,
  bg: TONE_BG.yellow,
};

interface DisplayStepLike {
  step_id?: string | null;
  status?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

/** 步骤/slice 是否正在等待人工：只消费 read model 的 WaitFacts 字段。 */
export function stepWaitingHuman(
  step: { waiting_for_human?: boolean | null } | null | undefined,
): boolean {
  return Boolean(step?.waiting_for_human);
}

/** 步骤/slice 已派发但 run 处于 suspended：工作流侧也应显示“等待唤醒”。 */
export function stepWaitingWake(
  step: Pick<DisplayStepLike, "step_id" | "status"> | null | undefined,
  suspendedStepIds?: Set<string>,
): boolean {
  return Boolean(
    step && suspendedStepIds && step.status === "running"
    && step.step_id && suspendedStepIds.has(step.step_id));
}

export function displayStepMeta(
  step: DisplayStepLike | null | undefined,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  if (stepWaitingHuman(step)) {
    return WAITING_HUMAN_META;
  }
  if (stepWaitingWake(step, suspendedStepIds)) {
    return WAITING_WAKE_META;
  }
  return workflowStatusDisplayMeta(step?.status ?? "pending");
}

/** 等待事实的 title 文案：让等待原因/起始时间在悬停时可见。 */
export function waitingFactTitle(
  wait: {
    waiting_for_human?: boolean | null;
    waiting_reason?: string | null;
    waiting_since?: string | null;
    waitingForHuman?: boolean | null;
    waitingReason?: string | null;
    waitingSince?: string | null;
  } | null | undefined,
): string | undefined {
  const active = Boolean(wait?.waiting_for_human ?? wait?.waitingForHuman);
  if (!active) return undefined;
  const reason = wait?.waiting_reason ?? wait?.waitingReason ?? null;
  const since = wait?.waiting_since ?? wait?.waitingSince ?? null;
  const parts = [WAITING_HUMAN_META.label];
  if (reason) parts.push(reason);
  if (since) parts.push(`自 ${since}`);
  return parts.join(" · ");
}

export function cycleDisplayMeta(
  cycle: Pick<WorkflowViewModelCycle, "status" | "active_slice" | "waiting_for_human">,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const active = cycle.active_slice;
  if (cycle.waiting_for_human || stepWaitingHuman(active)) return WAITING_HUMAN_META;
  if (stepWaitingWake(active, suspendedStepIds)) return WAITING_WAKE_META;
  return workflowStatusDisplayMeta(cycle.status);
}

export function loopDisplayMeta(
  loop: Pick<WorkflowViewModelLoop, "status" | "current_slice" | "waiting_for_human">,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const current = loop.current_slice;
  if (loop.waiting_for_human || stepWaitingHuman(current)) return WAITING_HUMAN_META;
  if (stepWaitingWake(current, suspendedStepIds)) return WAITING_WAKE_META;
  return workflowStatusDisplayMeta(loop.status);
}

export function phaseDisplayMeta(
  phase: Pick<WorkflowViewModelPhase, "status" | "slices">,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  if (phase.status === "running"
    && phase.slices.some((slice) => slice.waiting_for_human)) {
    return WAITING_HUMAN_META;
  }
  if (phase.status === "running"
    && phase.slices.some((slice) => stepWaitingWake(slice, suspendedStepIds))) {
    return WAITING_WAKE_META;
  }
  return workflowStatusDisplayMeta(phase.status);
}

interface SliceCriteriaInput {
  present?: boolean | null;
  entry?: string[] | null;
  acceptance?: string[] | null;
  invalid?: boolean | null;
  warning?: string | null;
}

export interface WorkflowSlicesSliceInput {
  step_id?: string | null;
  slice_id?: string | null;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  loop_id?: string | null;
  loop_item_id?: string | null;
  body_step_id?: string | null;
  logical_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: string | null;
  slice_index?: number | null;
  status?: string | null;
  pending_decision_id?: string | null;
  run_id?: string | null;
  subagent_hint?: boolean | null;
  cycle_spec?: Record<string, unknown> | null;
  criteria?: SliceCriteriaInput | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesCycleInput {
  cycle_key?: string | null;
  title?: string | null;
  loop_id?: string | null;
  loop_item_id?: string | null;
  status?: string | null;
  slice_count?: number | null;
  done_count?: number | null;
  pending_decision_count?: number | null;
  delivers?: string[] | null;
  acceptance?: string[] | null;
  entry?: string[] | null;
  blocked_by?: string[] | null;
  phase?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesLoopInput {
  loop_id?: string | null;
  loop_item_id?: string | null;
  kind?: string | null;
  parent_loop_id?: string | null;
  parent_loop_item_id?: string | null;
  depth?: number | null;
  status?: string | null;
  cycles?: string[] | null;
  body?: string[] | null;
  concurrency?: string | null;
  slice_count?: number | null;
  done_count?: number | null;
  pending_decision_count?: number | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesModelInput {
  workflow_id?: string | null;
  task_id?: string | null;
  loops?: ReadonlyArray<WorkflowSlicesLoopInput> | null;
  cycles?: ReadonlyArray<WorkflowSlicesCycleInput> | null;
  slices?: ReadonlyArray<WorkflowSlicesSliceInput> | null;
  done_count?: number | null;
  total_count?: number | null;
  aggregate_status?: string | null;
  pending_decision_count?: number | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowStepInput {
  step_id: string;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  loop_item_id?: string | null;
  loop_id?: string | null;
  logical_step_id?: string | null;
  body_step_id?: string | null;
  source_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: string | null;
  slice_index?: number | null;
  status?: string | null;
  pending_decision_id?: string | null;
  run_id?: string | null;
  subagent_hint?: boolean | null;
  criteria?: SliceCriteriaInput | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowFallbackInput {
  id?: string | null;
  task_id?: string | null;
  steps?: ReadonlyArray<WorkflowStepInput> | null;
  aggregate_status?: string | null;
  done_count?: number | null;
  total_count?: number | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function textOrNull(value: unknown): string | null {
  const out = text(value);
  return out || null;
}

function numberOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function textList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : [];
}

function criteriaOf(value: unknown): SliceCriteriaView | null {
  if (!isRecord(value)) return null;
  return {
    present: value.present === true,
    entry: textList(value.entry),
    acceptance: textList(value.acceptance),
    invalid: value.invalid === true,
    warning: textOrNull(value.warning),
  };
}

function normalizeWait(raw: {
  waiting_for_human?: unknown;
  waiting_reason?: unknown;
  waiting_since?: unknown;
} | null | undefined): WorkflowViewModelWait {
  return {
    waiting_for_human: raw?.waiting_for_human === true,
    waiting_reason: textOrNull(raw?.waiting_reason),
    waiting_since: textOrNull(raw?.waiting_since),
  };
}

/**
 * cycle/loop/workflow 的等待事实：优先使用读模型显式字段；字段缺失时
 * 从子 slice 派生第一个等待事实（保持输入顺序，结果确定）。
 */
function mergeWait(
  items: ReadonlyArray<WorkflowViewModelWait>,
  explicit?: {
    waiting_for_human?: unknown;
    waiting_reason?: unknown;
    waiting_since?: unknown;
  } | null,
): WorkflowViewModelWait {
  const firstWaiting = items.find((item) => item.waiting_for_human);
  const hasExplicitFlag = typeof explicit?.waiting_for_human === "boolean";
  return {
    waiting_for_human: hasExplicitFlag
      ? explicit?.waiting_for_human === true
      : Boolean(firstWaiting),
    waiting_reason: textOrNull(explicit?.waiting_reason)
      ?? firstWaiting?.waiting_reason ?? null,
    waiting_since: textOrNull(explicit?.waiting_since)
      ?? firstWaiting?.waiting_since ?? null,
  };
}

function sliceKindOf(
  slice: { slice_kind?: string | null; loop_id?: string | null },
): WorkflowSliceKind {
  const kind = text(slice.slice_kind);
  if (kind === "plain" || kind === "loop_body" || kind === "loop_header") {
    return kind;
  }
  return text(slice.loop_id) ? "loop_body" : "plain";
}

function countDone(items: ReadonlyArray<{ status?: unknown }>): number {
  return items.filter((item) => isDoneStatus(item.status)).length;
}

function pendingDecisionCount(
  items: ReadonlyArray<Pick<WorkflowViewModelSlice, "pending_decision_id">>,
): number {
  return items.filter((item) => Boolean(item.pending_decision_id)).length;
}

function sliceStatusMeta(status: string): WorkflowStatusMeta {
  return workflowStatusMeta(status);
}

function withStatus(
  status: string,
): { status: string; status_meta: WorkflowStatusMeta } {
  return { status, status_meta: sliceStatusMeta(status) };
}

function toSliceFromSlicesInput(
  raw: WorkflowSlicesSliceInput,
  rawStep: WorkflowStep | null,
): WorkflowViewModelSlice {
  const stepId = text(raw.step_id) || text(raw.slice_id);
  const loopId = textOrNull(raw.loop_item_id ?? raw.loop_id);
  const status = text(raw.status) || "pending";
  const sliceKind = sliceKindOf({ slice_kind: raw.slice_kind, loop_id: loopId });
  return {
    slice_id: text(raw.slice_id) || stepId,
    step_id: stepId,
    title: textOrNull(raw.title),
    role_slug: textOrNull(raw.role_slug),
    cycle_key: text(raw.cycle_key) || stepId,
    loop_id: loopId,
    body_step_id: textOrNull(raw.logical_step_id ?? raw.body_step_id),
    slice_kind: sliceKind,
    slice_index: numberOr(raw.slice_index, 0),
    ...withStatus(status),
    pending_decision_id: textOrNull(raw.pending_decision_id),
    criteria: criteriaOf(raw.criteria),
    run_id: textOrNull(raw.run_id ?? rawStep?.run_id),
    subagent_hint: Boolean(raw.subagent_hint ?? rawStep?.subagent_hint),
    step: rawStep,
    ...normalizeWait({
      waiting_for_human: raw.waiting_for_human ?? rawStep?.waiting_for_human,
      waiting_reason: raw.waiting_reason ?? rawStep?.waiting_reason,
      waiting_since: raw.waiting_since ?? rawStep?.waiting_since,
    }),
  };
}

const KNOWN_PHASE_KEYS = new Set([
  "scope", "execute", "verify", "fix", "verify2", "decide",
]);

const PHASE_ORDER: { key: string; label: string }[] = [
  { key: "scope", label: "范围确认" },
  { key: "execute", label: "执行" },
  { key: "verify", label: "验证" },
  { key: "fix", label: "修复" },
  { key: "verify2", label: "复验" },
  { key: "decide", label: "决策" },
];

const STEP_PHASE_LABELS: Record<string, string> = {
  scope: "范围确认",
  verify: "验证",
  fix: "修复",
  verify2: "复验",
  decide: "决策",
};

function stepSuffix(slice: WorkflowViewModelSlice): string {
  return slice.step_id.split(".").pop() || "";
}

function slicePhaseLabel(slice: WorkflowViewModelSlice): string {
  return STEP_PHASE_LABELS[stepSuffix(slice)] ?? "执行";
}

function phaseKeyOfSlice(slice: WorkflowViewModelSlice): string {
  const suffix = stepSuffix(slice);
  if (KNOWN_PHASE_KEYS.has(suffix)) return suffix;
  return `custom:${slice.body_step_id || suffix || slice.step_id}`;
}

function buildPhases(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelPhase[] {
  const buckets = new Map<string, WorkflowViewModelSlice[]>();
  const customOrder: string[] = [];
  for (const slice of slices) {
    const key = phaseKeyOfSlice(slice);
    const list = buckets.get(key);
    if (list) list.push(slice);
    else {
      buckets.set(key, [slice]);
      if (key.startsWith("custom:")) customOrder.push(key);
    }
  }
  const labels = new Map<string, string>(
    PHASE_ORDER.map(({ key, label }) => [key, label]),
  );
  for (const key of customOrder) {
    labels.set(key, key.slice("custom:".length));
  }
  // v2 loop 的 body 自定义顺序优先；旧形状保持 scope → execute → … → decide。
  const keys: { key: string; label: string }[] = customOrder.length > 0
    ? [...new Set(slices.map(phaseKeyOfSlice))].map((key) => ({
        key,
        label: labels.get(key) ?? key,
      }))
    : PHASE_ORDER;
  return keys.flatMap(({ key, label }) => {
    const phaseSlices = buckets.get(key);
    if (!phaseSlices || phaseSlices.length === 0) return [];
    const status = aggregateWorkflowStatus(
      phaseSlices.map((slice) => slice.status),
    );
    return [{
      key,
      label,
      slices: phaseSlices,
      ...withStatus(status),
      done: countDone(phaseSlices),
      total: phaseSlices.length,
      subagent_count: phaseSlices.filter((slice) => slice.subagent_hint).length,
      role_slug: phaseSlices[0].role_slug || "",
    }];
  });
}

function activeSliceOf(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelSlice | null {
  return slices.find((slice) => (
    slice.status === "running" || slice.status === "submitted"
    || slice.status === "rejected" || slice.status === "failed"
  )) ?? null;
}

function currentSliceOf(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelSlice | null {
  return activeSliceOf(slices)
    ?? slices.find((slice) => slice.status === "pending")
    ?? null;
}

function finalizeCycle(
  base: Omit<WorkflowViewModelCycle,
    "active_slice" | "current_slice" | "phase_label" | "role_slug"
    | "subagent_count" | "phases">,
): WorkflowViewModelCycle {
  const active = activeSliceOf(base.slices);
  const current = currentSliceOf(base.slices);
  return {
    ...base,
    active_slice: active,
    current_slice: current,
    phase_label: current ? slicePhaseLabel(current) : "完成",
    role_slug: current?.role_slug || "",
    subagent_count: base.slices.filter((slice) => slice.subagent_hint).length,
    phases: buildPhases(base.slices),
  };
}

function currentCycleOf(
  cycles: WorkflowViewModelCycle[],
): WorkflowViewModelCycle | null {
  return cycles.find((cycle) => (
    cycle.status === "running" || cycle.status === "rejected"
  ))
    ?? cycles.find((cycle) => cycle.status !== "approved")
    ?? cycles[cycles.length - 1]
    ?? null;
}

function finalizeLoop(
  base: Omit<WorkflowViewModelLoop,
    "current_cycle" | "current_slice" | "current_phase" | "current_progress"
    | "total_cycles" | "done_cycles" | "total_steps" | "done_steps"
    | "subagent_count" | "graph_deps">,
  graphDeps: string[] = [],
): WorkflowViewModelLoop {
  const currentCycle = currentCycleOf(base.cycles);
  return {
    ...base,
    current_cycle: currentCycle,
    current_slice: currentCycle?.current_slice ?? null,
    current_phase: currentCycle?.phase_label ?? "完成",
    current_progress: currentCycle
      ? `${currentCycle.done_count}/${currentCycle.slice_count}`
      : "0/0",
    total_cycles: base.cycles.length,
    done_cycles: base.cycles.filter((cycle) => cycle.status === "approved").length,
    total_steps: base.slices.length,
    done_steps: countDone(base.slices),
    subagent_count: base.slices.filter((slice) => slice.subagent_hint).length,
    graph_deps: graphDeps,
  };
}

function rawWorkflowSteps(
  workflow: WorkflowFallbackInput | null | undefined,
): WorkflowStep[] {
  const raw = Array.isArray(workflow?.steps) ? workflow.steps : [];
  return raw.filter(
    (step) => (
      Boolean(step) && typeof step === "object"
      && typeof (step as unknown as WorkflowStep).step_id === "string"
    ),
  ) as unknown as WorkflowStep[];
}

function rawStepIndex(steps: WorkflowStep[]): Map<string, WorkflowStep> {
  const byId = new Map<string, WorkflowStep>();
  for (const step of steps) byId.set(step.step_id, step);
  return byId;
}

function isDynamicRawStep(step: WorkflowStep): boolean {
  return Boolean(step.source_step_id) || step.slice_kind === "loop_body";
}

function computeLoopGraphDeps(
  loop: WorkflowViewModelLoop,
  rawSteps: WorkflowStep[],
): string[] {
  if (rawSteps.length === 0) return [];
  const byId = rawStepIndex(rawSteps);
  const visualId = (stepId: string): string => {
    const step = byId.get(stepId);
    if (!step) return `step:${stepId}`;
    if (step.loop_item_id) return `loop:${step.loop_item_id}`;
    return isDynamicRawStep(step) ? `loop:${step.source_step_id}` : `step:${step.step_id}`;
  };
  const selfId = `loop:${loop.loop_id}`;
  const deps = new Set<string>();
  const sourceVisual = visualId(loop.loop_id);
  if (sourceVisual && sourceVisual !== selfId) deps.add(sourceVisual);
  for (const dep of byId.get(loop.loop_id)?.depends_on ?? []) {
    const target = visualId(dep);
    if (target !== selfId) deps.add(target);
  }
  if (loop.parent_loop_id) deps.add(`loop:${loop.parent_loop_id}`);
  for (const step of rawSteps) {
    if (step.source_step_id !== loop.loop_id) continue;
    for (const depId of step.depends_on ?? []) {
      if (byId.get(depId)?.kind === "external") deps.add(`step:${depId}`);
    }
  }
  return [...deps];
}

function buildListEntries(
  loops: WorkflowViewModelLoop[],
  slices: WorkflowViewModelSlice[],
  standalone: WorkflowViewModelSlice[],
  rawSteps: WorkflowStep[],
): WorkflowViewModelListEntry[] {
  const sliceById = new Map(slices.map((slice) => [slice.step_id, slice]));
  const loopById = new Map(loops.map((loop) => [loop.loop_id, loop]));
  const entries: WorkflowViewModelListEntry[] = [];
  const renderedLoops = new Set<string>();
  const renderedSlices = new Set<string>();
  const emitLoop = (id: string) => {
    const loop = loopById.get(id);
    if (!loop || renderedLoops.has(id)) return;
    renderedLoops.add(id);
    entries.push({ kind: "loop", loop });
  };
  const emitStandalone = () => {
    for (const slice of standalone) {
      if (slice.slice_kind === "loop_header") continue;
      if (renderedSlices.has(slice.step_id)) continue;
      renderedSlices.add(slice.step_id);
      entries.push({ kind: "step", slice });
    }
  };
  if (rawSteps.length === 0) {
    emitStandalone();
    for (const loop of loops) emitLoop(loop.loop_id);
    return entries;
  }
  for (const raw of rawSteps) {
    if (raw.slice_kind === "loop_header") {
      emitLoop(text(raw.loop_item_id) || raw.step_id);
      continue;
    }
    if (isDynamicRawStep(raw)) continue;
    const slice = sliceById.get(raw.step_id);
    if (slice && slice.slice_kind !== "loop_header") {
      renderedSlices.add(slice.step_id);
      entries.push({ kind: "step", slice });
    }
    emitLoop(raw.step_id);
  }
  for (const loop of loops) emitLoop(loop.loop_id);
  emitStandalone();
  return entries;
}

function statusCountsOf(
  slices: WorkflowViewModelSlice[],
): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const slice of slices) {
    if (slice.slice_kind === "loop_header") continue;
    counts[slice.status] = (counts[slice.status] ?? 0) + 1;
  }
  return counts;
}

function assembleViewModel(
  base: Omit<WorkflowViewModel,
    "slices" | "status_counts" | "list_entries" | "execution">,
  slices: WorkflowViewModelSlice[],
  rawSteps: WorkflowStep[],
): Omit<WorkflowViewModel, "execution"> {
  const loops = base.loops.map((loop) => ({
    ...loop,
    graph_deps: computeLoopGraphDeps(loop, rawSteps),
  }));
  return {
    ...base,
    loops,
    slices,
    status_counts: statusCountsOf(slices),
    list_entries: buildListEntries(loops, slices, base.standalone, rawSteps),
  };
}

function cycleIdentity(loopId: string | null | undefined, cycleKey: string): string {
  return `${text(loopId)}::${cycleKey}`;
}

function toCycleFromSlicesInput(
  raw: WorkflowSlicesCycleInput,
  cycleSlices: WorkflowViewModelSlice[],
): WorkflowViewModelCycle {
  const status = text(raw.status)
    || aggregateWorkflowStatus(cycleSlices.map((slice) => slice.status));
  const loopId = textOrNull(raw.loop_item_id ?? raw.loop_id);
  return finalizeCycle({
    cycle_key: text(raw.cycle_key),
    title: textOrNull(raw.title),
    loop_id: loopId,
    ...withStatus(status),
    slice_count: numberOr(raw.slice_count, cycleSlices.length),
    done_count: numberOr(raw.done_count, countDone(cycleSlices)),
    pending_decision_count: numberOr(
      raw.pending_decision_count,
      pendingDecisionCount(cycleSlices),
    ),
    phase: cyclePhaseOf(raw.phase),
    delivers: textList(raw.delivers),
    acceptance: textList(raw.acceptance),
    entry: textList(raw.entry),
    blocked_by: textList(raw.blocked_by),
    slices: cycleSlices,
    ...mergeWait(cycleSlices, raw),
  });
}

function toLoopFromSlicesInput(
  raw: WorkflowSlicesLoopInput,
  loopSlices: WorkflowViewModelSlice[],
  loopCycles: WorkflowViewModelCycle[],
): WorkflowViewModelLoop {
  const loopId = text(raw.loop_item_id ?? raw.loop_id);
  const status = text(raw.status)
    || aggregateWorkflowStatus(loopSlices.map((slice) => slice.status));
  const concurrency: LoopConcurrency =
    text(raw.concurrency) === "parallel" ? "parallel" : "serial";
  const kind = loopKindOf(raw.kind);
  return finalizeLoop({
    loop_id: loopId,
    kind,
    kind_label: loopKindLabel(kind),
    parent_loop_id: textOrNull(
      raw.parent_loop_item_id ?? raw.parent_loop_id,
    ),
    depth: numberOr(raw.depth, 0),
    ...withStatus(status),
    body: textList(raw.body),
    concurrency,
    concurrency_label: concurrencyLabel(concurrency),
    parallel: concurrency === "parallel",
    slice_count: numberOr(raw.slice_count, loopSlices.length),
    done_count: numberOr(raw.done_count, countDone(loopSlices)),
    pending_decision_count: numberOr(
      raw.pending_decision_count,
      pendingDecisionCount(loopSlices),
    ),
    cycles: loopCycles,
    slices: loopSlices,
    ...mergeWait(loopSlices, raw),
  });
}

function viewModelFromSlices(
  input: WorkflowSlicesModelInput,
  workflow: WorkflowFallbackInput | null | undefined,
): Omit<WorkflowViewModel, "execution"> {
  const rawSteps = rawWorkflowSteps(workflow);
  const rawById = rawStepIndex(rawSteps);
  const slices = (Array.isArray(input.slices) ? input.slices : [])
    .filter((slice) => Boolean(slice) && typeof slice === "object")
    .map((raw) => {
      const stepId = text(raw.step_id) || text(raw.slice_id);
      return toSliceFromSlicesInput(
        raw,
        rawById.get(stepId) ?? rawById.get(text(raw.slice_id)) ?? null,
      );
    });

  const slicesByCycle = new Map<string, WorkflowViewModelSlice[]>();
  for (const slice of slices) {
    const key = cycleIdentity(slice.loop_id, slice.cycle_key);
    const list = slicesByCycle.get(key);
    if (list) list.push(slice);
    else slicesByCycle.set(key, [slice]);
  }

  const cycles = (Array.isArray(input.cycles) ? input.cycles : [])
    .filter((cycle) => Boolean(cycle) && typeof cycle === "object")
    .map((cycle) => {
      const cycleKey = text(cycle.cycle_key);
      const loopId = textOrNull(cycle.loop_item_id ?? cycle.loop_id);
      const cycleSlices = slicesByCycle.get(cycleIdentity(loopId, cycleKey)) ?? [];
      return toCycleFromSlicesInput(cycle, cycleSlices);
    });

  const loops = (Array.isArray(input.loops) ? input.loops : [])
    .filter((loop) => Boolean(loop) && typeof loop === "object")
    .map((loop) => {
      const loopId = text(loop.loop_item_id ?? loop.loop_id);
      const loopCycleKeys = textList(loop.cycles);
      const loopCycles = cycles.filter((cycle) => (
        cycle.loop_id
          ? cycle.loop_id === loopId
          : loopCycleKeys.includes(cycle.cycle_key)
      ));
      const loopSlices = slices.filter((slice) => slice.loop_id === loopId);
      return toLoopFromSlicesInput(loop, loopSlices, loopCycles);
    });

  const executableSlices = slices.filter(
    (slice) => slice.slice_kind !== "loop_header",
  );
  const status = text(input.aggregate_status)
    || aggregateWorkflowStatus(executableSlices.map((slice) => slice.status));

  return assembleViewModel({
    workflow_id: text(input.workflow_id) || text(workflow?.id),
    task_id: text(input.task_id) || text(workflow?.task_id),
    source: "slices",
    ...withStatus(status),
    done_count: numberOr(input.done_count, countDone(executableSlices)),
    total_count: numberOr(input.total_count, executableSlices.length),
    pending_decision_count: numberOr(
      input.pending_decision_count,
      pendingDecisionCount(slices),
    ),
    loops,
    cycles,
    standalone: slices.filter(
      (slice) => !slice.loop_id && slice.slice_kind !== "loop_header",
    ),
    ...mergeWait(slices, input),
  }, slices, rawSteps);
}

function isDynamicStep(step: WorkflowStepInput): boolean {
  return Boolean(step.source_step_id) || step.slice_kind === "loop_body";
}

function loopKeyOf(step: WorkflowStepInput): string {
  return text(step.source_step_id) || text(step.loop_item_id)
    || text(step.loop_id);
}

function lastSegment(stepId: string): string {
  const parts = stepId.split(".");
  return parts[parts.length - 1] || stepId;
}

function toStepSlice(step: WorkflowStepInput): WorkflowViewModelSlice {
  const stepId = text(step.step_id);
  const loopId = textOrNull(loopKeyOf(step));
  const status = text(step.status) || "pending";
  const sliceKind = sliceKindOf({ slice_kind: step.slice_kind, loop_id: loopId });
  return {
    slice_id: stepId,
    step_id: stepId,
    title: textOrNull(step.title),
    role_slug: textOrNull(step.role_slug),
    cycle_key: text(step.cycle_key) || stepId,
    loop_id: loopId,
    body_step_id: textOrNull(step.logical_step_id ?? step.body_step_id),
    slice_kind: sliceKind,
    slice_index: numberOr(step.slice_index, 0),
    ...withStatus(status),
    pending_decision_id: textOrNull(step.pending_decision_id),
    criteria: criteriaOf(step.criteria),
    run_id: textOrNull(step.run_id),
    subagent_hint: Boolean(step.subagent_hint),
    step: step as unknown as WorkflowStep,
    ...normalizeWait(step),
  };
}

function legacyCycleTitle(
  first: WorkflowStepInput,
  cycleKey: string,
): string | null {
  const titleParts = (text(first.title) || "").split(" · ");
  const title = (first.slice_kind === "loop_body"
    ? (titleParts[1] || cycleKey)
    : titleParts[0]) || cycleKey || text(first.step_id);
  return textOrNull(title);
}

function toFallbackCycle(
  groupKey: string,
  cycleKey: string,
  steps: WorkflowStepInput[],
): WorkflowViewModelCycle {
  const cycleSlices = steps.map(toStepSlice);
  const status = aggregateWorkflowStatus(
    cycleSlices.map((slice) => slice.status),
  );
  return finalizeCycle({
    cycle_key: cycleKey || groupKey,
    title: legacyCycleTitle(steps[0], cycleKey),
    loop_id: null,
    ...withStatus(status),
    slice_count: cycleSlices.length,
    done_count: countDone(cycleSlices),
    pending_decision_count: pendingDecisionCount(cycleSlices),
    phase: null,
    delivers: [],
    acceptance: [],
    entry: [],
    blocked_by: [],
    slices: cycleSlices,
    ...mergeWait(cycleSlices),
  });
}

function viewModelFromSteps(
  workflow: WorkflowFallbackInput | null | undefined,
): Omit<WorkflowViewModel, "execution"> {
  const rawSteps = rawWorkflowSteps(workflow);
  const steps = rawSteps as unknown as WorkflowStepInput[];

  const loopOrder: string[] = [];
  const loopSteps = new Map<string, WorkflowStepInput[]>();
  for (const step of steps) {
    if (!isDynamicStep(step)) continue;
    const loopId = loopKeyOf(step);
    const list = loopSteps.get(loopId);
    if (list) list.push(step);
    else {
      loopSteps.set(loopId, [step]);
      loopOrder.push(loopId);
    }
  }

  const headerById = new Map<string, WorkflowStepInput>();
  for (const step of steps) {
    if (step.slice_kind === "loop_header") headerById.set(step.step_id, step);
  }
  const knownLoops = new Set(loopOrder);
  const parentOf = new Map<string, string | null>();
  for (const loopId of loopOrder) {
    const parent = headerById.get(loopId)?.parent_slice_id ?? null;
    parentOf.set(loopId, parent && knownLoops.has(parent) ? parent : null);
  }
  const depthOf = (loopId: string): number => {
    let depth = 0;
    let cursor = parentOf.get(loopId) ?? null;
    const seen = new Set<string>();
    while (cursor && !seen.has(cursor)) {
      seen.add(cursor);
      depth += 1;
      cursor = parentOf.get(cursor) ?? null;
    }
    return depth;
  };

  const loops = loopOrder
    .map((loopId) => {
      const sourceSteps = loopSteps.get(loopId) ?? [];
      const cycleOrder: string[] = [];
      const byCycle = new Map<string, WorkflowStepInput[]>();
      for (const step of sourceSteps) {
        const cycleKey = text(step.cycle_key) || text(step.step_id);
        const list = byCycle.get(cycleKey);
        if (list) list.push(step);
        else {
          byCycle.set(cycleKey, [step]);
          cycleOrder.push(cycleKey);
        }
      }
      const cycles = cycleOrder.map((cycleKey) => {
        const cycle = toFallbackCycle(
          `${loopId}::${cycleKey}`,
          cycleKey,
          byCycle.get(cycleKey) ?? [],
        );
        return { ...cycle, loop_id: loopId };
      });
      const loopSlices = cycles.flatMap((cycle) => cycle.slices);
      const body: string[] = [];
      for (const slice of loopSlices) {
        const bodyStep = slice.body_step_id || lastSegment(slice.step_id);
        if (bodyStep && !body.includes(bodyStep)) body.push(bodyStep);
      }
      const status = aggregateWorkflowStatus(
        loopSlices.map((slice) => slice.status),
      );
      const parent = parentOf.get(loopId) ?? null;
      return finalizeLoop({
        loop_id: loopId,
        kind: null,
        kind_label: "",
        parent_loop_id: parent,
        depth: depthOf(loopId),
        ...withStatus(status),
        body,
        concurrency: "serial" as const,
        concurrency_label: concurrencyLabel("serial"),
        parallel: false,
        slice_count: loopSlices.length,
        done_count: countDone(loopSlices),
        pending_decision_count: pendingDecisionCount(loopSlices),
        cycles,
        slices: loopSlices,
        ...mergeWait(loopSlices),
      });
    })
    .sort((a, b) => a.depth - b.depth);

  const standalone = steps
    .filter((step) => !isDynamicStep(step) && !isLoopHeader(step))
    .map(toStepSlice);

  const cycles = loops.flatMap((loop) => loop.cycles);
  const allSlices = loops.flatMap((loop) => loop.slices).concat(standalone);
  const status = text(workflow?.aggregate_status)
    || aggregateWorkflowStatus(allSlices.map((slice) => slice.status));

  return assembleViewModel({
    workflow_id: text(workflow?.id),
    task_id: text(workflow?.task_id),
    source: "steps",
    ...withStatus(status),
    done_count: numberOr(workflow?.done_count, countDone(allSlices)),
    total_count: numberOr(workflow?.total_count, allSlices.length),
    pending_decision_count: pendingDecisionCount(allSlices),
    loops,
    cycles,
    standalone,
    ...mergeWait(allSlices, workflow),
  }, allSlices, rawSteps);
}

export interface LoopConcurrencyEntry {
  loop_id: string;
  concurrency: LoopConcurrency;
  label: string;
  parallel: boolean;
}

/** 工作流页用：逐 loop 暴露后端声明的并发方式（并行 cycle 可同时推进）。 */
export function loopConcurrencyEntries(
  view: Pick<WorkflowViewModel, "loops">,
): LoopConcurrencyEntry[] {
  return view.loops.map((loop) => ({
    loop_id: loop.loop_id,
    concurrency: loop.concurrency,
    label: loop.concurrency_label,
    parallel: loop.parallel,
  }));
}

/** 看板用：把每个 slice 的细化准则与所属 cycle 要求并排成一行。 */
export interface SliceCriteriaRow {
  cycle_key: string;
  cycle_title: string | null;
  cycle_entry: string[];
  cycle_acceptance: string[];
  slice_step_id: string;
  slice_title: string | null;
  slice_role: string | null;
  criteria: SliceCriteriaView | null;
}

export function sliceCriteriaRows(
  view: Pick<WorkflowViewModel, "loops" | "standalone">,
): SliceCriteriaRow[] {
  const rows: SliceCriteriaRow[] = [];
  for (const loop of view.loops) {
    for (const cycle of loop.cycles) {
      for (const slice of cycle.slices) {
        rows.push({
          cycle_key: cycle.cycle_key,
          cycle_title: cycle.title,
          cycle_entry: cycle.entry ?? [],
          cycle_acceptance: cycle.acceptance ?? [],
          slice_step_id: slice.step_id,
          slice_title: slice.title,
          slice_role: slice.role_slug,
          criteria: slice.criteria,
        });
      }
    }
  }
  for (const slice of view.standalone) {
    rows.push({
      cycle_key: "",
      cycle_title: null,
      cycle_entry: [],
      cycle_acceptance: [],
      slice_step_id: slice.step_id,
      slice_title: slice.title,
      slice_role: slice.role_slug,
      criteria: slice.criteria,
    });
  }
  return rows;
}

/** 缺失或格式非法的准则记录：只用于提醒，不阻止任何操作。 */
export function missingCriteriaSlices(
  view: Pick<WorkflowViewModel, "loops" | "standalone">,
): SliceCriteriaRow[] {
  return sliceCriteriaRows(view).filter(
    (row) => row.criteria !== null && !row.criteria.present,
  );
}

/**
 * 构建唯一 WorkflowViewModel。
 *
 * - slices read model 有任意 loop/cycle/slice 时以它为唯一数据源；
 * - 否则在模块内部回退 legacy `workflow.steps`；
 * - 缺失字段全部归一化为稳定默认值（false/null/0/空数组）。
 */
export function buildWorkflowViewModel(
  slicesResponse: WorkflowSlicesModelInput | WorkflowSlices | null | undefined,
  workflow: WorkflowFallbackInput | Workflow | null | undefined,
  execution?: WorkflowExecutionInput | null,
): WorkflowViewModel {
  const hasSlicesModel = Boolean(
    slicesResponse
    && ((slicesResponse.slices?.length ?? 0) > 0
      || (slicesResponse.loops?.length ?? 0) > 0
      || (slicesResponse.cycles?.length ?? 0) > 0),
  );
  const primary = hasSlicesModel
    ? viewModelFromSlices(
        slicesResponse as WorkflowSlicesModelInput,
        workflow as WorkflowFallbackInput | null | undefined,
      )
    : viewModelFromSteps(
        workflow as WorkflowFallbackInput | null | undefined,
      );
  return {
    ...primary,
    execution: buildExecutionBoard(execution, primary),
  };
}

// ---------------------------------------------------------------------------
// Execution board (canonical /cycles + /execution-slices read model)
// ---------------------------------------------------------------------------

export const EXEC_CYCLE_TERM = "迭代";
export const EXEC_SLICE_TERM = "块";

export interface WorkingSetView {
  available: boolean;
  version: number | null;
  label: string;
  tone: StatusTone;
}

export interface EvidenceView {
  available: boolean;
  status: string | null;
  label: string;
  tone: StatusTone;
}

export interface CandidateView {
  available: boolean;
  ref: string | null;
  status: string | null;
  label: string;
  tone: StatusTone;
}

export interface SubIssueCard {
  deliverables: string[];
  blockers: string[];
  hasDeliverables: boolean;
  hasBlockers: boolean;
}

export interface ExecutionSliceView {
  sliceId: string;
  stepId: string | null;
  logicalStepId: string | null;
  cycleId: string | null;
  cycleKey: string | null;
  loopItemId: string | null;
  isEntrySlice: boolean;
  status: string;
  roleSlug: string | null;
  title: string | null;
  sliceKind: string | null;
  sliceIndex: number | null;
  dependsOn: string[];
  cycleBlockedBy: string[];
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
  pendingDecisionId: string | null;
  waitingForHuman: boolean;
  waitingReason: string | null;
  waitingSince: string | null;
  cyclePhase: CyclePhase | null;
}

export interface ExecutionCycleView {
  cycleId: string;
  cycleKey: string | null;
  loopItemId: string | null;
  title: string | null;
  state: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  entrySliceId: string | null;
  entryLogicalStepId: string | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blockedBy: string[];
  splitPlanId: string | null;
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
  subIssue: SubIssueCard;
  slices: ExecutionSliceView[];
  phase: CyclePhase | null;
  pendingDecisionCount: number;
  waitingForHuman: boolean;
  waitingReason: string | null;
  waitingSince: string | null;
}

export interface ExecutionLoopView {
  loopItemId: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  cycleCount: number;
}

export type ExecutionPhase = "empty" | "published" | "running" | "done";

export const EXECUTION_PHASE_META: Record<ExecutionPhase, WorkflowStatusMeta> = {
  empty: { label: "尚无执行实例", tone: "gray" },
  published: { label: "已发布", tone: "green" },
  running: { label: "执行中", tone: "yellow" },
  done: { label: "已完成", tone: "green" },
};

export interface ExecutionBoard {
  workflowId: string;
  cycles: ExecutionCycleView[];
  standalone: ExecutionSliceView[];
  unmatched: ExecutionSliceView[];
  loops: ExecutionLoopView[];
  totalCycles: number;
  totalSlices: number;
  phase: ExecutionPhase;
  phaseLabel: string;
}

export interface WorkflowExecutionInput {
  cycles?: unknown;
  slices?: unknown;
}

function countOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** git:<sha> / artifact:<digest> 等不可变引用只展示短摘要。 */
export function shortRef(ref: string, size = 8): string {
  if (ref.length <= size * 2) return ref;
  const [prefix, value] = ref.includes(":")
    ? [ref.slice(0, ref.indexOf(":") + 1), ref.slice(ref.indexOf(":") + 1)]
    : ["", ref];
  return `${prefix}${value.slice(0, size)}…`;
}

const EVIDENCE_LABELS: Record<string, WorkflowStatusMeta> = {
  recorded: { label: "验收证据已记录", tone: "green" },
  used_for_release: { label: "证据已用于发布", tone: "green" },
  accepted_for_review: { label: "证据已受理", tone: "green" },
  submitted: { label: "证据待核验", tone: "yellow" },
  invalidated: { label: "证据已失效", tone: "red" },
  rejected: { label: "证据被驳回", tone: "red" },
};

function evidenceView(source: Record<string, unknown>): EvidenceView {
  const status = text(source.acceptance_evidence_status)
    || text(source.evidence_status);
  if (!status) {
    return {
      available: false, status: null,
      label: "暂无验收证据", tone: "gray",
    };
  }
  const meta = EVIDENCE_LABELS[status] ?? { label: status, tone: "gray" as StatusTone };
  return { available: true, status, label: meta.label, tone: meta.tone };
}

function candidateView(source: Record<string, unknown>): CandidateView {
  const ref = textOrNull(source.candidate_version_ref);
  const status = textOrNull(source.candidate_status);
  if (!ref && !status) {
    return {
      available: false, ref: null, status: null,
      label: "候选版本待登记", tone: "gray",
    };
  }
  const label = ref
    ? `候选 ${shortRef(ref)}${status ? ` · ${status}` : ""}`
    : `候选 ${status}`;
  return {
    available: true, ref, status, label,
    tone: status && /reject|invalid|fail/i.test(status) ? "red" : "green",
  };
}

function workingSetView(source: Record<string, unknown>): WorkingSetView {
  const version = countOrNull(source.working_set_version);
  const bound = Boolean(text(source.working_set_id));
  if (version !== null && version > 0) {
    return {
      available: true, version,
      label: `Working Set v${version}`, tone: "green",
    };
  }
  if (bound) {
    return {
      available: true, version: null,
      label: "Working Set 已绑定", tone: "green",
    };
  }
  return {
    available: false, version: null,
    label: "Working Set 未发布", tone: "gray",
  };
}

function subIssueCardOf(
  cycle: Record<string, unknown>,
  slices: ExecutionSliceView[],
): SubIssueCard {
  const deliverables = textList(cycle.delivers);
  const blockers = textList(cycle.blocked_by);
  if (blockers.length === 0) {
    for (const slice of slices) {
      for (const key of slice.cycleBlockedBy) {
        if (!blockers.includes(key)) blockers.push(key);
      }
    }
  }
  return {
    deliverables,
    blockers,
    hasDeliverables: deliverables.length > 0,
    hasBlockers: blockers.length > 0,
  };
}

function toExecutionSliceView(slice: ExecutionSlice): ExecutionSliceView {
  return {
    sliceId: text(slice.slice_id),
    stepId: textOrNull(slice.step_id),
    logicalStepId: textOrNull(slice.logical_step_id),
    cycleId: textOrNull(slice.cycle_id),
    cycleKey: textOrNull(slice.cycle_key),
    loopItemId: textOrNull(slice.loop_item_id),
    isEntrySlice: slice.is_entry_slice === true,
    status: text(slice.status) || "pending",
    roleSlug: textOrNull(slice.role_slug),
    title: textOrNull(slice.title),
    sliceKind: textOrNull(slice.slice_kind),
    sliceIndex: countOrNull(slice.slice_index),
    dependsOn: textList(slice.depends_on),
    cycleBlockedBy: textList(slice.cycle_blocked_by),
    workingSet: workingSetView(slice as unknown as Record<string, unknown>),
    evidence: evidenceView(slice as unknown as Record<string, unknown>),
    candidate: candidateView(slice as unknown as Record<string, unknown>),
    pendingDecisionId: null,
    waitingForHuman: false,
    waitingReason: null,
    waitingSince: null,
    cyclePhase: null,
  };
}

function toExecutionCycleView(
  cycle: ExecutionCycle,
  slices: ExecutionSliceView[],
): ExecutionCycleView {
  const raw = cycle as unknown as Record<string, unknown>;
  const serverDone = countOrNull(cycle.done_count);
  const serverSliceCount = countOrNull(cycle.slice_count);
  const doneCount = serverDone
    ?? slices.filter((slice) => isDoneStatus(slice.status)).length;
  return {
    cycleId: text(cycle.cycle_id),
    cycleKey: textOrNull(cycle.cycle_key),
    loopItemId: textOrNull(cycle.loop_item_id),
    title: textOrNull(cycle.title),
    state: text(cycle.state) || "published",
    status: text(cycle.status) || "pending",
    sliceCount: serverSliceCount ?? slices.length,
    doneCount,
    entrySliceId: textOrNull(cycle.entry_slice_id),
    entryLogicalStepId: textOrNull(cycle.entry_logical_step_id),
    delivers: textList(cycle.delivers),
    acceptance: textList(cycle.acceptance),
    entry: textList(cycle.entry),
    blockedBy: textList(cycle.blocked_by),
    splitPlanId: textOrNull(cycle.split_plan_id),
    workingSet: workingSetView(raw),
    evidence: evidenceView(raw),
    candidate: candidateView(raw),
    subIssue: subIssueCardOf(raw, slices),
    slices,
    phase: null,
    pendingDecisionCount: 0,
    waitingForHuman: false,
    waitingReason: null,
    waitingSince: null,
  };
}

function executionSummary(
  data: Record<string, unknown>,
): ExecutionSummary | undefined {
  if (!isRecord(data.summary)) return undefined;
  return {
    done_count: numberOr(data.summary.done_count, 0),
    total_count: numberOr(data.summary.total_count, 0),
    aggregate_status: text(data.summary.aggregate_status) || "pending",
  };
}

function parseExecutionCycles(payload: unknown): ExecutionCyclesResponse {
  const data = isRecord(payload) ? payload : {};
  const cycles = (Array.isArray(data.cycles) ? data.cycles : [])
    .filter(isRecord) as unknown as ExecutionCycle[];
  const loops = (Array.isArray(data.loops) ? data.loops : [])
    .filter(isRecord) as unknown as ExecutionCyclesResponse["loops"];
  return {
    workflow_id: text(data.workflow_id),
    cycles,
    loops,
    summary: executionSummary(data),
    total: numberOr(data.total, 0) || cycles.length,
    limit: countOrNull(data.limit),
    offset: numberOr(data.offset, 0),
  };
}

function parseExecutionSlices(payload: unknown): ExecutionSlicesResponse {
  const data = isRecord(payload) ? payload : {};
  const slices = (Array.isArray(data.slices) ? data.slices : [])
    .filter(isRecord) as unknown as ExecutionSlice[];
  return {
    workflow_id: text(data.workflow_id),
    slices,
    summary: executionSummary(data),
    total: numberOr(data.total, 0) || slices.length,
    limit: countOrNull(data.limit),
    offset: numberOr(data.offset, 0),
  };
}

function isActiveStatus(status: string): boolean {
  return status === "running" || status === "submitted"
    || status === "rejected" || status === "failed";
}

function computeExecutionPhase(
  totalCycles: number,
  totalSlices: number,
  slices: ExecutionSliceView[],
): ExecutionPhase {
  if (totalCycles === 0 && totalSlices === 0) return "empty";
  const aggregate = aggregateWorkflowStatus(slices.map((slice) => slice.status));
  if (slices.some((slice) => isActiveStatus(slice.status))
    || isActiveStatus(aggregate)) {
    return "running";
  }
  if (slices.length > 0 && slices.every((slice) => isDoneStatus(slice.status))) {
    return "done";
  }
  return "published";
}

function computeExecutionPhaseFromSummary(
  summary: ExecutionSummary,
): ExecutionPhase {
  if (summary.total_count === 0) return "empty";
  if (summary.done_count >= summary.total_count) return "done";
  if (isActiveStatus(summary.aggregate_status)) return "running";
  return "published";
}

function cycleLookup(
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
) {
  const byLoopKey = new Map<string, WorkflowViewModelCycle>();
  const byKey = new Map<string, WorkflowViewModelCycle>();
  for (const cycle of primary.cycles) {
    byLoopKey.set(`${text(cycle.loop_id)}::${cycle.cycle_key}`, cycle);
    if (!byKey.has(cycle.cycle_key)) byKey.set(cycle.cycle_key, cycle);
  }
  const find = (
    loopItemId: string | null | undefined,
    cycleKey: string | null | undefined,
  ): WorkflowViewModelCycle | null => {
    const key = text(cycleKey);
    return byLoopKey.get(`${text(loopItemId)}::${key}`)
      ?? (key ? byKey.get(key) ?? null : null);
  };
  const sliceById = new Map<string, WorkflowViewModelSlice>();
  for (const slice of primary.slices) {
    sliceById.set(slice.step_id, slice);
    sliceById.set(slice.slice_id, slice);
  }
  return { find, sliceById };
}

function enrichExecutionBoard(
  board: ExecutionBoard,
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
): ExecutionBoard {
  const { find, sliceById } = cycleLookup(primary);
  const enrichSlice = (
    slice: ExecutionSliceView,
    fallbackCycle?: WorkflowViewModelCycle | null,
  ): ExecutionSliceView => {
    const primarySlice = sliceById.get(slice.sliceId)
      ?? (slice.stepId ? sliceById.get(slice.stepId) : undefined);
    const primaryCycle = find(slice.loopItemId, slice.cycleKey)
      ?? fallbackCycle
      ?? (primarySlice ? find(primarySlice.loop_id, primarySlice.cycle_key) : null);
    const waitSource = primarySlice ?? primaryCycle;
    return {
      ...slice,
      pendingDecisionId: primarySlice?.pending_decision_id ?? null,
      waitingForHuman: waitSource?.waiting_for_human ?? false,
      waitingReason: waitSource?.waiting_reason ?? null,
      waitingSince: waitSource?.waiting_since ?? null,
      cyclePhase: primaryCycle?.phase ?? null,
    };
  };
  const cycles = board.cycles.map((cycle) => {
    const primaryCycle = find(cycle.loopItemId, cycle.cycleKey);
    return {
      ...cycle,
      phase: primaryCycle?.phase ?? null,
      pendingDecisionCount: primaryCycle?.pending_decision_count ?? 0,
      waitingForHuman: primaryCycle?.waiting_for_human ?? false,
      waitingReason: primaryCycle?.waiting_reason ?? null,
      waitingSince: primaryCycle?.waiting_since ?? null,
      slices: cycle.slices.map((slice) => enrichSlice(slice, primaryCycle)),
    };
  });
  return {
    ...board,
    cycles,
    standalone: board.standalone.map((slice) => enrichSlice(slice)),
    unmatched: board.unmatched.map((slice) => enrichSlice(slice)),
  };
}

function buildExecutionBoard(
  input: WorkflowExecutionInput | null | undefined,
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
): ExecutionBoard {
  const cyclesResponse = input?.cycles == null
    ? null : parseExecutionCycles(input.cycles);
  const slicesResponse = input?.slices == null
    ? null : parseExecutionSlices(input.slices);
  const cyclesRaw = cyclesResponse?.cycles ?? [];
  const slicesRaw = slicesResponse?.slices ?? [];
  const slices = slicesRaw.map(toExecutionSliceView);

  const byCycle = new Map<string, ExecutionSliceView[]>();
  for (const slice of slices) {
    if (!slice.cycleId) continue;
    const list = byCycle.get(slice.cycleId);
    if (list) list.push(slice);
    else byCycle.set(slice.cycleId, [slice]);
  }
  const cycles = cyclesRaw.map((cycle) => {
    const cycleId = text(cycle.cycle_id);
    return toExecutionCycleView(cycle, byCycle.get(cycleId) ?? []);
  });
  const known = new Set(cycles.map((cycle) => cycle.cycleId));
  const standalone: ExecutionSliceView[] = [];
  const unmatched: ExecutionSliceView[] = [];
  for (const slice of slices) {
    if (!slice.cycleId) standalone.push(slice);
    else if (!known.has(slice.cycleId)) unmatched.push(slice);
  }
  const loops: ExecutionLoopView[] = (cyclesResponse?.loops ?? []).map((loop) => ({
    loopItemId: text(loop.loop_item_id),
    status: text(loop.status) || "pending",
    sliceCount: numberOr(loop.slice_count, 0),
    doneCount: numberOr(loop.done_count, 0),
    cycleCount: numberOr(loop.cycle_count, 0),
  }));
  const summary = slicesResponse?.summary ?? cyclesResponse?.summary;
  const totalSlices = summary?.total_count ?? slices.length;
  const phase = summary
    ? computeExecutionPhaseFromSummary(summary)
    : computeExecutionPhase(cycles.length, totalSlices, slices);
  return enrichExecutionBoard({
    workflowId: text(cyclesResponse?.workflow_id)
      || text(slicesResponse?.workflow_id),
    cycles,
    standalone,
    unmatched,
    loops,
    totalCycles: cycles.length,
    totalSlices,
    phase,
    phaseLabel: EXECUTION_PHASE_META[phase].label,
  }, primary);
}

/** 入口 Slice 徽标：优先用 cycle 声明的 entry_slice_id，退回 Slice 标记。 */
export function isEntrySlice(
  cycle: ExecutionCycleView,
  slice: ExecutionSliceView,
): boolean {
  if (slice.isEntrySlice) return true;
  return Boolean(cycle.entrySliceId && cycle.entrySliceId === slice.sliceId);
}

/** 入口 Slice 的显示名：logical_step_id 优先，其次 slice_id。 */
export function entrySliceLabel(cycle: ExecutionCycleView): string {
  if (cycle.entryLogicalStepId) return cycle.entryLogicalStepId;
  if (cycle.entrySliceId) return shortRef(cycle.entrySliceId, 10);
  return "未声明";
}

/** Cycle 卡标题：cycle_key + title，身份另在 mono 中显示。 */
export function cycleCardTitle(cycle: ExecutionCycleView): string {
  const key = cycle.cycleKey || shortRef(cycle.cycleId, 10);
  return cycle.title && cycle.title !== cycle.cycleKey
    ? `${key} · ${cycle.title}`
    : key;
}

/** Slice 卡标题：logical_step_id 优先，其次 slice_id。 */
export function sliceCardTitle(slice: ExecutionSliceView): string {
  return slice.logicalStepId || slice.title || shortRef(slice.sliceId, 12);
}

export function sliceProgress(cycle: ExecutionCycleView): string {
  return `${cycle.doneCount}/${cycle.sliceCount} ${EXEC_SLICE_TERM}`;
}
