/** Shared domain layer: single vocabulary/transition/label/readiness/decision rules. */
export * from "./vocabulary";
export * from "./transitions";
export * from "./labels";
export * from "./readiness";
export * from "./actionOutcomes";
export * from "./gateReview";
export {
  DECISION_LABELS,
  TASK_REVIEW_BADGE,
  awaitingHumanActionHref,
  awaitingHumanBadge,
  awaitingHumanReasonLabel,
  canAnswerDecision,
  canAutoDecide,
  decisionAuthorityLabel,
  decisionAuthorityShortLabel,
  decisionLabel,
  decisionStateLabel,
  isDerivedWaiting,
  isHumanOnlyDecision,
  isReviewableSlice,
  isTaskCardDraggable,
  lobbyColumnFor,
  normalizeDecisionState,
  requiresHumanApproval,
  resolveDecisionAuthority,
  showsTaskReviewActions,
} from "./decisions";
