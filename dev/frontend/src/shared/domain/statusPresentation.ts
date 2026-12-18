/**
 * Compatibility facade for status presentation helpers.
 *
 * The single label/tone table now lives in `shared/domain/labels.ts` (#488);
 * this module only re-exports the subset consumed by existing pages/tests, so
 * no second status list or mapping can appear here.
 */
export {
  DISPATCH_STATUS_META,
  TASK_STATUS_META,
  dispatchStatusVocabulary,
  normalizeWorkflowStatus,
  runStatusLabel,
  runStatusShortLabel,
  workflowStatusLabel,
} from "./labels";
