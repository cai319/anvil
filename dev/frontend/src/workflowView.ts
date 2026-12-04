/**
 * 工作流视图模型适配器（issue #88）。
 *
 * 直接消费 ``GET /workflows/{wid}/slices`` 的只读模型，把 loops → cycles →
 * slices 组装成嵌套视图，并暴露后端声明的并发方式（serial/parallel）。
 * 旧响应（读模型为空）回退到 ``workflow.steps`` 的前端分组，保证升级期间
 * 工作流页仍可渲染。
 *
 * 纯函数，不依赖 React；由 Vitest 直接覆盖。
 */
import type { Workflow, WorkflowStep } from "./api/client";
import {
  aggregateSliceStatus,
  isSliceDone,
  sliceKindOf,
  type SliceKind,
} from "./sliceModel";
import { isDynamicStep, isLoopHeader, summarizeLoops } from "./workflowGroups";

/** slice 首轮结构化 comment 里细化出的准则（缺失/非法带非阻断 warning）。 */
interface SliceCriteriaView {
  present: boolean;
  entry: string[];
  acceptance: string[];
  invalid: boolean;
  warning: string | null;
}

interface WorkflowViewSlice {
  step_id: string;
  title: string | null;
  role_slug: string | null;
  cycle_key: string;
  loop_id: string | null;
  body_step_id: string | null;
  slice_kind: SliceKind;
  slice_index: number;
  status: string;
  pending_decision_id: string | null;
  /** T16：该 slice 自己细化后的准则；平铺步骤为空。 */
  criteria: SliceCriteriaView | null;
}

export type LoopKind =
  | "delivery"
  | "verification"
  | "integration"
  | "refactor";

const LOOP_KINDS = new Set<LoopKind>([
  "delivery", "verification", "integration", "refactor",
]);

const LOOP_KIND_LABELS: Record<LoopKind, string> = {
  delivery: "交付",
  verification: "验证",
  integration: "集成",
  refactor: "重构",
};

/** 归一化后端 loop.kind；旧 workflow 没有该字段时返回 null。 */
function loopKindOf(value: unknown): LoopKind | null {
  const kind = text(value);
  return LOOP_KINDS.has(kind as LoopKind) ? (kind as LoopKind) : null;
}

/** 循环类型的中文短标签；未知/缺失返回空串（UI 不渲染）。 */
export function loopKindLabel(kind: unknown): string {
  const value = text(kind) as LoopKind;
  return LOOP_KINDS.has(value) ? LOOP_KIND_LABELS[value] : "";
}

/** refactor loop 的 cycle 阶段：expand → migrate → contract。 */
type CyclePhase = "expand" | "migrate" | "contract";

const CYCLE_PHASES = new Set<CyclePhase>(["expand", "migrate", "contract"]);

/** 归一化 cycle.phase；缺失或非 refactor 值时返回 null。 */
export function cyclePhaseOf(value: unknown): CyclePhase | null {
  const phase = text(value);
  return CYCLE_PHASES.has(phase as CyclePhase) ? (phase as CyclePhase) : null;
}

interface WorkflowViewCycle {
  cycle_key: string;
  title: string | null;
  loop_id: string | null;
  status: string;
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  /** 审批/读模型：cycle 交付物与验收（schema_version=2）。 */
  delivers?: string[];
  acceptance?: string[];
  /** T15/T16：cycle 入口准则，与 slice 细化准则一起展示。 */
  entry?: string[];
  /** cycle 间阻塞关系（T14）：同 loop 内更早的 cycle key。 */
  blocked_by?: string[];
  /** refactor 阶段；非重构 loop 为 null。 */
  phase: CyclePhase | null;
  slices: WorkflowViewSlice[];
}

interface WorkflowViewLoop {
  loop_id: string;
  kind: LoopKind | null;
  parent_loop_id: string | null;
  depth: number;
  status: string;
  body: string[];
  concurrency: "serial" | "parallel";
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  cycles: WorkflowViewCycle[];
  slices: WorkflowViewSlice[];
}

export interface WorkflowView {
  workflow_id: string;
  task_id: string;
  loops: WorkflowViewLoop[];
  /** 不属于任何 loop 的平铺 slice。 */
  standalone: WorkflowViewSlice[];
  /** 数据来源：slices 读模型，或旧版 workflow.steps 回退。 */
  source: "slices" | "steps";
}

/**
 * 循环视图的 canonical 标识。
 *
 * slices 读模型暴露的 `loop_id` 实际是 loop 身份（读模型回退时是可读
 * step id）；需要提交给后端时统一通过此访问器读取，避免新代码直接使用
 * 旧字段名。
 */
export function loopItemIdOf(loop: Pick<WorkflowViewLoop, "loop_id">): string {
  return loop.loop_id;
}

export function concurrencyLabel(value: WorkflowViewLoop["concurrency"]): string {
  return value === "parallel" ? "并行" : "串行";
}

interface LoopConcurrencyEntry {
  loop_id: string;
  concurrency: WorkflowViewLoop["concurrency"];
  label: string;
  parallel: boolean;
}

