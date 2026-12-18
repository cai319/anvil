import { describe, expect, it } from "vitest";
import type { ClarificationState, Task, TimelineEvent } from "../../../app/api";
import {
  deriveChatPending, filterTimelineEvents, pendingQuestionCount,
} from "./chatPending";

const task = { id: "T1", planner: "planner" } as unknown as Task;

describe("chat pending rules", () => {
  it("counts blocking and open questions across current and legacy shapes", () => {
    expect(pendingQuestionCount({
      questions: { blocking: [1], open: [2, 3] },
    } as unknown as ClarificationState)).toBe(3);
    expect(pendingQuestionCount({
      blocking_open_questions: [1, 2], legacy_open_questions: [3],
    } as unknown as ClarificationState)).toBe(3);
    expect(pendingQuestionCount(null)).toBe(0);
  });

  it("keeps Cindy pending while awaiting a not-yet-visible question mention", () => {
    const clarification = {
      status: "in_progress",
      waiting_for_human: true,
      questions: { blocking: [{}], open: [] },
      thinking: false,
    } as unknown as ClarificationState;
    const state = deriveChatPending(task, clarification, []);
    expect(state.awaitingQuestionMessage).toBe(true);
    expect(state.cindyPending).toBe(true);
  });

  it("clears the waiting indicator once a planner/human mention is visible", () => {
    const clarification = {
      status: "in_progress",
      waiting_for_human: true,
      questions: { blocking: [{}], open: [] },
    } as unknown as ClarificationState;
    const timeline = [{
      key: "a", kind: "mention", role: "planner", ts: "", payload: {},
    } as unknown as TimelineEvent];
    const state = deriveChatPending(task, clarification, timeline);
    expect(state.cindyMentionVisible).toBe(true);
    expect(state.awaitingQuestionMessage).toBe(false);
    expect(state.cindyPending).toBe(false);
  });

  it("filters timeline events by tab filter", () => {
    const events = [
      { key: "1", kind: "comment" },
      { key: "2", kind: "mention" },
      { key: "3", kind: "step" },
      { key: "4", kind: "delegation" },
      { key: "5", kind: "decision" },
    ] as unknown as TimelineEvent[];
    expect(filterTimelineEvents(events, "all").map((e) => e.key)).toEqual(
      ["1", "2", "3", "4", "5"]);
    expect(filterTimelineEvents(events, "dialog").map((e) => e.key)).toEqual(["1", "2"]);
    expect(filterTimelineEvents(events, "step").map((e) => e.key)).toEqual(["3", "4"]);
    expect(filterTimelineEvents(events, "decision").map((e) => e.key)).toEqual(["5"]);
  });
});
