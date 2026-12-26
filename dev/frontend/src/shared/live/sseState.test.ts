import { describe, expect, it } from "vitest";

import {
  INITIAL_SSE_STATUS,
  describeSseStatus,
  isSseDegraded,
  reduceSseStatus,
  type SseStatus,
} from "./sseState";

describe("reduceSseStatus", () => {
  it("starts idle and becomes connecting", () => {
    expect(INITIAL_SSE_STATUS.state).toBe("idle");
    const connecting = reduceSseStatus(INITIAL_SSE_STATUS, "connecting");
    expect(connecting.state).toBe("connecting");
    expect(isSseDegraded(connecting)).toBe(false);
  });

  it("marks the stream healthy on open/connected", () => {
    const open = reduceSseStatus(INITIAL_SSE_STATUS, "open");
    expect(open.state).toBe("open");
    expect(open.everConnected).toBe(true);
    expect(isSseDegraded(open)).toBe(false);
  });

  it("degrades after an error and counts reconnect attempts", () => {
    const open = reduceSseStatus(INITIAL_SSE_STATUS, "open");
    const error = reduceSseStatus(open, "error");
    expect(error.state).toBe("reconnecting");
    expect(error.attempt).toBe(1);
    expect(isSseDegraded(error)).toBe(true);

    const retrying = reduceSseStatus(error, "connecting");
    expect(retrying.state).toBe("reconnecting");
    expect(isSseDegraded(retrying)).toBe(true);

    const reconnected = reduceSseStatus(retrying, "connected");
    expect(reconnected.state).toBe("open");
    expect(reconnected.attempt).toBe(0);
    expect(isSseDegraded(reconnected)).toBe(false);
  });

  it("reports closed once all subscribers leave", () => {
    const open = reduceSseStatus(INITIAL_SSE_STATUS, "open");
    const closed = reduceSseStatus(open, "closed");
    expect(closed.state).toBe("closed");
    expect(closed.everConnected).toBe(false);
    expect(isSseDegraded(closed)).toBe(false);
  });
});

describe("describeSseStatus", () => {
  it("returns null while healthy", () => {
    expect(describeSseStatus(INITIAL_SSE_STATUS)).toBeNull();
    expect(describeSseStatus({ state: "open", attempt: 0, everConnected: true })).toBeNull();
  });

  it("describes a reconnecting stream with the attempt count", () => {
    const status: SseStatus = { state: "reconnecting", attempt: 2, everConnected: true };
    const text = describeSseStatus(status);
    expect(text).toContain("重连");
    expect(text).toContain("第 2 次");
  });
});

describe("scheduler progress", () => {
  it("distinguishes a connected but stalled scheduler from a stream outage", () => {
    const paused = reduceSseStatus(INITIAL_SSE_STATUS, { scheduler: "recovery.pump_created" });
    const connected = reduceSseStatus(paused, "connected");
    expect(isSseDegraded(connected)).toBe(false);
    expect(connected.stalledPhase).toBe("recovery.pump_created");
    expect(reduceSseStatus(connected, { scheduler: "recovery.pump_created" })).toBe(connected);
    const disconnected = reduceSseStatus(connected, "error");
    expect(disconnected.stalledPhase).toBe(connected.stalledPhase);
    const healthy = reduceSseStatus(disconnected, { scheduler: undefined });
    expect(healthy.stalledPhase).toBeUndefined();
    expect(isSseDegraded(healthy)).toBe(true);
  });
});
