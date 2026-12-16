/**
 * Pure refresh coordinator (#450).
 *
 * One coordinator owns a page/task refresh scope:
 * - SSE task events are matched by exact task id + task version;
 * - matching events/tick/reconnect bursts are coalesced into one refresh cycle;
 * - multiple subscribers (e.g. task detail + role runtime + role sessions) in the
 *   same scope run together in one cycle and share the cycle AbortSignal;
 * - hidden tabs schedule nothing and pull once when visible again;
 * - terminal tasks pass ``pollMs: null`` + a tick-rejecting match so they never
 *   poll, while exact task events still pull once;
 * - stale/overflowing cycles are aborted and late completions discarded.
 *
 * This module has no React/DOM dependency so the scheduling rules are covered
 * by plain vitest tests; ``useLiveRefresh`` is the thin React adapter.
 */

export interface CoordinatorEvent {
  topic: string;
  payload?: Record<string, unknown>;
  at?: string;
  event_schema_version?: number;
}

export type RefreshReason =
  | "initial"
  | "event"
  | "tick"
  | "poll"
  | "visible"
  | "reconnect";

export interface RefreshContext {
  signal: AbortSignal;
  reason: RefreshReason;
}

export type RefreshCallback = (ctx: RefreshContext) => void | Promise<unknown>;

export interface RefreshSubscriberOptions {
  refresh: RefreshCallback;
  match?: (ev: CoordinatorEvent) => boolean;
  topics?: readonly string[];
  onEvent?: (ev: CoordinatorEvent) => void;
  pollMs?: number | null;
  tickMinGapMs?: number;
  minGapMs?: number;
  initial?: boolean;
  enabled?: boolean;
}

export interface SubscriberTiming {
  pollMs?: number | null;
  tickMinGapMs?: number;
  minGapMs?: number;
}

/**
 * Unsubscribe handle returned by `subscribe`. `update` lets a subscriber change
 * polling/tick timing in place; resubscribing just to apply timing changes
 * would transiently drop the last subscriber, abort the active cycle and
 * briefly kill polling for terminal tasks.
 */
export type SubscriptionHandle = (() => void) & {
  update: (timing: SubscriberTiming) => void;
};

export interface CoordinatorOptions {
  /** Current browser visibility; defaults to always visible for pure tests. */
  isVisible?: () => boolean;
  /** Clock injection; defaults to Date.now. */
  now?: () => number;
}

export const DEFAULT_POLL_MS = 30_000;
export const DEFAULT_TICK_GAP_MS = 10_000;
export const DEFAULT_MIN_GAP_MS = 1_000;
const SETTLE_WATCHDOG_MS = 45_000;

interface SubscriberState {
  id: number;
  refresh: RefreshCallback;
  match?: (ev: CoordinatorEvent) => boolean;
  topics?: readonly string[];
  onEvent?: (ev: CoordinatorEvent) => void;
  pollMs: number | null;
  tickMinGapMs: number;
  minGapMs: number;
  initialPending: boolean;
  enabled: boolean;
  due: number | null;
  reason: RefreshReason | null;
  lastRun: number;
  pollTimer: ReturnType<typeof setInterval> | null;
}

function topicMatches(state: SubscriberState, ev: CoordinatorEvent): boolean {
  if (state.match) return state.match(ev);
  return !state.topics || state.topics.includes(ev.topic);
}

export class RefreshCoordinator {
  private readonly isVisibleFn: () => boolean;
  private readonly nowFn: () => number;
  private readonly subscribers = new Map<number, SubscriberState>();
  private nextId = 1;
  private visible: boolean;
  private disposed = false;
  private running = false;
  private generation = 0;
  private controller: AbortController | null = null;
  private scheduleTimer: ReturnType<typeof setTimeout> | null = null;
  private watchdog: ReturnType<typeof setTimeout> | null = null;
  private microtaskScheduled = false;

  constructor(options: CoordinatorOptions = {}) {
    this.isVisibleFn = options.isVisible ?? (() => true);
    this.nowFn = options.now ?? (() => Date.now());
    this.visible = this.isVisibleFn();
  }

  get subscriberCount(): number {
    return this.subscribers.size;
  }