/** 工作流页用：逐 loop 暴露后端声明的并发方式（并行 cycle 可同时推进）。 */
export function loopConcurrencyEntries(view: WorkflowView): LoopConcurrencyEntry[] {
  return view.loops.map((loop) => ({
    loop_id: loop.loop_id,
    concurrency: loop.concurrency,
    label: concurrencyLabel(loop.concurrency),
    parallel: loop.concurrency === "parallel",
  }));
}

/** 读模型入参：字段放宽，兼容旧版/部分负载。 */
interface WorkflowSlicesSliceInput {
  step_id: string;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  loop_id?: string | null;
  loop_item_id?: string | null;
  loop_header_id?: string | null;
  body_step_id?: string | null;
  logical_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: string | null;
  slice_index?: number | null;
  status?: string | null;
  pending_decision_id?: string | null;
  cycle_spec?: Record<string, unknown> | null;
  criteria?: {
    present?: boolean;
    entry?: string[] | null;
    acceptance?: string[] | null;
    invalid?: boolean;
    warning?: string | null;
  } | null;
}

interface WorkflowSlicesCycleInput {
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
}

interface WorkflowSlicesLoopInput {
  loop_id?: string | null;
  loop_item_id?: string | null;
  kind?: string | null;
  parent_loop_id?: string | null;
  depth?: number;
  status?: string | null;
  cycles?: string[] | null;
  body?: string[] | null;
  concurrency?: string | null;
  slice_count?: number | null;
  done_count?: number | null;
  pending_decision_count?: number | null;
}

interface WorkflowSlicesInput {
  workflow_id?: string | null;
  task_id?: string | null;
  loops?: ReadonlyArray<WorkflowSlicesLoopInput> | null;
  cycles?: ReadonlyArray<WorkflowSlicesCycleInput> | null;
  slices?: ReadonlyArray<WorkflowSlicesSliceInput> | null;
}

