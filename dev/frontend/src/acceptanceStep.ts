/**
 * Acceptance-step decision card copy (#292).
 *
 * A workflow step may declare ``accepts_task``: approving it is the task
 * sign-off (model A), so the decision card must name the consequence
 * 「通过即结项」. AI recommendation under joint authority is unchanged — only a
 * human can approve, and the copy only tells the human what approval does.
 *
 * Pure functions so the copy is covered by the repo's node-env Vitest setup.
 */

/** Structural view of the fields this module needs from a workflow step. */
export interface AcceptanceStepLike {
  accepts_task?: boolean | null;
}

/** Decision-card heading for an acceptance step. */
export const ACCEPTANCE_STEP_TITLE = "最终验收（通过即结项）";

/** Consequence notice shown above the acceptance packet. */
export const ACCEPTANCE_CONSEQUENCE =
  "通过即结项：批准后任务直接完成，不再进行任务级最终评审。";

/** Is this step the task's explicit acceptance step? */
export function isAcceptanceStep(
  step: AcceptanceStepLike | null | undefined,
): boolean {
  return Boolean(step?.accepts_task);
}

/** Card heading: acceptance steps read 「最终验收」, not a generic decision. */
export function decisionCardTitle(
  step: AcceptanceStepLike | null | undefined,
  fallback = "人工决策",
): string {
  return isAcceptanceStep(step) ? ACCEPTANCE_STEP_TITLE : fallback;
}

/** Approve button label: passing the acceptance step closes the task. */
export function decisionApproveLabel(
  step: AcceptanceStepLike | null | undefined,
  fallback = "批准决策",
): string {
  return isAcceptanceStep(step) ? "通过并结项" : fallback;
}

/** Consequence notice; null for ordinary decision steps. */
export function acceptanceNotice(
  step: AcceptanceStepLike | null | undefined,
): string | null {
  return isAcceptanceStep(step) ? ACCEPTANCE_CONSEQUENCE : null;
}
