import { describe, expect, expectTypeOf, it } from "vitest";

import { parseAnvilEvent, type AnvilEvent, type SseTopic } from "./sse";
import type { TaskPayload } from "../../api/sseEvents.generated";

describe("parseAnvilEvent", () => {
  it("parses every documented topic", () => {
    const topics: SseTopic[] = ["connected", "tick", "task", "proposal"];
    for (const topic of topics) {
      const ev = parseAnvilEvent({ topic, payload: {}, at: "2026-01-01T00:00:00Z" });
      expect(ev?.topic).toBe(topic);
      expect(ev?.at).toBe("2026-01-01T00:00:00Z");
    }
  });

  it("keeps task payload fields addressable", () => {
    const ev = parseAnvilEvent({
      topic: "task",
      payload: { id: "T-1", kind: "plan", planner: "cindy" },
      at: "x",
    });
    expect(ev?.topic).toBe("task");
    if (ev?.topic === "task") {
      expect(ev.payload.id).toBe("T-1");
      expect(ev.payload.kind).toBe("plan");
      expect(ev.payload.planner).toBe("cindy");
    }
  });

  it("rejects unknown topics and malformed frames", () => {
    expect(parseAnvilEvent({ topic: "mystery", payload: {}, at: "x" })).toBeNull();
    expect(parseAnvilEvent(null)).toBeNull();
    expect(parseAnvilEvent("task")).toBeNull();
    expect(parseAnvilEvent({ payload: {}, at: "x" })).toBeNull();
  });

  it("defaults a missing payload to an empty object", () => {
    const ev = parseAnvilEvent({ topic: "proposal", at: "x" });
    expect(ev?.payload).toEqual({});
  });

  it("preserves the envelope schema version and defaults it when absent", () => {
    const withVersion = parseAnvilEvent({
      topic: "task",
      payload: {},
      event_schema_version: 7,
      at: "x",
    });
    expect(withVersion?.event_schema_version).toBe(7);
    const withoutVersion = parseAnvilEvent({ topic: "task", payload: {}, at: "x" });
    expect(withoutVersion?.event_schema_version).toBe(2);
  });
});

describe("AnvilEvent is a discriminated union on topic", () => {
  it("narrows the payload type from the topic", () => {
    const ev: AnvilEvent = {
      topic: "task",
      payload: { id: "T-1" },
      event_schema_version: 2,
      at: "x",
    };
    if (ev.topic === "task") {
      expectTypeOf(ev.payload).toEqualTypeOf<TaskPayload>();
      expectTypeOf(ev.payload.id).toEqualTypeOf<string | null | undefined>();
    }
  });
});
