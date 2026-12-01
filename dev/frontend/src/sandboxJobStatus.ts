/** Single source of truth for sandbox job (PoC + check) status labels. */
export const SANDBOX_JOB_STATUS_LABEL: Record<string, string> = {
  queued: "已排队",
  waiting_approval: "待批准",
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  canceled: "已取消",
  rejected: "已驳回",
};

export function sandboxJobStatusLabel(status: string): string {
  return SANDBOX_JOB_STATUS_LABEL[status] ?? status;
}
