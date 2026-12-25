import { describe, expect, it } from "vitest";

import {
  buildTaskRefreshPlan,
  isTerminalTaskStatus,
  refreshCadence,
  ACTIVE_POLL_MS,
  ACTIVE_TICK_GAP_MS,
  TERMINAL_POLL_MS,
  TERMINAL_TICK_GAP_MS,
} from "./taskRefreshPlan";

describe("isTerminalTaskStatus", () => {
  it("treats done and closed as terminal", () => {
    expect(isTerminalTaskStatus("done")).toBe(true);
    expect(isTerminalTaskStatus("closed")).toBe(true);
  });

  it("keeps actionable statuses non-terminal", () => {
    for (const status of ["todo", "in_progress", "in_review", null, undefined, ""]) {
      expect(isTerminalTaskStatus(status)).toBe(false);
    }
  });
});

describe("buildTaskRefreshPlan", () => {
  it("always refreshes the task itself so header/status stay truthful", () => {
    for (const tab of ["chat", "workflow", "deliverables", "findings", "subtasks", "runtime"] as const) {
      expect(buildTaskRefreshPlan({ tab }).task).toBe(true);
    }
  });

  it("fetches only chat-owned data on the chat tab (plus header/role summary)", () => {
    const plan = buildTaskRefreshPlan({ tab: "chat" });
    expect(plan.chat).toBe(true);
    // chat buttons read workflow.status and the side panel reads role states.
    expect(plan.workflow).toBe(true);
    expect(plan.roleStates).toBe(true);
    expect(plan.findings).toBe(true);
    // no other tab's data is pulled on a routine chat refresh.
    expect(plan.workflowDetails).toBe(false);
    expect(plan.deliverables).toBe(false);
    expect(plan.children).toBe(false);
  });

  it("fetches workflow core and detail only on the workflow tab", () => {
    const plan = buildTaskRefreshPlan({ tab: "workflow" });
    expect(plan.workflow).toBe(true);
    expect(plan.workflowDetails).toBe(true);
    expect(plan.chat).toBe(false);
    expect(plan.deliverables).toBe(false);
    expect(plan.children).toBe(false);
    expect(plan.roleStates).toBe(false);
  });

  it("scopes deliverables, subtasks and runtime tabs to their own data", () => {
    expect(buildTaskRefreshPlan({ tab: "deliverables" })).toMatchObject({
      deliverables: true, chat: false, workflow: false, children: false, roleStates: false,
    });
    expect(buildTaskRefreshPlan({ tab: "subtasks" })).toMatchObject({
      children: true, chat: false, workflow: false, deliverables: false, roleStates: false,
    });
    expect(buildTaskRefreshPlan({ tab: "runtime" })).toMatchObject({
      roleStates: true, chat: false, workflow: true, workflowDetails: false, deliverables: false, children: false,
    });
  });

  it("does not duplicate the finding summary on the findings tab (board owns listFindings)", () => {
    expect(buildTaskRefreshPlan({ tab: "findings" }).findings).toBe(false);
    // listFindings on other tabs never runs, so the parent summary request stays.
    expect(buildTaskRefreshPlan({ tab: "chat" }).findings).toBe(true);
  });

  it("skips the parent finding summary when the issue board is disabled", () => {
    expect(buildTaskRefreshPlan({ tab: "chat", issueBoardEnabled: false }).findings).toBe(false);
  });

  it("bootstraps every group once so tab badges are truthful on first load", () => {
    const plan = buildTaskRefreshPlan({ tab: "chat", bootstrap: true });
    expect(plan).toEqual({
      task: true, chat: true, workflow: true, workflowDetails: true,
      deliverables: true, findings: true, children: true, roleStates: true,
    });
  });

  it("never duplicates the summary on a findings-tab bootstrap (board is mounting)", () => {
    expect(buildTaskRefreshPlan({ tab: "findings", bootstrap: true }).findings).toBe(false);
  });
});

describe("refreshCadence", () => {
  it("keeps the active cadence for actionable tasks", () => {
    expect(refreshCadence("in_progress")).toEqual({
      pollMs: ACTIVE_POLL_MS,
      tickMinGapMs: ACTIVE_TICK_GAP_MS,
    });
  });

  it("stops polling and greatly widens the tick gap for terminal tasks", () => {
    for (const status of ["done", "closed"]) {
      expect(refreshCadence(status)).toEqual({
        pollMs: TERMINAL_POLL_MS,
        tickMinGapMs: TERMINAL_TICK_GAP_MS,
      });
    }
    expect(TERMINAL_POLL_MS).toBeNull();
    expect(TERMINAL_TICK_GAP_MS).toBeGreaterThan(ACTIVE_TICK_GAP_MS);
  });
});
