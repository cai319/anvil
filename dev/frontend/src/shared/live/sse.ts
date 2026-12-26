import { noteDiagnostic } from "../api/frontendMetrics";
import { BASE, getSessionToken, registerAuthCleanup } from "../api/http";
import { invalidateForEvent } from "../data/queryCache";
import {
  INITIAL_SSE_STATUS,
  reduceSseStatus,
  type SseStatus,
  type SseStatusEvent,
} from "./sseState";
import {
  EVENT_SCHEMA_VERSION,
  type AnvilEvent,
  type ConnectedPayload,
  type ProposalPayload,
  type SseTopic,
  type TaskPayload,
  type TickPayload,
} from "../../api/sseEvents.generated";

export type { AnvilEvent, SseTopic } from "../../api/sseEvents.generated";

const SSE_TOPICS: ReadonlySet<SseTopic> = new Set<SseTopic>([
  "connected",
  "tick",
  "task",
  "proposal",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Validate a raw SSE frame against the generated discriminated union.
 *
 * Returns ``null`` for unknown topics or malformed envelopes so a future
 * backend topic cannot silently leak an unchecked payload into the UI. The
 * switch is what makes the union discriminated: each branch carries its own
 * payload type to consumers.
 */
export function parseAnvilEvent(raw: unknown): AnvilEvent | null {
  if (!isRecord(raw)) return null;
  const rawTopic = raw.topic;
  if (typeof rawTopic !== "string" || !SSE_TOPICS.has(rawTopic as SseTopic)) return null;
  const topic = rawTopic as SseTopic;
  const payload = isRecord(raw.payload) ? raw.payload : {};
  const at = typeof raw.at === "string" ? raw.at : "";
  const eventSchemaVersion =
    typeof raw.event_schema_version === "number"
      ? raw.event_schema_version
      : EVENT_SCHEMA_VERSION;
  switch (topic) {
    case "connected":
      return { topic, payload: payload as ConnectedPayload, event_schema_version: eventSchemaVersion, at };
    case "tick":
      return { topic, payload: payload as TickPayload, event_schema_version: eventSchemaVersion, at };
    case "task":
      return { topic, payload: payload as TaskPayload, event_schema_version: eventSchemaVersion, at };
    case "proposal":
      return { topic, payload: payload as ProposalPayload, event_schema_version: eventSchemaVersion, at };
    default:
      return null;
  }
}

/** 订阅 SSE 事件流（§11.2），返回取消订阅函数。 */
// 全应用共享一条 SSE 连接：HTTP/1.1 每域名最多 6 个连接，
// 每个页面各开一条会把连接池占满，导致后续请求排队、页面像卡死。
type EventListener = (ev: AnvilEvent) => void;
const RETRY_BASE_MS = 1_000;
const RETRY_MAX_MS = 30_000;
let sharedES: EventSource | null = null;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let retryAttempt = 0;
let everConnected = false;
const listeners = new Set<EventListener>();

// 连接状态是用户可见的：断线/重连时应用外壳展示提示（见 App.tsx）。
let sseStatus: SseStatus = INITIAL_SSE_STATUS;
const sseStatusListeners = new Set<(status: SseStatus) => void>();

function setSseStatus(event: SseStatusEvent) {
  const next = reduceSseStatus(sseStatus, event);
  if (next === sseStatus) return;
  sseStatus = next;
  for (const fn of Array.from(sseStatusListeners)) {
    try {
      fn(sseStatus);
    } catch {
      /* 单个订阅者异常不影响其他消费者 */
    }
  }
}

/** Current SSE connection status (used to seed the shell banner state). */
export function getSseStatus(): SseStatus {
  return sseStatus;
}

/** Subscribe to SSE connection status changes; fires immediately with the current one. */
export function subscribeSseStatus(listener: (status: SseStatus) => void): () => void {
  sseStatusListeners.add(listener);
  listener(sseStatus);
  return () => {
    sseStatusListeners.delete(listener);
  };
}

/**
 * Invalidate the shared query cache for one typed SSE event (#490).
 *
 * Task events carry `task_id` (and usually `workflow_id`), so only that
 * task's detail/workflow/job caches are evicted; unrelated tasks stay cached.
 * Exported so the invalidation rules are covered by tests without a DOM.
 */
export function invalidateForAnvilEvent(ev: Pick<AnvilEvent, "topic" | "payload">): void {
  invalidateForEvent(ev.topic, { ...ev.payload });
}

function notifyEvent(ev: AnvilEvent) {
  // 先失效共享缓存，再通知订阅者：任何订阅者的 refresher 都会看到 stale 状态，
  // 而不会先读到尚未失效的旧缓存。
  invalidateForAnvilEvent(ev);
  // 快照遍历 + 单订阅者隔离：一个组件抛错不能杀死整条事件流。
  for (const fn of Array.from(listeners)) {
    try {
      fn(ev);
    } catch {
      /* 单个订阅者异常不影响其他消费者 */
    }
  }
}

function clearRetry() {
  if (retryTimer !== null) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
}

function scheduleReconnect() {
  if (retryTimer !== null || listeners.size === 0 || !getSessionToken()) return;
  const base = Math.min(RETRY_MAX_MS, RETRY_BASE_MS * 2 ** retryAttempt);
  retryAttempt += 1;
  // ±20% 抖动，避免多标签页同时重连。
  const delay = Math.round(base * (0.8 + Math.random() * 0.4));
  retryTimer = setTimeout(() => {
    retryTimer = null;
    if (listeners.size > 0) ensureEventSource();
  }, delay);
}

function closeShared() {
  clearRetry();
  if (sharedES) {
    sharedES.close();
    sharedES = null;
    setSseStatus("closed");
  }
}

function ensureEventSource(): EventSource | null {
  // 不能复用 CLOSED 的共享连接：浏览器在 401/403 后会关闭且不再自动重连。
  if (sharedES && sharedES.readyState !== EventSource.CLOSED) return sharedES;
  if (sharedES) closeShared();
  const token = getSessionToken();
  if (!token) {
    setSseStatus("closed");
    return null;
  }
  setSseStatus("connecting");
  const es = new EventSource(`${BASE}/events?token=${encodeURIComponent(token)}`);
  es.onopen = () => {
    noteDiagnostic("stream_connected");
    retryAttempt = 0;
    setSseStatus("open");
  };
  // 服务端握手是命名事件，不会触发 onmessage；重连成功后用它补拉一次。
  es.addEventListener("connected", (frame) => {
    // The handshake carries health even on a first open during an outage.
    // Keep initial page data loads separate from reconnect invalidation.
    let payload: ConnectedPayload = {};
    try {
      const ev = parseAnvilEvent(JSON.parse((frame as MessageEvent).data));
      if (ev?.topic === "connected") payload = ev.payload;
    } catch {
      /* 兼容不带 JSON 的旧握手 */
    }
    setSseStatus({ scheduler: payload.stalled_phase });
    retryAttempt = 0;
    setSseStatus("connected");
    if (everConnected) {
      notifyEvent({
        topic: "connected",
        payload,
        event_schema_version: EVENT_SCHEMA_VERSION,
        at: new Date().toISOString(),
      });
    }
    everConnected = true;
  });
  es.onmessage = (e) => {
    try {
      const ev = parseAnvilEvent(JSON.parse(e.data));
      if (ev?.topic === "tick") setSseStatus({ scheduler: ev.payload.stalled_phase });
      if (ev) notifyEvent(ev);
    } catch {
      /* 忽略无法解析的心跳/其他行 */
    }
  };
  es.onerror = () => {
    if (sharedES !== es) return;
    sharedES = null;
    es.close();
    noteDiagnostic("stream_disconnected");
    setSseStatus("error");
    scheduleReconnect();
  };
  sharedES = es;
  return es;
}

export function subscribeEvents(onEvent: EventListener): () => void {
  listeners.add(onEvent);
  ensureEventSource();
  return () => {
    listeners.delete(onEvent);
    if (listeners.size === 0) {
      closeShared();
      everConnected = false;
      retryAttempt = 0;
    }
  };
}

// A rejected session must tear down the shared connection so a retry cannot
// reuse the closed-after-401 EventSource.
registerAuthCleanup(closeShared);
