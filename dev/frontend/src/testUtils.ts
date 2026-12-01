import type { WorkflowStep } from "./api/client";

/** 构造测试用 WorkflowStep：只填 step_id，其余字段按 pending 默认。 */
export function step(o: Partial<WorkflowStep> & { step_id: string }): WorkflowStep {
  return {
    status: "pending",
    title: o.step_id,
    depends_on: [],
    acceptance: [],
    ...o,
  } as unknown as WorkflowStep;
}
