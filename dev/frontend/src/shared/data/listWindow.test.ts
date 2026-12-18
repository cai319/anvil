import { describe, expect, it } from "vitest";
import {
  DEFAULT_LIST_LIMIT,
  growWindowLimit,
  headWindow,
  tailWindow,
  virtualWindow,
} from "./listWindow";

const range = (n: number) => Array.from({ length: n }, (_, i) => i);

describe("headWindow", () => {
  it("returns every item when the list is within the limit", () => {
    expect(headWindow(range(10), 20)).toEqual({ visible: range(10), hidden: 0 });
  });

  it("returns the first N items and counts the rest as hidden", () => {
    expect(headWindow(range(25), 10)).toEqual({
      visible: range(10),
      hidden: 15,
    });
  });

  it("floors a fractional limit", () => {
    expect(headWindow(range(10), 3.9)).toEqual({ visible: range(3), hidden: 7 });
  });

  it("treats a non-positive limit as showing nothing", () => {
    expect(headWindow(range(4), 0)).toEqual({ visible: [], hidden: 4 });
    expect(headWindow(range(4), -3)).toEqual({ visible: [], hidden: 4 });
  });
});

describe("tailWindow", () => {
  it("returns every item when the list is within the limit", () => {
    expect(tailWindow(range(5), 8)).toEqual({ visible: range(5), hidden: 0 });
  });

  it("returns the most recent N items and counts earlier ones as hidden", () => {
    expect(tailWindow(range(25), 5)).toEqual({
      visible: [20, 21, 22, 23, 24],
      hidden: 20,
    });
  });

  it("treats a non-positive limit as showing nothing", () => {
    expect(tailWindow(range(4), 0)).toEqual({ visible: [], hidden: 4 });
  });
});

describe("growWindowLimit", () => {
  it("grows by the step", () => {
    expect(growWindowLimit(40, 200, 40)).toBe(80);
  });

  it("never grows past the total", () => {
    expect(growWindowLimit(90, 100, 40)).toBe(100);
  });

  it("always advances by at least one", () => {
    expect(growWindowLimit(10, 100, 0)).toBe(11);
    expect(growWindowLimit(10, 100, -5)).toBe(11);
  });

  it("stays put once everything is visible", () => {
    expect(growWindowLimit(100, 100, 40)).toBe(100);
  });
});

describe("DEFAULT_LIST_LIMIT", () => {
  it("is a positive bound", () => {
    expect(DEFAULT_LIST_LIMIT).toBeGreaterThan(0);
  });
});

describe("virtualWindow", () => {
  it("renders only the viewport range plus overscan from a large list", () => {
    expect(virtualWindow({
      total: 1000, scrollTop: 0, viewportHeight: 400, itemHeight: 40, overscan: 2,
    })).toEqual({
      start: 0,
      end: 12,
      offsetTop: 0,
      offsetBottom: 39_520,
      totalHeight: 40_000,
      hiddenBefore: 0,
      hiddenAfter: 988,
    });
  });

  it("moves the window with scrollTop and skips rows above/below", () => {
    expect(virtualWindow({
      total: 1000, scrollTop: 4_000, viewportHeight: 400, itemHeight: 40, overscan: 2,
    })).toEqual({
      start: 98,
      end: 112,
      offsetTop: 3_920,
      offsetBottom: (1000 - 112) * 40,
      totalHeight: 40_000,
      hiddenBefore: 98,
      hiddenAfter: 888,
    });
  });

  it("clamps to the end of the list and never exceeds total", () => {
    const end = virtualWindow({
      total: 20, scrollTop: 100_000, viewportHeight: 400, itemHeight: 40, overscan: 3,
    });
    expect(end.end).toBe(20);
    expect(end.hiddenAfter).toBe(0);
    expect(end.end - end.start).toBeLessThanOrEqual(20);
    expect(end.offsetTop + (end.end - end.start) * 40 + end.offsetBottom)
      .toBe(end.totalHeight);
  });

  it("normalizes invalid inputs to an empty window", () => {
    expect(virtualWindow({
      total: 0, scrollTop: 0, viewportHeight: 400, itemHeight: 40,
    })).toEqual({
      start: 0, end: 0, offsetTop: 0, offsetBottom: 0,
      totalHeight: 0, hiddenBefore: 0, hiddenAfter: 0,
    });
    const negative = virtualWindow({
      total: 10, scrollTop: -50, viewportHeight: 100, itemHeight: 20, overscan: 1,
    });
    expect(negative.start).toBe(0);
    expect(negative.hiddenBefore).toBe(0);
  });

  it("keeps rendered rows bounded by viewport rows + overscan for 10k items", () => {
    const window = virtualWindow({
      total: 10_000, scrollTop: 50_000, viewportHeight: 600, itemHeight: 48, overscan: 4,
    });
    // A viewport can straddle ceil(600/48)=13 rows plus one partial row,
    // with 4 overscan rows on each side: at most 22 rendered rows.
    expect(window.end - window.start).toBeLessThanOrEqual(22);
  });
});