  subscribe(options: RefreshSubscriberOptions): SubscriptionHandle {
    if (this.disposed) {
      // A disposed coordinator is only reused through a fresh instance; keep
      // the adapter simple by allowing a clean no-op subscription.
      this.disposed = false;
    }
    const state: SubscriberState = {
      id: this.nextId++,
      refresh: options.refresh,
      match: options.match,
      topics: options.topics,
      onEvent: options.onEvent,
      pollMs: options.pollMs === undefined ? DEFAULT_POLL_MS : options.pollMs,
      tickMinGapMs: options.tickMinGapMs ?? DEFAULT_TICK_GAP_MS,
      minGapMs: options.minGapMs ?? DEFAULT_MIN_GAP_MS,
      initialPending: false,
      enabled: options.enabled !== false,
      due: null,
      reason: null,
      lastRun: 0,
      pollTimer: null,
    };
    this.subscribers.set(state.id, state);

    if (state.enabled && options.initial !== false) {
      if (this.isCurrentlyVisible()) {
        this.scheduleSub(state, "initial", this.nowFn());
      } else {
        state.initialPending = true;
      }
    }
    this.syncPollTimer(state);

    const unsubscribe = (() => {
      this.removeSubscriber(state.id);
    }) as SubscriptionHandle;
    unsubscribe.update = (timing) => {
      const current = this.subscribers.get(state.id);
      if (this.disposed || !current) return;
      if (timing.pollMs !== undefined) current.pollMs = timing.pollMs;
      if (timing.tickMinGapMs !== undefined) current.tickMinGapMs = timing.tickMinGapMs;
      if (timing.minGapMs !== undefined) current.minGapMs = timing.minGapMs;
      if (timing.pollMs !== undefined) {
        this.clearPollTimer(current);
        this.syncPollTimer(current);
      }
      if (
        current.due !== null && current.reason === "tick"
        && (timing.tickMinGapMs !== undefined || timing.minGapMs !== undefined)
      ) {
        const now = this.nowFn();
        const gap = Math.max(current.minGapMs, current.tickMinGapMs);
        current.due = Math.max(now, current.lastRun + gap);
        this.armTimer();
      }
    };
    return unsubscribe;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.generation += 1;
    this.abortActive();
    this.running = false;
    this.clearScheduled();
    for (const state of this.subscribers.values()) {
      this.clearPollTimer(state);
    }
    this.subscribers.clear();
  }

  /** Abort the active cycle, drop pending schedule and keep subscribers. */
  reset(): void {
    this.generation += 1;
    this.abortActive();
    this.running = false;
    this.clearScheduled();
    for (const state of this.subscribers.values()) {
      state.lastRun = 0;
      state.initialPending = false;
      this.syncPollTimer(state);
    }
  }

  /** Report a browser visibility transition (idempotent). */
  setVisible(visible: boolean): void {
    if (this.disposed || visible === this.visible) return;
    this.visible = visible;
    if (!visible) {
      // Background tabs do not schedule polling/pending refresh work.
      this.clearScheduled();
      for (const state of this.subscribers.values()) this.clearPollTimer(state);
      return;
    }
    const now = this.nowFn();
    for (const state of this.subscribers.values()) {
      if (!state.enabled) continue;
      if (state.initialPending) {
        state.initialPending = false;
        this.scheduleSub(state, "initial", now);
      } else {
        this.scheduleSub(
          state,
          "visible",
          Math.max(now, state.lastRun + state.minGapMs),
        );
      }
      this.syncPollTimer(state);
    }
  }

  notifyEvent(ev: CoordinatorEvent): void {
    if (this.disposed) return;
    for (const state of Array.from(this.subscribers.values())) {
      if (!state.enabled) continue;
      if (state.onEvent) {
        try {
          state.onEvent(ev);
        } catch {
          /* incremental callback failure must not block补拉 */
        }
      }
      if (!this.isCurrentlyVisible()) continue;
      if (ev.topic === "connected") {
        // Reconnection补拉 once (ignores min gap), coalesced with any cycle.
        this.scheduleSub(state, "reconnect", this.nowFn());
        continue;
      }
      if (!topicMatches(state, ev)) continue;
      const now = this.nowFn();
      if (ev.topic === "tick") {
        const gap = Math.max(state.minGapMs, state.tickMinGapMs);
        this.scheduleSub(state, "tick", Math.max(now, state.lastRun + gap));
      } else {
        this.scheduleSub(
          state,
          "event",
          Math.max(now, state.lastRun + state.minGapMs),
        );
      }
    }
  }

