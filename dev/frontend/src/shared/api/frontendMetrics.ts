/**
 * #491 frontend request-chain metrics.
 *
 * Every `/api/v1` request routed through `authFetch` records:
 * - a client-generated `X-Request-Id` (echoed by the backend access log and run
 *   logs) plus the response's `X-Request-Id`;
 * - latency, status and normalized path;
 * - error count and first-load timing.
 *
 * Counters are bounded and always-on but tiny; `reportFrontendChainMetrics`
 * drains the pending delta and posts it to `/api/v1/system/frontend-metrics`,
 * where `/api/v1/system/metrics` exposes it as `slo.frontend_chain`.
 * Each POST carries only the delta since the previous successful flush, so the
 * backend totals are cumulative without double counting.
 */
import { getRequestStats, isRequestTimingEnabled, normalizeRequestPath, nowMs } from "./requestTiming";
import { getSessionToken } from "./http";

export interface FrontendChainSample {
  request_id: string;
  method: string;
  path: string;
  status?: number;
  duration_ms: number;
  ok: boolean;
}

export interface FrontendChainDelta {
  client_id: string;
  captured_at: string;
  requests_total: number;
  errors_total: number;
  latencies_ms: number[];
  first_load_ms: number | null;
  by_path: Record<string, number>;
  samples: FrontendChainSample[];
}

export interface FrontendChainRecord {
  requestId?: string | null;
  responseRequestId?: string | null;
  url: string;
  method?: string;
  status?: number;
  ok?: boolean;
  durationMs: number;
}

const MAX_LATENCY_SAMPLES = 1000;
const MAX_PATH_KEYS = 200;
const MAX_SAMPLES = 100;
const MAX_RECENT_IDS = 50;
const MAX_ID_DURATION = 64;

function newClientId(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObj?.randomUUID) return `web-${cryptoObj.randomUUID().slice(0, 8)}`;
  return `web-${Math.random().toString(36).slice(2, 10)}`;
}

const clientId = newClientId();

interface PendingState {
  requests: number;
  errors: number;
  latencies: number[];
  droppedLatencies: number[];
  byPath: Record<string, number>;
  samples: FrontendChainSample[];
  firstLoadMs: number | null;
  firstLoadSent: boolean;
}

interface LifetimeState {
  requests: number;
  errors: number;
  lastRequestMs: number | null;
  recentRequestIds: string[];
}

function emptyPending(): PendingState {
  return {
    requests: 0,
    errors: 0,
    latencies: [],
    droppedLatencies: [],
    byPath: {},
    samples: [],
    firstLoadMs: null,
    firstLoadSent: false,
  };
}

let pending: PendingState = emptyPending();
let lifetime: LifetimeState = { requests: 0, errors: 0, lastRequestMs: null, recentRequestIds: [] };

function sanitizeRequestId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > MAX_ID_DURATION) return null;
  if (!/^[A-Za-z0-9._:-]+$/.test(trimmed)) return null;
  return trimmed;
}

function percentile(values: number[], p: number): number {
  if (!values.length) return 0;
  const ordered = [...values].sort((a, b) => a - b);
  if (ordered.length === 1) return ordered[0];
  const rank = (ordered.length - 1) * (p / 100);
  const lower = Math.floor(rank);
  const upper = Math.ceil(rank);
  if (lower === upper) return ordered[lower];
  const weight = rank - lower;
  return ordered[lower] * (1 - weight) + ordered[upper] * weight;
}

export function recordFrontendChainRequest(record: FrontendChainRecord): void {
  const duration = Math.max(0, Number(record.durationMs) || 0);
  const status = record.status ?? 0;
  const ok = record.ok !== undefined ? record.ok : status > 0 && status < 400;
  const method = String(record.method || "GET").toUpperCase();
  const path = normalizeRequestPath(record.url);
  const requestId = sanitizeRequestId(record.responseRequestId) ?? sanitizeRequestId(record.requestId);

  pending.requests += 1;
  if (!ok) pending.errors += 1;
  if (pending.latencies.length < MAX_LATENCY_SAMPLES) pending.latencies.push(duration);
  else pending.droppedLatencies.push(duration);
  if (Object.prototype.hasOwnProperty.call(pending.byPath, path)
      || Object.keys(pending.byPath).length < MAX_PATH_KEYS) {
    pending.byPath[path] = (pending.byPath[path] || 0) + 1;
  }
  if (requestId) {
    pending.samples.push({
      request_id: requestId,
      method,
      path,
      status: status || undefined,
      duration_ms: Math.round(duration * 100) / 100,
      ok,
    });
    if (pending.samples.length > MAX_SAMPLES) pending.samples.shift();
  }

  lifetime.requests += 1;
  if (!ok) lifetime.errors += 1;
  lifetime.lastRequestMs = duration;
  if (requestId) {
    lifetime.recentRequestIds.push(requestId);
    if (lifetime.recentRequestIds.length > MAX_RECENT_IDS) {
      lifetime.recentRequestIds.shift();
    }
  }
}

