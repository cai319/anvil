/**
 * Compatibility helpers for Slice/Step completion. The vocabulary and
 * transition predicates now live in `transitions.ts`; these wrappers keep old
 * call sites on the same completion rule as the backend
 * `anvil.status_vocab.STEP_DONE_STATUSES`.
 */
import { isDoneSliceStatus } from "./transitions";
import { SLICE_DONE_STATUSES } from "./vocabulary";

export const DONE_STATUSES: ReadonlySet<string> = new Set(SLICE_DONE_STATUSES);

export function isDoneStatus(status: unknown): boolean {
  return isDoneSliceStatus(status);
}

export function countDone(items: ReadonlyArray<{ status?: unknown }>): number {
  return items.filter((item) => isDoneStatus(item.status)).length;
}
