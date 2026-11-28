/**
 * Slice/cycle/loop 读模型选择器（issue #23）。
 *
 * 术语：slice = 一个块（workflow_steps 行）；cycle = 同一 slice_key 的一组块；
 * loop = 多个 cycle 的聚合。这里只做纯数据归一化与聚合，方便 UI 与 Vitest
 * 独立验证，不依赖 React。
 */

export const LOOP_TERM = "循环";
export const CYCLE_TERM = "迭代";
export const SLICE_TERM = "块";

export type SliceKind = "plain" | "loop_body" | "loop_header";

export interface SliceView {
  step_id: string;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  /** 旧字段：读模型重解释为 cycle；仅作兼容回退。 */
  slice_key?: string | null;
  loop_id?: string | null;
  loop_header_id?: string | null;
  body_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: SliceKind | string | null;
  slice_index?: number | null;
  status?: string | null;
  run_id?: string | null;
  context_key?: string | null;
  pending_decision_id?: string | null;
  updated_at?: string | null;
}

export interface CycleView {
  cycle_key: string;
  title: string | null;
  loop_id: string | null;
  status: string;
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  slices: SliceView[];
}

export interface LoopView {
  loop_id: string;
  status: string;
  cycles: string[];
  body: string[];
  concurrency: "serial" | "parallel";
  slice_count: number;
  done_count: number;
  pending_decision_count: number;
  slices: SliceView[];
}

export interface SlicesResponse {
  workflow_id: string;
  task_id: string;
  loops: LoopView[];
  cycles: CycleView[];
  slices: SliceView[];
}

const DONE_STATUSES = new Set(["approved", "skipped"]);
const PRIORITY = ["failed", "rejected", "running", "submitted"] as const;
const KINDS = new Set<SliceKind>(["plain", "loop_body", "loop_header"]);

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isSliceRecord(value: unknown): value is Record<string, unknown> & { step_id: string } {
  return isRecord(value) && typeof value.step_id === "string";
}

export function isSliceDone(status: unknown): boolean {
  return DONE_STATUSES.has(text(status));
}

export function sliceCycleKey(slice: Pick<SliceView, "step_id" | "cycle_key" | "slice_key">): string {
  return text(slice.cycle_key) || text(slice.slice_key) || slice.step_id;
}

export function sliceBodyStepId(slice: Pick<SliceView, "step_id" | "body_step_id">): string {
  return text(slice.body_step_id) || slice.step_id;
}

export function sliceKindOf(slice: Pick<SliceView, "loop_id" | "slice_kind">): SliceKind {
  const kind = text(slice.slice_kind);
  if (KINDS.has(kind as SliceKind)) return kind as SliceKind;
  return text(slice.loop_id) ? "loop_body" : "plain";
}

/** cycle/loop 状态聚合：失败/驳回/进行中/待审核优先于“全部完成”。 */
export function aggregateSliceStatus(statuses: unknown[]): string {
  const values = statuses.map((s) => text(s) || "pending");
  for (const wanted of PRIORITY) {
    if (values.includes(wanted)) return wanted;
  }
  if (values.length > 0 && values.every((s) => DONE_STATUSES.has(s))) return "approved";
  return "pending";
}

function countDone(slices: SliceView[]): number {
  return slices.filter((s) => isSliceDone(s.status)).length;
}

function countPendingDecisions(slices: SliceView[]): number {
  return slices.filter((s) => text(s.pending_decision_id)).length;
}

export function groupSlicesByCycle(slices: SliceView[]): CycleView[] {
  const order: string[] = [];
  const groups = new Map<string, SliceView[]>();
  for (const slice of slices) {
    const key = sliceCycleKey(slice);
    const list = groups.get(key);
    if (list) list.push(slice);
    else {
      groups.set(key, [slice]);
      order.push(key);
    }
  }
  return order.map((key) => {
    const items = groups.get(key) ?? [];
    return {
      cycle_key: key,
      title: items.map((s) => text(s.title)).find(Boolean) ?? null,
      loop_id: items.map((s) => text(s.loop_id)).find(Boolean) ?? null,
      status: aggregateSliceStatus(items.map((s) => s.status)),
      slice_count: items.length,
      done_count: countDone(items),
      pending_decision_count: countPendingDecisions(items),
      slices: items,
    };
  });
}

export function groupSlicesByLoop(slices: SliceView[]): LoopView[] {
  const order: string[] = [];
  const groups = new Map<string, SliceView[]>();
  for (const slice of slices) {
    const key = text(slice.loop_id);
    if (!key) continue;
    const list = groups.get(key);
    if (list) list.push(slice);
    else {
      groups.set(key, [slice]);
      order.push(key);
    }
  }
  return order.map((loopId) => {
    const items = groups.get(loopId) ?? [];
    const cycles: string[] = [];
    const body: string[] = [];
    for (const slice of items) {
      const cycleKey = sliceCycleKey(slice);
      if (!cycles.includes(cycleKey)) cycles.push(cycleKey);
      const bodyStepId = sliceBodyStepId(slice);
      if (!body.includes(bodyStepId)) body.push(bodyStepId);
    }
    return {
      loop_id: loopId,
      status: aggregateSliceStatus(items.map((s) => s.status)),
      cycles,
      body,
      concurrency: "serial",
      slice_count: items.length,
      done_count: countDone(items),
      pending_decision_count: countPendingDecisions(items),
      slices: items,
    };
  });
}

/** 宽容解析后端读模型：旧版/部分负载不应让工作流页崩溃。 */
export function parseSlicesResponse(payload: unknown): SlicesResponse {
  const data = isRecord(payload) ? payload : {};
  const rawSlices = Array.isArray(data.slices) ? data.slices : [];
  const slices = rawSlices.filter(isSliceRecord) as unknown as SliceView[];
  return {
    workflow_id: text(data.workflow_id),
    task_id: text(data.task_id),
    loops: (Array.isArray(data.loops) ? data.loops.filter(isRecord) : []) as unknown as LoopView[],
    cycles: (Array.isArray(data.cycles) ? data.cycles.filter(isRecord) : []) as unknown as CycleView[],
    slices,
  };
}

/** cycle 分组标题：有标题时保留人类可读名称，否则用序号。 */
export function cycleGroupLabel(index: number, title?: string | null): string {
  const name = text(title);
  return name ? `${index + 1}. ${name}` : `${CYCLE_TERM} ${index + 1}`;
}

/** slice 块进度文案，例如 “2/3 块”。 */
export function sliceBlockLabel(
  cycle: Pick<CycleView, "done_count" | "slice_count">,
): string {
  return `${cycle.done_count}/${cycle.slice_count} ${SLICE_TERM}`;
}
