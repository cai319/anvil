import type { components } from "./schema";
import { ApiError } from "./errors";
import { isRequestTimingEnabled, nowMs, recordRequest } from "./requestTiming";
import { createRequestSignal, shouldClearSession } from "./requestControl";
import { invalidateForMutation, resetQueryCache } from "../queryCache";

export const BASE = "/api/v1";

export type Schemas = components["schemas"];

export async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    // FastAPI 的错误原因在响应体 detail 里；只显示状态码会丢失最有用的诊断信息。
    const raw = await res.text().catch(() => "");
    let detail: unknown = raw.trim();
    let detailText = raw.trim();
    try {
      const parsed = JSON.parse(raw);
      if (typeof parsed?.detail === "string") {
        detail = parsed.detail;
        detailText = parsed.detail;
      } else if (parsed?.detail != null) {
        detail = parsed.detail;
        detailText = JSON.stringify(parsed.detail);
      }
    } catch {
      // 非 JSON 响应：保留原文
    }
    throw new ApiError(
      detailText ? `${res.status} ${res.statusText}: ${detailText}` : `${res.status} ${res.statusText}`,
      res.status,
      detail,
    );
  }
  return res.json() as Promise<T>;
}

// 人类 token 由首次启动配对/设置页写入 localStorage；不再提供公开默认 token。
const ENV_TOKEN = (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_ANVIL_TOKEN;

/** 401 已经发生过；晚注册的订阅者也要立即收到，避免错过首个失败请求。 */
let sessionRejected = false;

export function hasRejectedSession(): boolean {
  return sessionRejected;
}

export function getSessionToken(): string {
  // 用户重新输入/更新过的 token 优先于构建期注入的 token，否则后端换
  // token 后，旧 ENV_TOKEN 会一直覆盖 TokenGate 保存的新值。
  if (typeof localStorage !== "undefined") {
    const stored = localStorage.getItem("anvil-session");
    if (stored) return stored;
  }
  return ENV_TOKEN || "";
}

export function setSessionToken(token: string): void {
  sessionRejected = false;
  if (typeof localStorage !== "undefined") {
    localStorage.setItem("anvil-session", token.trim());
  }
}

/** Drop the stored human token (used when the backend answers 401). */
export function clearSessionToken(): void {
  if (typeof localStorage !== "undefined") {
    localStorage.removeItem("anvil-session");
  }
}

type UnauthorizedListener = () => void;
const unauthorizedListeners = new Set<UnauthorizedListener>();

type AuthCleanup = () => void;
const authCleanupHooks = new Set<AuthCleanup>();

/**
 * Register module-level cleanup that must run when the backend rejects the
 * session (e.g. closing the shared SSE connection). Keeps `http` independent
 * of the modules it cleans up.
 */
export function registerAuthCleanup(cleanup: AuthCleanup): void {
  authCleanupHooks.add(cleanup);
}

/**
 * Subscribe to 401 responses. The app uses this to send the user back to
 * TokenGate without a full reload. Listeners fire after the token is cleared.
 */
export function subscribeUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener);
  // 首个 401 可能在父组件 effect 注册之前就返回（子组件先发请求）。
  // 立即补发一次，TokenGate 不会因为错过早期事件而停留在已登录界面。
  if (sessionRejected) {
    try {
      listener();
    } catch {
      /* 单个订阅者异常不影响注册 */
    }
  }
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

function notifyUnauthorized(): void {
  sessionRejected = true;
  clearSessionToken();
  // Never reuse another session's cached lists after the token is rejected.
  resetQueryCache();
  for (const cleanup of Array.from(authCleanupHooks)) {
    try {
      cleanup();
    } catch {
      /* 单个清理异常不影响其他消费者 */
    }
  }
  for (const fn of Array.from(unauthorizedListeners)) {
    try {
      fn();
    } catch {
      /* 单个订阅者异常不影响其他消费者 */
    }
  }
}

const nativeFetch = typeof window !== "undefined" ? window.fetch.bind(window) : fetch;

/** 所有 /api/v1 请求统一带人类会话头；显式传入的 role 优先。 */
export function authFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
  if (url.startsWith(BASE)) {
    const headers = new Headers(init.headers || {});
    const token = getSessionToken();
    if (!headers.has("X-Anvil-Session") && token) headers.set("X-Anvil-Session", token);
    if (!headers.has("X-Anvil-Role")) headers.set("X-Anvil-Role", "human");
    init = { ...init, headers };
  }
  const timingEnabled = isRequestTimingEnabled();
  const startedAt = timingEnabled ? nowMs() : 0;
  const method = String(init.method || "GET").toUpperCase();
  // 统一超时 + 调用方取消：挂起的请求不会永久卡住页面。
  const { signal, cleanup } = createRequestSignal(init.signal);
  const response = nativeFetch(input, { ...init, signal }).finally(cleanup);
  response.then(
    (res) => {
      if (url.startsWith(BASE) && shouldClearSession(res.status)) notifyUnauthorized();
      if (timingEnabled) {
        // Measure until response headers arrive; body read time is not included.
        recordRequest({
          url,
          method,
          startedAt,
          endedAt: nowMs(),
          status: res.status,
          ok: res.ok,
        });
      }
    },
    () => {
      if (timingEnabled) recordRequest({ url, method, startedAt, endedAt: nowMs(), ok: false });
    },
  );
  return response;
}

export function req(method: string, path: string, body?: unknown, role?: string): Promise<Response> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const token = getSessionToken();
  if (token) headers["X-Anvil-Session"] = token;
  if (role) headers["X-Anvil-Role"] = role;
  return authFetch(`${BASE}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  }).then((response) => {
    // Successful mutations invalidate the shared lists they can change, so the
    // page's own post-mutation refresh cannot read a stale cached value.
    if (response.ok) invalidateForMutation(method, path);
    return response;
  });
}
