import { tasksApi } from "./tasks";
import { workflowsApi } from "./workflows";
import { runsApi } from "./runs";
import { sandboxApi } from "./sandbox";
import { rolesApi } from "./roles";
import { knowledgeApi } from "./knowledge";
import { lessonsApi } from "./lessons";
import { inboxApi } from "./inbox";
import { boardApi } from "./board";
import { findingsApi } from "./findings";
import { channelsApi } from "./channels";
import { workflowTemplatesApi } from "./workflowTemplates";
import { toolingApi } from "./tooling";
import { governanceApi } from "./governance";
import { remindersApi } from "./reminders";
import { proposalsApi } from "./proposals";
import { runtimesApi } from "./runtimes";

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
} from "./http";
export { subscribeEvents, getSseStatus, subscribeSseStatus } from "./sse";
export type { AnvilEvent } from "./sse";

export * from "./tasks";
export * from "./workflows";
export * from "./runs";
export * from "./sandbox";
export * from "./roles";
export * from "./knowledge";
export * from "./lessons";
export * from "./inbox";
export * from "./board";
export * from "./findings";
export * from "./channels";
export * from "./workflowTemplates";
export * from "./tooling";
export * from "./governance";
export * from "./reminders";
export * from "./proposals";
export * from "./runtimes";
