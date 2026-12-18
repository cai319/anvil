/**
 * Sandbox job (PoC + check) status labels.
 *
 * Status values come from the generated `SANDBOX_JOB_STATUSES` vocabulary
 * (`anvil.status_vocab.SandboxJobStatus`); this module only adds labels. The
 * `Record<SandboxJobStatus, string>` type makes a missing/extra label a
 * compile error instead of a silent drift.
 */
import {
  SANDBOX_JOB_STATUSES,
  type SandboxJobStatus,
} from "../../../generated/statusVocabulary";

const SANDBOX_JOB_STATUS_LABELS: Record<SandboxJobStatus, string> = {
  queued: "已排队",
  waiting_approval: "待批准",
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  canceled: "已取消",
  rejected: "已驳回",
};

export const SANDBOX_JOB_STATUS_LABEL: Record<string, string> =
  SANDBOX_JOB_STATUS_LABELS;

export function sandboxJobStatusLabel(status: string): string {
  return SANDBOX_JOB_STATUS_LABEL[status] ?? status;
}

/** Test/guard helper: the generated vocabulary, not a local list. */
export function sandboxJobStatusVocabulary(): readonly string[] {
  return SANDBOX_JOB_STATUSES;
}
