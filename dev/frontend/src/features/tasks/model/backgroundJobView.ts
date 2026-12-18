import type { BackgroundJob } from "../../../shared/api/jobs";
import { isTerminalJobStatus } from "../../../shared/api/jobs";

export type BackgroundJobTone = "info" | "success" | "error" | "warn";

const STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  succeeded: "已完成",
  failed: "失败",
  timed_out: "已超时",
  canceled: "已取消",
};

const KIND_LABELS: Record<string, string> = {
  "task.delete_cleanup": "后台清理",
  "role.generate": "角色画像生成",
  "sandbox.self_check": "沙箱自检",
  "issue_tracker.test": "问题跟踪测试",
  "dispatch.prepare": "派发准备",
};

export function backgroundJobStatusLabel(status: string | null | undefined): string {
  const key = String(status || "");
  return STATUS_LABELS[key] ?? (key || "未知状态");
}

export function backgroundJobKindLabel(kind: string | null | undefined): string {
  const key = String(kind || "");
  return KIND_LABELS[key] ?? "后台作业";
}

export function backgroundJobTone(status: string | null | undefined): BackgroundJobTone {
  switch (String(status || "")) {
    case "succeeded":
      return "success";
    case "failed":
    case "timed_out":
      return "error";
    case "canceled":
      return "warn";
    default:
      return "info";
  }
}

export interface BackgroundJobView {
  label: string;
  detail: string;
  tone: BackgroundJobTone;
  terminal: boolean;
  retryable: boolean;
}

export function backgroundJobView(
  job: BackgroundJob | null | undefined,
  options: { label?: string } = {},
): BackgroundJobView {
  const kindLabel = options.label ?? backgroundJobKindLabel(job?.kind);
  const status = String(job?.status || "queued");
  const statusLabel = backgroundJobStatusLabel(status);
  const error = job?.error ? String(job.error) : "";
  return {
    label: kindLabel,
    detail: error || `${kindLabel}：${statusLabel}`,
    tone: backgroundJobTone(status),
    terminal: isTerminalJobStatus(status),
    retryable: job?.retryable === true,
  };
}
