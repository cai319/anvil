import { tasksApi } from "../features/tasks/api/tasks";
import { workflowsApi } from "../features/workflow/api/workflows";
import { runsApi } from "../features/roles-runtime/api/runs";
import { sandboxApi } from "../features/roles-runtime/api/sandbox";
import { rolesApi } from "../features/roles-runtime/api/roles";
import { knowledgeApi } from "../features/knowledge/api/knowledge";
import { lessonsApi } from "../features/knowledge/api/lessons";
import { inboxApi } from "../features/inbox/api/inbox";
import { boardApi } from "../features/tasks/api/board";
import { qualityReviewsApi } from "../features/tasks/api/qualityReviews";
import { findingsApi } from "../features/tasks/api/findings";
import { channelsApi } from "../features/tasks/api/channels";
import { workflowTemplatesApi } from "../features/templates/api/workflowTemplates";
import { toolingApi } from "../shared/api/tooling";
import { governanceApi } from "../shared/api/governance";
import { remindersApi } from "../features/tasks/api/reminders";
import { proposalsApi } from "../features/roles-runtime/api/proposals";
import { runtimesApi } from "../features/roles-runtime/api/runtimes";

/**
 * Frontend API client façade.
 *
 * The implementation is split by domain (tasks, workflows, runs, roles,
 * knowledge, inbox, tooling, sandbox, …) so each module stays reviewable.
 * Call sites keep importing the single `api` object from this module; the
 * methods, types and behavior are unchanged.
 */
export const api = {
  ...tasksApi,
  ...workflowsApi,
  ...runsApi,
  ...sandboxApi,
  ...rolesApi,
  ...knowledgeApi,
  ...lessonsApi,
  ...inboxApi,
  ...boardApi,
  ...findingsApi,
  ...qualityReviewsApi,
  ...channelsApi,
  ...workflowTemplatesApi,
  ...toolingApi,
  ...governanceApi,
  ...remindersApi,
  ...proposalsApi,
  ...runtimesApi,
};

export {
  getSessionToken, setSessionToken, clearSessionToken, subscribeUnauthorized,
  hasRejectedSession,
} from "../shared/api/http";
export { subscribeEvents, getSseStatus, subscribeSseStatus } from "../shared/live/sse";
export type { AnvilEvent } from "../shared/live/sse";

export * from "../features/tasks/api/tasks";
export * from "../features/workflow/api/workflows";
export * from "../features/roles-runtime/api/runs";
export * from "../features/roles-runtime/api/sandbox";
export * from "../features/roles-runtime/api/roles";
export * from "../features/knowledge/api/knowledge";
export * from "../features/knowledge/api/lessons";
export * from "../features/inbox/api/inbox";
export * from "../features/tasks/api/board";
export * from "../features/tasks/api/findings";
export * from "../features/tasks/api/qualityReviews";
export * from "../features/tasks/api/channels";
export * from "../features/templates/api/workflowTemplates";
export * from "../shared/api/tooling";
export * from "../shared/api/governance";
export * from "../features/tasks/api/reminders";
export * from "../features/roles-runtime/api/proposals";
export * from "../features/roles-runtime/api/runtimes";