  private isCurrentlyVisible(): boolean {
    return this.visible && this.isVisibleFn();
  }

  private scheduleSub(state: SubscriberState, reason: RefreshReason, due: number): void {
    if (!state.enabled || !this.isCurrentlyVisible()) return;
    state.due = state.due === null ? due : Math.min(state.due, due);
    state.reason = reason;
    this.armTimer();
  }

  private clearScheduled(): void {
    if (this.scheduleTimer !== null) {
      clearTimeout(this.scheduleTimer);
      this.scheduleTimer = null;
    }
    for (const state of this.subscribers.values()) {
      state.due = null;
      state.reason = null;
    }
  }

  private armTimer(): void {
    if (this.scheduleTimer !== null) {
      clearTimeout(this.scheduleTimer);
      this.scheduleTimer = null;
    }
    if (this.running || !this.isCurrentlyVisible()) return;
    let minDue: number | null = null;
    for (const state of this.subscribers.values()) {
      if (!state.enabled || state.due === null) continue;
      minDue = minDue === null ? state.due : Math.min(minDue, state.due);
    }
    if (minDue === null) return;
    const delay = Math.max(0, minDue - this.nowFn());
    if (delay === 0) {
      // Coalesce every event arriving in the same tick into one microtask
      // cycle instead of a separate timer per event.
      if (this.microtaskScheduled) return;
      this.microtaskScheduled = true;
      queueMicrotask(() => {
        this.microtaskScheduled = false;
        this.runDue();
      });
      return;
    }
    this.scheduleTimer = setTimeout(() => {
      this.scheduleTimer = null;
      this.runDue();
    }, delay);
  }

  private runDue(): void {
    if (this.disposed || this.running || !this.isCurrentlyVisible()) return;
    const now = this.nowFn();
    const dueStates = Array.from(this.subscribers.values()).filter(
      (state) => state.enabled && state.due !== null && state.due <= now,
    );
    if (dueStates.length === 0) {
      this.armTimer();
      return;
    }
    const jobs = dueStates.map((state) => {
      const reason = state.reason ?? "event";
      state.due = null;
      state.reason = null;
      state.lastRun = now;
      return { state, reason };
    });

    this.running = true;
    const gen = ++this.generation;
    const controller = new AbortController();
    this.controller = controller;
    const ctxSignal = controller.signal;

    const tasks = jobs.map(({ state, reason }) => {
      try {
        return Promise.resolve(state.refresh({ signal: ctxSignal, reason }));
      } catch {
        return Promise.resolve();
      }
    });

    this.watchdog = setTimeout(() => this.finishCycle(gen), SETTLE_WATCHDOG_MS);
    Promise.allSettled(tasks).then(() => this.finishCycle(gen));
  }

  private finishCycle(gen: number): void {
    if (gen !== this.generation) return;
    if (!this.running) return;
    this.running = false;
    if (this.watchdog !== null) {
      clearTimeout(this.watchdog);
      this.watchdog = null;
    }
    this.controller = null;
    if (!this.disposed) this.armTimer();
  }

  private abortActive(): void {
    if (this.controller !== null) {
      this.controller.abort();
      this.controller = null;
    }
    if (this.watchdog !== null) {
      clearTimeout(this.watchdog);
      this.watchdog = null;
    }
  }

