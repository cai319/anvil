/**
 * v1.70 M0 frontend baseline helper.
 *
 * Counts API requests per normalized path / method and records first-load
 * timing between explicit marks. Disabled by default; the dev entrypoint
 * enables it and exposes `window.__anvilPerf` for manual benchmarks. Keeping
 * the state aggregation here (instead of an unbounded request log) bounds
 * memory during long sessions.
 */

export interface RequestTimingRecord {
  url: string;
  method?: string;
  startedAt: number;
  endedAt: number;
  status?: number;
  ok?: boolean;
  requestId?: string | null;
}

export interface RequestTimingStats {
  enabled: boolean;
  total: number;
  byPath: Record<string, number>;
  byMethod: Record<string, number>;
  errorCount: number;
  lastRequestMs: number | null;
  firstLoadStartedAt: number | null;
  firstLoadReadyAt: number | null;
  firstLoadMs: number | null;
}

interface RequestTimingState {
  enabled: boolean;
  total: number;
  byPath: Record<string, number>;
  byMethod: Record<string, number>;
  errorCount: number;
  lastRequestMs: number | null;
  firstLoadStartedAt: number | null;
  firstLoadReadyAt: number | null;
}

const state: RequestTimingState = {
  enabled: false,
  total: 0,
  byPath: {},
  byMethod: {},
  errorCount: 0,
  lastRequestMs: null,
  firstLoadStartedAt: null,
  firstLoadReadyAt: null,
};

export function newRequestId(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObj?.randomUUID) return cryptoObj.randomUUID().replace(/-/g, "").slice(0, 12);
  return Math.random().toString(16).slice(2, 14).padEnd(12, "0");
}

export function nowMs(): number {
  if (typeof performance !== "undefined" && typeof performance.now === "function") {
    return performance.now();
  }
  return Date.now();
}

export function setRequestTimingEnabled(enabled: boolean): void {
  state.enabled = enabled;
}

export function isRequestTimingEnabled(): boolean {
  return state.enabled;
}

export function resetRequestTiming(): void {
  state.total = 0;
  state.byPath = {};
  state.byMethod = {};
  state.errorCount = 0;
  state.lastRequestMs = null;
  state.firstLoadStartedAt = null;
  state.firstLoadReadyAt = null;
}

export function markFirstLoadStarted(at: number = nowMs()): void {
  state.firstLoadStartedAt = at;
}

export function markFirstLoadReady(at: number = nowMs()): void {
  state.firstLoadReadyAt = at;
}

/** Normalize an absolute or relative API URL to a query-less pathname. */
export function normalizeRequestPath(url: string): string {
  try {
    return new URL(url, "http://anvil.local").pathname;
  } catch {
    return url.split("?")[0];
  }
}

export function recordRequest(record: RequestTimingRecord): void {
  if (!state.enabled) return;
  const method = (record.method || "GET").toUpperCase();
  const path = normalizeRequestPath(record.url);
  state.total += 1;
  state.byPath[path] = (state.byPath[path] || 0) + 1;
  state.byMethod[method] = (state.byMethod[method] || 0) + 1;
  if (record.ok === false || (record.status ?? 0) >= 400) {
    state.errorCount += 1;
  }
  state.lastRequestMs = Math.max(0, record.endedAt - record.startedAt);
}

export function getRequestStats(options?: { reset?: boolean }): RequestTimingStats {
  const firstLoadMs =
    state.firstLoadStartedAt !== null && state.firstLoadReadyAt !== null
      ? Math.max(0, state.firstLoadReadyAt - state.firstLoadStartedAt)
      : null;
  const stats: RequestTimingStats = {
    enabled: state.enabled,
    total: state.total,
    byPath: { ...state.byPath },
    byMethod: { ...state.byMethod },
    errorCount: state.errorCount,
    lastRequestMs: state.lastRequestMs,
    firstLoadStartedAt: state.firstLoadStartedAt,
    firstLoadReadyAt: state.firstLoadReadyAt,
    firstLoadMs,
  };
  if (options?.reset) resetRequestTiming();
  return stats;
}

/**
 * Expose the helper in the dev console:
 *   __anvilPerf.enable(); __anvilPerf.stats({reset:true})
 */
export function installRequestTimingDebug(target: object = globalThis): void {
  (target as Record<string, unknown>).__anvilPerf = {
    enable: (enabled = true) => setRequestTimingEnabled(enabled),
    stats: getRequestStats,
    markFirstLoadStarted,
    markFirstLoadReady,
    reset: resetRequestTiming,
  };
}
