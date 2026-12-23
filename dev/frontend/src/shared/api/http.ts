import type { components } from "../../api/schema";
import { ENV_TOKEN } from "./env";
import { ApiError } from "./errors";
import { isRequestTimingEnabled, newRequestId, nowMs, recordRequest } from "./requestTiming";
import { recordFrontendChainRequest, setDiagnosticLevel } from "./frontendMetrics";
import { createRequestSignal, shouldClearSession } from "./requestControl";
import { invalidateForMutation, resetQueryCache } from "../data/queryCache";

export const BASE = "/api/v1";

export type Schemas = components["schemas"];

/**
 * Build the unified ApiError from a non-2xx response. Used by both the legacy
 * `json()` helper and the generated typed client adapter so error envelopes
 * cannot diverge.
 */
export async function errorFromResponse(res: Response): Promise<ApiError> {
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
      // 结构化 detail（如 #305 的 dispatch 暂停）带可读 message 时优先展示，
      // 完整事实仍在 ApiError.detail 里供调用方判断。
      const readable = parsed.detail?.message;
      detailText = typeof readable === "string" && readable.trim()
        ? readable
        : JSON.stringify(parsed.detail);
    }
  } catch {
    // 非 JSON 响应：保留原文
  }
  return new ApiError(
    detailText ? `${res.status} ${res.statusText}: ${detailText}` : `${res.status} ${res.statusText}`,
    res.status,
    detail,
  );
}

export async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

// 人类 token 由首次启动配对/设置页写入 localStorage；不再提供公开默认 token。
const TOKEN_KEY = "anvil-session";
// 旧版本只写 TOKEN_KEY，无法区分“用户刚保存的新 token”和“构建期遗留的旧值”。
// 新版本额外打一个用户保存标记；只有带标记的 token 才有资格压过 ENV_TOKEN。
const USER_TOKEN_KEY = "anvil-session-user";

/** 401 已经发生过；晚注册的订阅者也要立即收到，避免错过首个失败请求。 */
let sessionRejected = false;

export function hasRejectedSession(): boolean {
  return sessionRejected;
}

export function getSessionToken(): string {
  // 优先级：用户显式保存的 token > 构建期 ENV_TOKEN > 迁移前的遗留 token。
  // 未标记的遗留值可能是旧构建注入的过期 token，不能反过来覆盖新配置。
  if (typeof localStorage !== "undefined") {
    const stored = localStorage.getItem(TOKEN_KEY);
    const userSaved = localStorage.getItem(USER_TOKEN_KEY) === "1";
    if (stored && userSaved) return stored;
    if (ENV_TOKEN) return ENV_TOKEN;
    if (stored) return stored;
    return "";
  }
  return ENV_TOKEN || "";
}

export function setSessionToken(token: string): void {
  sessionRejected = false;
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(TOKEN_KEY, token.trim());
    localStorage.setItem(USER_TOKEN_KEY, "1");
  }
}

/** Drop the stored human token (used when the backend answers 401). */
export function clearSessionToken(): void {
  if (typeof localStorage !== "undefined") {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_TOKEN_KEY);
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
  let clientRequestId = "";
  if (url.startsWith(BASE)) {
    const headers = new Headers(init.headers || {});
    const token = getSessionToken();
    if (!headers.has("X-Anvil-Session") && token) headers.set("X-Anvil-Session", token);
    if (!headers.has("X-Anvil-Role")) headers.set("X-Anvil-Role", "human");
    const existingId = headers.get("X-Request-Id");
    clientRequestId = existingId && /^[A-Za-z0-9._:-]{1,64}$/.test(existingId)
      ? existingId
      : newRequestId();
    headers.set("X-Request-Id", clientRequestId);
    init = { ...init, headers };
  }
  const timingEnabled = isRequestTimingEnabled();
  const startedAt = timingEnabled ? nowMs() : 0;
  const chainStartedAt = nowMs();
  const method = String(init.method || "GET").toUpperCase();
  // 统一超时 + 调用方取消：挂起的请求不会永久卡住页面。
  const { signal, cleanup } = createRequestSignal(init.signal);
  const response = nativeFetch(input, { ...init, signal }).finally(cleanup);
  response.then(
    (res) => {
      if (url.startsWith(BASE) && shouldClearSession(res.status)) notifyUnauthorized();
      const endedAt = nowMs();
      const responseHeader = (res.headers as { get?: (name: string) => string | null } | undefined)
        ?.get?.("X-Request-Id");
      if (timingEnabled) {
        // Measure until response headers arrive; body read time is not included.
        recordRequest({
          url,
          method,
          startedAt,
          endedAt,
          status: res.status,
          ok: res.ok,
          requestId: responseHeader || clientRequestId || null,
        });
      }
      if (url.startsWith("/api/v1")) {
        setDiagnosticLevel(res.headers?.get?.("X-Anvil-Log-Level"));
        recordFrontendChainRequest({
          requestId: clientRequestId || null,
          responseRequestId: responseHeader || null,
          url,
          method,
          status: res.status,
          ok: res.ok,
          durationMs: endedAt - chainStartedAt,
        });
      }
    },
    () => {
      if (init.signal?.aborted) return;
      const endedAt = nowMs();
      if (timingEnabled) {
        recordRequest({
          url, method, startedAt, endedAt, ok: false,
          requestId: clientRequestId || null,
        });
      }
      if (url.startsWith("/api/v1")) {
        recordFrontendChainRequest({
          requestId: clientRequestId || null,
          url,
          method,
          ok: false,
          durationMs: endedAt - chainStartedAt,
        });
      }
    },
  );
  return response;
}

export function req(
  method: string, path: string, body?: unknown, role?: string,
  opts?: { signal?: AbortSignal },
): Promise<Response> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const token = getSessionToken();
  if (token) headers["X-Anvil-Session"] = token;
  if (role) headers["X-Anvil-Role"] = role;
  return authFetch(`${BASE}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: opts?.signal,
  }).then((response) => {
    // Successful mutations invalidate the shared lists they can change, so the
    // page's own post-mutation refresh cannot read a stale cached value.
    if (response.ok) invalidateForMutation(method, path);
    return response;
  });
}
