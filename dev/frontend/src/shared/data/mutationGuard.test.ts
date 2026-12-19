import { describe, expect, it } from "vitest";
import { createMutationGate } from "./mutationGuard";

describe("createMutationGate", () => {
  it("blocks a duplicate in-flight mutation for the same key", () => {
    const gate = createMutationGate();
    expect(gate.begin("review:task-1")).toBe(true);
    expect(gate.begin("review:task-1")).toBe(false);
    expect(gate.isBusy("review:task-1")).toBe(true);

    gate.end("review:task-1");
    expect(gate.isBusy("review:task-1")).toBe(false);
    expect(gate.begin("review:task-1")).toBe(true);
  });

  it("tracks independent keys separately", () => {
    const gate = createMutationGate();
    expect(gate.begin("approve:draft-1")).toBe(true);
    expect(gate.begin("reject:draft-1")).toBe(true);
    expect(gate.begin("approve:draft-1")).toBe(false);
    expect(gate.activeKeys()).toEqual(["approve:draft-1", "reject:draft-1"]);

    gate.end("approve:draft-1");
    expect(gate.isBusy("approve:draft-1")).toBe(false);
    expect(gate.isBusy("reject:draft-1")).toBe(true);
  });

  it("ignores end for an unknown key", () => {
    const gate = createMutationGate();
    expect(() => gate.end("never-started")).not.toThrow();
    expect(gate.activeKeys()).toEqual([]);
  });

  it("reports whether any mutation is active", () => {
    const gate = createMutationGate();
    expect(gate.anyBusy()).toBe(false);
    gate.begin("a");
    expect(gate.anyBusy()).toBe(true);
    gate.end("a");
    expect(gate.anyBusy()).toBe(false);
  });
});
