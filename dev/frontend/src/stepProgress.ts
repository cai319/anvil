/**
 * Single frontend vocabulary for Slice/Step completion.
 *
 * The backend read model is the source of done/total/aggregate; these helpers
 * are the fallback used when a payload is older or a summary is absent. They
 * must stay identical to `anvil.status_vocab.STEP_DONE_STATUSES` and
 * `services.slice_state.aggregate_status`.
 */

export const DONE_STATUSES: ReadonlySet<string> = new Set(["approved", "skipped"]);

export const AGGREGATE_PRIORITY = [
  "failed",
  "rejected",
  "running",
  "submitted",
] as const;

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

export function isDoneStatus(status: unknown): boolean {
  return DONE_STATUSES.has(text(status));
}

export function countDone(items: ReadonlyArray<{ status?: unknown }>): number {
  return items.filter((item) => isDoneStatus(item.status)).length;
}

/** Aggregate Slice statuses into a Cycle/Loop status. */
export function aggregateStatus(statuses: ReadonlyArray<unknown>): string {
  const values = statuses.map((status) => text(status) || "pending");
  for (const wanted of AGGREGATE_PRIORITY) {
    if (values.includes(wanted)) return wanted;
  }
  if (values.length > 0 && values.every((status) => DONE_STATUSES.has(status))) {
    return "approved";
  }
  return "pending";
}

export function progressOf(
  items: ReadonlyArray<{ status?: unknown }>,
): { done: number; total: number; aggregateStatus: string } {
  return {
    done: countDone(items),
    total: items.length,
    aggregateStatus: aggregateStatus(items.map((item) => item.status)),
  };
}
