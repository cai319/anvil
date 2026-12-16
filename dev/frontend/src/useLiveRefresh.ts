import { useEffect, useRef } from "react";
import { subscribeEvents, type AnvilEvent } from "./api/client";
import {
  RefreshCoordinator,
  shouldResetSharedScope,
  type RefreshContext,
  type SubscriptionHandle,
} from "./refreshCoordinator";

/**
 * 统一的实时刷新 React 适配器（协调逻辑在 refreshCoordinator.ts）。
 *
 * - 同一 `scope`（页面/任务）共享一个 RefreshCoordinator：一个 SSE 订阅、一套
 *   合并/可见性/重连补拉/中断策略，多个消费者同周期刷新；
 * - SSE `task` 事件由调用方通过 `match` 做精确 task_id/版本匹配；
 * - 轮询间隔、tick 最小间隔、隐藏页签门控、重连补拉一次与终态不轮询均由
 *   协调器统一执行；
 * - `resetKey`（如任务 ID）变化时中断在途请求并重新开始（过期请求丢弃）。
 */
interface LiveRefreshOptions {
  /** 只响应这些 topic；省略表示全部。 */
  topics?: readonly string[];
  /** 自定义匹配（优先于 topics）。 */
  match?: (ev: AnvilEvent) => boolean;
  /** 每个事件都会回调（不受节流影响），用于增量更新。 */
  onEvent?: (ev: AnvilEvent) => void;
  /** 轮询间隔；默认 30000，传 null 关闭。 */
  pollMs?: number | null;
  /** tick 事件的最小刷新间隔；默认 10000。 */
  tickMinGapMs?: number;
  /** 事件触发的全局最小刷新间隔；默认 1000。 */
  minGapMs?: number;
  /** 是否在挂载时立即执行一次；默认 true。 */
  initial?: boolean;
  /** 是否启用；默认 true。 */
  enabled?: boolean;
  /** 共享刷新协调器作用域（例如 `task:<id>` / `page:lobby`）。 */
  scope?: string;
  /** 作用域内切换任务/视图的键：变化时中断旧请求并重新初始加载。 */
  resetKey?: string | number;
}

const DEFAULT_POLL_MS = 30_000;
const DEFAULT_TICK_GAP_MS = 10_000;
const DEFAULT_MIN_GAP_MS = 1_000;

/**
 * 页面是否可见。后台/最小化的浏览器页签不发起任何刷新（含 SSE/tick 触发），
 * 等切回前台时由协调器统一补拉一次。
 */
export function isPageVisible(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

interface CoordinatorHub {
  coordinator: RefreshCoordinator;
  unsubscribeEvents: () => void;
  users: number;
}

const scopeHubs = new Map<string, CoordinatorHub>();

function createHub(): CoordinatorHub {
  const coordinator = new RefreshCoordinator({ isVisible: isPageVisible });
  const unsubscribeEvents = subscribeEvents((ev) => {
    coordinator.notifyEvent(ev);
  });
  return { coordinator, unsubscribeEvents, users: 0 };
}

function acquireHub(scope?: string): CoordinatorHub {
  if (scope) {
    let hub = scopeHubs.get(scope);
    if (!hub) {
      hub = createHub();
      scopeHubs.set(scope, hub);
    }
    hub.users += 1;
    return hub;
  }
  const hub = createHub();
  hub.users = 1;
  return hub;
}

function releaseHub(hub: CoordinatorHub, scope?: string): void {
  hub.users -= 1;
  if (hub.users > 0) return;
  hub.unsubscribeEvents();
  hub.coordinator.dispose();
  if (scope && scopeHubs.get(scope) === hub) scopeHubs.delete(scope);
}

export function useLiveRefresh(
  refresh: (ctx: RefreshContext) => void | Promise<unknown>,
  options: LiveRefreshOptions = {},
): void {
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  const optsRef = useRef(options);
  optsRef.current = options;
  const hubRef = useRef<CoordinatorHub | null>(null);
  const subRef = useRef<SubscriptionHandle | null>(null);
  const lastResetKeyRef = useRef(options.resetKey);

  const {
    topics, pollMs, tickMinGapMs, minGapMs, scope, resetKey,
  } = options;
  const enabled = options.enabled !== false;
  const initial = options.initial !== false;
  const topicsKey = topics ? topics.join("|") : "*";
  const poll = pollMs === undefined ? DEFAULT_POLL_MS : pollMs;
  const tickGap = tickMinGapMs ?? DEFAULT_TICK_GAP_MS;
  const minGap = minGapMs ?? DEFAULT_MIN_GAP_MS;

  // 生命周期内持有共享协调器与唯一 SSE 订阅；卸载/换 scope 时释放。
  useEffect(() => {
    if (!enabled) return undefined;
    const hub = acquireHub(scope);
    hubRef.current = hub;
    const onVisibility = () => {
      hub.coordinator.setVisible(isPageVisible());
    };
    const onFocus = () => {
      if (isPageVisible()) hub.coordinator.setVisible(true);
    };
    hub.coordinator.setVisible(isPageVisible());
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("focus", onFocus);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("focus", onFocus);
      if (hubRef.current === hub) hubRef.current = null;
      releaseHub(hub, scope);
    };
  }, [enabled, scope]);

  useEffect(() => {
    if (!enabled) return undefined;
    const hub = hubRef.current;
    if (!hub) return undefined;
    const coordinator = hub.coordinator;
    if (shouldResetSharedScope(lastResetKeyRef.current, resetKey)) {
      coordinator.reset();
    }
    lastResetKeyRef.current = resetKey;
    const handle = coordinator.subscribe({
      refresh: (ctx) => refreshRef.current(ctx),
      match: (ev) => {
        const opts = optsRef.current;
        return opts.match
          ? opts.match(ev as AnvilEvent)
          : !opts.topics || opts.topics.includes(ev.topic);
      },
      onEvent: (ev) => {
        optsRef.current.onEvent?.(ev as AnvilEvent);
      },
      pollMs: poll,
      tickMinGapMs: tickGap,
      minGapMs: minGap,
      initial,
      enabled: true,
    });
    subRef.current = handle;
    return () => {
      if (subRef.current === handle) subRef.current = null;
      handle();
    };
  }, [enabled, initial, topicsKey, resetKey]);

  // 轮询/节流参数变化（例如任务加载为终态后关闭轮询）就地更新订阅，
  // 不重建订阅：否则会短暂退订到 0 并触发 dispose，中止同一轮首屏刷新。
  useEffect(() => {
    if (!enabled) return;
    subRef.current?.update({
      pollMs: poll,
      tickMinGapMs: tickGap,
      minGapMs: minGap,
    });
  }, [enabled, poll, tickGap, minGap]);
}
