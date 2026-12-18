import { describe, expect, it } from "vitest";
import { DEFAULT_LIST_LIMIT, growWindowLimit, headWindow, tailWindow } from "./listWindow";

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
