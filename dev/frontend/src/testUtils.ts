import type { WorkflowStep } from "./api/client";

/** 构造测试用 WorkflowStep：只填 step_id，其余字段按 pending 默认。
 *
 * 旧测试仍用 loop_id/body_step_id 命名；这里映射到 v1.8x canonical
 * loop_item_id/logical_step_id，顺便覆盖读模型的字段适配。
 */
export function step(
  o: Partial<WorkflowStep> & {
    step_id: string;
    loop_id?: string | null;
    loop_header_id?: string | null;
    body_step_id?: string | null;
  },
): WorkflowStep {
  const { loop_id, loop_header_id, body_step_id, ...rest } = o;
  return {
    status: "pending",
    title: o.step_id,
    depends_on: [],
    acceptance: [],
    ...rest,
    loop_item_id: rest.loop_item_id ?? loop_id ?? loop_header_id ?? null,
    logical_step_id: rest.logical_step_id ?? body_step_id ?? null,
  } as unknown as WorkflowStep;
}
