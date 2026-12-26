import type { Schemas } from "../api/http";
import type { RoleStatus } from "./roleStatus";

export type RunWait = Schemas["RunWaitOut"];
export type RunWaits = Schemas["WorkflowSummaryOut"]["run_waits"];

const reasons = {
  delivery: ["投递中", "正在向运行时写入上下文，尚未确认角色已接收"],
  idle: ["等待唤醒", "本轮已结束，尚未提交步骤，暂无可确认的后台活动"],
  output: ["有输出 · 待唤醒", "本轮有文件写入成功或子代理完成回执，步骤尚未提交。继续唤醒仍受总预算限制"],
  reply: ["等回复", "已请求其他角色回复，尚未收到答复"],
  delegation: ["等子任务", "正在等待委派的子任务交回结果"],
  return: ["等待回切", "正在等待结果或上下文回到本次运行"],
  subagent: ["子代理运行中", "本次运行有已确认的后台子代理活动"],
} as const;

export function runWaitPresentation(wait: RunWait) {
  const [reason, explanation] = reasons[wait.activity] ?? reasons.idle;
  const active = wait.activity === "subagent" || wait.activity === "delivery";
  const label = wait.held && !active ? "占用等待" : reason;
  // Suspended turns can yield the foreground while their running Slice
  // still counts towards this workflow's per-role concurrency limit.
  const foreground = wait.held === true ? "本轮仍占用前台"
    : wait.held === false ? "本轮未占用前台" : "前台占用情况未知";
  const capacity = foreground + " · 流程内占 1 个名额";
  const detail = explanation + " · " + foreground
    + "。此切片仍占本工作流的 1 个角色并发名额，其他任务能否派发由调度器判断。";
  return {
    label, detail, capacity, title: reason + " · " + detail,
    tone: active || wait.held ? "orange" as const : "gray" as const,
    marker: !active && wait.held ? "held" : wait.activity,
  };
}

export function withRoleWait(state: RoleStatus, waits: RunWaits,
  run?: { id: string; status: string }, currentRunId?: string | null): RoleStatus {
  if (!run || !waits?.[run.id]
    || (currentRunId && currentRunId !== run.id)
    || state.busyElsewhere || state.busyOtherCycle
    || !["idle", "suspended", "working", "todo", "return_pending"].includes(state.key)) {
    return state;
  }
  const wait = waits[run.id];
  if (wait.activity === "delivery" && run.status !== "running") return state;
  if (run.status === "running" && (wait.activity === "subagent" || wait.activity === "delivery")) {
    return { ...state, ...runWaitPresentation(wait), key: "working" };
  }
  return run.status === "suspended"
    ? { ...state, ...runWaitPresentation(wait), key: "suspended" }
    : state;
}
