import { describe, expect, it } from "vitest";
import { derivePlannerActivity } from "./taskPlannerActivity";

const task = {
  id: "T1",
  planner: "cindy",
  status: "todo",
} as Parameters<typeof derivePlannerActivity>[0];

const run = (overrides: Record<string, unknown>) => ({
  id: "r1",
  role_slug: "cindy",
  status: "running",
  origin: "task",
  ...overrides,
}) as Parameters<typeof derivePlannerActivity>[1][number];

const roles = [] as Parameters<typeof derivePlannerActivity>[2];

describe("derivePlannerActivity", () => {
  it("is false without a task or runs", () => {
    expect(derivePlannerActivity(null, [run({})], roles)).toEqual({
      plannerActive: false, planningActive: false,
    });
    expect(derivePlannerActivity(task, [], roles)).toEqual({
      plannerActive: false, planningActive: false,
    });
  });

  it("counts running planner runs as active and planning", () => {
    expect(derivePlannerActivity(task, [run({})], roles)).toEqual({
      plannerActive: true, planningActive: true,
    });
  });

  it("counts suspended planner runs as active but not planning", () => {
    expect(derivePlannerActivity(task, [run({ status: "suspended" })], roles)).toEqual({
      plannerActive: true, planningActive: false,
    });
  });

  it("excludes clarify-origin runs from planning", () => {
    expect(derivePlannerActivity(task, [run({ origin: "clarify" })], roles)).toEqual({
      plannerActive: true, planningActive: false,
    });
  });

  it("ignores non-planner role runs", () => {
    expect(derivePlannerActivity(task, [run({ role_slug: "dev" })], roles)).toEqual({
      plannerActive: false, planningActive: false,
    });
  });
});
