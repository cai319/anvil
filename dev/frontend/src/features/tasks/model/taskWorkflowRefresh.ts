/**
 * Task-detail workflow refresh gates (#448).
 *
 * Polling fetches only the compact workflow summary. The full definition and
 * history/lease detail are requested on demand: only when the workflow tab is
 * actually being viewed, once per distinct summary fingerprint, or when an
 * explicit user action forces a refresh.
 */
import type { WorkflowSummary } from "../../workflow/api/workflows";
import type { TaskTab } from "../../../shared/domain/taskTab";

function remediationFingerprint(source: {
  evidence_remediation_count?: number | null;
  evidence_remediation_paused?: boolean | null;
  evidence_remediation_in_progress?: boolean | null;
  evidence_remediation_round?: number | null;
  evidence_remediation_strategy?: string | null;
  evidence_remediation_next_at?: string | null;
  evidence_remediation_target_slice_ids?: string[] | null;
  context_remediation_count?: number | null;
  context_remediation_paused?: boolean | null;
  context_remediation_in_progress?: boolean | null;
  context_remediation_round?: number | null;
  context_remediation_strategy?: string | null;
  context_remediation_next_at?: string | null;
  context_remediation_target_slice_ids?: string[] | null;
}): unknown[] {
  return [
    source.evidence_remediation_count ?? 0,
    source.evidence_remediation_paused === true,
    source.evidence_remediation_in_progress === true,
    source.evidence_remediation_round ?? 0,
    source.evidence_remediation_strategy ?? null,
    source.evidence_remediation_next_at ?? null,
    source.evidence_remediation_target_slice_ids ?? [],
    source.context_remediation_count ?? 0,
    source.context_remediation_paused === true,
    source.context_remediation_in_progress === true,
    source.context_remediation_round ?? 0,
    source.context_remediation_strategy ?? null,
    source.context_remediation_next_at ?? null,
    source.context_remediation_target_slice_ids ?? [],
  ];
}

function stepFingerprint(step: WorkflowSummary["steps"][number]): unknown[] {
  return [
    step.step_id,
    step.status,
    step.updated_at,
    step.run_id,
    step.recovery_count,
    step.next_retry_at,
    step.failure_reason,
    step.waiting_for_human,
    step.waiting_reason,
    step.waiting_since,
    remediationFingerprint(step),
  ];
}

/**
 * Deterministic change key for a compact summary.
 *
 * Includes step rows/updated_at and WaitFacts because workflow.updated_at is
 * not touched by every step transition; identical payloads (even new object
 * identities) produce the same key, so repeated polls don't refetch detail.
 */
export function workflowSummaryFingerprint(
  summary: WorkflowSummary | null | undefined,
): string {
  if (!summary) return "";
  return JSON.stringify([
    summary.id,
    summary.status,
    summary.updated_at,
    summary.execution_no,
    summary.weight,
    summary.weight_source,
    summary.done_count,
    summary.total_count,
    summary.aggregate_status,
    summary.waiting_for_human,
    summary.waiting_reason,
    summary.waiting_since,
    summary.pending_revision?.draft_id ?? null,
    remediationFingerprint(summary),
    (summary.steps ?? []).map(stepFingerprint),
  ]);
}

export interface WorkflowDetailGateInput {
  summary: WorkflowSummary | null | undefined;
  /** Fingerprint of the summary the currently loaded full detail belongs to. */
  loadedFingerprint: string | null;
  tab: TaskTab;
  /** Historical executions are fetched directly and never poll current detail. */
  isViewingHistory?: boolean;
  /** Explicit user action / mutation refresh. */
  force?: boolean;
}

export function shouldLoadWorkflowDetail(input: WorkflowDetailGateInput): boolean {
  if (input.isViewingHistory) return false;
  if (input.tab !== "workflow") return false;
  if (!input.summary) return false;
  if (input.force) return true;
  return input.loadedFingerprint
    !== workflowSummaryFingerprint(input.summary);
}
