import { describe, expect, it } from "vitest";

import type { TimelineEvent, TimelinePage } from "../../../app/api";
import {
  EMPTY_TIMELINE_PAGE_STATE,
  applyEarlierTimelinePage,
  applyLatestTimelinePage,
  applyTimelineDeltaPage,
  latestTimelineEventKey,
  mergeTimelineEvents,
  timelineRenderWindow,
  TIMELINE_RENDER_WINDOW,
  type TimelinePageState,
} from "./taskTimelinePage";

function ev(key: string, ts: string, kind = "comment"): TimelineEvent {
  return {
    key, ts, kind, role: "dev", task_id: "T1", run_id: null, seq: null,
    workflow_id: null, step_id: null, cycle_key: null, execution_no: null,
    thread_id: null, reply_to: null, payload: { body: key },
  };
}

function page(
  items: TimelineEvent[], next_cursor: string | null, has_more: boolean,
): TimelinePage {
  return { items, next_cursor, has_more };
}

describe("task timeline pagination state", () => {
  it("replaces the timeline with the latest page before earlier pages are loaded", () => {
    const first = applyLatestTimelinePage(EMPTY_TIMELINE_PAGE_STATE, page(
      [ev("activity-10", "2026-01-01T00:00:10+00:00"),
       ev("activity-9", "2026-01-01T00:00:09+00:00")],
      "cursor-old", true,
    ));
    expect(first.events.map((e) => e.key)).toEqual(["activity-9", "activity-10"]);
    expect(first.nextCursor).toBe("cursor-old");
    expect(first.hasMore).toBe(true);
    expect(first.loadedEarlier).toBe(false);

    // A later refresh replaces (does not append) while only the latest page is held.
    const refreshed = applyLatestTimelinePage(first, page(
      [ev("activity-11", "2026-01-01T00:00:11+00:00"),
       ev("activity-10", "2026-01-01T00:00:10+00:00")],
      "cursor-old", true,
    ));
    expect(refreshed.events.map((e) => e.key)).toEqual(["activity-10", "activity-11"]);
    expect(refreshed.nextCursor).toBe("cursor-old");
  });

  it("loads earlier pages by cursor without duplicates or gaps", () => {
    let state: TimelinePageState = applyLatestTimelinePage(
      EMPTY_TIMELINE_PAGE_STATE,
      page([ev("activity-4", "t4"), ev("activity-5", "t5")], "c2", true),
    );
    state = applyEarlierTimelinePage(
      state, page([ev("activity-2", "t2"), ev("activity-3", "t3")], "c3", true));
    expect(state.events.map((e) => e.key)).toEqual([
      "activity-2", "activity-3", "activity-4", "activity-5",
    ]);
    expect(state.nextCursor).toBe("c3");

    // Overlapping page (server boundary row repeated) dedupes by key.
    state = applyEarlierTimelinePage(
      state, page([ev("activity-1", "t1"), ev("activity-2", "t2")], null, false));
    expect(state.events.map((e) => e.key)).toEqual([
      "activity-1", "activity-2", "activity-3", "activity-4", "activity-5",
    ]);
    expect(state.nextCursor).toBeNull();
    expect(state.hasMore).toBe(false);
    expect(state.loadedEarlier).toBe(true);
  });

  it("keeps loaded earlier history across latest-page refreshes", () => {
    let state = applyLatestTimelinePage(
      EMPTY_TIMELINE_PAGE_STATE,
      page([ev("activity-3", "t3"), ev("activity-4", "t4")], "c2", true),
    );
    state = applyEarlierTimelinePage(
      state, page([ev("activity-1", "t1"), ev("activity-2", "t2")], null, false));
    expect(state.hasMore).toBe(false);

    // Newer rows arrive: the latest page overlaps and drops activity-3.
    const refreshed = applyLatestTimelinePage(state, page(
      [ev("activity-4", "t4"), ev("activity-5", "t5")],
      "c2", true,
    ));
    expect(refreshed.events.map((e) => e.key)).toEqual([
      "activity-1", "activity-2", "activity-3", "activity-4", "activity-5",
    ]);
    // History is still fully loaded (activity-1..2 came from the earlier page).
    expect(refreshed.hasMore).toBe(false);
    expect(refreshed.nextCursor).toBeNull();
    expect(refreshed.loadedEarlier).toBe(true);
  });

  it("treats a full replacement when the latest page covers all history", () => {
    let state = applyLatestTimelinePage(
      EMPTY_TIMELINE_PAGE_STATE,
      page([ev("activity-8", "t8")], "c-old", true),
    );
    state = applyEarlierTimelinePage(
      state, page([ev("activity-7", "t7")], "c-older", true));
    const refreshed = applyLatestTimelinePage(state, page(
      [ev("activity-7", "t7"), ev("activity-8", "t8")], null, false));
    expect(refreshed).toEqual({
      events: [ev("activity-7", "t7"), ev("activity-8", "t8")],
      nextCursor: null,
      hasMore: false,
      loadedEarlier: false,
    });
  });

  it("sorts ties by source then numeric id like the backend", () => {
    const merged = mergeTimelineEvents(
      [ev("audit-2", "same"), ev("activity-10", "same")],
      [ev("activity-2", "same")],
    );
    expect(merged.map((e) => e.key)).toEqual([
      "activity-2", "activity-10", "audit-2",
    ]);
  });
});