type WorkflowFallback = Pick<Workflow, "id"> & {
  task_id?: string | null;
  steps?: WorkflowStep[] | null;
};

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function textOrNull(value: unknown): string | null {
  const out = text(value);
  return out || null;
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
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

function cycleIdentity(loopId: string | null | undefined, cycleKey: string): string {
  return `${text(loopId)}::${cycleKey}`;
}

function toViewSlice(slice: WorkflowSlicesSliceInput): WorkflowViewSlice {
  return {
    step_id: text(slice.step_id),
    title: textOrNull(slice.title),
    role_slug: textOrNull(slice.role_slug),
    cycle_key: text(slice.cycle_key) || text(slice.step_id),
    loop_id: textOrNull(slice.loop_item_id ?? slice.loop_id),
    body_step_id: textOrNull(slice.logical_step_id ?? slice.body_step_id),
    slice_kind: sliceKindOf(slice),
    slice_index: count(slice.slice_index),
    status: text(slice.status) || "pending",
    pending_decision_id: textOrNull(slice.pending_decision_id),
    criteria: criteriaOf(slice.criteria),
  };
}

function doneCount(slices: WorkflowViewSlice[]): number {
  return slices.filter((s) => isSliceDone(s.status)).length;
}

function pendingDecisionCount(slices: WorkflowViewSlice[]): number {
  return slices.filter((s) => Boolean(s.pending_decision_id)).length;
}

function lastSegment(stepId: string): string {
  const parts = stepId.split(".");
  return parts[parts.length - 1] || stepId;
}

function toViewStepSlice(step: WorkflowStep): WorkflowViewSlice {
  return {
    step_id: step.step_id,
    title: textOrNull(step.title),
    role_slug: textOrNull(step.role_slug),
    cycle_key: text(step.cycle_key) || step.step_id,
    loop_id: textOrNull(step.loop_item_id),
    body_step_id: textOrNull(step.logical_step_id),
    slice_kind: sliceKindOf(step),
    slice_index: count(step.slice_index),
    status: text(step.status) || "pending",
    pending_decision_id: null,
    criteria: null,
  };
}

function viewFromSteps(workflow: WorkflowFallback): WorkflowView {
  const steps = workflow.steps ?? [];
  const loops: WorkflowViewLoop[] = summarizeLoops(steps).map((summary) => {
    const cycles: WorkflowViewCycle[] = summary.groups.map((group) => {
      const cycleSlices = group.steps.map(toViewStepSlice);
      return {
        cycle_key: group.sliceKey || group.key,
        title: group.title || null,
        loop_id: summary.sourceStepId,
        status: group.status,
        slice_count: group.total,
        done_count: group.done,
        pending_decision_count: pendingDecisionCount(cycleSlices),
        phase: null,
        slices: cycleSlices,
      };
    });
    const loopSlices = cycles.flatMap((cycle) => cycle.slices);
    const body: string[] = [];
    for (const slice of loopSlices) {
      const bodyStep = slice.body_step_id || lastSegment(slice.step_id);
      if (bodyStep && !body.includes(bodyStep)) body.push(bodyStep);
    }
    return {
      loop_id: summary.sourceStepId,
      kind: null,
      parent_loop_id: summary.parentSourceStepId,
      depth: summary.depth,
      status: summary.status,
      body,
      concurrency: "serial",
      slice_count: summary.totalSteps,
      done_count: summary.doneSteps,
      pending_decision_count: pendingDecisionCount(loopSlices),
      cycles,
      slices: loopSlices,
    };
  });
  const standalone = steps
    .filter((step) => !isDynamicStep(step) && !isLoopHeader(step))
    .map(toViewStepSlice);
  return {
    workflow_id: workflow.id,
    task_id: text(workflow.task_id),
    loops,
    standalone,
    source: "steps",
  };
}

function viewFromSlices(
  input: WorkflowSlicesInput,
  workflow: WorkflowFallback,
): WorkflowView {
  const slices = (input.slices ?? []).map(toViewSlice);
  const byCycle = new Map<string, WorkflowViewSlice[]>();
  for (const slice of slices) {
    const key = cycleIdentity(slice.loop_id, slice.cycle_key);
    const list = byCycle.get(key);
    if (list) list.push(slice);
    else byCycle.set(key, [slice]);
  }

  const cycles: WorkflowViewCycle[] = (input.cycles ?? []).map((cycle) => {
    const cycleKey = text(cycle.cycle_key);
    const loopId = textOrNull(cycle.loop_item_id ?? cycle.loop_id);
    const cycleSlices = byCycle.get(cycleIdentity(loopId, cycleKey)) ?? [];
    return {
      cycle_key: cycleKey,
      title: textOrNull(cycle.title),
      loop_id: loopId,
      status: text(cycle.status) || aggregateSliceStatus(cycleSlices.map((s) => s.status)),
      slice_count: count(cycle.slice_count) || cycleSlices.length,
      done_count: count(cycle.done_count) || doneCount(cycleSlices),
      pending_decision_count: count(cycle.pending_decision_count)
        || pendingDecisionCount(cycleSlices),
      delivers: (cycle.delivers ?? []).map(text).filter(Boolean),
      acceptance: (cycle.acceptance ?? []).map(text).filter(Boolean),
      entry: (cycle.entry ?? []).map(text).filter(Boolean),
      blocked_by: (cycle.blocked_by ?? []).map(text).filter(Boolean),
      phase: cyclePhaseOf(cycle.phase),
      slices: cycleSlices,
    };
  });

  const loops: WorkflowViewLoop[] = (input.loops ?? []).map((loop) => {
    const loopId = text(loop.loop_item_id ?? loop.loop_id);
    const loopCycleKeys = (loop.cycles ?? []).map(text);
    const loopCycles = cycles.filter((cycle) => {
      if (cycle.loop_id) return cycle.loop_id === loopId;
      return loopCycleKeys.includes(cycle.cycle_key);
    });
    const loopSlices = slices.filter((slice) => slice.loop_id === loopId);
    return {
      loop_id: loopId,
      kind: loopKindOf(loop.kind),
      parent_loop_id: textOrNull(loop.parent_loop_id),
      depth: count(loop.depth),
      status: text(loop.status) || aggregateSliceStatus(loopSlices.map((s) => s.status)),
      body: (loop.body ?? []).map(text).filter(Boolean),
      concurrency: text(loop.concurrency) === "parallel" ? "parallel" : "serial",
      slice_count: count(loop.slice_count) || loopSlices.length,
      done_count: count(loop.done_count) || doneCount(loopSlices),
      pending_decision_count: count(loop.pending_decision_count)
        || pendingDecisionCount(loopSlices),
      cycles: loopCycles,
      slices: loopSlices,
    };
  });

  return {
    workflow_id: text(input.workflow_id) || workflow.id,
    task_id: text(input.task_id) || text(workflow.task_id),
    loops,
    standalone: slices.filter((slice) => !slice.loop_id),
    source: "slices",
  };
}

export function toWorkflowView(
  slicesResponse: WorkflowSlicesInput | null | undefined,
  workflow: WorkflowFallback,
): WorkflowView {
  const hasSlicesModel = Boolean(
    slicesResponse
    && ((slicesResponse.slices?.length ?? 0) > 0
      || (slicesResponse.loops?.length ?? 0) > 0
      || (slicesResponse.cycles?.length ?? 0) > 0),
  );
  if (hasSlicesModel) {
    return viewFromSlices(slicesResponse as WorkflowSlicesInput, workflow);
  }
  return viewFromSteps(workflow);
}

/** 看板用：把每个 slice 的细化准则与所属 cycle 要求并排成一行。 */
interface SliceCriteriaRow {
  cycle_key: string;
  cycle_title: string | null;
  cycle_entry: string[];
  cycle_acceptance: string[];
  slice_step_id: string;
  slice_title: string | null;
  slice_role: string | null;
  criteria: SliceCriteriaView | null;
}

export function sliceCriteriaRows(view: WorkflowView): SliceCriteriaRow[] {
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
export function missingCriteriaSlices(view: WorkflowView): SliceCriteriaRow[] {
  return sliceCriteriaRows(view).filter(
    (row) => row.criteria !== null && !row.criteria.present,
  );
}
