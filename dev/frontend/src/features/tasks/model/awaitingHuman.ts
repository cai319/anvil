/**
 * Compatibility facade for derived awaiting-human lobby rules (#287).
 *
 * The single implementation lives in `shared/domain/decisions.ts` (#488);
 * this module only re-exports the task-facing names used by lobby/task views.
 */
export {
  TASK_REVIEW_BADGE,
  awaitingHumanActionHref,
  awaitingHumanBadge,
  awaitingHumanReasonLabel,
  isDerivedWaiting,
  isTaskCardDraggable,
  lobbyColumnFor,
  showsTaskReviewActions,
} from "../../../shared/domain/decisions";
export type {
  AwaitingHumanReason,
  AwaitingHumanTask,
} from "../../../shared/domain/decisions";
