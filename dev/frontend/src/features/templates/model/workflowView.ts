/** 工作流模板页的共享视图常量、类型与画布模型（与 React 解耦）。 */
import { MarkerType, type Edge, type Node } from "@xyflow/react";
import {
  type TemplateLoopPhase,
  type TemplateRoleSlot,
  type TemplateStep,
  type TemplateValidationIssue,
  type WorkflowTemplateDefinition,
} from "../../../app/api";
import { ensureLayout, type TemplateLayout } from "./editorModel";
import { meepleDisplayKey, meepleDisplayLabel } from "./meepleDisplay";

export type Snap = { definition: WorkflowTemplateDefinition; layout: TemplateLayout };

export type TemplateNodeData = Record<string, unknown> & {
  step: TemplateStep;
  slotLabel: string;
  loop: boolean;
  errors: string[];
  warnings: string[];
};

export type FlowNode = Node<TemplateNodeData, "template">;

export type DraftMeta = {
  name: string;
  description: string;
  use_mode: "seed" | "manual" | "both";
};

export const PHASES = ["scope", "execute", "verify", "fix", "verify2", "decide"] as const;

export const PHASE_LABEL: Record<(typeof PHASES)[number], string> = {
  scope: "范围确认",
  execute: "执行",
  verify: "验证",
  fix: "修复",
  verify2: "复验",
  decide: "决策",
};

export function slotLabel(slots: TemplateRoleSlot[], key?: string | null): string {
  const slot = slots.find((item) => item.key === key);
  if (slot) return meepleDisplayLabel(slot);
  return key ? meepleDisplayKey(key) : "未设置";
}

/** Fit a complete plan where readable. Otherwise start at the first step,
 * with room for following columns instead of centering a single node. */
export function templateViewport(nodes: Pick<FlowNode, "position">[], width: number, height: number) {
  if (!nodes.length || !width || !height) return { x: 20, y: 20, zoom: 1 };
  const xs = nodes.map(n => n.position.x);
  const ys = nodes.map(n => n.position.y);
  const left = Math.min(...xs), top = Math.min(...ys);
  const w = Math.max(...xs) - left + 240;
  const h = Math.max(...ys) - top + 152;
  const pad = Math.min(32, width * 0.06);
  // Fit a nearly complete graph. For long chains keep the first step readable.
  const fit = Math.min(1.5, (width - pad * 2) / w, (height - pad * 2) / h);
  const zoom = fit >= 0.8 ? fit : 1;
  const first = nodes[0].position;
  return {
    zoom,
    x: w * zoom <= width ? (width - w * zoom) / 2 - left * zoom : pad - first.x * zoom,
    y: height / 2 - (h * zoom <= height ? top + h / 2 : first.y + 76) * zoom,
  };
}

export function makeNodes(definition: WorkflowTemplateDefinition,
                          layout: TemplateLayout,
                          selectedId: string | null,
                          issues: TemplateValidationIssue[]): FlowNode[] {
  const positions = ensureLayout(definition, layout);
  return (definition.steps || []).map((step) => {
    const nodeIssues = issues.filter((issue) => issue.node_id === step.id);
    return {
      id: step.id,
      type: "template",
      position: positions[step.id] || { x: 0, y: 0 },
      selected: step.id === selectedId,
      data: {
        step,
        slotLabel: slotLabel(definition.slots || [], step.meeple_slot),
        loop: Boolean(step.loop?.body?.length)
          || (step.kind === "plan_slices" && definition.loop?.from === step.id),
        errors: nodeIssues.filter((issue) => issue.severity === "error").map((issue) => issue.message),
        warnings: nodeIssues.filter((issue) => issue.severity !== "error").map((issue) => issue.message),
      },
    };
  });
}

export function makeEdges(definition: WorkflowTemplateDefinition, selectedEdgeId?: string | null): Edge[] {
  const edges: Edge[] = [];
  for (const step of definition.steps || []) {
    for (const dep of step.depends_on || []) {
      const id = `dep:${dep}->${step.id}`;
      edges.push({
        id,
        source: dep,
        target: step.id,
        type: "smoothstep",
        deletable: true,
        selectable: true,
        selected: id === selectedEdgeId,
        reconnectable: true,
        markerEnd: { type: MarkerType.ArrowClosed },
        data: { kind: "dependency", source: dep, target: step.id },
        style: { stroke: "#7c849c", strokeWidth: 1.5 },
      });
    }
    for (const [lane, target] of (step.on_reject || []).entries()) {
      const id = `reject:${step.id}->${target}`;
      edges.push({
        id,
        source: step.id,
        target,
        type: "reject",
        deletable: true,
        selectable: true,
        selected: id === selectedEdgeId,
        reconnectable: true,
        animated: false,
        data: { kind: "reject", source: step.id, target, lane },
        zIndex: 4,
        style: { stroke: "#fb923c", strokeWidth: 1.5, strokeDasharray: "6 4" },
      });
    }
  }
  return edges;
}

export function phaseSpec(
  loop: WorkflowTemplateDefinition["loop"],
  phase: string,
): TemplateLoopPhase | undefined {
  if (!loop) return undefined;
  switch (phase) {
    case "scope": return loop.scope;
    case "execute": return loop.execute;
    case "verify": return loop.verify;
    case "fix": return loop.fix;
    case "verify2": return loop.verify2;
    case "decide": return loop.decide;
    default: return undefined;
  }
}