describe("task timeline incremental delta (#450)", () => {
  it("returns the latest row key as the incremental anchor", () => {
    expect(latestTimelineEventKey([])).toBeNull();
    const state = applyLatestTimelinePage(EMPTY_TIMELINE_PAGE_STATE, page(
      [ev("activity-1", "t1"), ev("audit-2", "t2")], "c1", true,
    ));
    expect(latestTimelineEventKey(state.events)).toBe("audit-2");
  });

  it("appends only new rows and keeps loaded earlier history and cursor", () => {
    let state = applyLatestTimelinePage(
      EMPTY_TIMELINE_PAGE_STATE,
      page([ev("activity-3", "t3"), ev("activity-4", "t4")], "c-old", true),
    );
    state = applyEarlierTimelinePage(
      state, page([ev("activity-1", "t1"), ev("activity-2", "t2")], null, false));

    const delta = applyTimelineDeltaPage(state, page([
      ev("activity-4", "t4"), ev("activity-5", "t5"), ev("activity-6", "t6"),
    ], null, false));

    expect(delta.events.map((e) => e.key)).toEqual([
      "activity-1", "activity-2", "activity-3", "activity-4",
      "activity-5", "activity-6",
    ]);
    expect(delta.hasMore).toBe(false);
    expect(delta.nextCursor).toBeNull();
    expect(delta.loadedEarlier).toBe(true);
  });

  it("updates an existing row by key and sorts new rows chronologically", () => {
    const state: TimelinePageState = applyLatestTimelinePage(
      EMPTY_TIMELINE_PAGE_STATE,
      page([ev("activity-1", "t1"), ev("activity-2", "t2")], "c1", true),
    );
    const updated = { ...ev("activity-2", "t2"), payload: { body: "changed" } };
    const delta = applyTimelineDeltaPage(state, page([
      ev("activity-3", "t3"), updated,
    ], null, false));
    expect(delta.events.map((e) => e.key)).toEqual([
      "activity-1", "activity-2", "activity-3",
    ]);
    expect(delta.events[1].payload.body).toBe("changed");
    // The older-history continuation cursor is preserved.
    expect(delta.nextCursor).toBe("c1");
    expect(delta.hasMore).toBe(true);
  });

  it("replaces only loaded mentions of the same task without moving either cursor", () => {
    const original = ev("activity-1", "t1", "mention");
    original.payload = { mention_state: "live", reply_required: true, questions: ["A"] };
    const old = applyLatestTimelinePage(EMPTY_TIMELINE_PAGE_STATE, page(
      [original, ev("activity-2", "t2"), ev("activity-3", "t3", "mention")], "back", true,
    ));
    const withdrawn = { ...original, payload: { mention_state: "withdrawn", reply_required: false } };
    const audit = ev("audit-4", "t3", "mention.withdraw");
    const response = {
      ...page([audit], "forward", true),
      replacements: [
        withdrawn, { ...withdrawn, key: "activity-2", ts: "t2" },
        { ...withdrawn, key: "activity-3", ts: "t3", task_id: "T2" },
        { ...withdrawn, key: "activity-0", ts: "t0" },
        { ...audit, payload: {} },
      ],
    };
    const delta = applyTimelineDeltaPage(old, response);
    expect(delta.events).toEqual([withdrawn, old.events[1], old.events[2], audit]);
    expect(delta.events[0]).toBe(withdrawn);
    expect(original.payload.questions).toEqual(["A"]);
    expect(latestTimelineEventKey(delta.events)).toBe("audit-4");
    expect(delta.nextCursor).toBe("back");
    expect(applyTimelineDeltaPage(delta, structuredClone(response)).events).toBe(delta.events);
  });

  it("ignores unseen, unscoped or invalid replacements and never derives a row from audit text", () => {
    const current = ev("activity-1", "t1", "mention");
    const state = applyLatestTimelinePage(EMPTY_TIMELINE_PAGE_STATE, page([current], null, false));
    const replacements = [
      { ...current, key: "activity-2" }, { ...current, task_id: null },
      { ...current, kind: "comment" }, { ...current, ts: "t0" },
    ];
    expect(applyTimelineDeltaPage(state, { ...page([], null, false), replacements }).events)
      .toBe(state.events);
    const audit = ev("audit-2", "t3", "mention.edit");
    expect(applyTimelineDeltaPage(state, page([audit], null, false)).events[0]).toBe(current);
  });

  it("seeds an empty timeline from the first non-empty delta", () => {
    const delta = applyTimelineDeltaPage(EMPTY_TIMELINE_PAGE_STATE, page([
      ev("activity-10", "t10"),
    ], null, false));
    expect(delta.events.map((e) => e.key)).toEqual(["activity-10"]);
    expect(delta.loadedEarlier).toBe(false);
  });
});

