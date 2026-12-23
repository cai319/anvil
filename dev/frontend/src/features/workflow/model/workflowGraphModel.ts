import type { TaskChild } from "../../../app/api";
import { childState } from "../../tasks/components/ChildTaskCard";
import type { StatusTone } from "../../../shared/domain/roleStatus";
import type { ReworkEdgeGeometry } from "./workflowGraphLayout";
import { layoutReworkEdges } from "./workflowGraphLayout";
import type {
  WorkflowViewModel,
  WorkflowViewModelLoop,
  WorkflowViewModelSlice,
} from "./workflowViewModel";

export const NODE_W = 240;
// Keep layout and edge anchors aligned with three title lines, role and
// remediation text. Loops additionally show attention, blockers and progress.
export const NODE_H = 140;
export const LOOP_NODE_H = 164;
export const GAP_X = 64;
export const GAP_Y = 24;
export const PAD_X = 32;
export const PAD_TOP = 88;
export const PAD_BOTTOM = 32;
const NODE_TITLE_MAX = 56;

export const CHIP_W = 188;
export const CHIP_H = 40;
export const CHIP_GAP_X = 10;
export const CHIP_GAP_Y = 8;
export const LANE_GAP = 36;
export const LANE_TITLE_H = 22;

const CHILD_TONE: Record<string, StatusTone> = {
  done: "green",
  closed: "gray",
  in_review: "yellow",
  in_progress: "orange",
  todo: "gray",
};

export type DelegationChip = {
  child: TaskChild;
  x: number;
  y: number;
  /** 父步骤对应的可视化节点；null = 无父步骤或父步骤不在当前执行里。 */
  parentVisualId: string | null;
  tone: StatusTone;
  stateLabel: string;
};

export type VisualNode =
  | { id: string; kind: "step"; slice: WorkflowViewModelSlice; deps: string[] }
  | { id: string; kind: "loop"; loop: WorkflowViewModelLoop; deps: string[] };

export function nodeHeight(node: VisualNode): number {
  if (node.kind === "step") return NODE_H;
  const { loop } = node;
  return loop.attention_cycles?.length > 1 || loop.blocked_predecessors?.length
    || loop.pending_decision_count || loop.rework_in_progress_count || loop.remediations?.length
    ? LOOP_NODE_H : NODE_H;
}

export function fitNodeTitle(title: string): string {
  const chars = Array.from(title);
  return chars.length > NODE_TITLE_MAX
    ? `${chars.slice(0, NODE_TITLE_MAX).join("")}…`
    : title;
}

export function nodeTitleClass(title: string): string {
  const length = Array.from(title).length;
  if (length > 46) return "is-compact";
  if (length > 34) return "is-medium";
  return "";
}

export function visualIdMap(viewModel: WorkflowViewModel): Map<string, string> {
  const map = new Map<string, string>();
  for (const loop of viewModel.loops) {
    map.set(loop.loop_item_id, `loop:${loop.loop_item_id}`);
  }
  for (const slice of viewModel.slices) {
    if (slice.slice_kind === "loop_header") {
      map.set(slice.step_id, `loop:${slice.loop_item_id ?? slice.step_id}`);
    } else if (slice.loop_item_id) {
      map.set(slice.step_id, `loop:${slice.loop_item_id}`);
    } else {
      map.set(slice.step_id, `step:${slice.step_id}`);
    }
  }
  return map;
}

/** 把 ViewModel 的静态步骤与循环折叠成图谱节点。 */
export function buildVisualModel(viewModel: WorkflowViewModel): VisualNode[] {
  const visualIds = visualIdMap(viewModel);
  const visualId = (stepId: string): string => (
    visualIds.get(stepId) ?? `step:${stepId}`
  );

  const nodes: VisualNode[] = [];
  for (const slice of viewModel.standalone) {
    if (slice.slice_kind === "loop_header") continue;
    const id = `step:${slice.step_id}`;
    const deps = [...new Set(
      (slice.step?.depends_on ?? []).map(visualId),
    )].filter((dep) => dep !== id);
    nodes.push({ id, kind: "step", slice, deps });
  }
  for (const loop of viewModel.loops) {
    nodes.push({
      id: `loop:${loop.loop_item_id}`,
      kind: "loop",
      loop,
      deps: [...new Set(loop.graph_deps)],
    });
  }
  return nodes;
}

