/**
 * Pure helpers behind the React error boundary. The class component lives in
 * `components/ErrorBoundary.tsx`; the string/reset logic is kept here so it can
 * be tested in the node-only vitest environment.
 */

export const DEFAULT_BOUNDARY_MESSAGE = "页面渲染出错，可重试或刷新。";

/** Human-readable message for an error that escaped render. */
export function boundaryErrorMessage(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message;
  if (typeof error === "string" && error.trim()) return error;
  return DEFAULT_BOUNDARY_MESSAGE;
}

/** Reset a boundary when navigation changes the page-level reset key. */
export function shouldResetBoundary(previous: unknown, next: unknown): boolean {
  return previous !== next;
}