describe("timelineRenderWindow", () => {
  const events = Array.from({ length: 1000 }, (_, index) => ev(`activity-${index}`, `t${index}`));

  it("bounds the chat timeline to the latest window", () => {
    const window = timelineRenderWindow(events);
    expect(TIMELINE_RENDER_WINDOW).toBeGreaterThan(0);
    expect(window.visible).toHaveLength(TIMELINE_RENDER_WINDOW);
    expect(window.hiddenBefore).toBe(1000 - TIMELINE_RENDER_WINDOW);
    expect(window.visible[0].key).toBe(`activity-${1000 - TIMELINE_RENDER_WINDOW}`);
    expect(window.visible[window.visible.length - 1].key).toBe("activity-999");
  });

  it("returns all rows when the list fits", () => {
    const small = events.slice(0, 5);
    expect(timelineRenderWindow(small)).toEqual({
      visible: small, hiddenBefore: 0,
    });
  });

  it("expands the window to include a deep-linked anchor older than the tail", () => {
    const window = timelineRenderWindow(events, 120, "activity-10");
    expect(window.hiddenBefore).toBe(10);
    expect(window.visible[0].key).toBe("activity-10");
    expect(window.visible).toHaveLength(990);
  });

  it("treats a non-positive limit as an empty window", () => {
    const window = timelineRenderWindow(events, 0);
    expect(window.visible).toHaveLength(0);
    expect(window.hiddenBefore).toBe(1000);
  });
});
