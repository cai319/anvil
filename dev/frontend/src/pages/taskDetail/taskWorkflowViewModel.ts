import type { Workflow } from "../../api/client";
import type { WorkflowSlices } from "../../api/workflows";
import {
  buildWorkflowViewModel,
  type WorkflowExecutionInput,
  type WorkflowViewModel,
} from "../../workflowViewModel";

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function scopedPayload(payload: unknown, workflowId: string): unknown {
  if (payload == null) return null;
  if (!isRecord(payload)) return null;
  const owner = typeof payload.workflow_id === "string"
    ? payload.workflow_id.trim() : "";
  return !owner || owner === workflowId ? payload : null;
}

/**
 * 数据层入口：由当前显示的工作流与 slices 读模型构建唯一 WorkflowViewModel。
 *
 * slices 响应只在其 workflow_id 与当前显示的工作流一致时采用（查看历史
 * 工作流时不能误用当前执行的 slices）；缺失或不匹配时由 view model 内部
 * 回退到 workflow.steps。执行读模型同样按 workflow_id 收窄。
 */
export function buildTaskDetailWorkflowViewModel(
  displayWorkflow: Workflow | null,
  workflowSlices: WorkflowSlices | null,
  execution?: WorkflowExecutionInput | null,
): WorkflowViewModel | null {
  if (!displayWorkflow) return null;
  const slices = workflowSlices?.workflow_id === displayWorkflow.id
    ? workflowSlices
    : null;
  const scopedExecution = execution
    ? {
        cycles: scopedPayload(execution.cycles, displayWorkflow.id),
        slices: scopedPayload(execution.slices, displayWorkflow.id),
      }
    : null;
  return buildWorkflowViewModel(slices, displayWorkflow, scopedExecution);
}
