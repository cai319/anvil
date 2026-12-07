import { describe, expect, it } from "vitest";
import {
  awaitingHumanActionHref,
  awaitingHumanBadge,
  awaitingHumanReasonLabel,
  isDerivedWaiting,
  isTaskCardDraggable,
  lobbyColumnFor,
  showsTaskReviewActions,
  TASK_REVIEW_BADGE,
  type AwaitingHumanTask,
} from "./awaitingHuman";

function task(overrides: Partial<AwaitingHumanTask> = {}): AwaitingHumanTask {
  return {
    id: "T1",
    status: "in_progress",
    awaiting_human: false,
    awaiting_human_reason: null,
    ...overrides,
  };
}

/**
 * Ticket #287: the lobby keeps five status columns, but a derived waiting card
 * shares the 「待评审」 column with a real ``in_review`` card. The two must be
 * distinguished by copy and gated actions, and derived cards must never be
 * draggable to 「完成」.
 */
describe("derived awaiting-human copy", () => {
  it("maps each reason to the spec's human-facing text", () => {
    expect(awaitingHumanReasonLabel("decision")).toBe("待决策");
    expect(awaitingHumanReasonLabel("gate")).toBe("待审核");
    expect(awaitingHumanReasonLabel("mention")).toBe("待回复");
    expect(awaitingHumanReasonLabel("slice_decision")).toBe("待决策");
    expect(awaitingHumanReasonLabel("findings")).toBe("待确认发现");
    expect(awaitingHumanReasonLabel("acceptance")).toBe("待最终验收");
  });

  it("falls back to a generic label for an unknown or missing reason", () => {
    expect(awaitingHumanReasonLabel("bogus")).toBe("待确认");
    expect(awaitingHumanReasonLabel(null)).toBe("待确认");
    expect(awaitingHumanReasonLabel(undefined)).toBe("待确认");
  });

  it("prefixes the reason with 「待人工确认」", () => {
    expect(awaitingHumanBadge("decision")).toBe("待人工确认 · 待决策");
    expect(awaitingHumanBadge("findings")).toBe("待人工确认 · 待确认发现");
  });

  it("keeps the real task-review copy distinct from derived cards", () => {
    expect(TASK_REVIEW_BADGE).toBe("待任务评审");
    expect(awaitingHumanBadge("decision")).not.toBe(TASK_REVIEW_BADGE);
  });
});

describe("dual-copy card classification", () => {
  it("treats an in_progress task flagged by the API as a derived card", () => {
    expect(isDerivedWaiting(task({ awaiting_human: true, awaiting_human_reason: "gate" })))
      .toBe(true);
  });

  it("never treats a real in_review task as derived", () => {
    const reviewing = task({ status: "in_review", awaiting_human: false });
    expect(isDerivedWaiting(reviewing)).toBe(false);
    expect(showsTaskReviewActions(reviewing)).toBe(true);
  });

  it("does not treat an ordinary in_progress task as derived", () => {
    expect(isDerivedWaiting(task())).toBe(false);
    expect(showsTaskReviewActions(task())).toBe(false);
  });

  it("gates pass/reject actions to real in_review cards only", () => {
    const derived = task({ awaiting_human: true, awaiting_human_reason: "decision" });
    expect(showsTaskReviewActions(derived)).toBe(false);
  });

  it("never offers a second task review for an acceptance-step wait (#292)", () => {
    const acceptance = task({
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "acceptance",
    });
    // The acceptance step is the sign-off: approve there, no task-review banner.
    expect(isDerivedWaiting(acceptance)).toBe(true);
    expect(showsTaskReviewActions(acceptance)).toBe(false);
    expect(lobbyColumnFor(acceptance)).toBe("in_review");
    expect(awaitingHumanBadge("acceptance")).toBe("待人工确认 · 待最终验收");
  });
});

describe("derived cards are not draggable to 完成", () => {
  it("disables dragging for derived cards", () => {
    const derived = task({ awaiting_human: true, awaiting_human_reason: "slice_decision" });
    expect(isTaskCardDraggable(derived)).toBe(false);
  });

  it("keeps real in_review cards draggable", () => {
    expect(isTaskCardDraggable(task({ status: "in_review" }))).toBe(true);
  });

  it("keeps ordinary in_progress cards draggable", () => {
    expect(isTaskCardDraggable(task())).toBe(true);
  });
});

describe("lobby column placement", () => {
  it("puts derived cards in the in_review column without changing status", () => {
    const derived = task({ status: "in_progress", awaiting_human: true });
    expect(lobbyColumnFor(derived)).toBe("in_review");
  });

  it("keeps ordinary tasks in their real status column", () => {
    expect(lobbyColumnFor(task({ status: "in_progress" }))).toBe("in_progress");
    expect(lobbyColumnFor(task({ status: "in_review" }))).toBe("in_review");
    expect(lobbyColumnFor(task({ status: "todo" }))).toBe("todo");
  });
});

describe("「去确认」 target", () => {
  it("routes mention waits to the task conversation", () => {
    expect(awaitingHumanActionHref(
      task({ awaiting_human: true, awaiting_human_reason: "mention" })))
      .toBe("/tasks/T1?tab=chat");
  });

  it("routes finding confirmation to the issue board tab", () => {
    expect(awaitingHumanActionHref(
      task({ awaiting_human: true, awaiting_human_reason: "findings" })))
      .toBe("/tasks/T1?tab=findings");
  });

  it("routes decision, gate and slice waits to the inbox", () => {
    for (const reason of ["decision", "gate", "slice_decision", "acceptance"] as const) {
      expect(awaitingHumanActionHref(
        task({ awaiting_human: true, awaiting_human_reason: reason })))
        .toBe("/inbox");
    }
  });
});
