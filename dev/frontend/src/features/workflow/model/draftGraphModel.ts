import type { DraftStepView } from "../../templates/model/draftView";
import {
  GAP_X, GAP_Y, NODE_H, NODE_W, PAD_X,
} from "./workflowGraphModel";

export const DRAFT_PAD_Y = 24;

export interface DraftGraphNode {
  step: DraftStepView;
  deps: string[];
  x: number;
  y: number;
}

export interface DraftGraphEdge {
  from: string;
  to: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface DraftGraphLayout {
  nodes: DraftGraphNode[];
  edges: DraftGraphEdge[];
  width: number;
  height: number;
  layers: number;
}

export function draftStepKindLabel(kind: string): string {
  if (kind === "plan_slices" || kind === "split_plan") return "切片计划";
  if (kind === "decision") return "决策";
  if (kind === "loop") return "循环";
  if (kind === "external") return "旁路验证";
  return "";
}

/**
 * Deterministic left-to-right DAG layout for a pending workflow draft.
 * Only top-level steps are nodes; loop bodies stay inside the loop node.
 */
export function layoutDraftGraph(steps: readonly DraftStepView[]): DraftGraphLayout {
  const byId = new Map<string, DraftStepView>();
  for (const step of steps) {
    if (!byId.has(step.id)) byId.set(step.id, step);
  }
  const depsOf = (step: DraftStepView): string[] => [...new Set(
    step.dependsOn.filter((dep) => dep !== step.id && byId.has(dep)),
  )];
  const layers = new Map<string, number>();
  const visiting = new Set<string>();
  const layerOf = (id: string): number => {
    const cached = layers.get(id);
    if (cached !== undefined) return cached;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const step = byId.get(id);
    const deps = step ? depsOf(step) : [];
    const layer = deps.length ? Math.max(...deps.map((dep) => layerOf(dep) + 1)) : 0;
    visiting.delete(id);
    layers.set(id, layer);
    return layer;
  };

  const ordered = [...byId.values()];
  const layerIndices = [...new Set(ordered.map((step) => layerOf(step.id)))]
    .sort((a, b) => a - b);
  const denseLayer = new Map(layerIndices.map((layer, index) => [layer, index]));
  const columns: DraftStepView[][] = layerIndices.map(() => []);
  ordered.forEach((step) => {
    const layer = denseLayer.get(layerOf(step.id)) ?? 0;
    columns[layer].push(step);
  });
  const maxColumnHeight = Math.max(
    NODE_H,
    ...columns.map((column) =>
      column.length * NODE_H + Math.max(0, column.length - 1) * GAP_Y),
  );
  const columnCount = columns.length || 1;
  const width = PAD_X * 2 + columnCount * NODE_W
    + Math.max(0, columnCount - 1) * GAP_X;
  const height = DRAFT_PAD_Y * 2 + maxColumnHeight;

  const nodes: DraftGraphNode[] = [];
  const positions = new Map<string, { x: number; y: number }>();
  columns.forEach((column, layerIndex) => {
    column.forEach((step, index) => {
      const position = {
        x: PAD_X + layerIndex * (NODE_W + GAP_X),
        y: DRAFT_PAD_Y + index * (NODE_H + GAP_Y),
      };
      positions.set(step.id, position);
      nodes.push({
        step,
        deps: depsOf(step),
        x: position.x,
        y: position.y,
      });
    });
  });

  const edges: DraftGraphEdge[] = [];
  for (const node of nodes) {
    for (const dep of node.deps) {
      const from = positions.get(dep);
      if (!from) continue;
      edges.push({
        from: dep,
        to: node.step.id,
        x1: from.x + NODE_W,
        y1: from.y + NODE_H / 2,
        x2: node.x,
        y2: node.y + NODE_H / 2,
      });
    }
  }
  return { nodes, edges, width, height, layers: columnCount };
}
