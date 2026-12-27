import { expect, it } from "vitest";
import type { TimelineEvent } from "../../../app/api";
import { indexReplaySteps } from "./replaySteps";

it("seeks back and forth without re-reading the prefix or including future events", () => {
  let reads = 0;
  const events = [
    { step: "A", status: "running" },
    { step: "A", slice_id: "B", status: "planned" },
    { step: "A", status: "rework" },
    { step: "B", status: "failed" },
    { step: "B", status: "escalated" },
    { step: "C", status: "approved" },
    { step: "A", status: "rework_exhausted" },
  ].map((payload, i): TimelineEvent => ({
    key: "activity-" + i, ts: "same", role: "dev", task_id: "T1",
    get kind() { reads++; return i === 3 ? "comment" : "step"; },
    run_id: null, seq: null, workflow_id: null, step_id: null,
    cycle_key: null, execution_no: null, thread_id: null, reply_to: null, payload,
  }));
  const seek = indexReplaySteps(events, [{ step_id: "A" }, { step_id: "B" }]);
  for (const cursor of [7, 2, 1, 3, 4, 6, 5, 0]) {
    expect(Object.fromEntries(seek(cursor))).toEqual({
      A: cursor === 7 ? "failed" : cursor === 1 || cursor === 2 ? "running" : "pending",
      B: cursor >= 5 ? "submitted" : cursor >= 2 ? "approved" : "pending",
    });
  }
  // Adjacent comments, or steps outside this workflow, do not invalidate the snapshot.
  expect(seek(3)).toBe(seek(4));
  expect(seek(6)).toBe(seek(5));
  expect(seek(6)).not.toBe(seek(7));
  expect(reads).toBe(events.length);
});
