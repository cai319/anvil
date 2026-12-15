/**
 * Task timeline pagination state transitions (pure, vitest-covered).
 *
 * The chat panel loads the latest page only; "load earlier" prepends older
 * pages by opaque cursor. Periodic refresh replaces the latest page without
 * discarding pages the user already loaded, and merges by row key so
 * overlapping pages never duplicate or drop events.
 */
import type { TimelineEvent, TimelinePage } from "../../api/client";

export const TIMELINE_PAGE_SIZE = 50;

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

/** Same ordering as the backend: chronological, then timeline key. */
export function compareTimelineEvents(a: TimelineEvent, b: TimelineEvent): number {
  if (a.ts !== b.ts) return a.ts < b.ts ? -1 : 1;
  if (a.key === b.key) return 0;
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
  if (!state.loadedEarlier) {
    return {
      events: incoming,
      nextCursor: page.has_more ? page.next_cursor : null,
      hasMore: page.has_more,
      loadedEarlier: false,
    };
  }
  if (!page.has_more) {
    // The latest page now covers the whole history; earlier pages are no
    // longer needed (and any leftovers are duplicates of this page).
    return {
      events: incoming,
      nextCursor: null,
      hasMore: false,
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

/** Apply an older page fetched via the cursor. */
export function applyEarlierTimelinePage(
  state: TimelinePageState,
  page: TimelinePage,
): TimelinePageState {
  return {
    events: mergeTimelineEvents(page.items, state.events),
    nextCursor: page.has_more ? page.next_cursor : null,
    hasMore: page.has_more,
    loadedEarlier: true,
  };
}
