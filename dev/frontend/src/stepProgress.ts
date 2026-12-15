/**
 * Single frontend vocabulary for Slice/Step completion.
 *
 * The backend read model is the source of done/total/aggregate; these helpers
 * are the fallback used when a payload is older or a summary is absent. They
 * must stay identical to `anvil.status_vocab.STEP_DONE_STATUSES`.
 *
 * Status aggregation itself lives only in ``workflowViewModel.ts``.
 */

export const DONE_STATUSES: ReadonlySet<string> = new Set(["approved", "skipped"]);

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

export function isDoneStatus(status: unknown): boolean {
  return DONE_STATUSES.has(text(status));
}

export function countDone(items: ReadonlyArray<{ status?: unknown }>): number {
  return items.filter((item) => isDoneStatus(item.status)).length;
}