export function computeLayers(nodes: VisualNode[]): Map<string, number> {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const layers = new Map<string, number>();
  const visiting = new Set<string>();
  const layerOf = (id: string): number => {
    if (layers.has(id)) return layers.get(id)!;
    if (visiting.has(id)) return 0; // 环保护
    visiting.add(id);
    const deps = (byId.get(id)?.deps ?? []).filter((dep) => byId.has(dep));
    const value = deps.length ? Math.max(...deps.map((dep) => layerOf(dep) + 1)) : 0;
    visiting.delete(id);
    layers.set(id, value);
    return value;
  };
  nodes.forEach((node) => layerOf(node.id));
  return layers;
}

export interface WorkflowGraphEdge {
  from: string;
  to: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface WorkflowGraphLayout {
  visualNodes: VisualNode[];
  positions: Map<string, { x: number; y: number }>;
  edges: WorkflowGraphEdge[];
  rejectEdges: ReworkEdgeGeometry[];
  chips: DelegationChip[];
  delegEdges: { x1: number; y1: number; x2: number; y2: number }[];
  laneTop: number;
  laneHeight: number;
  width: number;
  height: number;
  parallelLayers: number[];
}

/**
 * Deterministic DAG layout for workflow steps, collapsed loops and runtime
 * delegation chips. Pure function shared by the graph component and tests.
 */
export function layoutWorkflowGraph(
  viewModel: WorkflowViewModel,
  childTasks?: readonly TaskChild[],
): WorkflowGraphLayout {
  const visualNodes = buildVisualModel(viewModel);
  const layers = computeLayers(visualNodes);
  const columns: VisualNode[][] = [];
  for (const node of visualNodes) {
    const layer = layers.get(node.id) ?? 0;
    (columns[layer] ??= []).push(node);
  }
  const columnHeights = columns.map((column) =>
    column.reduce((sum, node) => sum + nodeHeight(node), 0)
    + Math.max(0, column.length - 1) * GAP_Y);
  const maxColumnHeight = Math.max(NODE_H, ...columnHeights);
  const hasRejectEdge = visualNodes.some((node) =>
    node.kind === "step" && node.slice.step?.kind === "decision"
    && (node.slice.step.on_reject?.length ?? 0) > 0);
  const topPad = hasRejectEdge ? PAD_TOP : PAD_BOTTOM;
  const positions = new Map<string, { x: number; y: number }>();
  const nodeById = new Map(visualNodes.map((node) => [node.id, node]));
  columns.forEach((column, layerIndex) => {
    let cursorY = topPad;
    for (const node of column) {
      positions.set(node.id, {
        x: PAD_X + layerIndex * (NODE_W + GAP_X),
        y: cursorY,
      });
      cursorY += nodeHeight(node) + GAP_Y;
    }
  });
  const edges: WorkflowGraphEdge[] = [];
  for (const node of visualNodes) {
    const p2 = positions.get(node.id);
    if (!p2) continue;
    for (const dep of node.deps) {
      const p1 = positions.get(dep);
      if (!p1) continue;
      const depNode = nodeById.get(dep);
      edges.push({
        from: dep, to: node.id,
        x1: p1.x + NODE_W,
        y1: p1.y + (depNode ? nodeHeight(depNode) : NODE_H) / 2,
        x2: p2.x,
        y2: p2.y + nodeHeight(node) / 2,
      });
    }
  }
  // 静态 decision 步骤的打回回边；动态 decision 已折叠进循环节点，不单独画。
  const stepVisualId = visualIdMap(viewModel);
  const rejectEdges: ReworkEdgeGeometry[] = [];
  for (const node of visualNodes) {
    if (node.kind !== "step" || node.slice.step?.kind !== "decision") continue;
    const p2 = positions.get(node.id);
    if (!p2) continue;
    const targets: { x: number; y: number }[] = [];
    for (const target of node.slice.step.on_reject ?? []) {
      const targetId = stepVisualId.get(target) ?? `step:${target}`;
      if (targetId === node.id) continue;
      const p1 = positions.get(targetId);
      if (!p1) continue;
      targets.push(p1);
    }
    rejectEdges.push(...layoutReworkEdges(p2, targets, NODE_W));
  }
  // 运行期委派子任务：不进入 DAG 依赖，只在父步骤下方派生一个小块。
  const orderIndex = new Map(visualNodes.map((node, index) => [node.id, index]));
  const byCreated = (a: TaskChild, b: TaskChild) =>
    String(a.created_at ?? "").localeCompare(String(b.created_at ?? ""));
  const anchored: { child: TaskChild; parentId: string }[] = [];
  const unlinked: TaskChild[] = [];
  for (const child of childTasks ?? []) {
    if (child.relation_type !== "delegation") continue;
    const parentId = child.parent_step_id
      ? stepVisualId.get(child.parent_step_id) : undefined;
    if (parentId && positions.has(parentId)) anchored.push({ child, parentId });
    else unlinked.push(child);
  }
  anchored.sort((a, b) => (
    (orderIndex.get(a.parentId) ?? 0) - (orderIndex.get(b.parentId) ?? 0)
    || byCreated(a.child, b.child)));
  unlinked.sort(byCreated);

  const groups: { parentId: string | null; children: TaskChild[] }[] = [];
  for (const item of anchored) {
    const last = groups[groups.length - 1];
    if (last && last.parentId === item.parentId) last.children.push(item.child);
    else groups.push({ parentId: item.parentId, children: [item.child] });
  }
  if (unlinked.length) groups.push({ parentId: null, children: unlinked });

  const laneTop = topPad + maxColumnHeight + LANE_GAP;
  const rowRight: number[] = [];
  const chips: DelegationChip[] = [];
  const delegEdges: { x1: number; y1: number; x2: number; y2: number }[] = [];
  for (const group of groups) {
    const preferredX = group.parentId
      ? Math.max(PAD_X, positions.get(group.parentId)!.x + (NODE_W - CHIP_W) / 2)
      : PAD_X;
    const span = group.children.length * CHIP_W
      + Math.max(0, group.children.length - 1) * CHIP_GAP_X;
    let row = rowRight.findIndex((right) => preferredX >= right + CHIP_GAP_X);
    if (row < 0) {
      row = rowRight.length;
      rowRight.push(preferredX + span);
    } else {
      rowRight[row] = preferredX + span;
    }
    group.children.forEach((child, index) => {
      const x = preferredX + index * (CHIP_W + CHIP_GAP_X);
      const y = laneTop + LANE_TITLE_H + row * (CHIP_H + CHIP_GAP_Y);
      const state = childState(child);
      chips.push({
        child, x, y, parentVisualId: group.parentId,
        tone: CHILD_TONE[state.cls] ?? "gray", stateLabel: state.label,
      });
      if (group.parentId) {
        const p = positions.get(group.parentId)!;
        const parentNode = nodeById.get(group.parentId);
        delegEdges.push({
          x1: p.x + NODE_W / 2,
          y1: p.y + (parentNode ? nodeHeight(parentNode) : NODE_H),
          x2: x + CHIP_W / 2, y2: y,
        });
      }
    });
  }
  const laneHeight = chips.length
    ? LANE_TITLE_H + rowRight.length * (CHIP_H + CHIP_GAP_Y) + 4
    : 0;
  const baseHeight = topPad + maxColumnHeight + PAD_BOTTOM;

  const layerCounts = new Map<number, number>();
  for (const layer of layers.values()) {
    layerCounts.set(layer, (layerCounts.get(layer) ?? 0) + 1);
  }
  const parallelLayers = [...layerCounts.entries()]
    .filter(([, count]) => count > 1)
    .map(([layer]) => layer);

  return {
    visualNodes,
    positions,
    edges,
    rejectEdges,
    chips,
    delegEdges,
    laneTop,
    laneHeight,
    width: PAD_X * 2 + columns.length * NODE_W
      + Math.max(0, columns.length - 1) * GAP_X,
    height: chips.length ? laneTop + laneHeight + 8 : baseHeight,
    parallelLayers,
  };
}