  private clearPollTimer(state: SubscriberState): void {
    if (state.pollTimer !== null) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  private syncPollTimer(state: SubscriberState): void {
    this.clearPollTimer(state);
    if (this.disposed || !state.enabled || !this.isCurrentlyVisible()) return;
    if (!state.pollMs || state.pollMs <= 0) return;
    state.pollTimer = setInterval(() => {
      if (!this.isCurrentlyVisible() || !state.enabled) return;
      this.scheduleSub(state, "poll", this.nowFn());
    }, state.pollMs);
  }

  private removeSubscriber(id: number): void {
    const state = this.subscribers.get(id);
    if (!state) return;
    state.enabled = false;
    this.clearPollTimer(state);
    this.subscribers.delete(id);
    if (this.subscribers.size === 0) {
      this.dispose();
      return;
    }
    this.armTimer();
  }
}

/**
 * Whether a subscriber's `resetKey` transition should reset the shared
 * coordinator for its scope.
 *
 * Joining a scope for the first time (e.g. a hook that only enables once its
 * task finishes loading and goes from no key to `task.id`) is not a switch:
 * resetting here aborts the initial refresh already started by sibling
 * subscribers in the same scope, delaying first paint until the next tick.
 * Only a real defined-to-different-defined key switch aborts in-flight work.
 */
export function shouldResetSharedScope(
  previousResetKey: string | number | undefined,
  nextResetKey: string | number | undefined,
): boolean {
  return previousResetKey !== undefined
    && nextResetKey !== undefined
    && previousResetKey !== nextResetKey;
}

/** Canonical task id from a task SSE payload; prefers `task_id` over legacy `id`. */
export function taskEventTaskId(payload: Record<string, unknown> | undefined): string | null {
  const canonical = payload?.task_id;
  if (typeof canonical === "string" && canonical) return canonical;
  const legacy = payload?.id;
  if (typeof legacy === "string" && legacy) return legacy;
  return null;
}

/** Task revision from a task SSE payload (`version`, else `updated_at`). */
export function taskEventVersion(
  payload: Record<string, unknown> | undefined,
): string | number | null {
  const value = payload?.version ?? payload?.updated_at;
  if (typeof value === "string" || typeof value === "number") return value;
  return null;
}

interface ParsedVersion {
  /** Numeric form when both sides are plain numbers (including numeric strings). */
  numeric?: number;
  /** Epoch ms for ISO timestamps (timezone/format normalized). */
  time?: number;
  /** Monotonic suffix emitted by the backend (~ `timestamp#000...1`). */
  seq: number;
}

function parseVersion(value: string | number): ParsedVersion {
  if (typeof value === "number") {
    return Number.isFinite(value) ? { numeric: value, seq: 0 } : { seq: 0 };
  }
  if (/^-?\d+(\.\d+)?$/.test(value)) {
    return { numeric: Number(value), seq: 0 };
  }
  let base = value;
  let seq = 0;
  const suffix = /^(.*)#(\d+)$/.exec(value);
  if (suffix) {
    base = suffix[1];
    seq = Number(suffix[2]);
  }
  const parsed = Date.parse(base);
  if (Number.isFinite(parsed)) {
    return { time: parsed, seq };
  }
  return { seq: 0 };
}

function compareVersions(a: string | number, b: string | number): number {
  const pa = parseVersion(a);
  const pb = parseVersion(b);
  if (pa.numeric !== undefined && pb.numeric !== undefined) {
    return pa.numeric - pb.numeric;
  }
  if (pa.time !== undefined && pb.time !== undefined) {
    if (pa.time !== pb.time) return pa.time - pb.time;
    return pa.seq - pb.seq;
  }
  const sa = String(a);
  const sb = String(b);
  return sa < sb ? -1 : sa > sb ? 1 : 0;
}

export interface TaskEventTarget {
  taskId: string;
  /** Current task revision (e.g. `task.updated_at`). */
  version?: string | number | null;
}

/**
 * Exact match rules for task SSE events:
 * - topic must be `task`, canonical `task_id` (or legacy `id`) must equal the target;
 * - if both event and target carry a version, only a strictly newer event passes
 *   (older/equal events are stale or already reflected in the current task);
 * - legacy events without a version still match by task id.
 */
export function matchesTaskEvent(
  ev: Pick<CoordinatorEvent, "topic" | "payload">,
  target: TaskEventTarget,
): boolean {
  if (ev.topic !== "task") return false;
  if (taskEventTaskId(ev.payload) !== target.taskId) return false;
  const eventVersion = taskEventVersion(ev.payload);
  const targetVersion = target.version ?? null;
  if (eventVersion !== null && targetVersion !== null) {
    return compareVersions(eventVersion, targetVersion) > 0;
  }
  return true;
}
