/**
 * Task timeline pagination state transitions (pure, vitest-covered).
 *
 * The chat panel loads the latest page only; "load earlier" prepends older
 * pages by opaque cursor. Periodic refresh replaces the latest page without
 * discarding pages the user already loaded, and merges by row key so
 * overlapping pages never duplicate or drop events.
 */
import type { TimelineEvent, TimelinePage } from "../../../app/api";

export const TIMELINE_PAGE_SIZE = 50;
/** 聊天时间线一次渲染的最大条数；更早的行按需展开，避免长会话节点爆炸。 */
export const TIMELINE_RENDER_WINDOW = 120;

export interface TimelinePageState {
  events: TimelineEvent[];
  nextCursor: string | null;
  hasMore: boolean;
  loadedEarlier: boolean;
}

export const EMPTY_TIMELINE_PAGE_STATE: TimelinePageState = {
  events: [],
  nextCursor: null,
  hasMore: false,
  loadedEarlier: false,
};

function timelineKeyOrder(key: string): [string, number] | null {
  const match = /^(activity|audit)-(\d+)$/.exec(key);
  if (!match) return null;
  return [match[1], Number(match[2])];
}

/** Same ordering as the backend: chronological, then source + numeric id. */
export function compareTimelineEvents(a: TimelineEvent, b: TimelineEvent): number {
  if (a.ts !== b.ts) return a.ts < b.ts ? -1 : 1;
  if (a.key === b.key) return 0;
  const pa = timelineKeyOrder(a.key);
  const pb = timelineKeyOrder(b.key);
  if (pa && pb) {
    if (pa[0] !== pb[0]) return pa[0] < pb[0] ? -1 : 1;
    if (pa[1] !== pb[1]) return pa[1] - pb[1];
    return 0;
  }
  return a.key < b.key ? -1 : 1;
}

export function mergeTimelineEvents(
  ...groups: ReadonlyArray<ReadonlyArray<TimelineEvent>>
): TimelineEvent[] {
  const byKey = new Map<string, TimelineEvent>();
  for (const group of groups) {
    for (const event of group) byKey.set(event.key, event);
  }
  return Array.from(byKey.values()).sort(compareTimelineEvents);
}

/** Apply a default (latest page) refresh. */
export function applyLatestTimelinePage(
  state: TimelinePageState,
  page: TimelinePage,
): TimelinePageState {
  const incoming = [...page.items].sort(compareTimelineEvents);
  if (!state.loadedEarlier || !page.has_more) {
    return {
      events: incoming,
      nextCursor: page.has_more ? page.next_cursor : null,
      hasMore: page.has_more,
      loadedEarlier: false,
    };
  }
  return {
    events: mergeTimelineEvents(state.events, incoming),
    nextCursor: state.nextCursor,
    hasMore: state.hasMore,
    loadedEarlier: true,
  };
}

// A projected edit can change the entire payload, including delivery state.
// Only the server can tell us the new row. It cannot change the message identity.
function replaceMentions(
  events: TimelineEvent[], replacements: Iterable<TimelineEvent>,
): TimelineEvent[] {
  let next = events;
  for (const row of replacements) {
    if (row.kind !== "mention" || !row.task_id) continue;
    // Both the merged timeline and earlier pages are chronological. Locate
    // the original without re-indexing the entire history for each delta.
    let lo = 0, hi = next.length;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (compareTimelineEvents(next[mid], row) < 0) lo = mid + 1;
      else hi = mid;
    }
    const original = next[lo];
    if (original?.key !== row.key || original.ts !== row.ts ||
        original.kind !== "mention" || original.task_id !== row.task_id ||
        JSON.stringify(original) === JSON.stringify(row)) continue;
    if (next === events) next = events.slice();
    next[lo] = row;
  }
  return next;
}

/** Apply an older page fetched via the cursor. */
export function applyEarlierTimelinePage(
  state: TimelinePageState,
  page: TimelinePage,
  concurrentEdits: Iterable<TimelineEvent> = [],
): TimelinePageState {
  return {
    events: mergeTimelineEvents(replaceMentions(page.items, concurrentEdits), state.events),
    nextCursor: page.has_more ? page.next_cursor : null,
    hasMore: page.has_more,
    loadedEarlier: true,
  };
}

/** Key of the newest locally held row; the anchor for incremental polling. */
export function latestTimelineEventKey(
  events: ReadonlyArray<TimelineEvent>,
): string | null {
  if (events.length === 0) return null;
  return events[events.length - 1].key;
}

/**
 * Apply an incremental (`after_id`) delta (#450).
 *
 * Raw anchors can replay same-timestamp siblings. Merge by key while
 * preserving the separate older-history cursor across forward pages.
 */
export function applyTimelineDeltaPage(
  state: TimelinePageState,
  page: TimelinePage,
): TimelinePageState {
  const merged = page.items.length ? mergeTimelineEvents(state.events, page.items) : state.events;
  const events = replaceMentions(merged, page.replacements ?? []);
  if (events === state.events) return state;
  if (events.length === state.events.length && events.every((row, i) =>
    row === state.events[i] || JSON.stringify(row) === JSON.stringify(state.events[i]),
  )) return state;
  return { ...state, events };
}

export interface TimelineRenderWindow {
  visible: TimelineEvent[];
  /** Number of earlier loaded rows not currently rendered. */
  hiddenBefore: number;
}

/**
 * Bound the rendered chat timeline to the latest window (#490).
 *
 * A deep-linked `anchorKey` older than the window expands the window to
 * include it, so `?highlight=` targeting an older row still mounts that row.
 */
export function timelineRenderWindow(
  events: ReadonlyArray<TimelineEvent>,
  limit: number = TIMELINE_RENDER_WINDOW,
  anchorKey?: string | null,
): TimelineRenderWindow {
  const total = events.length;
  const normalized = Number.isFinite(limit) ? Math.max(0, Math.floor(limit)) : 0;
  let start = Math.max(0, total - normalized);
  if (anchorKey) {
    const index = events.findIndex((event) => event.key === anchorKey);
    if (index >= 0 && index < start) start = index;
  }
  if (start >= total) return { visible: [], hiddenBefore: total };
  return { visible: events.slice(start), hiddenBefore: start };
}
