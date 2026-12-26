/**
 * Pure SSE connection-state machine shared by the client and the shell banner.
 *
 * The event stream reconnects with backoff; users must be able to tell when the
 * UI has stopped receiving live data. Keeping the transitions pure makes the
 * "disconnect/reconnect is visible" behaviour unit testable.
 */

export type SseState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface SseStatus {
  state: SseState;
  /** Consecutive reconnect attempts; reset when the stream opens. */
  attempt: number;
  everConnected: boolean;
  stalledPhase?: string;
}

export type SseStatusEvent =
  | "connecting"
  | "open"
  | "connected"
  | "error"
  | "closed"
  | { scheduler: unknown };

export const INITIAL_SSE_STATUS: SseStatus = {
  state: "idle",
  attempt: 0,
  everConnected: false,
};

/** Advance the connection state machine. */
export function reduceSseStatus(status: SseStatus, event: SseStatusEvent): SseStatus {
  if (typeof event === "object") {
    const stalledPhase = typeof event.scheduler === "string" && event.scheduler ? event.scheduler : undefined;
    return stalledPhase === status.stalledPhase ? status : { ...status, stalledPhase };
  }
  switch (event) {
    case "connecting":
      return {
        ...status,
        state: status.everConnected || status.attempt > 0 ? "reconnecting" : "connecting",
      };
    case "open":
    case "connected":
      return { ...status, state: "open", attempt: 0, everConnected: true };
    case "error":
      return {
        ...status,
        state: "reconnecting",
        attempt: status.attempt + 1,
      };
    case "closed":
      return { state: "closed", attempt: 0, everConnected: false };
    default:
      return status;
  }
}

/** Whether the UI is currently missing live updates and should warn the user. */
export function isSseDegraded(status: SseStatus): boolean {
  return status.state === "reconnecting";
}

/** Banner text for a degraded stream, or null when healthy. */
export function describeSseStatus(status: SseStatus): string | null {
  if (status.state === "reconnecting") {
    const attempt = status.attempt > 1 ? `（第 ${status.attempt} 次）` : "";
    return `实时连接已断开，正在重连${attempt}…数据可能不是最新的`;
  }
  if (status.state === "closed" && status.everConnected) {
    return "实时连接已断开。";
  }
  return null;
}
