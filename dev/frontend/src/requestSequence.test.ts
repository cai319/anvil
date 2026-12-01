import { describe, expect, it } from "vitest";
import { createLatestRequestGate } from "./requestSequence";

describe("createLatestRequestGate", () => {
  it("treats only the newest request as current", () => {
    const gate = createLatestRequestGate();
    const first = gate.begin();
    const second = gate.begin();

    expect(gate.isCurrent(first)).toBe(false);
    expect(gate.isCurrent(second)).toBe(true);
  });

  it("invalidates in-flight work when the selection changes", () => {
    const gate = createLatestRequestGate();
    const inFlight = gate.begin();
    gate.invalidate();

    expect(gate.isCurrent(inFlight)).toBe(false);
  });

  it("keeps a token current until a newer request or invalidation", () => {
    const gate = createLatestRequestGate();
    const token = gate.begin();
    expect(gate.isCurrent(token)).toBe(true);
    expect(gate.isCurrent(token + 1000)).toBe(false);
  });

  it("recovers after invalidation when a new request begins", () => {
    const gate = createLatestRequestGate();
    gate.invalidate();
    const token = gate.begin();
    expect(gate.isCurrent(token)).toBe(true);
  });
});
