/**
 * Gate/decision review rules (#489).
 *
 * Validation, payload construction, manual-verdict seeding and rework-target
 * selection used to live inline in GateReviewDrawer. Keeping them here makes
 * the review contract explicit and testable without a DOM, and keeps the
 * drawer a presentation shell.
 */
import type { ResolvedDecisionAuthority } from "./decisions";

export interface GateManualItem {
  id?: string | null;
  status?: string | null;
  evidence_refs?: readonly string[] | null;
}

export interface GateManualVerdict {
  status: string;
  evidence_refs: string;
}

export interface GateReviewStepLike {
  step_id: string;
  depends_on?: readonly string[] | null;
  on_reject?: readonly string[] | null;
}

export interface GateValidationInput {
  approve: boolean;
  feedback: string;
  overrideReason: string;
  isDecision: boolean;
  authority: ResolvedDecisionAuthority;
  stale: boolean;
  acknowledgeStale: boolean;
  manualItems: readonly GateManualItem[];
  manualVerdicts: Record<string, GateManualVerdict | undefined>;
}

export interface GateSubmissionInput extends GateValidationInput {
  packetId?: string;
  reworkTargets: readonly string[];
}

export interface GateSubmissionBody {
  approve: boolean;
  feedback?: string;
  packet_id?: string;
  rework_targets?: string[];
  override_reason?: string;
  acknowledge_stale: boolean;
  verdicts?: { id: string; status: string; evidence_refs: string[] }[];
}

export const GATE_REJECT_FEEDBACK_REQUIRED = "打回必须填写具体原因与修改要求";
export const GATE_OVERRIDE_REASON_REQUIRED = "人工覆盖 AI 决策时必须填写覆盖理由";
export const GATE_STALE_EVIDENCE_REQUIRED =
  "本步骤证据已过期：请附新鲜证据（decide/escalate）或勾选确认接受";
export const GATE_MANUAL_VERDICT_REQUIRED =
  "manual 验收项必须逐项判定后才能通过（met / unmet / n.a.）";

/** Return the first validation error blocking submission, or null when valid. */
export function validateGateSubmission(input: GateValidationInput): string | null {
  if (!input.approve && !input.feedback.trim()) {
    return GATE_REJECT_FEEDBACK_REQUIRED;
  }
  if (
    input.approve && input.isDecision && input.authority === "ai"
    && !input.overrideReason.trim()
  ) {
    return GATE_OVERRIDE_REASON_REQUIRED;
  }
  if (input.approve && input.stale && !input.acknowledgeStale) {
    return GATE_STALE_EVIDENCE_REQUIRED;
  }
  if (
    input.isDecision
    && input.manualItems.some((item) => item.id && !input.manualVerdicts[item.id]?.status)
  ) {
    return GATE_MANUAL_VERDICT_REQUIRED;
  }
  return null;
}

export function splitEvidenceRefs(raw: string): string[] {
  return raw.split(",").map((ref) => ref.trim()).filter(Boolean);
}

/** Build the review/decide request body from validated drawer state. */
export function buildGateSubmission(input: GateSubmissionInput): GateSubmissionBody {
  const verdicts = input.isDecision
    ? input.manualItems
      .filter((item) => item.id && input.manualVerdicts[item.id]?.status)
      .map((item) => {
        const value = input.manualVerdicts[item.id!]!;
        return {
          id: item.id!,
          status: value.status,
          evidence_refs: splitEvidenceRefs(value.evidence_refs),
        };
      })
    : undefined;
  return {
    approve: input.approve,
    feedback: input.feedback.trim() || undefined,
    packet_id: input.packetId,
    rework_targets: input.approve ? undefined : [...input.reworkTargets],
    override_reason: input.overrideReason.trim() || undefined,
    acknowledge_stale: input.acknowledgeStale,
    verdicts,
  };
}

/** Rework targets selectable in the drawer. */
export function gateReworkChoices(
  step: GateReviewStepLike | null | undefined,
  isDecision: boolean,
): string[] {
  if (!step) return [];
  if (isDecision) return [...(step.on_reject ?? [])];
  return [...new Set([step.step_id, ...(step.depends_on ?? [])])];
}

/**
 * Default rejection scope: rejecting always redoes the current step;
 * decision steps additionally default to the full on_reject closure.
 */
export function gateInitialReworkTargets(
  step: GateReviewStepLike | null | undefined,
  isDecision: boolean,
): string[] {
  if (!step) return [];
  return [step.step_id, ...(isDecision ? step.on_reject ?? [] : [])];
}

/** Seed controlled manual verdict inputs from the packet's acceptance rows. */
export function initialManualVerdicts(
  items: readonly GateManualItem[],
): Record<string, GateManualVerdict> {
  const next: Record<string, GateManualVerdict> = {};
  for (const item of items) {
    if (!item.id) continue;
    next[item.id] = {
      status: item.status === "unknown" ? "" : (item.status ?? ""),
      evidence_refs: (item.evidence_refs ?? []).join(", "),
    };
  }
  return next;
}
