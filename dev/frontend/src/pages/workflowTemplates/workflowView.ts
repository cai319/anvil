/** 工作流模板页的共享视图常量、类型与画布模型（与 React 解耦）。 */
import { MarkerType, type Edge, type Node } from "@xyflow/react";
import {
  type TemplateLoopPhase,
  type TemplateRoleSlot,
  type TemplateStep,
  type TemplateValidationIssue,
  type WorkflowTemplateDefinition,
} from "../../api/client";
import { ensureLayout, type TemplateLayout } from "../../templates/editorModel";
import { meepleDisplayKey, meepleDisplayLabel } from "../../templates/meepleDisplay";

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

export function makeNodes(definition: WorkflowTemplateDefinition,
                          layout: TemplateLayout,
                          selectedId: string | null,
                          issues: TemplateValidationIssue[]): FlowNode[] {
  // Template v2 由 Meeple/Logical Step 编辑器渲染，不进入依赖图画布。
  if (definition.schema_version === 2) return [];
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
        slotLabel: slotLabel(definition.role_slots || [], step.role_slot),
        loop: Boolean(step.loop?.body?.length)
          || (step.kind === "plan_slices" && definition.loop?.from === step.id),
        errors: nodeIssues.filter((issue) => issue.severity === "error").map((issue) => issue.message),
        warnings: nodeIssues.filter((issue) => issue.severity !== "error").map((issue) => issue.message),
      },
    };
  });
}

export function makeEdges(definition: WorkflowTemplateDefinition, selectedEdgeId?: string | null): Edge[] {
  if (definition.schema_version === 2) return [];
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

export function phaseSpec(loop: WorkflowTemplateDefinition["loop"], phase: string): TemplateLoopPhase | undefined {
  if (!loop || !(phase in loop)) return undefined;
  return (loop as unknown as Record<string, TemplateLoopPhase | string>)[phase] as TemplateLoopPhase | undefined;
}
