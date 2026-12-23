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
import type { Schemas } from "./http";
import { getSessionToken } from "./http";

export interface FrontendChainSample {
  request_id: string;
  method: string;
  path: string;
  status?: number;
  duration_ms: number;
  ok: boolean;
}

type Diagnostic = Schemas["FrontendDiagnosticIn"];
const levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
let threshold = 1;
const MAX_EVENTS = 50;

export function setDiagnosticLevel(value?: string | null) {
  const index = levels.indexOf(value ?? "");
  if (index >= 0) threshold = index;
}

function priority(event: Diagnostic["event"]) {
  if (event === "request_ok" || event === "stream_connected") return 0;
  if (["network_error", "http_rejected", "stream_disconnected"].includes(event)) return 2;
  return 3;
}

export function noteDiagnostic(event: Diagnostic["event"], fields: Omit<Diagnostic, "event"> = {}) {
  if (priority(event) < threshold) return;
  const events = pending.diagnostics;
  events.push({ event, ...fields });
  if (events.length > MAX_EVENTS) {
    // Debug traffic must not evict the only report of a render failure.
    const lowest = Math.min(...events.map((item) => priority(item.event)));
    events.splice(events.findIndex((item) => priority(item.event) === lowest), 1);
  }
}

export interface FrontendChainDelta {
  client_id: string;
  captured_at: string;
  requests_total: number;
  errors_total: number;
  latencies_ms: number[];
  first_load_ms: number | null;
  by_path: Record<string, number>;
  diagnostics: Diagnostic[];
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
  byPath: Record<string, number>;
  diagnostics: Diagnostic[];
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
    diagnostics: [],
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
  const duration = Number.isFinite(record.durationMs) ? Math.max(0, record.durationMs) : 0;
  const status = record.status ?? 0;
  const ok = record.ok !== undefined ? record.ok : status > 0 && status < 400;
  const method = String(record.method || "GET").toUpperCase();
  const path = normalizeRequestPath(record.url);
  const requestId = sanitizeRequestId(record.responseRequestId) ?? sanitizeRequestId(record.requestId);

  if (!/^\/api\/v1\/system\/(diagnostics|metrics|frontend-metrics)(\?|$)/.test(record.url)) {
    const event = ok ? "request_ok" : !status ? "network_error"
      : status >= 500 ? "http_error" : "http_rejected";
    noteDiagnostic(event, {
      request_id: requestId,
      operation: ["GET", "POST", "PUT", "PATCH", "DELETE"].includes(method)
        ? method as Diagnostic["operation"] : undefined,
      status: status >= 100 && status <= 599 ? status : undefined,
      duration_ms: Math.round(duration),
    });
  }
  pending.requests = Math.min(1_000_000, pending.requests + 1);
  if (!ok) pending.errors = Math.min(1_000_000, pending.errors + 1);
  if (pending.latencies.length < MAX_LATENCY_SAMPLES) pending.latencies.push(duration);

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
  threshold = 1;
  lifetime = { requests: 0, errors: 0, lastRequestMs: null, recentRequestIds: [] };
}

function currentFirstLoadMs(): number | null {
  if (!isRequestTimingEnabled()) return null;
  const stats = getRequestStats();
  return stats.firstLoadMs;
}

export function drainFrontendChainDelta(): FrontendChainDelta | null {
  if (pending.requests === 0 && pending.diagnostics.length === 0) return null;
  const firstLoad = pending.firstLoadSent ? null : (pending.firstLoadMs ?? currentFirstLoadMs());
  const delta: FrontendChainDelta = {
    client_id: clientId,
    captured_at: new Date().toISOString(),
    requests_total: pending.requests,
    errors_total: pending.errors,
    latencies_ms: pending.latencies.map(
      (value) => Math.round(value * 100) / 100,
    ),
    first_load_ms: firstLoad,
    by_path: { ...pending.byPath },
    diagnostics: pending.diagnostics.filter((item) => priority(item.event) >= threshold),
    samples: [...pending.samples],
  };
  pending = emptyPending();
  if (firstLoad !== null) pending.firstLoadSent = true;
  return delta;
}

function mergeDeltaBack(delta: FrontendChainDelta): void {
  pending.requests = Math.min(1_000_000, pending.requests + delta.requests_total);
  pending.errors = Math.min(1_000_000, pending.errors + delta.errors_total);
  pending.latencies = [...delta.latencies_ms, ...pending.latencies].slice(-MAX_LATENCY_SAMPLES);
  const newer = pending.diagnostics;
  pending.diagnostics = [];
  for (const { event, ...fields } of [...delta.diagnostics, ...newer]) noteDiagnostic(event, fields);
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
  let sending = false;
  let failures = 0;
  let skip = 0;
  const flush = async () => {
    if (sending || (!pending.requests && !pending.diagnostics.length)) return;
    sending = true;
    try {
      const ok = await reportFrontendChainMetrics(fetchImpl);
      failures = ok ? 0 : Math.min(3, failures + 1);
      skip = 2 ** failures - 1;
    } finally {
      sending = false;
    }
  };
  const timer = setInterval(() => {
    if (skip > 0) { skip -= 1; return; }
    void flush();
  }, intervalMs);
  const scriptError = () => noteDiagnostic("script_error");
  const rejection = (event: PromiseRejectionEvent) => {
    if (event.reason?.name !== "AbortError") noteDiagnostic("unhandled_rejection");
  };
  const flushOnHide = () => {
    void flush();
  };
  if (typeof window !== "undefined") {
    window.addEventListener("pagehide", flushOnHide);
    window.addEventListener("error", scriptError);
    window.addEventListener("unhandledrejection", rejection);
  }
  void flush();
  return () => {
    clearInterval(timer);
    if (typeof window !== "undefined") {
      window.removeEventListener("pagehide", flushOnHide);
      window.removeEventListener("error", scriptError);
      window.removeEventListener("unhandledrejection", rejection);
    }
  };
}

export { nowMs };
