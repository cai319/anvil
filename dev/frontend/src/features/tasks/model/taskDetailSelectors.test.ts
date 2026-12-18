import { describe, expect, it } from "vitest";
import {
  buildDecisionsById,
  buildRelatedTaskIds,
  taskTabBadges,
} from "./taskDetailSelectors";

describe("buildRelatedTaskIds", () => {
  it("includes the task, its delegations and dispatch targets in order", () => {
    expect(buildRelatedTaskIds("task-1", ["child-a", "child-b"], ["dispatch-x"])).toEqual([
      "task-1", "child-a", "child-b", "dispatch-x",
    ]);
  });

  it("deduplicates repeated ids", () => {
    expect(buildRelatedTaskIds("task-1", ["task-1", "child-a"], ["child-a", null])).toEqual([
      "task-1", "child-a",
    ]);
  });

  it("drops empty dispatch targets", () => {
    expect(buildRelatedTaskIds("task-1", [], [null, undefined, ""])).toEqual(["task-1"]);
  });
});

describe("buildDecisionsById", () => {
  it("indexes decisions by id", () => {
    const a = { id: "d1", state: "pending" };
    const b = { id: "d2", state: "answered" };
    expect(buildDecisionsById([a, b])).toEqual({ d1: a, d2: b });
  });

  it("returns an empty map for no decisions", () => {
    expect(buildDecisionsById([])).toEqual({});
  });
});

describe("taskTabBadges", () => {
  it("shows a chat count only when the timeline has events", () => {
    expect(taskTabBadges({
      timelineLength: 3, workflow: null, deliverables: null,
      findingSummary: null, childrenCount: 0, assigneeCount: 0,
    }).chat).toEqual({ text: "3" });
    expect(taskTabBadges({
      timelineLength: 0, workflow: null, deliverables: null,
      findingSummary: null, childrenCount: 0, assigneeCount: 0,
    }).chat).toBeUndefined();
  });

  it("shows done/total for the workflow", () => {
    expect(taskTabBadges({
      timelineLength: 0,
      workflow: { steps: [{ status: "approved" }, { status: "running" }, { status: "approved" }] },
      deliverables: null, findingSummary: null, childrenCount: 0, assigneeCount: 0,
    }).workflow).toEqual({ text: "2/3" });
  });

  it("counts skipped steps as done", () => {
    expect(taskTabBadges({
      timelineLength: 0,
      workflow: { steps: [{ status: "approved" }, { status: "skipped" }, { status: "running" }] },
      deliverables: null, findingSummary: null, childrenCount: 0, assigneeCount: 0,
    }).workflow).toEqual({ text: "2/3" });
  });

  it("prefers server-computed workflow counts", () => {
    expect(taskTabBadges({
      timelineLength: 0,
      workflow: {
        steps: [{ status: "running" }],
        done_count: 4, total_count: 4,
      },
      deliverables: null, findingSummary: null, childrenCount: 0, assigneeCount: 0,
    }).workflow).toEqual({ text: "4/4" });
  });

  it("shows deliverable, finding (alert), subtask and runtime counts", () => {
    const badges = taskTabBadges({
      timelineLength: 0, workflow: null,
      deliverables: { count: 4 },
      findingSummary: { pending: 2 },
      childrenCount: 1,
      assigneeCount: 3,
    });
    expect(badges.deliverables).toEqual({ text: "4" });
    expect(badges.findings).toEqual({ text: "2", alert: true });
    expect(badges.subtasks).toEqual({ text: "1" });
    expect(badges.runtime).toEqual({ text: "3" });
  });

  it("prefers core_count for the deliverables badge", () => {
    const badges = taskTabBadges({
      timelineLength: 0, workflow: null,
      deliverables: { count: 9, core_count: 3 },
      findingSummary: null, childrenCount: 0, assigneeCount: 0,
    });
    expect(badges.deliverables).toEqual({ text: "3" });
  });

  it("falls back to count when core_count is missing", () => {
    const badges = taskTabBadges({
      timelineLength: 0, workflow: null,
      deliverables: { count: 4 },
      findingSummary: null, childrenCount: 0, assigneeCount: 0,
    });
    expect(badges.deliverables).toEqual({ text: "4" });
  });

  it("hides the deliverables badge when only process files exist", () => {
    const badges = taskTabBadges({
      timelineLength: 0, workflow: null,
      deliverables: { count: 5, core_count: 0 },
      findingSummary: null, childrenCount: 0, assigneeCount: 0,
    });
    expect(badges.deliverables).toBeUndefined();
  });

  it("omits zero or empty tabs", () => {
    expect(taskTabBadges({
      timelineLength: 0,
      workflow: { steps: [] },
      deliverables: { count: 0 },
      findingSummary: { pending: 0 },
      childrenCount: 0,
      assigneeCount: 0,
    })).toEqual({ workflow: { text: "0/0" } });
  });
});