export function peekFrontendChainStats(): {
  requests: number;
  errors: number;
  errorRate: number;
  p50Ms: number;
  p95Ms: number;
  lastRequestMs: number | null;
  recentRequestIds: string[];
} {
  const values = pending.latencies;
  return {
    requests: lifetime.requests,
    errors: lifetime.errors,
    errorRate: lifetime.requests ? lifetime.errors / lifetime.requests : 0,
    p50Ms: percentile(values, 50),
    p95Ms: percentile(values, 95),
    lastRequestMs: lifetime.lastRequestMs,
    recentRequestIds: [...lifetime.recentRequestIds],
  };
}

export function resetFrontendChainMetrics(): void {
  pending = emptyPending();
  lifetime = { requests: 0, errors: 0, lastRequestMs: null, recentRequestIds: [] };
}

function currentFirstLoadMs(): number | null {
  if (!isRequestTimingEnabled()) return null;
  const stats = getRequestStats();
  return stats.firstLoadMs;
}

export function drainFrontendChainDelta(): FrontendChainDelta | null {
  if (pending.requests === 0 && pending.droppedLatencies.length === 0) return null;
  const firstLoad = pending.firstLoadSent ? null : (pending.firstLoadMs ?? currentFirstLoadMs());
  const delta: FrontendChainDelta = {
    client_id: clientId,
    captured_at: new Date().toISOString(),
    requests_total: pending.requests,
    errors_total: pending.errors,
    latencies_ms: [...pending.latencies, ...pending.droppedLatencies].map(
      (value) => Math.round(value * 100) / 100,
    ),
    first_load_ms: firstLoad,
    by_path: { ...pending.byPath },
    samples: [...pending.samples],
  };
  pending = emptyPending();
  if (firstLoad !== null) pending.firstLoadSent = true;
  return delta;
}

function mergeDeltaBack(delta: FrontendChainDelta): void {
  pending.requests += delta.requests_total;
  pending.errors += delta.errors_total;
  const merged = [...delta.latencies_ms];
  if (pending.latencies.length < MAX_LATENCY_SAMPLES) {
    const room = MAX_LATENCY_SAMPLES - pending.latencies.length;
    pending.latencies.push(...merged.slice(0, room));
    pending.droppedLatencies.push(...merged.slice(room));
  } else {
    pending.droppedLatencies.push(...merged);
  }
  for (const [path, count] of Object.entries(delta.by_path)) {
    if (Object.prototype.hasOwnProperty.call(pending.byPath, path)
        || Object.keys(pending.byPath).length < MAX_PATH_KEYS) {
      pending.byPath[path] = (pending.byPath[path] || 0) + count;
    }
  }
  pending.samples = [...delta.samples, ...pending.samples].slice(-MAX_SAMPLES);
  if (delta.first_load_ms !== null && !pending.firstLoadSent) {
    pending.firstLoadMs = delta.first_load_ms;
  }
}

export async function reportFrontendChainMetrics(
  fetchImpl: typeof fetch = fetch,
): Promise<boolean> {
  const delta = drainFrontendChainDelta();
  if (!delta) return false;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Anvil-Role": "human",
  };
  const token = getSessionToken();
  if (token) headers["X-Anvil-Session"] = token;
  try {
    const response = await fetchImpl("/api/v1/system/frontend-metrics", {
      method: "POST",
      headers,
      body: JSON.stringify(delta),
      keepalive: true,
    });
    if (!response.ok) {
      mergeDeltaBack(delta);
      return false;
    }
    return true;
  } catch {
    mergeDeltaBack(delta);
    return false;
  }
}

export function startFrontendChainReporting(options?: {
  intervalMs?: number;
  fetchImpl?: typeof fetch;
}): () => void {
  const intervalMs = options?.intervalMs ?? 30_000;
  const fetchImpl = options?.fetchImpl ?? fetch;
  const timer = setInterval(() => {
    void reportFrontendChainMetrics(fetchImpl);
  }, intervalMs);
  const flushOnHide = () => {
    void reportFrontendChainMetrics(fetchImpl);
  };
  if (typeof window !== "undefined") {
    window.addEventListener("pagehide", flushOnHide);
  }
  void reportFrontendChainMetrics(fetchImpl);
  return () => {
    clearInterval(timer);
    if (typeof window !== "undefined") {
      window.removeEventListener("pagehide", flushOnHide);
    }
  };
}

export { nowMs };
