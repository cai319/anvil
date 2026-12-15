import type { Workflow } from "../../api/client";
import type { WorkflowSlices } from "../../api/workflows";
import {
  buildWorkflowViewModel,
  type WorkflowViewModel,
} from "../../workflowViewModel";

/**
 * 数据层入口：由当前显示的工作流与 slices 读模型构建唯一 WorkflowViewModel。
 *
 * slices 响应只在其 workflow_id 与当前显示的工作流一致时采用（查看历史
 * 工作流时不能误用当前执行的 slices）；缺失或不匹配时由 view model 内部
 * 回退到 workflow.steps。
 */
export function buildTaskDetailWorkflowViewModel(
  displayWorkflow: Workflow | null,
  workflowSlices: WorkflowSlices | null,
): WorkflowViewModel | null {
  if (!displayWorkflow) return null;
  const slices = workflowSlices?.workflow_id === displayWorkflow.id
    ? workflowSlices
    : null;
  return buildWorkflowViewModel(slices, displayWorkflow);
}
