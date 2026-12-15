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
import type { Workflow } from "./api/client";
import type { WorkflowSlices } from "./api/workflows";
import type { StatusTone } from "./roleStatus";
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
}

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
): WorkflowViewModelSlice {
  const stepId = text(raw.step_id) || text(raw.slice_id);
  const loopId = textOrNull(raw.loop_item_id ?? raw.loop_id);
  const status = text(raw.status) || "pending";
  const sliceKind = sliceKindOf({ slice_kind: raw.slice_kind, loop_id: loopId });
  return {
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
    ...normalizeWait(raw),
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
  return {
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
  };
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
  return {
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
  };
}

function viewModelFromSlices(
  input: WorkflowSlicesModelInput,
  workflow: WorkflowFallbackInput | null | undefined,
): WorkflowViewModel {
  const slices = (Array.isArray(input.slices) ? input.slices : [])
    .filter((slice) => Boolean(slice) && typeof slice === "object")
    .map(toSliceFromSlicesInput);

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

  return {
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
    standalone: slices.filter((slice) => !slice.loop_id),
    ...mergeWait(slices, input),
  };
}

function isLoopHeader(step: WorkflowStepInput): boolean {
  return step.slice_kind === "loop_header";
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
  return {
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
  };
}

function viewModelFromSteps(
  workflow: WorkflowFallbackInput | null | undefined,
): WorkflowViewModel {
  const rawSteps = Array.isArray(workflow?.steps) ? workflow.steps : [];
  const steps = rawSteps.filter(
    (step): step is WorkflowStepInput => (
      Boolean(step) && typeof step === "object"
      && typeof (step as WorkflowStepInput).step_id === "string"
    ),
  );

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
      return {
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
      };
    })
    .sort((a, b) => a.depth - b.depth);

  const standalone = steps
    .filter((step) => !isDynamicStep(step) && !isLoopHeader(step))
    .map(toStepSlice);

  const cycles = loops.flatMap((loop) => loop.cycles);
  const allSlices = loops.flatMap((loop) => loop.slices).concat(standalone);
  const status = text(workflow?.aggregate_status)
    || aggregateWorkflowStatus(allSlices.map((slice) => slice.status));

  return {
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
  };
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
): WorkflowViewModel {
  const hasSlicesModel = Boolean(
    slicesResponse
    && ((slicesResponse.slices?.length ?? 0) > 0
      || (slicesResponse.loops?.length ?? 0) > 0
      || (slicesResponse.cycles?.length ?? 0) > 0),
  );
  if (hasSlicesModel) {
    return viewModelFromSlices(
      slicesResponse as WorkflowSlicesModelInput,
      workflow as WorkflowFallbackInput | null | undefined,
    );
  }
  return viewModelFromSteps(
    workflow as WorkflowFallbackInput | null | undefined,
  );
}
