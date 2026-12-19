import { createLatestRequestGate } from "./requestSequence";

export interface ScopedRequest {
  /** Signal passed to the fetch; aborted when superseded or cancelled. */
  signal: AbortSignal;
  /** True while this request is still the latest and not aborted. */
  isCurrent: () => boolean;
}

export interface RequestScope {
  /**
   * Start a new scoped request. Any previous request in this scope is
   * aborted and invalidated; the returned signal also follows `external`.
   */
  begin: (external?: AbortSignal | null) => ScopedRequest;
  /** Invalidate the latest request and abort it (unmount / id switch). */
  cancel: () => void;
}

/**
 * Per-resource request scope combining abort + sequence guards.
 *
 * Reusable across hooks with many independent loaders: each resource gets its
 * own scope so a slow/failed resource does not abort or overwrite another.
 */
export function createRequestScope(): RequestScope {
  const gate = createLatestRequestGate();
  let controller: AbortController | null = null;
  let removeExternal: (() => void) | null = null;

  const cleanupExternal = () => {
    removeExternal?.();
    removeExternal = null;
  };

  const cancel = () => {
    gate.invalidate();
    cleanupExternal();
    controller?.abort();
    controller = null;
  };

  const begin = (external?: AbortSignal | null): ScopedRequest => {
    const token = gate.begin();
    cleanupExternal();
    controller?.abort();
    const next = new AbortController();
    controller = next;
    if (external) {
      if (external.aborted) next.abort(external.reason);
      else {
        const onAbort = () => next.abort(external.reason);
        external.addEventListener("abort", onAbort, { once: true });
        removeExternal = () => external.removeEventListener("abort", onAbort);
      }
    }
    const signal = next.signal;
    return {
      signal,
      isCurrent: () => gate.isCurrent(token) && !signal.aborted,
    };
  };

  return { begin, cancel };
}
