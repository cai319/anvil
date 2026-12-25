import type { Schemas } from "../api/http";
import type { RoleStatus } from "./roleStatus";

export type RunWait = Schemas["RunWaitOut"];
export type RunWaits = Schemas["WorkflowSummaryOut"]["run_waits"];

const reasons = {
  idle: ["等待唤醒", "主角色已挂起，暂无可确认的后台活动"],
  reply: ["等回复", "已请求其他角色回复，尚未收到答复"],
  delegation: ["等子任务", "正在等待委派的子任务交回结果"],
  return: ["等待回切", "正在等待结果或上下文回到本次运行"],
  subagent: ["子代理运行中", "主角色已挂起，本次运行仍有后台子代理活动"],
} as const;

export function runWaitPresentation(wait: RunWait) {
  const [reason, explanation] = reasons[wait.activity] ?? reasons.idle;
  const active = wait.activity === "subagent";
  const label = wait.held && !active ? "占用等待" : reason;
  const capacity = wait.held === true ? "本轮仍占用角色"
    : wait.held === false ? "本轮未占用角色" : "占用情况未知";
  const occupancy = wait.held === true ? "本次运行仍占用角色"
    : wait.held === false ? "本次运行未占用角色，能否接新任务取决于调度"
    : "角色占用情况未知";
  const detail = explanation + " · " + occupancy;
  return {
    label, detail, capacity, title: reason + " · " + detail,
    tone: active || wait.held ? "orange" as const : "gray" as const,
    marker: !active && wait.held ? "held" : wait.activity,
  };
}

export function withRoleWait(state: RoleStatus, waits: RunWaits,
  run?: { id: string; status: string }, currentRunId?: string | null): RoleStatus {
  if (!run || run.status !== "suspended" || !waits?.[run.id]
    || (currentRunId && currentRunId !== run.id)
    || state.busyElsewhere || state.busyOtherCycle
    || !["idle", "suspended", "working", "todo", "return_pending"].includes(state.key)) {
    return state;
  }
  return { ...state, ...runWaitPresentation(waits[run.id]), key: "suspended" };
}
