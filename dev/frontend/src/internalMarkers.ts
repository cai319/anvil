/** Internal agent blocks that are parsed by the engine and must not render. */

const SLICE_CRITERIA_BLOCK =
  /```anvil-slice-criteria[ \t]*\r?\n?([\s\S]*?)```/gi;

/** Remove `anvil-slice-criteria` fenced blocks from user-visible text. */
export function stripSliceCriteria(text: string): string {
  return text.replace(SLICE_CRITERIA_BLOCK, "").trim();
}
