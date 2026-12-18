/** Shared API layer: generated client/types, unified HTTP/errors, shared jobs. */
export * from "./generatedClient";
export * from "./errors";
export * from "./http";
export { jobsApi, isTerminalJobStatus, waitForBackgroundJob } from "./jobs";
