import type { IntentBrief } from "../api/tasks";

/** BriefContent fields a human may edit; question state is server-owned. */
export const BRIEF_CONTENT_FIELDS = [
  "goal",
  "true_intent",
  "non_goals",
  "constraints",
  "acceptance",
  "assumptions",
  "risks",
  "weight",
  "weight_rationale",
  "plan_shape",
  "plan_shape_rationale",
] as const;

/**
 * Strip server-owned brief fields (open_questions, question_decisions,
 * confirmation metadata) so edits stay content-only.
 */
export function briefContentOnly(brief: IntentBrief): IntentBrief {
  const source = brief as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const field of BRIEF_CONTENT_FIELDS) {
    const value = source[field];
    if (value === undefined || value === null) continue;
    out[field] = Array.isArray(value) ? [...value] : value;
  }
  return out as IntentBrief;
}
